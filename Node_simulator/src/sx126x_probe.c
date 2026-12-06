/*
 * Direct SPI check of the SX126x radio (see sx126x_probe.h).
 *
 * The Zephyr LoRa driver leaves the chip in sleep after init. In sleep BUSY
 * is high and the first falling edge of NSS wakes the chip, so the probe
 * starts with GetStatus (the usual wake-up command) without waiting for BUSY,
 * then waits for BUSY to drop. The driver still believes the chip sleeps and
 * sends its own wake-up before its next command, which is harmless.
 */

#include <string.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/spi.h>
#include <zephyr/kernel.h>

#include "sx126x_probe.h"

#define LORA_NODE DT_ALIAS(lora0)

#define SX126X_GET_STATUS        0xC0
#define SX126X_READ_REGISTER     0x1D
#define SX126X_GET_DEVICE_ERRORS 0x17
#define SX126X_CLR_DEVICE_ERRORS 0x07
#define SX126X_SET_STANDBY       0x80
#define SX126X_STDBY_RC          0x00
#define SX126X_STDBY_XOSC        0x01
#define SX126X_ERR_XOSC_START    BIT(5)
#define SX126X_REG_VERSION       0x0320
#define SX126X_NOP               0x00

static const struct spi_dt_spec bus =
	SPI_DT_SPEC_GET(LORA_NODE, SPI_WORD_SET(8) | SPI_TRANSFER_MSB | SPI_OP_MODE_CONTROLLER);
static const struct gpio_dt_spec busy = GPIO_DT_SPEC_GET(LORA_NODE, busy_gpios);
static const struct gpio_dt_spec nreset = GPIO_DT_SPEC_GET(LORA_NODE, reset_gpios);

static int wait_not_busy(uint32_t timeout_ms)
{
	const int64_t end = k_uptime_get() + timeout_ms;

	while (gpio_pin_get_dt(&busy) > 0) {
		if (k_uptime_get() > end) {
			return -ETIMEDOUT;
		}
		k_busy_wait(100);
	}
	return 0;
}

static int xfer(const uint8_t *tx, uint8_t *rx, size_t len)
{
	const struct spi_buf tb = {.buf = (void *)tx, .len = len};
	const struct spi_buf rb = {.buf = rx, .len = len};
	const struct spi_buf_set ts = {.buffers = &tb, .count = 1};
	const struct spi_buf_set rs = {.buffers = &rb, .count = 1};

	return spi_transceive_dt(&bus, &ts, &rs);
}

/* Send a command once BUSY is low, then wait for the chip to finish it. */
static int command(const uint8_t *tx, uint8_t *rx, size_t len)
{
	int ret = wait_not_busy(20);

	if (ret == 0) {
		ret = xfer(tx, rx, len);
	}
	if (ret == 0) {
		ret = wait_not_busy(20);
	}
	return ret;
}

static int read_version(struct sx126x_probe_info *info)
{
	uint8_t tx[20] = {0};
	uint8_t rx[20] = {0};
	int ret;

	tx[0] = SX126X_READ_REGISTER;
	tx[1] = SX126X_REG_VERSION >> 8;
	tx[2] = SX126X_REG_VERSION & 0xFF;
	tx[3] = SX126X_NOP;
	ret = command(tx, rx, sizeof(rx));
	if (ret < 0) {
		return ret;
	}
	for (int i = 0; i < 16; i++) {
		const uint8_t c = rx[4 + i];

		info->version[i] = (c >= 0x20 && c < 0x7F) ? (char)c : (c ? '?' : '\0');
		if (c == 0) {
			break;
		}
	}
	info->version[16] = '\0';
	info->found = strncmp(info->version, "SX126", 5) == 0;
	return info->found ? 0 : -ENODEV;
}

int sx126x_preinit_check(struct sx126x_probe_info *info, uint32_t *busy_ms)
{
	int64_t t0;
	int ret;

	memset(info, 0, sizeof(*info));
	*busy_ms = 0;

	if (!spi_is_ready_dt(&bus) || !gpio_is_ready_dt(&busy) || !gpio_is_ready_dt(&nreset)) {
		return -ENODEV;
	}

	/* Hold the chip in reset for 2 ms, release it, time how long BUSY stays high */
	if (gpio_pin_configure_dt(&busy, GPIO_INPUT) < 0 ||
	    gpio_pin_configure_dt(&nreset, GPIO_OUTPUT_ACTIVE) < 0) {
		return -EIO;
	}
	k_msleep(2);
	gpio_pin_set_dt(&nreset, 0);
	t0 = k_uptime_get();
	k_busy_wait(200);
	ret = wait_not_busy(100);
	*busy_ms = (uint32_t)(k_uptime_get() - t0);
	if (ret < 0) {
		return -ETIMEDOUT;
	}

	return read_version(info);
}

static int simple_cmd(uint8_t op, uint8_t p0, uint8_t p1, size_t len)
{
	const uint8_t tx[3] = {op, p0, p1};
	uint8_t rx[3];

	return command(tx, rx, len);
}

static int get_errors(uint16_t *errors)
{
	const uint8_t tx[4] = {SX126X_GET_DEVICE_ERRORS, SX126X_NOP, SX126X_NOP, SX126X_NOP};
	uint8_t rx[4] = {0};
	int ret = command(tx, rx, sizeof(rx));

	*errors = ((uint16_t)rx[2] << 8) | rx[3];
	return ret;
}

int sx126x_probe(struct sx126x_probe_info *info)
{
	uint8_t tx[20] = {0};
	uint8_t rx[20] = {0};
	int ret;

	memset(info, 0, sizeof(*info));

	if (!spi_is_ready_dt(&bus) || !gpio_is_ready_dt(&busy)) {
		return -ENODEV;
	}

	/* Wake-up: GetStatus without waiting for BUSY (BUSY is high in sleep). */
	tx[0] = SX126X_GET_STATUS;
	ret = xfer(tx, rx, 2);
	if (ret < 0) {
		return ret;
	}
	ret = wait_not_busy(50);
	if (ret < 0) {
		return ret; /* BUSY stuck high: wrong BUSY/RESET pin or no radio */
	}

	ret = read_version(info);
	if (ret < 0) {
		return ret; /* SPI reads garbage: no radio, or wrong SPI/NSS pins */
	}

	/* Errors latched since power-up. With a TCXO, XOSC_START is normally set
	 * here: the chip tried its oscillator before the driver told it (DIO3)
	 * to power the TCXO.
	 */
	ret = get_errors(&info->boot_errors);
	if (ret < 0) {
		return ret;
	}

	/* TCXO test: clear the errors, switch to STDBY_XOSC (runs on the TCXO),
	 * then read the errors and the chip mode again.
	 */
	ret = simple_cmd(SX126X_CLR_DEVICE_ERRORS, 0x00, 0x00, 3);
	if (ret == 0) {
		ret = simple_cmd(SX126X_SET_STANDBY, SX126X_STDBY_XOSC, 0, 2);
	}
	if (ret == 0) {
		k_msleep(10);
		ret = get_errors(&info->tcxo_errors);
	}
	if (ret == 0) {
		memset(tx, 0, sizeof(tx));
		tx[0] = SX126X_GET_STATUS;
		ret = command(tx, rx, 2);
		info->status = rx[1];
	}
	/* Back to STDBY_RC with a clean error register for the driver */
	(void)simple_cmd(SX126X_SET_STANDBY, SX126X_STDBY_RC, 0, 2);
	(void)simple_cmd(SX126X_CLR_DEVICE_ERRORS, 0x00, 0x00, 3);
	if (ret < 0) {
		return ret;
	}
	info->tcxo_ok = ((info->status >> 4) & 0x7) == 3 &&
			!(info->tcxo_errors & SX126X_ERR_XOSC_START);

	return 0;
}

const char *sx126x_mode_str(uint8_t status)
{
	switch ((status >> 4) & 0x7) {
	case 2:
		return "STDBY_RC";
	case 3:
		return "STDBY_XOSC";
	case 4:
		return "FS";
	case 5:
		return "RX";
	case 6:
		return "TX";
	default:
		return "unknown";
	}
}

void sx126x_errors_str(uint16_t op_errors, char *buf, size_t len)
{
	static const char *const names[] = {
		"RC64K_CALIB", "RC13M_CALIB", "PLL_CALIB", "ADC_CALIB", "IMG_CALIB",
		"XOSC_START", "PLL_LOCK", "bit7", "PA_RAMP",
	};
	size_t pos = 0;

	if (len == 0) {
		return;
	}
	buf[0] = '\0';
	if (op_errors == 0) {
		snprintk(buf, len, "none");
		return;
	}
	for (size_t i = 0; i < ARRAY_SIZE(names); i++) {
		if ((op_errors & BIT(i)) && pos < len) {
			pos += snprintk(&buf[pos], len - pos, "%s%s", pos ? "," : "", names[i]);
		}
	}
}

void sx126x_probe_report(const struct sx126x_probe_info *info, char *buf, size_t len)
{
	char boot[64];
	char tcxo[64];

	sx126x_errors_str(info->boot_errors, boot, sizeof(boot));
	sx126x_errors_str(info->tcxo_errors, tcxo, sizeof(tcxo));

	if (info->tcxo_ok) {
		snprintk(buf, len,
			 "version \"%s\", TCXO OK (%s, errors: %s), flags latched at power-up: "
			 "%s%s",
			 info->version, sx126x_mode_str(info->status), tcxo, boot,
			 (info->boot_errors == BIT(5)) ? " (normal with a TCXO)" : "");
	} else {
		snprintk(buf, len,
			 "version \"%s\", TCXO FAULT (mode %s, errors: %s) - check the DIO3 "
			 "TCXO voltage",
			 info->version, sx126x_mode_str(info->status), tcxo);
	}
}
