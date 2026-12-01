/*
 * Audio from an analog microphone module (MAX4466) on A0, for the dev kit.
 *
 * The SAADC's own sampling timer paces the conversions, so each adc_read()
 * fills one 100 ms block at about 16 kHz with no CPU work per sample.
 * The module's output sits at half the supply; each block has its mean
 * removed and is scaled to 16-bit PCM before it reaches features_push(), the
 * same path the PDM microphone uses.
 */
#include <zephyr/kernel.h>
#include <zephyr/drivers/adc.h>
#include <zephyr/logging/log.h>

#include "audio.h"
#include "config.h"

LOG_MODULE_REGISTER(audio, LOG_LEVEL_INF);

/* 62 us between samples = 16.13 kHz (the SAADC timer counts in 1/16 us). */
#define ADC_INTERVAL_US 62
/* 12-bit samples to 16-bit PCM */
#define PCM_SCALE       16

static const struct adc_dt_spec mic = ADC_DT_SPEC_GET(DT_PATH(zephyr_user));
static int16_t block[AUDIO_BLOCK_SAMPLES];
static bool calibrated;

int audio_init(void)
{
	if (!adc_is_ready_dt(&mic)) {
		LOG_ERR("ADC not ready");
		return -ENODEV;
	}
	int err = adc_channel_setup_dt(&mic);

	if (err) {
		LOG_ERR("A0 channel setup failed: %d", err);
	}
	return err;
}

/* Mean-remove and scale one block in place. Returns the block's peak-to-peak
 * in raw ADC counts, for the level log. */
static int to_pcm(int16_t *s, size_t n)
{
	int32_t sum = 0;
	int16_t lo = INT16_MAX, hi = INT16_MIN;

	for (size_t i = 0; i < n; i++) {
		sum += s[i];
		lo = MIN(lo, s[i]);
		hi = MAX(hi, s[i]);
	}
	int32_t mean = sum / (int32_t)n;

	for (size_t i = 0; i < n; i++) {
		s[i] = (int16_t)CLAMP((s[i] - mean) * PCM_SCALE, INT16_MIN, INT16_MAX);
	}
	return hi - lo;
}

int audio_capture(struct audio_features *f, int ms)
{
	struct adc_sequence_options opt = {
		.interval_us = ADC_INTERVAL_US,
		.extra_samplings = AUDIO_BLOCK_SAMPLES - 1,
	};
	struct adc_sequence seq = {
		.options = &opt,
		.buffer = block,
		.buffer_size = sizeof(block),
		.calibrate = !calibrated,
	};
	int blocks = ms / AUDIO_BLOCK_MS;
	int peak = 0;
	int err = adc_sequence_init_dt(&mic, &seq);
	int64_t t0 = k_uptime_get();

	if (err) {
		return err;
	}
	/* The first block is dropped, as with the PDM mic. */
	for (int i = 0; i <= blocks; i++) {
		err = adc_read_dt(&mic, &seq);
		if (err) {
			LOG_ERR("A0 read failed: %d", err);
			return err;
		}
		seq.calibrate = false;
		calibrated = true;

		int pp = to_pcm(block, AUDIO_BLOCK_SAMPLES);

		if (i > 0) {
			features_push(f, block, AUDIO_BLOCK_SAMPLES);
			peak = MAX(peak, pp);
		}
	}
	/* Peak-to-peak near 0: mic not connected or gain pot at minimum.
	 * Near 4095: clipping, turn the MAX4466 gain pot down. */
	LOG_INF("mic: %d ms in %lld ms, peak-to-peak %d of 4095", blocks * AUDIO_BLOCK_MS,
		k_uptime_get() - t0, peak);
	return 0;
}
