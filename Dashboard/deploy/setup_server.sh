#!/bin/sh
# One-time setup of the SylvaEcho Canopy server, with Docker.
# Works on Amazon Linux 2023 (dnf) and Ubuntu 22.04 / 24.04 (apt).
#
# Before: the domain's A record points at this server, and the firewall (on AWS: the
# Lightsail firewall or EC2 security group) lets in TCP 22, 80, 443 and 8883.
#
# Run it from the repository you cloned on the server (git over SSH, as your own user):
#   cd ~/sylvaecho-lora-tree-sensor/Dashboard
#   sudo SITE=ai.aegisnex.in sh deploy/setup_server.sh
#
# It installs Docker, writes Dashboard/.env with new passwords, builds the server and the
# dashboard, and starts four containers: Caddy (HTTPS), Mosquitto (MQTT over TLS for the
# gateways), the Canopy server and the dashboard. Running it again is safe: it keeps the
# passwords in .env and all the data (Docker volumes).
set -eu
SITE=${SITE:?set SITE, e.g.  sudo SITE=ai.aegisnex.in sh deploy/setup_server.sh}
DASH=$(cd "$(dirname "$0")/.." && pwd)
[ "$(id -u)" = 0 ] || { echo "run it with sudo"; exit 1; }
cd "$DASH"
[ -f docker-compose.yml ] || { echo "run it from the repository (Dashboard/deploy/setup_server.sh)"; exit 1; }

echo "== swap (building the dashboard needs about 1.5 GB of memory)"
mem_kb=$(awk '/MemTotal/ {print $2}' /proc/meminfo)
if [ "$mem_kb" -lt 3000000 ] && [ -z "$(swapon --show 2>/dev/null)" ]; then
	dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
	chmod 600 /swapfile
	mkswap /swapfile >/dev/null
	swapon /swapfile
	grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
	echo "added a 2 GB swap file"
else
	echo "ok"
fi

echo "== Docker"
if ! command -v docker >/dev/null 2>&1; then
	if command -v dnf >/dev/null 2>&1; then
		dnf install -y docker
	elif command -v apt-get >/dev/null 2>&1; then
		apt-get update -q
		apt-get install -y -q docker.io
	else
		echo "install Docker yourself, then run this again"; exit 1
	fi
fi
systemctl enable --now docker
if ! docker compose version >/dev/null 2>&1; then
	if command -v apt-get >/dev/null 2>&1 && apt-get install -y -q docker-compose-v2 >/dev/null 2>&1; then
		:
	else
		# The Compose plugin is not packaged for Amazon Linux 2023: take Docker's release build.
		install -d /usr/local/lib/docker/cli-plugins
		curl -fsSL "https://github.com/docker/compose/releases/latest/download/docker-compose-linux-$(uname -m)" \
			-o /usr/local/lib/docker/cli-plugins/docker-compose
		chmod 755 /usr/local/lib/docker/cli-plugins/docker-compose
	fi
fi
docker --version
docker compose version

echo "== automatic security updates for the operating system"
if command -v dnf >/dev/null 2>&1; then
	if dnf install -y -q dnf-automatic >/dev/null 2>&1 && [ -f /etc/dnf/automatic.conf ]; then
		sed -i -e 's/^upgrade_type *=.*/upgrade_type = security/' -e 's/^apply_updates *=.*/apply_updates = yes/' /etc/dnf/automatic.conf
		systemctl enable --now dnf-automatic.timer >/dev/null 2>&1 && echo "on (dnf-automatic, security updates daily)"
	else
		echo "skipped: dnf-automatic is not available; run  sudo dnf upgrade  now and then"
	fi
else
	echo "Ubuntu applies security updates by itself (unattended-upgrades)"
fi

echo "== settings in $DASH/.env"
rnd() { tr -dc 'A-Za-z0-9' < /dev/urandom | head -c "$1"; }
if [ ! -f .env ]; then
	umask 077
	{
		echo "# Canopy server settings (made by deploy/setup_server.sh; keep private, never commit)"
		echo "SITE=$SITE"
		echo "DASH_PASSWORD=$(rnd 16)"
		echo "MQTT_PASS=$(rnd 32)"
		echo "# Phone alerts (optional): https://ntfy.sh/<long-random-topic>"
		echo "NTFY_URL="
	} > .env
	umask 022
	NEW=1
else
	sed -i "s|^SITE=.*|SITE=$SITE|" .env
	NEW=0
fi

echo "== build (a few minutes; the dashboard is the slow part)"
docker build -t canopy-backend backend
docker build -t canopy-frontend frontend

echo "== start"
docker compose up -d --no-build

echo "== waiting for the HTTPS certificate for $SITE"
ok=0
for _ in $(seq 1 40); do
	if curl -fsS -o /dev/null "https://$SITE/api/session" 2>/dev/null; then ok=1; break; fi
	sleep 3
done
docker compose ps
echo
if [ "$ok" = 1 ]; then
	echo "Canopy is up:  https://$SITE"
else
	echo "https://$SITE does not answer yet. Check: the A record, ports 80/443 in the firewall,"
	echo "and  sudo docker compose logs caddy"
fi
if [ "$NEW" = 1 ]; then
	echo "Dashboard password: $(sed -n 's/^DASH_PASSWORD=//p' .env)   (kept in $DASH/.env)"
else
	echo "Dashboard password (unchanged):  sudo grep DASH_PASSWORD $DASH/.env"
fi
echo "Next: sign in, press + and register your gateway (its Wi-Fi MAC) and a test tree."
