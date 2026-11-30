#!/bin/sh
# Copy Caddy's Let's Encrypt certificate for $SITE to Mosquitto, so the MQTT port (8883)
# uses the same certificate as the dashboard. Run by canopy-cert.timer once a day.
set -eu
SITE=$(sed -n 's/^SITE=//p' /etc/canopy/site.env)
SRC=/var/lib/caddy/.local/share/caddy/certificates/acme-v02.api.letsencrypt.org-directory/$SITE
DST=/etc/mosquitto/certs
[ -f "$SRC/$SITE.crt" ] || { echo "no certificate yet for $SITE (is Caddy running and the domain pointing here?)"; exit 1; }
install -d -o mosquitto -g mosquitto -m 750 "$DST"
if ! cmp -s "$SRC/$SITE.crt" "$DST/fullchain.pem"; then
	install -o mosquitto -g mosquitto -m 640 "$SRC/$SITE.crt" "$DST/fullchain.pem"
	install -o mosquitto -g mosquitto -m 600 "$SRC/$SITE.key" "$DST/privkey.pem"
	systemctl restart mosquitto
	echo "mqtt certificate updated for $SITE"
fi
