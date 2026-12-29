#!/bin/bash
# Pulls the nightly radius_db and school_identity_db dumps from contabo to this PC, so a copy
# survives if the server is lost. Run daily by pull-backups.timer (keeps 30 days here).
# The dumps hold customer/school data: folders are private (700) and must not be synced publicly.
set -euo pipefail

pull_one() {
  local name=$1 remote=$2 dest="/mnt/storage/matthew/backups/contabo/$1"
  mkdir -p "$dest" && chmod 700 "$dest"
  for try in $(seq 20); do
    rsync -a --chmod=F600 --exclude='*.part' -e 'ssh -o BatchMode=yes -o ConnectTimeout=20' \
      "contabo:${remote}/" "$dest/" && break
    [ "$try" = 20 ] && exit 1
    sleep 30
  done
  local newest
  newest=$(ls -t "$dest"/${name}-*.dump 2>/dev/null | head -1 || true)
  if [ -n "$newest" ]; then
    pg_restore -l "$newest" > /dev/null   # verify the copy can be read back
    find "$dest" -name "${name}-*.dump" -mtime +30 -delete
    echo "pulled ok: $newest ($(du -h "$newest" | cut -f1))"
  fi
}

pull_one radius_db /var/backups/radius_db
pull_one school_identity_db /home/matthew/backups/school_identity_db
