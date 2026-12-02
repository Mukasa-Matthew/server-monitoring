#!/bin/bash
# One-off setup on cloudserv so the PC's monitor can see its databases and per-site traffic.
# Run as: ssh -t cloudserv 'bash ~/monitor-alerting/cloudserv/monitor-setup.sh'
set -e
hostname

# 1. Read-only database user for the monitor. Postgres trusts the local Linux user "matthew"
#    (peer auth over the socket), so no password is created or stored. pg_monitor can read
#    statistics only, not table data.
for port in 5432 5433; do
  sudo -u postgres psql -p "$port" -qAt -c "DO \$\$BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'matthew') THEN CREATE ROLE matthew LOGIN; END IF;
  END\$\$; GRANT pg_monitor TO matthew;" && echo "database on port $port: monitor user ready"
done

# 2. nginx: add the site name and response time to each access-log line (same format as contabo).
conf=/etc/nginx/nginx.conf
if ! grep -qF 'host=$host rt=$request_time' "$conf"; then
  sudo cp "$conf" "$conf.before-monitor"
  sudo sed -i 's#^\(\s*\)access_log /var/log/nginx/access.log;#\1log_format main '"'"'$remote_addr - $remote_user [$time_local] "$request" $status $body_bytes_sent "$http_referer" "$http_user_agent" "$http_x_forwarded_for" host=$host rt=$request_time'"'"';\n\1access_log /var/log/nginx/access.log main;#' "$conf"
  if sudo nginx -t; then
    sudo systemctl reload nginx && echo "nginx: per-site logging on"
  else
    sudo cp "$conf.before-monitor" "$conf"; echo "nginx test failed, original config restored"; exit 1
  fi
else
  echo "nginx: per-site logging already on"
fi
echo DONE
