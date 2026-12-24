#!/bin/sh
# Canopy on a small server (512 MB), without Docker. Ubuntu 24.04.
#
#   sudo SITE=echo.example.org sh setup.sh
#
# Mosquitto, Caddy and the Canopy server run as systemd services. The dashboard is
# static files built off the server (deploy.sh puts them next to this folder, in ../web).
# Safe to run again: passwords, data and certificates are kept.
set -eu
SITE=${SITE:?set SITE, e.g.  sudo SITE=echo.example.org sh setup.sh}
REPO=${REPO:-https://github.com/amithgopakumar/sylvaecho-lora-tree-sensor.git}
REPO_SSH=${REPO_SSH:-git@github.com:amithgopakumar/sylvaecho-lora-tree-sensor.git}
KIT=$(cd "$(dirname "$0")" && pwd)
APP=/opt/canopy/app
VENV=/opt/canopy/venv
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
step() { echo "== $*"; }

step "swap (safety net on a small machine)"
if [ -z "$(swapon --show --noheadings)" ]; then
	fallocate -l 1G /swapfile
	chmod 600 /swapfile
	mkswap -q /swapfile
	swapon /swapfile
	grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
echo 'vm.swappiness=10' > /etc/sysctl.d/60-canopy.conf
sysctl -q -p /etc/sysctl.d/60-canopy.conf

step "packages"
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
if [ ! -f /etc/apt/sources.list.d/caddy-stable.list ]; then
	apt-get update -q
	apt-get install -y -q --no-install-recommends ca-certificates curl gnupg
	# Caddy's own signed package repository (caddyserver.com/docs/install)
	curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key |
		gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
	curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
	chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
fi
apt-get update -q
apt-get install -y -q --no-install-recommends mosquitto caddy python3-venv git sqlite3 rsync

step "account and folders"
id canopy >/dev/null 2>&1 || useradd --system --home /var/lib/canopy --shell /usr/sbin/nologin canopy
install -d -m 755 /opt/canopy /opt/canopy/bin /srv/canopy /srv/canopy/web
install -d -o canopy -g canopy -m 750 /var/lib/canopy /var/lib/canopy/mqtt
install -d -o root -g canopy -m 750 /etc/canopy
install -d -m 700 /var/backups/canopy

step "GitHub access (read-only deploy key)"
KEY=/etc/canopy/github_deploy_key
[ -f $KEY ] || ssh-keygen -q -t ed25519 -N '' -C "canopy deploy key ($SITE)" -f $KEY
# GitHub's published host key, pinned (docs.github.com: SSH key fingerprints)
echo 'github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl' > /etc/canopy/github_known_hosts
GIT_SSH="ssh -i $KEY -o IdentitiesOnly=yes -o BatchMode=yes -o UserKnownHostsFile=/etc/canopy/github_known_hosts"

step "code in $APP"
[ -d $APP/.git ] || git clone -q --depth 1 "$REPO" $APP
git -C $APP config core.sshCommand "$GIT_SSH"
if GIT_SSH_COMMAND="$GIT_SSH" git ls-remote "$REPO_SSH" HEAD >/dev/null 2>&1; then
	git -C $APP remote set-url origin "$REPO_SSH"
	echo "pulls over SSH with the deploy key"
else
	echo "deploy key not on GitHub yet: using HTTPS (the repository is public)"
fi

step "Python server"
[ -x $VENV/bin/python ] || python3 -m venv $VENV
$VENV/bin/pip install -q --no-cache-dir -r $APP/Dashboard/backend/requirements.txt
$VENV/bin/pip freeze > /opt/canopy/requirements.lock

step "settings"
rnd() { tr -dc 'A-Za-z0-9' < /dev/urandom | head -c "$1"; }
if [ ! -f /etc/canopy/canopy.env ]; then
	( umask 027
	cat > /etc/canopy/canopy.env <<ENV
# Canopy settings. Secrets: never commit or share this file.
SITE=$SITE
DASH_PASSWORD=$(rnd 20)
MQTT_HOST=127.0.0.1
MQTT_PORT=1883
MQTT_USER=canopy-server
MQTT_PASS=$(rnd 32)
MQTT_PASSWD_FILE=/var/lib/canopy/mqtt/passwd
DB_PATH=/var/lib/canopy/sylvaecho.db
KEYS_PATH=/var/lib/canopy/keys.json
CORS_ORIGINS=https://$SITE
PUBLIC_MQTT_HOST=$SITE
PUBLIC_MQTT_PORT=8883
NTFY_URL=
ENV
	)
fi
sed -i "s|^SITE=.*|SITE=$SITE|; s|^CORS_ORIGINS=.*|CORS_ORIGINS=https://$SITE|; s|^PUBLIC_MQTT_HOST=.*|PUBLIC_MQTT_HOST=$SITE|" /etc/canopy/canopy.env
chown root:canopy /etc/canopy/canopy.env
chmod 640 /etc/canopy/canopy.env

step "helper programs"
install -m 755 "$KIT/sync-mqtt-users.sh" "$KIT/sync-mqtt-cert.sh" "$KIT/backup.sh" "$KIT/canopy-admin" "$KIT/update.sh" /opt/canopy/bin/
install -m 644 "$KIT/provision.py" /opt/canopy/bin/

step "dashboard files"
if [ -f "$KIT/../web/index.html" ]; then
	rsync -a --delete --chmod=D755,F644 "$KIT/../web/" /srv/canopy/web/
fi
[ -f /srv/canopy/web/index.html ] || { echo "no dashboard build found (run deploy.sh from your computer)"; exit 1; }

step "MQTT broker"
install -m 644 "$KIT/mosquitto.conf" /etc/mosquitto/conf.d/canopy.conf
install -o mosquitto -g mosquitto -m 600 $APP/Dashboard/deploy/mosquitto/canopy.acl /etc/mosquitto/canopy.acl
[ -f /etc/mosquitto/canopy.passwd ] || install -o mosquitto -g mosquitto -m 600 /dev/null /etc/mosquitto/canopy.passwd

step "HTTPS"
sed "s|__SITE__|$SITE|" "$KIT/Caddyfile" > /etc/caddy/Caddyfile
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1

step "services"
install -m 644 "$KIT"/*.service "$KIT"/*.timer "$KIT"/*.path /etc/systemd/system/
install -d /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=200M\n' > /etc/systemd/journald.conf.d/canopy.conf
systemctl daemon-reload
systemctl restart systemd-journald
systemctl enable -q mosquitto caddy canopy canopy-mqtt-users.path canopy-mqtt-cert.timer canopy-backup.timer
systemctl restart mosquitto
systemctl restart caddy
systemctl restart canopy
systemctl restart canopy-mqtt-users.path canopy-mqtt-cert.timer canopy-backup.timer
sleep 3
/opt/canopy/bin/sync-mqtt-users.sh

step "hardening"
# Host firewall on top of the cloud one. SSH is allowed before the firewall is turned on.
ssh_port=$(sshd -T 2>/dev/null | awk '$1=="port"{print $2; exit}')
apt-get install -y -q --no-install-recommends ufw unattended-upgrades >/dev/null
ufw allow "${ssh_port:-22}/tcp" >/dev/null
for p in 80 443 8883; do ufw allow $p/tcp >/dev/null; done
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw --force enable >/dev/null
# SSH: keys only, no root login.
printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin no\nX11Forwarding no\n' \
	> /etc/ssh/sshd_config.d/10-canopy.conf
sshd -t
systemctl reload ssh
# Security updates install themselves; services come back if they stop.
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' > /etc/apt/apt.conf.d/20auto-upgrades
systemctl enable -q --now unattended-upgrades
for u in mosquitto caddy; do
	install -d /etc/systemd/system/$u.service.d
	printf '[Service]\nRestart=always\nRestartSec=3\n' > /etc/systemd/system/$u.service.d/canopy-restart.conf
done
systemctl daemon-reload

step "certificate"
for _ in $(seq 1 40); do
	find /var/lib/caddy -name "$SITE.crt" 2>/dev/null | grep -q . && break
	sleep 3
done
/opt/canopy/bin/sync-mqtt-cert.sh

echo
systemctl is-active mosquitto caddy canopy | tr '\n' ' '; echo "(mosquitto caddy canopy)"
echo "Dashboard:  https://$SITE"
echo "Password:   sudo grep DASH_PASSWORD /etc/canopy/canopy.env"
echo "Deploy key to add on GitHub (Settings > Deploy keys, read-only):"
cat $KEY.pub
