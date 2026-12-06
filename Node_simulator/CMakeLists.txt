# SylvaEcho node simulator: Seeed XIAO nRF52840 (Sense) + Wio-SX1262, Zephyr.
#
# Sends a scripted cycle of SylvaEcho reports with made-up readings (calm day, dawn
# chorus, rain, slope risk, tilt, chainsaw, borer, low battery, ...) over the real
# radio path, packed and signed by the node's own code (Firmware/src/payload.c and
# auth.c). Use it to test gateway -> broker -> Canopy end to end without sensors.
#
#   west build -b xiao_ble/nrf52840/sense Node_simulator     (or -b xiao_ble)
#   west flash -r uf2      (or double-tap reset and copy zephyr.uf2 to the XIAO drive)
#
# The signing key is read from Firmware/secrets.conf (the same file the real node uses),
# or from Node_simulator/secrets.conf. Both are git-ignored.
cmake_minimum_required(VERSION 3.20.0)

set(SYLVAECHO_FIRMWARE ${CMAKE_CURRENT_LIST_DIR}/../Firmware)
if(EXISTS ${SYLVAECHO_FIRMWARE}/secrets.conf)
  list(APPEND EXTRA_CONF_FILE ${SYLVAECHO_FIRMWARE}/secrets.conf)
endif()
if(EXISTS ${CMAKE_CURRENT_LIST_DIR}/secrets.conf)
  list(APPEND EXTRA_CONF_FILE ${CMAKE_CURRENT_LIST_DIR}/secrets.conf)
endif()

find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(sylvaecho_node_simulator)

target_include_directories(app PRIVATE ${SYLVAECHO_FIRMWARE}/src)
target_sources(app PRIVATE
	src/main.c
	src/scenarios.c
	src/sx126x_probe.c
	${SYLVAECHO_FIRMWARE}/src/payload.c
	${SYLVAECHO_FIRMWARE}/src/auth.c
)
