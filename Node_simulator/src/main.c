/*
 * SylvaEcho node simulator
 * Seeed XIAO nRF52840 (or nRF52840 Sense) + Wio-SX1262 for XIAO, Zephyr RTOS
 *
 * Sends the test cycle in scenarios.c, one report every CONFIG_SIM_STEP_S
 * seconds, over the same LoRa link as the real node (Firmware/src/config.h:
 * 865.0625 MHz, SF10, BW 125 kHz, CR 4/5, private sync word). Each report is
 * packed by payload_pack() and signed by auth_seal(), the node's own code, so the
 * gateway and the Canopy server treat it exactly like real data: it must come
 * from a registered tree (CONFIG_SIM_NODE_ID) with the right key.
 *
 * - USB serial: one line per report with what the dashboard should show.
 * - LEDs: blue = transmitting, green flash = sent, red = radio fault or no key.
 * - Opening the port at 1200 baud and closing it restarts the board into its
 *   UF2 bootloader (west flash -r uf2 does this).
 */

#include <stdarg.h>
#include <string.h>

#include <hal/nrf_power.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/lora.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#include <zephyr/random/random.h>
#include <zephyr/sys/printk-hooks.h>
#include <zephyr/sys/printk.h>
#include <zephyr/sys/reboot.h>

#include "auth.h"
#include "config.h"
#include "payload.h"
#include "scenarios.h"
#include "sx126x_probe.h"

#define UF2_BOOTLOADER_MAGIC 0x57 /* Adafruit nRF52 bootloader: start in UF2 mode */

static const struct device *const lora = DEVICE_DT_GET(DT_ALIAS(lora0));
static const struct device *const console = DEVICE_DT_GET(DT_CHOSEN(zephyr_console));
static const struct gpio_dt_spec led_red = GPIO_DT_SPEC_GET(DT_ALIAS(led0), gpios);
static const struct gpio_dt_spec led_green = GPIO_DT_SPEC_GET(DT_ALIAS(led1), gpios);
static const struct gpio_dt_spec led_blue = GPIO_DT_SPEC_GET(DT_ALIAS(led2), gpios);

static K_MUTEX_DEFINE(print_lock);
static bool signed_reports;
static uint16_t seq;
static uint32_t n_sent, n_failed;

/*
 * Zephyr 4.5's USB CDC ACM console drops output beyond each 64-byte USB packet
 * until that packet is sent, and flow control would block forever when no
 * computer reads the port. So printk is paced: after 48 bytes or a newline,
 * sleep 3 ms.
 */
static printk_hook_fn_t usb_console_out;

static int paced_console_out(int c)
{
	static uint32_t n;
	const int ret = usb_console_out(c);

	if (++n >= 48 || c == '\n') {
		n = 0;
		if (!k_is_in_isr()) {
			k_msleep(3);
		}
	}
	return ret;
}

static __printf_like(1, 2) void say(const char *fmt, ...)
{
	const int64_t ms = k_uptime_get();
	va_list ap;

	k_mutex_lock(&print_lock, K_FOREVER);
	printk("[%5u.%03u] ", (uint32_t)(ms / 1000), (uint32_t)(ms % 1000));
	va_start(ap, fmt);
	vprintk(fmt, ap);
	va_end(ap);
	printk("\n");
	k_mutex_unlock(&print_lock);
}

static void led_flash(const struct gpio_dt_spec *led, int ms)
{
	gpio_pin_set_dt(led, 1);
	k_msleep(ms);
	gpio_pin_set_dt(led, 0);
}

/* Reboot into the UF2 bootloader on a 1200-baud touch, like the Arduino IDE. */
static void port_watch_thread(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	for (;;) {
		uint32_t baud = 0, dtr = 0;

		(void)uart_line_ctrl_get(console, UART_LINE_CTRL_BAUD_RATE, &baud);
		(void)uart_line_ctrl_get(console, UART_LINE_CTRL_DTR, &dtr);
		if (baud == 1200 && !dtr) {
			printk("\n1200 baud touch: restarting into the UF2 bootloader\n");
			k_msleep(50);
			nrf_power_gpregret_set(NRF_POWER, 0, UF2_BOOTLOADER_MAGIC);
			sys_reboot(SYS_REBOOT_COLD);
		}
		k_msleep(100);
	}
}

K_THREAD_DEFINE(port_watch, 1024, port_watch_thread, NULL, NULL, NULL, 10, 0, 500);

static void radio_fault_forever(int err)
{
	for (;;) {
		say("ERROR: no working SX126x radio (%d). Check that the Wio-SX1262 is fully "
		    "seated on the XIAO headers, then reset.", err);
		for (int i = 0; i < 10; i++) {
			led_flash(&led_red, 100);
			k_msleep(400);
		}
	}
}

static int radio_start(void)
{
	struct sx126x_probe_info info;
	char line[160];
	uint32_t busy_ms;
	int err = sx126x_preinit_check(&info, &busy_ms);

	if (err == -ETIMEDOUT) {
		say("ERROR: SX126x BUSY (D3) stays high after reset: radio not seated?");
		return err;
	} else if (err < 0) {
		say("ERROR: no SX126x on SPI (%d): check NSS (D4) and SPI (D8-D10)", err);
		return err;
	}
	err = device_init(lora);
	if ((err < 0 && err != -EALREADY) || !device_is_ready(lora)) {
		say("ERROR: LoRa driver start failed: %d", err);
		return err < 0 ? err : -ENODEV;
	}
	err = sx126x_probe(&info);
	if (err < 0) {
		return err;
	}
	sx126x_probe_report(&info, line, sizeof(line));
	say("SX126x found: %s", line);

	struct lora_modem_config c = {
		.frequency = LORA_FREQ_HZ,
		.bandwidth = LORA_BW,
		.datarate = LORA_SF,
		.coding_rate = LORA_CR,
		.preamble_len = 8,
		.tx_power = CONFIG_SIM_TX_POWER_DBM,
		.tx = true,
		.iq_inverted = false,
		.public_network = false,
	};

	err = lora_config(lora, &c);
	if (err < 0) {
		say("ERROR: lora_config failed: %d", err);
	}
	return err;
}

static int send_report(struct report *r)
{
	uint8_t buf[PAYLOAD_MAX_LEN];

	r->node_id = CONFIG_SIM_NODE_ID;
	r->seq = seq++;

	size_t len = auth_seal(buf, payload_pack(r, buf, sizeof(buf)), sizeof(buf));

	gpio_pin_set_dt(&led_blue, 1);
	int err = lora_send(lora, buf, len);

	gpio_pin_set_dt(&led_blue, 0);
	if (err == 0) {
		n_sent++;
		led_flash(&led_green, 60);
	} else {
		n_failed++;
		led_flash(&led_red, 300);
	}
	return err < 0 ? err : (int)len;
}

static void print_banner(void)
{
	k_mutex_lock(&print_lock, K_FOREVER);
	printk("\n=========================================================\n");
	printk(" SylvaEcho node simulator  |  XIAO nRF52840 + Wio-SX1262\n");
	printk("---------------------------------------------------------\n");
	printk(" Tree   : node %d (0x%04X); register it in the dashboard\n", CONFIG_SIM_NODE_ID,
	       CONFIG_SIM_NODE_ID);
	printk(" Key    : %s\n", signed_reports ? "set: reports are signed"
					   : "MISSING: reports unsigned, the server rejects them");
	printk(" Radio  : %u Hz, SF10, BW 125 kHz, CR 4/5, %d dBm\n", LORA_FREQ_HZ,
	       CONFIG_SIM_TX_POWER_DBM);
	printk(" Cycle  : %d reports, one every %d s\n", scenario_count(), CONFIG_SIM_STEP_S);
	printk("=========================================================\n\n");
	k_mutex_unlock(&print_lock);
}

int main(void)
{
	usb_console_out = __printk_get_hook();
	if (usb_console_out != NULL) {
		__printk_hook_install(paced_console_out);
	}
	gpio_pin_configure_dt(&led_red, GPIO_OUTPUT_INACTIVE);
	gpio_pin_configure_dt(&led_green, GPIO_OUTPUT_INACTIVE);
	gpio_pin_configure_dt(&led_blue, GPIO_OUTPUT_INACTIVE);
	led_flash(&led_green, 200);

	k_msleep(CONFIG_SIM_STARTUP_DELAY_MS); /* let the USB monitor attach */
	say("Booting SylvaEcho node simulator on %s", CONFIG_BOARD_TARGET);

	int err = radio_start();

	if (err < 0) {
		radio_fault_forever(err);
	}

	/* Fresh boot epoch (replay protection) and a random sequence start, so the
	 * server never mistakes a report after a reboot for a duplicate. */
	signed_reports = auth_init(CONFIG_SYLVAECHO_AUTH_KEY, sys_rand32_get()) == 0;
	seq = (uint16_t)sys_rand32_get();
	print_banner();

	struct report r;

	scenario_boot(&r);
	err = send_report(&r);
	say("boot report -> %d bytes (%s)", err, signed_reports ? "signed" : "UNSIGNED");

	for (uint32_t cycle = 1;; cycle++) {
		for (int i = 0; i < scenario_count(); i++) {
			k_sleep(K_SECONDS(CONFIG_SIM_STEP_S));
			const struct scenario *s = scenario_fill(i, &r);
			const uint16_t this_seq = seq;

			err = send_report(&r);
			if (err < 0) {
				say("cycle %u, %2d/%d %s: LoRa send FAILED (%d)", cycle, i + 1,
				    scenario_count(), s->name, err);
				continue;
			}
			say("cycle %u, %2d/%d %s: %d bytes, seq %u%s", cycle, i + 1,
			    scenario_count(), s->name, err, this_seq,
			    signed_reports ? "" : ", UNSIGNED");
			say("            dashboard: %s", s->expect);
			if (!signed_reports) {
				led_flash(&led_red, 100);
			}
		}
		say("cycle %u done: %u sent, %u failed", cycle, n_sent, n_failed);
	}
	return 0;
}
