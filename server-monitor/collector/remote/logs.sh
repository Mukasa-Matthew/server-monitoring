# Runs on the server for as long as the collector is connected: follows logs and
# prints each new line as "<source>\t<line>". When the SSH connection closes,
# stdin hits EOF and the whole process group is killed, so nothing is left behind.
exec 3<&0
trap 'kill 0 2>/dev/null' EXIT
( cat <&3 >/dev/null; kill 0 ) &

tag() { sed -u "s/^/$1\t/"; }

tail -n0 -F /var/log/auth.log                2>/dev/null | tag auth &
tail -n0 -F /var/log/nginx/access.log        2>/dev/null | tag nginx_access &
tail -n0 -F /var/log/nginx/error.log         2>/dev/null | tag nginx_error &
tail -n0 -F /var/log/freeradius/radius.log   2>/dev/null | tag radius &
tail -n0 -F /var/log/fail2ban.log            2>/dev/null | tag fail2ban &
tail -n0 -F /var/log/ufw.log                 2>/dev/null | tag ufw &
journalctl -f -n0 -o json $JOURNAL_UNITS     2>/dev/null | tag journal &
journalctl -f -n0 -o json -k                 2>/dev/null | tag kernel &

# Container logs: start a follower for every running container, and pick up
# new or restarted containers every 30s.
declare -A pids
while true; do
  for name in $(docker ps --format '{{.Names}}'); do
    pid=${pids[$name]}
    if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
      ( docker logs -f --tail 0 "$name" 2>&1 | tag "container:$name" ) &
      pids[$name]=$!
    fi
  done
  sleep 30
done
