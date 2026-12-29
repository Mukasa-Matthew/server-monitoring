# Server monitor (contabo)

Grafana on this PC, watching the server live. **Nothing is installed on the server.**
A collector container logs in over SSH (via Tailscale) every 15 s, runs read-only
commands, and follows the server's logs over one long-lived SSH stream.

```
PC ──────────────────────────────────────────────┐     server (unchanged)
 collector ──ssh──► /proc, docker, systemctl, psql │──► <SERVER_TAILSCALE_IP>
     │      └─ssh─► tail -F auth/nginx/radius/...  │
     ├─► Prometheus (metrics, 30 d / 4 GB max)      │
     └─► Loki (logs, 14 d)                          │
 Grafana http://localhost:3030 ◄── both            │
```

## 24/7 alerts (cloudserv + this PC, redundant)

Telegram alerts work as long as **either** machine is on:

- **cloudserv** runs a light always-on stack (collector + Prometheus with 2 days of history + Alertmanager, about 160 MB RAM)
  in `~/monitor-alerting` (source: `cloudserv/` here).
- **This PC** runs the full stack (Grafana, 30-day history, logs) plus its own Alertmanager.
- The two Alertmanagers are **paired over Tailscale** (ports 9093/9094 on `<PC_TAILSCALE_IP>` and `<PEER_TAILSCALE_IP>`): both
  Prometheus servers send to both, whichever is up delivers, and when both are up each alert is sent once.
- The PC also watches cloudserv and alerts (**CloudservAlertingDown** / **CloudservMonitoringDown**) if it stops working.
  cloudserv does not alert when the PC is off, since that's normal.
- Tested: both up → 1 message; cloudserv stopped → PC sent; PC stopped → cloudserv sent.

- It reaches contabo with its own key (`~/.ssh/monitor_contabo` on cloudserv), allowed on contabo only from cloudserv's
  Tailscale address and with no terminal or tunnels. Remove the `monitor@cloudserv` line from contabo's
  `~/.ssh/authorized_keys` to revoke it.
- After changing alert rules or the collector, update cloudserv too:

```bash
tar -czf - collector alertmanager prometheus/alerts.yml cloudserv/docker-compose.yml cloudserv/prometheus.yml cloudserv/Dockerfile.prometheus | ssh cloudserv 'tar -xzf - -C ~/monitor-alerting && cd ~/monitor-alerting/cloudserv && docker compose up -d --build'
```

## Servers watched

| Server | Collector | Notes |
|---|---|---|
| contabo | `collector` (+ the 24/7 one on cloudserv) | Everything, including RADIUS/billing database, WinBox relay |
| cloudserv | `collector-cloudserv` (on this PC) | System, services, containers, apps, sites, logs, security. No RADIUS/billing database queries |

Every dashboard has a **Server** picker at the top. Alerts carry a `server` label, and Telegram messages say which server.
cloudserv's own alerts only fire while this PC is on (cloudserv can't report itself down); contabo is covered 24/7.

## Use

```bash
./monitor.sh up      # start or apply changes
./monitor.sh down    # stop (history is kept)
./monitor.sh logs    # collector log
```

Anyone on this PC can view dashboards without logging in. To edit, sign in as
`admin` with `GRAFANA_ADMIN_PASSWORD` from `.env`.

## Dashboards

| Dashboard | What's on it |
|---|---|
| Server Overview (home) | Online/CPU/RAM/disk/load, WiFi users, routers offline, unhealthy containers, services, firing alerts |
| Server Details | CPU modes, memory, disks, network, TCP states, pending/security updates, TLS cert expiry, who's logged in |
| Containers | State/health/restarts table, CPU/RAM/network per container, error-line counts, container logs |
| WiFi & RADIUS | Users online, sessions per router, router status/CPU/RAM, accepts vs rejects, top users by data, most-rejected logins, why sessions ended, FreeRADIUS logs |
| Security | Failed/accepted SSH, sudo/root use, fail2ban, scanner requests (wp-login, .env, traversal, injection…), top IPs, listening ports, live auth/nginx logs |
| Live Activity | Refreshes every 5s: every HTTP request as it happens (site, page, result, visitor IP, time taken, browser/tool) with filters; busiest visitors and pages; logins, sudo, firewall, fail2ban, WinBox relay and app errors |
| Log Explorer | Every log source with a level filter and regex search |
| Business | Revenue today/by day/by network/by router, payment success rate, time since last payment, stuck payments, webhooks, vouchers, NOC incidents |
| Databases | Host Postgres connections, running/blocked/long queries, cache hit ratio, deadlocks; sizes, growth and activity of every Postgres (host + containers) |
| Sites & Apps | Every app found automatically (nginx backends, containers, systemd services; live vs standby) with status, response time and log errors; every nginx domain checked from the internet every minute |

## Wall display (rotating dashboards)

A playlist named **Server Monitor** shows every dashboard for 1 minute each, in a loop, full-screen:

http://localhost:3030/playlists/play/bg43hsvv5zmyod?kiosk

Press **Esc** to stop. To change the order or timing, log in as admin and go to Dashboards → Playlists.

## How data is collected

- `collector/remote/metrics.sh`: runs every 15 s (system stats, docker, systemd, RADIUS DB).
- `collector/remote/slow.sh`: runs every 30 min (apt updates, reboot flag, nginx domains for cert checks).
- `collector/remote/logs.sh`: the log stream. It cleans itself up on the server when the connection drops.
- RADIUS numbers come from aggregate, read-only `SELECT`s on `radius_db`, using the DB login in
  the server's own `/var/www/wifi-billing/Backend/.env`. That file is read on the server and never copied here.
  Password and token columns are never selected, and the business queries are aggregate counts and sums only (no phone numbers or names).
- Website checks run from this PC over the public internet, so they show what customers see.
- nginx query strings are stripped, and long token-like path segments (for example `tok_…`) are masked, before logs are stored.

## Changing things

- Dashboards: edit `grafana/build_dashboards.py`, then `./monitor.sh up`. Changes made in the Grafana UI are
  lost on rebuild unless you export them.
- Alert rules: `prometheus/alerts.yml`. They show under Alerting → Alert rules and on the overview.
  They're sent to Telegram by the cloudserv stack.
- If the PC is off, nothing is recorded, so the history will have gaps.

## Optional: per-site traffic and response times

nginx's current log lines don't record which site a request was for or how long it took. To get per-site charts,
add this to the `http { }` block of `/etc/nginx/nginx.conf` on the server (needs sudo), then reload nginx.
The collector already understands the extra fields, and the existing log parsing keeps working.

```nginx
log_format monitor '$remote_addr - $remote_user [$time_local] "$request" $status $body_bytes_sent '
                   '"$http_referer" "$http_user_agent" "$http_x_forwarded_for" host=$host rt=$request_time';
access_log /var/log/nginx/access.log monitor;
```

```bash
sudo nginx -t && sudo systemctl reload nginx
```
