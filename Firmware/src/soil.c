/*
 * Capacitive soil moisture sensor v2.0 on A0 (dev kit).
 * The output falls as the soil gets wetter: about 2.5 V in air and 1.1 V in
 * water at 3.3 V supply, but every probe differs, so the raw millivolts are
 * logged for calibration (CONFIG_SYLVAECHO_SOIL_DRY_MV / _WET_MV).
 */
#include <zephyr/kernel.h>
#include <zephyr/drivers/adc.h>
#include <zephyr/logging/log.h>

#include "soil.h"

LOG_MODULE_REGISTER(soil, LOG_LEVEL_INF);

#define SOIL_SAMPLES 16

static const struct adc_dt_spec a0 = ADC_DT_SPEC_GET(DT_PATH(zephyr_user));

int soil_init(void)
{
	if (!adc_is_ready_dt(&a0)) {
		LOG_ERR("ADC not ready");
		return -ENODEV;
	}
	return adc_channel_setup_dt(&a0);
}

uint8_t soil_read_pct(void)
{
	int16_t raw;
	int32_t sum = 0;
	struct adc_sequence seq = {
		.buffer = &raw,
		.buffer_size = sizeof(raw),
		.calibrate = true,
	};

	if (adc_sequence_init_dt(&a0, &seq)) {
		return 0xFF;
	}
	for (int i = 0; i < SOIL_SAMPLES; i++) {
		if (adc_read_dt(&a0, &seq)) {
			return 0xFF;
		}
		seq.calibrate = false;
		sum += raw;
	}
	int32_t mv = sum / SOIL_SAMPLES;

	adc_raw_to_millivolts_dt(&a0, &mv);

	const int32_t dry = CONFIG_SYLVAECHO_SOIL_DRY_MV, wet = CONFIG_SYLVAECHO_SOIL_WET_MV;
	int32_t pct = (dry - mv) * 100 / (dry - wet);

	pct = CLAMP(pct, 0, 100);
	LOG_INF("soil: %d mV -> %d %%", mv, pct);
	return (uint8_t)pct;
}
