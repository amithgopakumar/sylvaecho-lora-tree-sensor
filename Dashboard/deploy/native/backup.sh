#!/bin/sh
# Nightly copy of the database and settings. Keeps 14 days.
set -eu
dir=/var/backups/canopy
out=$dir/sylvaecho-$(date +%F).db
[ -f /var/lib/canopy/sylvaecho.db ] || exit 0
sqlite3 /var/lib/canopy/sylvaecho.db ".backup '$out'"
[ "$(sqlite3 "$out" 'PRAGMA integrity_check')" = ok ]
gzip -f "$out"
install -m 600 /etc/canopy/canopy.env $dir/canopy.env
find $dir -name 'sylvaecho-*.db.gz' -mtime +14 -delete
