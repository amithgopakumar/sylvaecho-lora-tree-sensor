#!/bin/sh
# Give Mosquitto the certificate Caddy obtained, and open the TLS port for gateways.
set -eu
SITE=$(sed -n 's/^SITE=//p' /etc/canopy/canopy.env)
crt=$(find /var/lib/caddy -name "$SITE.crt" 2>/dev/null | head -n 1)
[ -n "$crt" ] || { echo "no certificate for $SITE yet"; exit 0; }
key=${crt%.crt}.key
dst=/etc/mosquitto/certs
conf=/etc/mosquitto/conf.d/canopy-tls.conf
install -d -o root -g mosquitto -m 750 $dst
changed=0
cmp -s "$crt" $dst/canopy-fullchain.pem || { install -o mosquitto -g mosquitto -m 640 "$crt" $dst/canopy-fullchain.pem; changed=1; }
cmp -s "$key" $dst/canopy-privkey.pem || { install -o mosquitto -g mosquitto -m 600 "$key" $dst/canopy-privkey.pem; changed=1; }
if [ ! -f $conf ]; then
	printf 'listener 8883\ncertfile %s/canopy-fullchain.pem\nkeyfile %s/canopy-privkey.pem\n' $dst $dst > $conf
	changed=1
fi
if [ $changed = 1 ]; then
	systemctl restart mosquitto
	echo "broker certificate updated for $SITE"
fi
