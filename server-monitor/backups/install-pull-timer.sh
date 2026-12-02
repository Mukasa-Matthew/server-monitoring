#!/bin/bash
# Installs a user-level systemd timer on this PC that runs pull-backups.sh daily at 07:00 (and on the
# next boot if the PC was off). No sudo needed; lingering is already on, so it runs without a login.
set -e
here=$(cd "$(dirname "$0")" && pwd)
units=~/.config/systemd/user
mkdir -p "$units"

cat > "$units/pull-backups.service" <<EOF
[Unit]
Description=Pull radius_db backups from contabo
Wants=network-online.target
After=network-online.target
[Service]
Type=oneshot
ExecStart=$here/pull-backups.sh
EOF

cat > "$units/pull-backups.timer" <<'EOF'
[Unit]
Description=Pull radius_db backups from contabo daily
[Timer]
OnCalendar=*-*-* 07:00:00
Persistent=true
RandomizedDelaySec=15min
[Install]
WantedBy=timers.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now pull-backups.timer
systemctl --user list-timers pull-backups.timer --no-pager | head -2
