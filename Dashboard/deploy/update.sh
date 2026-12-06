#!/bin/sh
# Update a running Canopy server after `git pull`:
#   cd ~/sylvaecho-lora-tree-sensor && git pull && cd Dashboard && sudo sh deploy/update.sh
# Rebuilds the server and the dashboard and restarts the containers. Data and passwords stay.
set -eu
[ "$(id -u)" = 0 ] || { echo "run it with sudo"; exit 1; }
cd "$(dirname "$0")/.."
docker build -t canopy-backend backend
docker build -t canopy-frontend frontend
docker compose up -d --no-build
docker compose restart mosquitto caddy   # pick up changes to run.sh, canopy.acl and the Caddyfile
docker image prune -f >/dev/null
docker compose ps
