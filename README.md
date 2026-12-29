# Agentless Production Server & Application Observability Stack

[![CI](https://github.com/Mukasa-Matthew/server-monitoring/actions/workflows/ci.yml/badge.svg)](https://github.com/Mukasa-Matthew/server-monitoring/actions/workflows/ci.yml)
[![Docker Compose](https://img.shields.io/badge/Docker%20Compose-Native%20Engine-2496ED?logo=docker&logoColor=white)](server-monitor/docker-compose.yml)
[![Grafana](https://img.shields.io/badge/Grafana-12.1%20Dashboards--as--Code-F46800?logo=grafana&logoColor=white)](server-monitor/grafana/build_dashboards.py)
[![Prometheus](https://img.shields.io/badge/Prometheus-v3.5%20%2B%20Alertmanager%20HA-E6522C?logo=prometheus&logoColor=white)](server-monitor/prometheus/alerts.yml)
[![Loki](https://img.shields.io/badge/Grafana%20Loki-Structured%20Log%20Streaming-F46800?logo=grafana&logoColor=white)](server-monitor/loki/loki.yml)
[![Tailscale](https://img.shields.io/badge/Transport-Zero--Trust%20Tailscale%20SSH-111111?logo=tailscale&logoColor=white)](server-monitor/docker-compose.yml)

A lightweight, **agentless**, production-grade observability platform built with **Prometheus, Grafana, Loki, Alertmanager (HA), and a custom Python SSH collector**—monitoring Linux servers, Docker containers, systemd JVMs, PostgreSQL, Redis, Nginx reverse-proxy traffic, API latency (`p50`/`p95`), FreeRADIUS WiFi networks, payment pipelines, TLS certificates, security events, and automated offsite database backups—**without installing a single monitoring agent or exposing a single metrics port on production servers.**

---

## Architecture

```mermaid
flowchart LR
  subgraph Prod["Production Linux Server (Zero Agents Installed)"]
    SYS["/proc · systemd · ps (JVMs)"]
    DKR["Docker Engine (Containers · Stats · Logs)"]
    NGX["Nginx (access.log & error.log)"]
    DB["PostgreSQL (Host + Containers) & Redis"]
    SEC["FreeRADIUS · auth.log · fail2ban · UFW"]
    BKP["Nightly pg_dump + pg_restore verify"]
  end

  subgraph Control["Monitoring Workstation (Docker Compose · ~500 MiB RAM)"]
    COL["Custom Python Collector\n(SSH ControlMaster + Auto-Heal)"]
    TUN["Read-Only SSH Unix Socket Tunnel"]
    PROM["Prometheus v3.5\n(30d / 4GB TSDB + 35+ Alert Rules)"]
    LOKI["Grafana Loki\n(PII/Token-Masked Log Streams)"]
    AM["Alertmanager HA\n(Tailscale Gossip Pair)"]
    GRAF["Grafana 12.1\n(14 Dashboards-as-Code · 4 Folders)"]
    PULL["Offsite Backup Puller\n(rsync + pg_restore verify)"]
  end

  subgraph External["External & Notifications"]
    TG["Telegram Alerts"]
    WEB["Public HTTPS & TLS Probes"]
  end

  COL -- "Tailscale SSH (read-only)" --> SYS
  COL -- "Tailscale SSH (read-only)" --> DKR
  COL -- "Tailscale SSH (stream)" --> NGX
  COL -- "Tailscale SSH (read-only SQL & INFO)" --> DB
  COL -- "Tailscale SSH (stream)" --> SEC
  COL -- "Tailscale SSH (stat)" --> BKP
  COL -- "Public Internet Check" --> WEB
  COL --> PROM
  COL --> LOKI
  TUN -- "SSH Socket Forward" --> DB
  PULL -- "Daily rsync over Tailscale" --> BKP
  PROM --> AM
  AM --> TG
  PROM --> GRAF
  LOKI --> GRAF
  TUN --> GRAF
```

---

## Live Dashboard Screenshots

### Server Overview (Executive Health, Capacity & Live API Traffic)
![Server Overview](docs/screenshots/server-overview.png)

### API Traffic (Request Rate, HTTP Outcomes & True p95 Latency)
![API Traffic](docs/screenshots/api-traffic.png)

### Databases (Multi-Cluster PostgreSQL, Cache Hit Ratio & Transactions)
![Databases](docs/screenshots/databases.png)

---

## Key DevOps & SRE Engineering Highlights

- **Zero-Footprint Agentless Design:** Production servers run **no** node_exporter, cAdvisor, Promtail, or exposed metrics ports. A single Python collector ([collector.py](server-monitor/collector/collector.py)) multiplexes read-only scrapes over Tailscale SSH (`ControlMaster`) with automatic stale-socket recovery on network blips.
- **Dashboards-as-Code (14 Dashboards, 4 Folders):** Every Grafana dashboard is generated reproducibly from [build_dashboards.py](server-monitor/grafana/build_dashboards.py)—zero click-ops drift, automatic drilldown links, consistent color semantics, and clean single-row categorized navigation.
- **True API Latency & Long-Poll Isolation:** Parses Nginx `rt=` timings in Loki to compute real `p50`/`p95` API latency per application and endpoint while deliberately excluding `management.rsc` (`?wait=8`) MikroTik router long-polls so artificial hold times never distort user-facing SLA metrics.
- **Full Process & JVM Visibility (Systemd + Containers):** Tracks both containerized workloads (`docker stats`) and host systemd JVMs (`node_top_process_memory_bytes` / `node_top_process_cpu_percent`) in one view—eliminating the classic blind spot between Docker and systemd services.
- **High-Availability Alerting Over Tailscale:** Dual Alertmanager instances peered via gossip over Tailscale deliver deduplicated **Telegram** alerts even if the primary workstation is offline.
- **Security & Privacy by Default:**
  - Automatically strips URL query strings and masks long bearer/provisioning tokens (`tok_…`) before shipping Nginx logs to Loki.
  - Read-only SQL transactions (`SET default_transaction_read_only = on`) and peer-auth socket tunneling—zero plaintext database passwords in Grafana.
  - Redis health inspection reads container credentials internally without leaking secrets to host logs.
  - All local UIs bind strictly to `127.0.0.1`.
- **Verified Offsite Backup Pipeline:** Nightly `pg_dump -Fc` on the server is validated with `pg_restore -l`, pulled daily to an offsite drive via [pull-backups.sh](server-monitor/backups/pull-backups.sh), and continuously guarded by Prometheus `BackupMissed`, `BackupNotCopiedToPC`, and `BackupShrank` (>50% size drop) alerts.

---

## Dashboard Catalog (4 Organized Folders)

| Folder | Dashboard | What It Monitors |
| :--- | :--- | :--- |
| **01 · Operations & Infrastructure** | **Server Overview** | Executive status, Core Apps health, uptime, CPU/RAM/Disk/Swap/Load gauges, AirPairy & Synergy API traffic, top processes by RAM, active alerts |
| | **Server Health & Processes** | Top systemd & container processes by RAM/CPU, systemd unit uptime & restarts, CPU modes (iowait/steal), memory/swap/disk I/O, TCP states, APT security updates, TLS cert expiry |
| | **Containers** | Running/unhealthy counts, restarts, per-container CPU/RAM/network/block I/O, error log lines |
| | **Databases** | Multi-cluster PostgreSQL (connections, cache hit ratio, locks, slow queries, deadlocks, growth), **Redis** (status, memory, clients, ops/s, RDB save), server + offsite backup age & size |
| **02 · Apps & Traffic** | **API Traffic** | Dedicated AirPairy & Synergy `/api/*` request rates (user/payment vs. router/WinBox sync), HTTP status breakdown, true `p50`/`p95` latency, direct loopback probe speed, busiest/slowest/failing endpoint leaderboards, filtered live API log stream |
| | **Sites & Apps** | Core Production Platforms strip, **Nginx reverse-proxy status, traffic, error.log graphs & live logs**, auto-discovered apps, WinBox TCP relay probes, public HTTPS & TLS checks |
| | **Live Activity** | 5-second live request rate, distinct visitors, live access stream, busiest IPs/pages, SSH logins, fail2ban/UFW blocks, FreeRADIUS auths |
| | **Log Explorer** | Full-text regex search across all Loki sources (`nginx`, `auth`, `freeradius`, `fail2ban`, `ufw`, `journal`, `kernel`, `container`) |
| **03 · AirPairy & Business** | **WiFi & RADIUS** | Online WiFi users, open sessions, MikroTik router CPU/RAM/online status, FreeRADIUS accept/reject spikes, top consumers |
| | **Business / Payments / Hotspot Finances / Sales Forecast** | Real-time revenue, payment gateway pipeline & webhooks, stuck-payment detection, voucher lifecycle, wallet balances, and 30/90-day SQL linear-regression forecasts |
| **04 · Security** | **Security** | SSH brute-force attempts, human root sessions, sudo commands, fail2ban bans, UFW firewall drops, web scanner probes (`php`, `.env`, path traversal, injection), public listening port drift |

---

## Repository Layout

```text
server-monitoring/
├── README.md                              # Portfolio overview & architecture
└── server-monitor/
    ├── docker-compose.yml                 # Local monitoring stack (Prometheus, Loki, Grafana, Alertmanager, Collectors)
    ├── .env.example                       # Configuration template (copy to .env)
    ├── monitor.sh                         # Convenience CLI wrapper
    ├── collector/
    │   ├── collector.py                   # Prometheus exporter + Loki shipper + auto-discovery + public probes
    │   └── remote/                        # Read-only shell probes streamed over SSH (metrics.sh, slow.sh, logs.sh)
    ├── prometheus/
    │   ├── prometheus.yml                 # Scrape & Alertmanager config
    │   └── alerts.yml                     # 35+ production alert rules (infra, API 5xx, Redis, Postgres, backups, security)
    ├── alertmanager/                      # Telegram notification routing & templates
    ├── loki/                              # Loki 30-day log retention config
    ├── grafana/
    │   ├── build_dashboards.py            # Dashboards-as-Code generator (outputs 4 categorized folders)
    │   ├── provisioning/                  # Auto-provisioned datasources & folder-structured dashboards
    │   └── dashboards/                    # Generated Grafana JSONs
    ├── backups/                           # Offsite backup puller (rsync + pg_restore verification) & systemd timer
    ├── contabo/                           # Read-only DB role setup helper for monitored server
    └── cloudserv/                         # Secondary HA Alertmanager & Prometheus peer config
```

---

## Quick Start

1. **Configure environment:**
   ```bash
   cd server-monitor
   cp .env.example .env
   chmod 600 .env
   # Edit .env with your Tailscale SSH host, key path, Grafana password, and Telegram credentials
   ```
2. **Generate dashboards & launch stack:**
   ```bash
   python3 grafana/build_dashboards.py
   docker compose up -d --build
   ```
3. **Open Grafana:**
   - Dashboard UI: `http://localhost:3030`
   - Prometheus UI: `http://localhost:9091`
   - Loki API: `http://localhost:3101`

---

## Alert Coverage Highlights ([alerts.yml](server-monitor/prometheus/alerts.yml))

- **Infrastructure:** `ServerUnreachable`, `HighCPU`, `LowMemory`, `DiskFilling`, `OOMKill`, `ServiceDown`, `ContainerUnhealthy` (paused-aware), `ContainerRestarting`, `CertExpiringSoon`
- **Applications & APIs:** `CoreApp5xxErrors` (targeted per-domain 5xx alerting), `WebsiteDown`, `LiveAppDown`, `AppSlow`, `WinboxRelayUnreachable`, `AirPairyWarmStandbyStillRunning`
- **Data & Backups:** `PostgresConnectionsHigh`, `PostgresLongQuery`, `PostgresDeadlocks`, `RedisDown`, `BackupMissed`, `BackupNotCopiedToPC`, `BackupShrank`
- **Business & Network:** `RadiusDatabaseQueryFailing`, `RouterOffline`, `RadiusRejectSpike`, `StuckPayments`, `PaymentKeyRejected`, `VoucherNotIssued`, `NocCriticalIncident`
- **Security:** `SSHBruteForce`, `RootSessionOpened`, `ScannerActivity`, `NewPublicPort`, `LogStreamDown`
