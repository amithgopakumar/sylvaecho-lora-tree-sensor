#!/bin/sh
# Copy the broker logins the Canopy server wrote into Mosquitto, then reload it.
set -eu
SRC=/var/lib/canopy/mqtt/passwd
DST=/etc/mosquitto/canopy.passwd
[ -f "$SRC" ] && [ ! -L "$SRC" ] || exit 0
if grep -vqE '^[A-Za-z0-9_.-]+:\$[67]\$[A-Za-z0-9+/=$]+$' "$SRC"; then
	echo "unexpected line in $SRC, not loaded" >&2
	exit 1
fi
cmp -s "$SRC" "$DST" && exit 0
install -o mosquitto -g mosquitto -m 600 "$SRC" "$DST"
systemctl reload mosquitto 2>/dev/null || systemctl restart mosquitto
echo "$(wc -l < "$DST") broker login(s) loaded"
