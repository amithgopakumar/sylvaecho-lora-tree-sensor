#ifndef SYLVAECHO_SOIL_H
#define SYLVAECHO_SOIL_H

#include <stdint.h>

/* Capacitive soil moisture sensor v2.0 on A0 (dev kit, CONFIG_SYLVAECHO_A0_SOIL). */
int soil_init(void);

/* 0-100 % between the dry and wet calibration points, or 0xFF on error. */
uint8_t soil_read_pct(void);

#endif
