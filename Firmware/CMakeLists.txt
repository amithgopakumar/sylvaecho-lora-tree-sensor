# SylvaEcho firmware (Zephyr / nRF Connect SDK)
# Build:  west build -b xiao_ble/nrf52840 Firmware                       (rev 0.4, BME680)
#         west build -b xiao_ble/nrf52840 Firmware -- -DSENSOR=bme280      (rev 0.3, BME280)
#         west build -b xiao_ble/nrf52840/sense Firmware -- -DHW=devkit    (dev kit, see variants/devkit.overlay)
cmake_minimum_required(VERSION 3.20.0)

# Hardware: pcb (SylvaEcho carrier board) or devkit (XIAO nRF52840 Sense + Wio-SX1262 + modules)
set(HW pcb CACHE STRING "Hardware: pcb or devkit")
set_property(CACHE HW PROPERTY STRINGS pcb devkit)

if(HW STREQUAL "devkit")
  if(NOT BOARD MATCHES "^xiao_ble/nrf52840/sense")
    message(FATAL_ERROR "HW=devkit needs -b xiao_ble/nrf52840/sense (got '${BOARD}')")
  endif()
  # Replaces boards/xiao_ble_nrf52840.overlay, which describes the carrier board.
  set(DTC_OVERLAY_FILE ${CMAKE_CURRENT_SOURCE_DIR}/variants/devkit.overlay)
  list(APPEND EXTRA_CONF_FILE ${CMAKE_CURRENT_SOURCE_DIR}/variants/devkit.conf)
elseif(HW STREQUAL "pcb")
  # Environment sensor variant: bme680 (board rev 0.4, default) or bme280 (board rev 0.3)
  set(SENSOR bme680 CACHE STRING "Environment sensor: bme680 or bme280")
  set_property(CACHE SENSOR PROPERTY STRINGS bme680 bme280)
  if(NOT SENSOR MATCHES "^(bme680|bme280)$")
    message(FATAL_ERROR "SENSOR must be bme680 or bme280, got '${SENSOR}'")
  endif()
  list(APPEND EXTRA_DTC_OVERLAY_FILE ${CMAKE_CURRENT_SOURCE_DIR}/variants/${SENSOR}.overlay)
else()
  message(FATAL_ERROR "HW must be pcb or devkit, got '${HW}'")
endif()

# Per-node secrets (auth key): copy secrets.conf.example to secrets.conf (git-ignored).
if(EXISTS ${CMAKE_CURRENT_LIST_DIR}/secrets.conf)
  list(APPEND EXTRA_CONF_FILE ${CMAKE_CURRENT_LIST_DIR}/secrets.conf)
endif()

find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(sylvaecho)

target_sources(app PRIVATE
    src/main.c
    src/features.c
    src/payload.c
    src/sc1.c
    src/auth.c
)

# Audio source: MAX4466 on A0 (dev kit default) or a PDM microphone.
if(CONFIG_SYLVAECHO_A0_MIC)
  target_sources(app PRIVATE src/audio_adc.c)
else()
  target_sources(app PRIVATE src/audio.c)
endif()
target_sources_ifdef(CONFIG_SYLVAECHO_A0_SOIL app PRIVATE src/soil.c)
