/*
 * Direct SPI check of the SX126x radio, run once at boot before the LoRa
 * driver is used. Reads the chip's version string (proves SPI, NSS and
 * BUSY wiring), then clears the error register and switches the chip to
 * STDBY_XOSC, which only works when the DIO3-powered TCXO starts.
 *
 * From the LoRa text-link bring-up apps (known good on the Wio-SX1262).
 */

#ifndef SX126X_PROBE_H_
#define SX126X_PROBE_H_

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

struct sx126x_probe_info {
	char version[17];     /* e.g. "SX1261 V2D 2D02" (same string on SX1262) */
	uint16_t boot_errors; /* errors latched since power-up (XOSC_START is normal
			       * with a TCXO: set before DIO3 powers it) */
	uint16_t tcxo_errors; /* errors after clearing and switching to STDBY_XOSC */
	uint8_t status;       /* GetStatus byte in STDBY_XOSC */
	bool tcxo_ok;         /* STDBY_XOSC reached with no XOSC_START error */
	bool found;
};

/*
 * Check run BEFORE the LoRa driver starts (the lora0 node is marked
 * zephyr,deferred-init, main() calls device_init() afterwards). Pulses NRESET,
 * times how long BUSY stays high (*busy_ms, normally a few ms) and reads the
 * version register. The driver's own start-up waits for BUSY without a
 * timeout, so a wiring fault would otherwise hang the board silently.
 * Returns 0, -ETIMEDOUT (BUSY never fell), -ENODEV (no SX126x on SPI) or
 * another negative errno.
 */
int sx126x_preinit_check(struct sx126x_probe_info *info, uint32_t *busy_ms);

/* Run AFTER the driver started: version, power-up error flags and a TCXO
 * start test. Returns 0 when an SX126x answered, negative errno otherwise.
 */
int sx126x_probe(struct sx126x_probe_info *info);

/* Human readable chip mode from the status byte, e.g. "STDBY_RC". */
const char *sx126x_mode_str(uint8_t status);

/* Comma separated names of the bits set in op_errors ("none" if zero). */
void sx126x_errors_str(uint16_t op_errors, char *buf, size_t len);

/* One-line summary of a successful probe for the log. */
void sx126x_probe_report(const struct sx126x_probe_info *info, char *buf, size_t len);

#endif /* SX126X_PROBE_H_ */
