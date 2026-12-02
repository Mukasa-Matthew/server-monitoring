#!/bin/bash
# One-off setup on contabo: nightly backup of the WiFi billing database (radius_db).
# Run as: ssh -t contabo 'sudo bash ~/radius-db-backup-setup.sh'   (safe to run again)
#
# pg_dump runs as the postgres Linux user over the local socket (peer auth), so no password is used or
# stored. Dumps go to /var/backups/radius_db, readable by postgres and the "matthew" group only, so the
# PC can pull a copy over SSH. They hold customer data: never put them anywhere public.
set -e
hostname

DIR=/var/backups/radius_db
install -d -o postgres -g matthew -m 2750 "$DIR"

cat > /usr/local/bin/radius-db-backup.sh <<'EOF'
#!/bin/bash
# Nightly radius_db dump (custom format, compressed). Keeps 14 days. Fails loudly if the dump is unreadable.
set -euo pipefail
DIR=/var/backups/radius_db
f="$DIR/radius_db-$(date +%Y%m%d-%H%M).dump"
pg_dump -p 5432 -d radius_db -Fc -Z 6 -f "$f.part"
pg_restore -l "$f.part" > /dev/null   # the archive can be read back
mv "$f.part" "$f"
find "$DIR" -name 'radius_db-*.dump' -mtime +14 -delete
find "$DIR" -name '*.part' -mmin +60 -delete
echo "backup ok: $f ($(du -h "$f" | cut -f1))"
EOF
chmod 755 /usr/local/bin/radius-db-backup.sh

cat > /etc/systemd/system/radius-db-backup.service <<'EOF'
[Unit]
Description=Nightly WiFi billing database (radius_db) backup
After=postgresql.service
Requires=postgresql.service
[Service]
Type=oneshot
User=postgres
Group=matthew
UMask=0027
Nice=10
IOSchedulingClass=idle
ExecStart=/usr/local/bin/radius-db-backup.sh
EOF

cat > /etc/systemd/system/radius-db-backup.timer <<'EOF'
[Unit]
Description=Run radius_db backup nightly at 02:00
[Timer]
OnCalendar=*-*-* 02:00:00
Persistent=true
RandomizedDelaySec=10min
[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now radius-db-backup.timer
echo "Taking the first backup now..."
systemctl start radius-db-backup.service
journalctl -u radius-db-backup.service -n 1 --no-pager -o cat
ls -lh "$DIR"
systemctl list-timers radius-db-backup.timer --no-pager | head -2
echo DONE
