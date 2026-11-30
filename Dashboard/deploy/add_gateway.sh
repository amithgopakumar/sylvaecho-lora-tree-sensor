#!/bin/sh
# Give one gateway its own MQTT login on the Canopy broker.
#   sudo ./add_gateway.sh gw-home
# Prints the password once: put it in the gateway's secrets.h (MQTT_USER / MQTT_PASS).
set -eu
NAME=${1:?usage: add_gateway.sh <gateway-name>}
PASS=$(openssl rand -base64 18 | tr -d '/+=')
mosquitto_passwd -b /etc/mosquitto/canopy.passwd "$NAME" "$PASS"
grep -q "^user $NAME\$" /etc/mosquitto/canopy.acl || printf '\nuser %s\ntopic write sylvaecho/#\n' "$NAME" >> /etc/mosquitto/canopy.acl
systemctl restart mosquitto
echo "gateway $NAME added"
echo "  MQTT_HOST \"$(sed -n 's/^SITE=//p' /etc/canopy/site.env)\"  MQTT_PORT 8883  MQTT_TLS 1"
echo "  MQTT_USER \"$NAME\"  MQTT_PASS \"$PASS\""
