#!/bin/sh
# Mosquitto for Canopy: the entrypoint of the mosquitto container (docker-compose.yml).
#
#  - Gateway logins: the Canopy server writes the broker's password file (its own login
#    and one per registered gateway, user name gw-<Wi-Fi MAC>) to $LOGINS. This script
#    copies it into place and reloads the broker whenever it changes.
#  - TLS on 8883 for gateways, with the Let's Encrypt certificate Caddy got for $SITE.
#    The 8883 listener starts as soon as the certificate exists and restarts on renewal.
#  - 1883 is plain and reachable only on the compose network (the server); it is never
#    published on the host.
# The paths can be changed with the variables below (used to test this on a laptop).
set -u
SITE=${SITE:?set SITE to the server domain}
LOGINS=${LOGINS:-/logins/passwd}
CERTS=${CERTS:-/caddy/caddy/certificates}
ACL=${ACL:-/canopy/canopy.acl}
CONF=${CONF:-/mosquitto/config}
DATA=${DATA:-/mosquitto/data}
PORT_TLS=${PORT_TLS:-8883}
PORT_LOCAL=${PORT_LOCAL:-1883}
BIND_LOCAL=${BIND_LOCAL:-}
MOSQUITTO=${MOSQUITTO:-mosquitto}
OWNER=${OWNER:-mosquitto}
TICK=${TICK:-5}

mkdir -p "$CONF/certs" "$DATA"

own() {  # readable by the broker after it drops root, by nobody else
	if id "$OWNER" >/dev/null 2>&1; then chown "$OWNER:$(id -gn "$OWNER")" "$@"; fi
	chmod 600 "$@"
}

load_logins() {  # 0 when the password file changed
	[ -f "$LOGINS" ] || return 1
	if grep -vqE '^[A-Za-z0-9_.-]+:\$[67]\$[A-Za-z0-9+/=$]+$' "$LOGINS"; then
		echo "canopy: $LOGINS has an unexpected line, not loaded"
		return 1
	fi
	cmp -s "$LOGINS" "$CONF/passwd" && return 1
	cp "$LOGINS" "$CONF/passwd.new" && own "$CONF/passwd.new" && mv -f "$CONF/passwd.new" "$CONF/passwd"
	echo "canopy: $(wc -l < "$CONF/passwd" | tr -d ' ') broker login(s) loaded"
}

load_cert() {  # 0 when the certificate changed
	crt=$(find "$CERTS" -name "$SITE.crt" 2>/dev/null | head -n 1)
	[ -n "$crt" ] && [ -f "${crt%.crt}.key" ] || return 1
	if cmp -s "$crt" "$CONF/certs/fullchain.pem" && cmp -s "${crt%.crt}.key" "$CONF/certs/privkey.pem"; then
		return 1
	fi
	cp "$crt" "$CONF/certs/fullchain.pem" && cp "${crt%.crt}.key" "$CONF/certs/privkey.pem"
	own "$CONF/certs/fullchain.pem" "$CONF/certs/privkey.pem"
	echo "canopy: TLS certificate for $SITE loaded"
}

write_conf() {
	{
		echo "allow_anonymous false"
		echo "password_file $CONF/passwd"
		echo "acl_file $CONF/canopy.acl"
		echo "persistence true"
		echo "persistence_location $DATA/"
		echo "log_dest stdout"
		echo "log_timestamp_format %Y-%m-%dT%H:%M:%S"
		echo "listener $PORT_LOCAL $BIND_LOCAL"
		if [ -f "$CONF/certs/fullchain.pem" ]; then
			echo "listener $PORT_TLS"
			echo "certfile $CONF/certs/fullchain.pem"
			echo "keyfile $CONF/certs/privkey.pem"
		else
			echo "canopy: no certificate for $SITE yet, gateway port $PORT_TLS waits for it" >&2
		fi
	} > "$CONF/mosquitto.conf"
}

start() {
	write_conf
	"$MOSQUITTO" -c "$CONF/mosquitto.conf" &
	PID=$!
}

stop() {
	kill "$PID" 2>/dev/null
	wait "$PID" 2>/dev/null
}

cp "$ACL" "$CONF/canopy.acl" && own "$CONF/canopy.acl"
[ -f "$CONF/passwd" ] || { : > "$CONF/passwd"; own "$CONF/passwd"; }
load_logins
load_cert
trap 'stop; exit 0' TERM INT
start
while :; do
	sleep "$TICK" &
	wait $!
	if load_cert; then
		echo "canopy: restarting the broker with the new certificate"
		stop
		start
	elif load_logins; then
		kill -HUP "$PID"
	fi
	if ! kill -0 "$PID" 2>/dev/null; then
		echo "canopy: broker stopped, starting it again"
		sleep 2
		start
	fi
done
