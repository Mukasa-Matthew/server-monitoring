#!/bin/bash
# Pulls the nightly radius_db dumps from contabo to this PC, so a copy survives if the server is lost.
# Run daily by the pull-backups.timer user unit (see install-pull-timer.sh). Keeps 30 days here.
# The dumps hold customer data: the folder is private (700) and must not be synced anywhere public.
set -euo pipefail
DEST=/mnt/storage/matthew/backups/contabo/radius_db
mkdir -p "$DEST" && chmod 700 "$DEST"

rsync -a --chmod=F600 --exclude='*.part' -e 'ssh -o BatchMode=yes -o ConnectTimeout=20' \
  contabo:/var/backups/radius_db/ "$DEST/"

newest=$(ls -t "$DEST"/radius_db-*.dump | head -1)
pg_restore -l "$newest" > /dev/null   # the copy can be read back
find "$DEST" -name 'radius_db-*.dump' -mtime +30 -delete
echo "pulled ok: $newest ($(du -h "$newest" | cut -f1))"
