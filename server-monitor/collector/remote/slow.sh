# Runs on the server every ~30 minutes: things that change slowly.
echo "@@apt";    /usr/lib/update-notifier/apt-check 2>&1; echo
echo "@@aptlist"
apt list --upgradable 2>/dev/null | tail -n +2 | awk '{split($1, a, "/"); print a[1] "|" a[2] "|" $2 "|" $NF}' | tr -d ']'
echo "@@reboot"; [ -f /var/run/reboot-required ] && echo 1 || echo 0
echo "@@domains"
grep -hoE '^\s*server_name[^;]+' /etc/nginx/sites-enabled/* /etc/nginx/conf.d/*.conf 2>/dev/null \
  | sed -E 's/^\s*server_name\s+//' | tr ' ' '\n' | grep -E '^[a-z0-9.-]+\.[a-z]{2,}$' | sort -u
echo "@@kernel"; uname -r
echo "@@nginxconf"
cat /etc/nginx/sites-enabled/* /etc/nginx/conf.d/*.conf 2>/dev/null | sed 's/#.*//'
echo  # config files may not end with a newline
echo "@@listeners"
ss -Htulnp | while read -r proto st rq sq local peer proc; do
  pid=$(echo "$proc" | grep -oE 'pid=[0-9]+' | head -1 | cut -d= -f2)
  pname=$(echo "$proc" | grep -oE '\(\("[^"]+"' | head -1 | tr -d '("')
  unit=""; [ -n "$pid" ] && unit=$(ps -o unit= -p "$pid" 2>/dev/null)
  echo "$local|$unit|$pname|$proto"
done
echo "@@dockerports"
docker ps --format '{{.Names}}|{{.Image}}|{{.Ports}}'
echo "@@end"
