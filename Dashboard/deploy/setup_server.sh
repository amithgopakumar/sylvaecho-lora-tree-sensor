#!/bin/sh
# One-time setup of the Canopy cloud server on a fresh Ubuntu 24.04 machine.
#
#   1. Point a domain at the server (an A record), open ports 80, 443 and 8883.
#   2. sudo SITE=canopy.example.org sh setup_server.sh
#
# It installs Mosquitto (MQTT broker), Caddy (HTTPS), Python and Node, builds the
# dashboard, starts everything as services, and prints the dashboard password.
# Then add a login per gateway: sudo /opt/canopy/Dashboard/deploy/add_gateway.sh gw-home
set -eu
SITE=${SITE:?set SITE to the server domain, e.g. SITE=canopy.example.org}
REPO=${REPO:-https://github.com/amithgopakumar/sylvaecho-lora-tree-sensor.git}
APP=/opt/canopy
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }

echo "== packages"
apt-get update -q
apt-get install -y -q mosquitto mosquitto-clients caddy python3-venv nodejs npm git openssl

echo "== code in $APP"
id canopy >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin canopy
[ -d "$APP/.git" ] || git clone --depth 1 "$REPO" "$APP"
install -d -o canopy -g canopy /var/lib/canopy
python3 -m venv "$APP/Dashboard/backend/.venv"
"$APP/Dashboard/backend/.venv/bin/pip" install -q -r "$APP/Dashboard/backend/requirements.txt"
(cd "$APP/Dashboard/frontend" && npm ci --no-audit --no-fund && NEXT_PUBLIC_API=same-origin npm run build)
chown -R canopy:canopy "$APP"

echo "== settings in /etc/canopy"
install -d -m 750 -o root -g canopy /etc/canopy
MQTT_PASS=$(openssl rand -hex 16); DASH_PASS=$(openssl rand -base64 12 | tr -d '/+=')
if [ ! -f /etc/canopy/canopy.env ]; then
	sed -e "s|^MQTT_PASS=.*|MQTT_PASS=$MQTT_PASS|" -e "s|^DASH_PASSWORD=.*|DASH_PASSWORD=$DASH_PASS|" \
	    -e "s|^CORS_ORIGINS=.*|CORS_ORIGINS=https://$SITE|" "$APP/Dashboard/deploy/canopy.env.example" > /etc/canopy/canopy.env
	chmod 640 /etc/canopy/canopy.env; chgrp canopy /etc/canopy/canopy.env
	NEW=1
else
	MQTT_PASS=$(sed -n 's/^MQTT_PASS=//p' /etc/canopy/canopy.env); NEW=0
fi
echo "SITE=$SITE" > /etc/canopy/site.env
[ -f /etc/canopy/keys.json ] || { echo '{}' > /etc/canopy/keys.json; chmod 640 /etc/canopy/keys.json; chgrp canopy /etc/canopy/keys.json; }

echo "== MQTT broker"
cp "$APP/Dashboard/deploy/mosquitto-canopy.conf" /etc/mosquitto/conf.d/canopy.conf
[ -f /etc/mosquitto/canopy.acl ] || cp "$APP/Dashboard/deploy/canopy.acl" /etc/mosquitto/canopy.acl
touch /etc/mosquitto/canopy.passwd
mosquitto_passwd -b /etc/mosquitto/canopy.passwd canopy-server "$MQTT_PASS"
chown mosquitto:mosquitto /etc/mosquitto/canopy.passwd /etc/mosquitto/canopy.acl
chmod 640 /etc/mosquitto/canopy.passwd

echo "== HTTPS (Caddy)"
sed "s|{\$SITE:localhost}|$SITE|" "$APP/Dashboard/Caddyfile" > /etc/caddy/Caddyfile
systemctl restart caddy

echo "== services"
cp "$APP"/Dashboard/deploy/canopy-*.service "$APP"/Dashboard/deploy/canopy-cert.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now canopy-frontend canopy-cert.timer
echo "waiting for the certificate from Let's Encrypt ..."
for i in $(seq 1 60); do curl -s -o /dev/null "https://$SITE" && break; sleep 3; done
sh "$APP/Dashboard/deploy/sync_mqtt_cert.sh" || true
systemctl enable mosquitto; systemctl restart mosquitto
systemctl enable --now canopy-backend
command -v ufw >/dev/null && ufw status | grep -q active && ufw allow 80,443,8883/tcp || true

echo
echo "Canopy is up:  https://$SITE"
[ "$NEW" = 1 ] && echo "Dashboard password (shown once, also in /etc/canopy/canopy.env): $DASH_PASS"
echo "Next: sudo $APP/Dashboard/deploy/add_gateway.sh gw-home   (prints the gateway's MQTT login)"
echo "      put each node's signing key in /etc/canopy/keys.json, then: sudo systemctl restart canopy-backend"
