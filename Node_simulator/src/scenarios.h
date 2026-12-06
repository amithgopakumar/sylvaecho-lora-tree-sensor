/*
 * The scripted test cycle: one SylvaEcho report per step, with made-up readings
 * chosen so each step shows one feature of the Canopy dashboard.
 */
#ifndef SIM_SCENARIOS_H
#define SIM_SCENARIOS_H

#include "payload.h"

struct scenario {
	const char *name;   /* short title for the console */
	const char *expect; /* what the dashboard should show */
};

/* Number of steps in one cycle. */
int scenario_count(void);

/* Fill report `r` for step `i` (0 .. scenario_count()-1); node_id and seq are left
 * to the caller. Returns the step's title and expectation. */
const struct scenario *scenario_fill(int i, struct report *r);

/* The start-up report (type boot) sent once after power-up. */
void scenario_boot(struct report *r);

#endif
