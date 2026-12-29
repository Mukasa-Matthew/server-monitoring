# Runs on the server every scrape cycle (sent over SSH, nothing is installed there).
# Read-only: it only prints system state. Each section starts with "@@name".

echo "@@stat";      grep -E '^(cpu |ctxt|procs_running|procs_blocked)' /proc/stat
echo "@@loadavg";   cat /proc/loadavg
echo "@@uptime";    cat /proc/uptime
echo "@@meminfo";   cat /proc/meminfo
echo "@@df";        df -B1 -P -x tmpfs -x devtmpfs -x overlay -x squashfs -x efivarfs 2>/dev/null | tail -n +2
echo "@@netdev";    tail -n +3 /proc/net/dev
echo "@@diskstats"; awk '$3 ~ /^(sd[a-z]+|vd[a-z]+|nvme[0-9]+n[0-9]+)$/' /proc/diskstats
echo "@@sockstat";  cat /proc/net/sockstat
echo "@@who";       who | awk '{print $1"|"$2"|"$NF}'
echo "@@procs";     ls /proc | grep -c '^[0-9]'
echo "@@tcpstates"; ss -Htan | awk '{print $1}' | sort | uniq -c
echo "@@listen";    ss -Htuln | awk '{print $1"|"$5}'
echo "@@services";  systemctl list-units --type=service --all --no-legend --plain | awk '{print $1"|"$2"|"$3"|"$4}'
echo "@@restarts";  for u in $WATCH_UNITS; do echo "$u|$(systemctl show -p NRestarts --value "$u" 2>/dev/null)"; done

echo "@@docker_inspect"
ids=$(docker ps -aq)
[ -n "$ids" ] && docker inspect --format '{{.Name}}|{{.State.Status}}|{{.RestartCount}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}|{{.State.StartedAt}}|{{.State.OOMKilled}}|{{.Config.Image}}' $ids
echo "@@docker_stats"
docker stats --no-stream --format '{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.MemPerc}}|{{.NetIO}}|{{.BlockIO}}|{{.PIDs}}'

echo "@@radius"
if [ -n "$RADIUS_ENV_FILE" ] && [ -r "$RADIUS_ENV_FILE" ]; then
  (
    set -a; . "$RADIUS_ENV_FILE"; set +a
    export PGPASSWORD="$SPRING_DATASOURCE_PASSWORD"
    db=$(echo "$SPRING_DATASOURCE_URL" | sed -E 's#.*/([^/?]+).*#\1#')
    # Only aggregate, read-only SELECTs. Secret columns (passwords, tokens) are never selected.
    psql -h 127.0.0.1 -U "$SPRING_DATASOURCE_USERNAME" -d "$db" -AtF'|' -v ON_ERROR_STOP=0 -q <<'SQL' 2>&1 | sed 's/^psql:/err|/'
SET statement_timeout = '5s';
SET default_transaction_read_only = on;
SELECT 'open', coalesce(n.shortname, r.nasipaddress), count(*), count(distinct r.username),
       coalesce(sum(r.acctinputoctets),0), coalesce(sum(r.acctoutputoctets),0),
       count(*) FILTER (WHERE coalesce(r.acctupdatetime, r.acctstarttime) < now() - interval '1 hour')
  FROM radacct r LEFT JOIN nas n ON n.nasname = r.nasipaddress
 WHERE r.acctstoptime IS NULL GROUP BY 2;
SELECT 'online_users', count(distinct username) FROM radacct WHERE acctstoptime IS NULL;
SELECT 'auth', reply,
       count(*) FILTER (WHERE authdate > now() - interval '5 minutes'),
       count(*) FILTER (WHERE authdate > now() - interval '1 hour'),
       count(*)
  FROM radpostauth WHERE authdate > now() - interval '24 hours' GROUP BY reply;
SELECT 'started', count(*) FILTER (WHERE acctstarttime > now() - interval '1 hour'), count(*)
  FROM radacct WHERE acctstarttime > now() - interval '24 hours';
SELECT 'ended', coalesce(acctterminatecause,'unknown'), count(*), coalesce(avg(acctsessiontime),0)
  FROM radacct WHERE acctstoptime > now() - interval '24 hours' GROUP BY 2;
SELECT 'traffic24h', coalesce(sum(acctinputoctets),0), coalesce(sum(acctoutputoctets),0)
  FROM radacct WHERE coalesce(acctstoptime, now()) > now() - interval '24 hours';
-- Byte counts of sessions that can still change (open, or closed in the last 2h), by row id only:
-- the collector adds up their growth into a running total, so any time range can be summed.
SELECT 'sessbytes', radacctid, coalesce(acctinputoctets,0), coalesce(acctoutputoctets,0)
  FROM radacct WHERE acctstoptime IS NULL OR acctstoptime > now() - interval '2 hours';
SELECT 'topuser', r.username, coalesce(n.shortname, r.nasipaddress),
       coalesce(r.acctinputoctets,0)+coalesce(r.acctoutputoctets,0), coalesce(r.acctsessiontime,0)
  FROM radacct r LEFT JOIN nas n ON n.nasname = r.nasipaddress
 WHERE r.acctstoptime IS NULL ORDER BY 4 DESC LIMIT 10;
SELECT 'topreject', username, count(*) FROM radpostauth
 WHERE reply <> 'Access-Accept' AND authdate > now() - interval '1 hour'
 GROUP BY username ORDER BY 3 DESC LIMIT 10;
SELECT 'router', name, coalesce(status,'unknown'), coalesce(active_users,0), coalesce(cpu_load,0),
       coalesce(memory_usage,0), coalesce(extract(epoch FROM now() - last_seen),-1), id
  FROM routers WHERE coalesce(status,'') <> 'DELETED';
-- Business (aggregates only; no phone numbers or names)
SELECT 'tx', status,
       count(*) FILTER (WHERE created_at > now() - interval '1 hour'),
       count(*) FILTER (WHERE created_at > now() - interval '24 hours'),
       count(*) FILTER (WHERE created_at >= date_trunc('day', now()))
  FROM transactions WHERE created_at > now() - interval '2 days' GROUP BY status;
SELECT 'revenue', coalesce(currency,'UGX'),
       coalesce(sum(amount) FILTER (WHERE coalesce(completed_at,created_at) >= date_trunc('day', now())),0),
       coalesce(sum(amount) FILTER (WHERE coalesce(completed_at,created_at) > now() - interval '24 hours'),0),
       coalesce(sum(amount) FILTER (WHERE coalesce(completed_at,created_at) > now() - interval '1 hour'),0)
  FROM transactions WHERE status = 'SUCCESSFUL' AND coalesce(completed_at,created_at) > now() - interval '2 days' GROUP BY 2;
SELECT 'revday', to_char(date_trunc('day', coalesce(completed_at,created_at)), 'YYYY-MM-DD'), sum(amount), count(*)
  FROM transactions WHERE status = 'SUCCESSFUL'
   AND coalesce(completed_at,created_at) >= date_trunc('day', now()) - interval '6 days' GROUP BY 2;
SELECT 'network', coalesce(network,'unknown'),
       count(*) FILTER (WHERE status = 'SUCCESSFUL'), count(*) FILTER (WHERE status = 'FAILED'),
       coalesce(sum(amount) FILTER (WHERE status = 'SUCCESSFUL'),0)
  FROM transactions WHERE created_at > now() - interval '24 hours' GROUP BY 2;
SELECT 'routerrev', coalesce(r.name,'unknown'), coalesce(sum(t.amount),0), count(*)
  FROM transactions t LEFT JOIN routers r ON r.id = t.router_id
 WHERE t.status = 'SUCCESSFUL' AND coalesce(t.completed_at,t.created_at) >= date_trunc('day', now()) GROUP BY 2;
-- "Abandoned" = the provider has no record of the request and the app has stopped re-checking:
-- nobody was charged, so no action is needed. Everything else still PENDING after 15 minutes is "stuck".
SELECT 'stuck', count(*) FILTER (WHERE NOT abandoned), count(*) FILTER (WHERE abandoned)
  FROM (SELECT (coalesce(recheck_count,0) >= 40 AND provider_transaction_id IS NULL AND provider_uuid IS NULL
                AND coalesce(notes,'') ILIKE 'Provider has no record%') AS abandoned
          FROM transactions
         WHERE status = 'PENDING' AND created_at < now() - interval '15 minutes' AND created_at > now() - interval '7 days') x;
SELECT 'lastpay', coalesce(extract(epoch FROM now() - max(coalesce(completed_at,created_at))),-1)
  FROM transactions WHERE status = 'SUCCESSFUL';
SELECT 'webhook', coalesce(status,'unknown'), count(*) FILTER (WHERE created_at > now() - interval '1 hour'), count(*)
  FROM webhook_events WHERE created_at > now() - interval '24 hours' GROUP BY 2;
SELECT 'vouchers', status, count(*) FROM vouchers WHERE NOT coalesce(archived,false) GROUP BY status;
SELECT 'vouchers_used_today', count(*) FROM vouchers WHERE first_login >= date_trunc('day', now());
SELECT 'incidents', coalesce(severity,'unknown'), count(*) FROM noc_incidents WHERE resolved_at IS NULL GROUP BY 2;
SELECT 'stuckrow', replace(coalesce(t.reference,'-'),'|','/'), t.amount, coalesce(t.network,'?'),
       round(extract(epoch FROM now() - t.created_at)), replace(coalesce(r.name,'-'),'|','/')
  FROM transactions t LEFT JOIN routers r ON r.id = t.router_id
 WHERE t.status = 'PENDING' AND t.created_at < now() - interval '15 minutes' AND t.created_at > now() - interval '7 days'
   AND NOT (coalesce(t.recheck_count,0) >= 40 AND t.provider_transaction_id IS NULL AND t.provider_uuid IS NULL
            AND coalesce(t.notes,'') ILIKE 'Provider has no record%')
 ORDER BY t.created_at DESC LIMIT 25;
SELECT 'incident', i.id, coalesce(i.severity,'?'), coalesce(i.type,'?'), replace(left(coalesce(i.title,''),80),'|','/'),
       round(extract(epoch FROM now() - i.opened_at)), replace(coalesce(r.name,'-'),'|','/')
  FROM noc_incidents i LEFT JOIN routers r ON r.id = i.router_id WHERE i.resolved_at IS NULL ORDER BY i.opened_at DESC LIMIT 25;
-- Database health (host Postgres)
SELECT 'pgconn', current_setting('max_connections'), count(*),
       count(*) FILTER (WHERE state = 'active'), count(*) FILTER (WHERE wait_event_type = 'Lock'),
       coalesce(max(extract(epoch FROM now() - query_start)) FILTER (WHERE state = 'active' AND backend_type = 'client backend' AND pid <> pg_backend_pid()),0),
       count(*) FILTER (WHERE state = 'idle in transaction')
  FROM pg_stat_activity;
SELECT 'pgdb', 'host', datname, pg_database_size(datname), numbackends, xact_commit, xact_rollback,
       blks_hit, blks_read, deadlocks, temp_bytes
  FROM pg_stat_database WHERE datname IS NOT NULL AND datname NOT LIKE 'template%';
SQL
  )
elif [ -n "$RADIUS_ENV_FILE" ]; then
  echo "err|radius env file not readable"
fi
echo "@@apps"
# APP_TARGETS = "name|url name|url ..." discovered by the collector from nginx + docker + systemd
for t in $APP_TARGETS; do
  ( n=${t%%|*}; u=${t#*|}
    r=$(curl -s -o /dev/null -m 5 -w '%{http_code}|%{time_connect}|%{time_starttransfer}|%{time_total}' "$u" 2>/dev/null)
    echo "$n|${r:-000|0|0|0}" ) &
done
wait
echo "@@pgcontainers"
# Same read-only stats from each Postgres container, using the container's own superuser.
for c in $(docker ps --format '{{.Names}} {{.Image}}' | awk '$2 ~ /^postgres/ && $1 !~ /backup/ {print $1}'); do
  echo "SELECT 'pgdb', '$c', datname, pg_database_size(datname), numbackends, xact_commit, xact_rollback, blks_hit, blks_read, deadlocks, temp_bytes FROM pg_stat_database WHERE datname IS NOT NULL AND datname NOT LIKE 'template%';
        SELECT 'pgconnc', '$c', current_setting('max_connections'), count(*) FROM pg_stat_activity;" \
    | timeout 5 docker exec -i "$c" sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}" -AtF"|" -q' 2>/dev/null
done
echo "@@pglocal"
# Host Postgres clusters on PG_LOCAL_PORTS, over the local socket as this login user (peer auth with a
# read-only pg_monitor role, so no password is stored or read). Cluster label: pg<major version>.
for port in $PG_LOCAL_PORTS; do
  PGPASSFILE=/nonexistent timeout 5 psql -h /var/run/postgresql -p "$port" -d postgres -w -AtF'|' -q <<'SQL' 2>/dev/null
SELECT 'pgconnh', 'pg' || current_setting('server_version_num')::int / 10000, current_setting('max_connections'), count(*),
       count(*) FILTER (WHERE state = 'active'), count(*) FILTER (WHERE wait_event_type = 'Lock'),
       coalesce(max(extract(epoch FROM now() - query_start)) FILTER (WHERE state = 'active' AND backend_type = 'client backend' AND pid <> pg_backend_pid()),0),
       count(*) FILTER (WHERE state = 'idle in transaction')
  FROM pg_stat_activity;
SELECT 'pgdb', 'pg' || current_setting('server_version_num')::int / 10000, datname, pg_database_size(datname), numbackends,
       xact_commit, xact_rollback, blks_hit, blks_read, deadlocks, temp_bytes
  FROM pg_stat_database WHERE datname IS NOT NULL AND datname NOT LIKE 'template%';
SQL
done
echo "@@backups"
# Newest file in each backup folder: name|mtime|bytes (the folders are readable by matthew)
for d in /var/backups/radius_db /home/matthew/backups/school_identity_db; do
  f=$(ls -t "$d" 2>/dev/null | grep -v '\.part$' | head -1)
  [ -n "$f" ] && echo "$(basename "$d")|$(stat -c '%Y|%s' "$d/$f")"
done
echo "@@redis"
for c in $(docker ps --format '{{.Names}} {{.Image}}' | awk '$2 ~ /^redis/ {print $1}'); do
  info=$(timeout 3 docker exec "$c" sh -c 'pw="${REDIS_PASSWORD:-}"; [ -z "$pw" ] && pw=$(tr "\0" "\n" < /proc/1/cmdline | awk "\$0==\"--requirepass\"{getline; print; exit}"); REDISCLI_AUTH="$pw" redis-cli INFO memory stats clients persistence 2>/dev/null' | tr -d '\r')
  if [ -z "$info" ]; then
    echo "$c|0|0|0|0|0|0|0"
    continue
  fi
  used=$(printf '%s\n' "$info" | awk -F: '$1=="used_memory"{print $2; exit}')
  cli=$(printf '%s\n' "$info" | awk -F: '$1=="connected_clients"{print $2; exit}')
  ops=$(printf '%s\n' "$info" | awk -F: '$1=="instantaneous_ops_per_sec"{print $2; exit}')
  hits=$(printf '%s\n' "$info" | awk -F: '$1=="keyspace_hits"{print $2; exit}')
  miss=$(printf '%s\n' "$info" | awk -F: '$1=="keyspace_misses"{print $2; exit}')
  bgs=$(printf '%s\n' "$info" | awk -F: '$1=="rdb_last_bgsave_status"{print ($2=="ok"?1:0); exit}')
  echo "$c|1|${used:-0}|${cli:-0}|${ops:-0}|${hits:-0}|${miss:-0}|${bgs:-1}"
done
echo "@@top_procs"
ps -eo rss,pcpu,user,comm,args --sort=-rss --no-headers | head -n 25
echo "@@end"
