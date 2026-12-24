#!/bin/sh
# On the server: take the newest server code from GitHub and restart.
# (The dashboard pages are updated with deploy.sh from your computer.)
set -eu
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
git -C /opt/canopy/app pull --ff-only
/opt/canopy/venv/bin/pip install -q --no-cache-dir -r /opt/canopy/app/Dashboard/backend/requirements.txt
systemctl restart canopy
systemctl is-active canopy
