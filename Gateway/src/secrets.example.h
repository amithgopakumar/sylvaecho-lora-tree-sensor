/*
 * Copy to secrets.h (git-ignored) and fill in. The gateway always prints JSON
 * on USB serial; with MQTT_HOST set it also publishes every report over MQTT.
 *
 * One uplink: MQTT. Topic sylvaecho/<node_id>/<message type>, not retained.
 *
 *   Local test (broker on your PC):   MQTT_HOST "192.168.1.10", MQTT_PORT 1883, MQTT_TLS 0
 *   Cloud server (Dashboard/deploy): MQTT_HOST "canopy.example.org", MQTT_PORT 8883, MQTT_TLS 1,
 *                                     the gateway's user name and password, and the CA below.
 */
#pragma once

#define WIFI_SSID      "your-wifi"
#define WIFI_PASS      "your-password"

#define MQTT_HOST      ""            /* empty: serial output only */
#define MQTT_PORT      1883
#define MQTT_USER      ""            /* required by the cloud broker */
#define MQTT_PASS      ""

/* TLS (encrypted MQTT, port 8883). Needed whenever the broker is on the internet. */
#define MQTT_TLS       0

/* Root certificate that signed the broker's certificate, as PEM. For a server with a
 * Let's Encrypt certificate this is "ISRG Root X1": paste the text of
 * https://letsencrypt.org/certs/isrgrootx1.pem (also on Ubuntu servers at
 * /etc/ssl/certs/ISRG_Root_X1.pem). Each line ends in \n inside the string. */
#define MQTT_CA_PEM    ""
