/*
 * Test cycle for the Canopy dashboard. Values are made up but realistic, and set
 * so that the server's thresholds trip where intended:
 *   highlights   bird >= 80, buzz >= 60, rain 1 h >= 4 mm, borer >= 20,
 *                tilt_alert and logging_alert reports
 *   slope risk   100 * (0.35 rain24h/120 + 0.25 rain3d/250
 *                       + 0.2 (soil-30)/60 + 0.2 tilt/3), alert at 60
 *   SC-1 alerts  status bits for rain, low battery and borer
 */
#include <string.h>

#include "sc1_regs.h"
#include "scenarios.h"

/* Rounded conversions to the report's fixed-point units. */
#define ROUND(v) ((v) < 0.0f ? (v) - 0.5f : (v) + 0.5f)
#define MM(x)  ((uint16_t)ROUND((float)(x) * 5.0f))    /* mm of rain -> 0.2 mm tips */
#define C(x)   ((int16_t)ROUND((float)(x) * 100.0f))   /* degC -> 0.01 degC */
#define DEG(x) ((int16_t)ROUND((float)(x) * 10.0f))    /* degrees -> 0.1 degree */

static const struct scenario steps[] = {
	{"Calm day", "Test Tree live, Stable, signed, battery 84 %"},
	{"Dawn chorus", "Now hearing: Dawn chorus (bird 92)"},
	{"Pollinators at midday", "Now hearing: Pollinator buzz (76), battery charging"},
	{"Rain starts", "Now hearing: Heavy rain, 4.6 mm in the last hour"},
	{"Heavy rain alert (SC-1)", "Rain alert 14.2 mm/h, slope risk about 53 (Watch)"},
	{"Slope risk high", "Slope risk about 93: Warning, phone alert"},
	{"Tree tilt alert", "Tree tilt alert +4.8 / +1.2 degrees"},
	{"Chainsaw", "Chainsaw guard: Alert!, Chainsaw confirmed (score 91)"},
	{"Borer activity (SC-1)", "Now hearing: Borer clicks, index 34"},
	{"Low battery (SC-1)", "Battery 11 %: Low battery"},
	{"Hot enclosure", "Air temperature 47.5: Hot, charge-temperature flag"},
	{"All clear", "Back to Stable, battery charging"},
};

int scenario_count(void)
{
	return (int)(sizeof(steps) / sizeof(steps[0]));
}

/* A calm afternoon: the starting point of every step. */
static void calm(struct report *r)
{
	memset(r, 0, sizeof(*r));
	r->type = MSG_REPORT;
	r->buzz_index = 22;
	r->bird_score = 38;
	r->saw_score = 2;
	r->tilt_x_dx10 = DEG(0.3f);
	r->tilt_y_dx10 = DEG(-0.1f);
	r->temp_cx100 = C(26.4f);
	r->rh_pct = 72;
	r->press_hpa_x10 = 10092;
	r->has_sc1 = true;
	r->sc1 = (struct sc1_data){
		.vbat_mv = 3950,
		.ibat_ma_x10 = 9, /* 0.9 mA, discharging */
		.soc_pct = 84,
		.status = SC1_ST_NEW_DATA,
		.temp_cell_cx100 = C(27.1f),
		.temp_soil_cx100 = C(24.0f),
		.soil_pct = 41,
		.borer_index = 3,
	};
}

static void rain(struct report *r, float h1, float h24, float d3, float d5, float d7,
		 float d15)
{
	r->sc1.rain_1h = MM(h1);
	r->sc1.rain_24h = MM(h24);
	r->sc1.rain_3d = MM(d3);
	r->sc1.rain_5d = MM(d5);
	r->sc1.rain_7d = MM(d7);
	r->sc1.rain_15d = MM(d15);
}

void scenario_boot(struct report *r)
{
	calm(r);
	r->type = MSG_BOOT;
}

const struct scenario *scenario_fill(int i, struct report *r)
{
	calm(r);
	switch (i) {
	case 0: /* calm day */
		break;
	case 1: /* dawn chorus: cool, humid, birds loud */
		r->bird_score = 92;
		r->buzz_index = 10;
		r->temp_cx100 = C(22.1f);
		r->rh_pct = 88;
		break;
	case 2: /* midday: bees, sun on the panel */
		r->buzz_index = 76;
		r->bird_score = 45;
		r->temp_cx100 = C(31.0f);
		r->rh_pct = 58;
		r->sc1.ibat_ma_x10 = -185; /* charging 18.5 mA */
		r->sc1.soc_pct = 88;
		r->sc1.vbat_mv = 4080;
		break;
	case 3: /* first rain */
		rain(r, 4.6f, 6.0f, 8.0f, 8.0f, 9.0f, 12.0f);
		r->sc1.status |= SC1_ST_RAIN_TIP;
		r->sc1.soil_pct = 52;
		r->temp_cx100 = C(23.5f);
		r->rh_pct = 96;
		r->press_hpa_x10 = 10041;
		r->bird_score = 12;
		r->buzz_index = 4;
		break;
	case 4: /* SC-1 raises its rain alert */
		r->type = MSG_SC1_EVENT;
		rain(r, 14.2f, 62.0f, 118.0f, 130.0f, 140.0f, 160.0f);
		r->sc1.status |= SC1_ST_RAIN_TIP | SC1_ST_RAIN_ALERT;
		r->sc1.soil_pct = 78;
		r->tilt_x_dx10 = DEG(1.1f);
		r->temp_cx100 = C(22.8f);
		r->rh_pct = 98;
		r->press_hpa_x10 = 10012;
		r->bird_score = 3;
		r->buzz_index = 0;
		break;
	case 5: /* saturated slope, tree starting to lean */
		rain(r, 9.0f, 118.0f, 215.0f, 230.0f, 236.0f, 250.0f);
		r->sc1.status |= SC1_ST_RAIN_TIP;
		r->sc1.soil_pct = 90;
		r->tilt_x_dx10 = DEG(2.6f);
		r->tilt_y_dx10 = DEG(0.4f);
		r->temp_cx100 = C(22.5f);
		r->rh_pct = 99;
		r->press_hpa_x10 = 10005;
		r->bird_score = 2;
		r->buzz_index = 0;
		break;
	case 6: /* tilt beyond 3 degrees */
		r->type = MSG_TILT;
		rain(r, 2.0f, 96.0f, 214.0f, 230.0f, 236.0f, 250.0f);
		r->sc1.soil_pct = 88;
		r->tilt_x_dx10 = DEG(4.8f);
		r->tilt_y_dx10 = DEG(1.2f);
		r->rh_pct = 95;
		break;
	case 7: /* chainsaw: vibration and sound agree, birds go quiet */
		r->type = MSG_LOGGING;
		r->saw_score = 91;
		r->buzz_index = 30;
		r->bird_score = 5;
		break;
	case 8: /* night listen hears borer larvae */
		r->type = MSG_SC1_EVENT;
		r->sc1.status |= SC1_ST_BORER_ALERT;
		r->sc1.borer_index = 34;
		r->temp_cx100 = C(21.0f);
		r->rh_pct = 90;
		r->bird_score = 0;
		r->buzz_index = 0;
		break;
	case 9: /* battery low after cloudy days */
		r->type = MSG_SC1_EVENT;
		r->sc1.status |= SC1_ST_LOW_BATT;
		r->sc1.soc_pct = 11;
		r->sc1.vbat_mv = 3310;
		r->sc1.ibat_ma_x10 = 21;
		break;
	case 10: /* enclosure in full sun: outside the LiFePO4 charge window */
		r->flags = FLAG_TEMP_OUT_OF_CHARGE_RANGE;
		r->temp_cx100 = C(47.5f);
		r->rh_pct = 31;
		r->sc1.temp_cell_cx100 = C(49.0f);
		r->sc1.soc_pct = 35;
		r->sc1.ibat_ma_x10 = 4;
		break;
	default: /* all clear: drying out, charging */
		rain(r, 0.0f, 30.0f, 190.0f, 228.0f, 236.0f, 250.0f);
		r->sc1.soil_pct = 55;
		r->tilt_x_dx10 = DEG(0.4f);
		r->sc1.soc_pct = 60;
		r->sc1.ibat_ma_x10 = -120;
		r->sc1.vbat_mv = 3980;
		break;
	}
	return &steps[i < scenario_count() ? i : scenario_count() - 1];
}
