#!/bin/sh
# Deploy Canopy to a small server: build the dashboard on this computer, copy it
# with this kit, and run setup.sh there.
#
#   HOST=ubuntu@1.2.3.4 KEY=~/path/key.pem sh deploy.sh echo.example.org
set -eu
SITE=${1:?usage: HOST=user@server KEY=ssh_key sh deploy.sh <domain>}
: "${HOST:?set HOST=user@server}" "${KEY:?set KEY=path to the SSH key}"
KIT=$(cd "$(dirname "$0")" && pwd)
FRONT=$(cd "$KIT/../../frontend" && pwd)
RSH="ssh -i $KEY -o IdentitiesOnly=yes"

echo "== building the dashboard"
cd "$FRONT"
[ -d node_modules ] || npm ci --no-audit --no-fund
STATIC_EXPORT=1 NEXT_PUBLIC_API=same-origin NEXT_TELEMETRY_DISABLED=1 npm run build

echo "== copying to $HOST"
$RSH "$HOST" 'mkdir -p canopy-deploy'
rsync -az --delete -e "$RSH" "$KIT/" "$HOST:canopy-deploy/kit/"
rsync -az --delete -e "$RSH" "$FRONT/out/" "$HOST:canopy-deploy/web/"

$RSH "$HOST" "sudo SITE=$SITE sh canopy-deploy/kit/setup.sh"
