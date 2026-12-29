"""Agentless server collector.

Logs in to the server over SSH (like a person would), runs read-only shell
snippets, and exposes the results as Prometheus metrics on :9877. A second SSH
stream follows the server's logs and pushes them into Loki, counting security
events (failed logins, bans, scanner requests) along the way.

Nothing is installed on the server.
"""

import base64
import json
import logging
import os
import re
import shlex
import socket
import ssl
import subprocess
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import requests
from prometheus_client import Counter, Gauge, start_http_server
from prometheus_client.core import REGISTRY, CounterMetricFamily, GaugeMetricFamily

log = logging.getLogger("collector")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

HOST = os.environ["SSH_HOST"]
USER = os.environ.get("SSH_USER", "matthew")
SERVER = os.environ.get("SERVER_NAME", "contabo")
INTERVAL = int(os.environ.get("SCRAPE_INTERVAL", "15"))
SLOW_INTERVAL = int(os.environ.get("SLOW_INTERVAL", "600"))
LOKI_URL = (os.environ.get("LOKI_URL", "http://loki:3100").rstrip("/") + "/loki/api/v1/push") if os.environ.get("LOKI_URL", "x") else ""
RADIUS_ENV_FILE = os.environ.get("RADIUS_ENV_FILE", "")
PG_LOCAL_PORTS = os.environ.get("PG_LOCAL_PORTS", "")  # host Postgres ports read via peer auth (no password)
WATCH_UNITS = os.environ.get("WATCH_UNITS", "")
JOURNAL_UNITS = os.environ.get("JOURNAL_UNITS", "")
OFFSITE_BACKUPS = os.environ.get("OFFSITE_BACKUPS", "")  # folder on this PC holding pulled copies, one subfolder per backup

REMOTE = Path(__file__).parent / "remote"

SSH = [
    "ssh", "-i", "/ssh/id", "-o", "BatchMode=yes",
    "-o", "UserKnownHostsFile=/ssh/known_hosts", "-o", "StrictHostKeyChecking=yes",
    "-o", "ControlMaster=auto", "-o", "ControlPath=/tmp/ssh-%C", "-o", "ControlPersist=10m",
    "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "-o", "ConnectTimeout=10",
    f"{USER}@{HOST}",
]


APPS = {}  # name -> {"url", "port", "sites", "routed", "kind"}; refreshed by discovery
PORT_OWNERS = {}  # (proto, port) -> what is listening, refreshed by discovery
WELL_KNOWN = {("tcp", "22"): "SSH (remote login)", ("tcp", "80"): "nginx (websites, http)",
              ("tcp", "443"): "nginx (websites, https)", ("udp", "443"): "HTTP/3 (websites over QUIC)",
              ("udp", "41641"): "Tailscale VPN", ("udp", "3478"): "TURN relay (coturn, video calls)",
              ("tcp", "3478"): "TURN relay (coturn, video calls)", ("udp", "1812"): "RADIUS authentication",
              ("udp", "1813"): "RADIUS accounting", ("tcp", "5432"): "PostgreSQL", ("udp", "53"): "DNS"}


def guess_port(proto, port):
    """Ports whose owner the SSH user can't see (confirmed once with sudo ss -tulnp)."""
    n = int(port) if port.isdigit() else 0
    if proto == "tcp" and 30000 <= n <= 30099:
        return "airpairy-winbox-relay (WinBox access to routers)"
    if proto == "udp" and n >= 32768:
        return "FreeRADIUS outgoing socket (random port, changes on restart)"
    return "unknown (owned by another user)"


def remote_env():
    targets = " ".join(f"{n}|{a['url']}" for n, a in APPS.items())
    env = {"WATCH_UNITS": WATCH_UNITS, "RADIUS_ENV_FILE": RADIUS_ENV_FILE, "JOURNAL_UNITS": JOURNAL_UNITS,
           "PG_LOCAL_PORTS": PG_LOCAL_PORTS, "APP_TARGETS": targets}
    return "".join(f"{k}={shlex.quote(v)}\n" for k, v in env.items())


def run_remote(script_name, timeout):
    script = remote_env() + (REMOTE / script_name).read_text()
    try:
        out = subprocess.run(SSH + ["bash -s"], input=script, capture_output=True, text=True, timeout=timeout)
        return out.stdout
    except subprocess.TimeoutExpired:
        # Clear any wedged SSH ControlMaster socket so the next scrape reconnects cleanly.
        for sock in Path("/tmp").glob("ssh-*"):
            try:
                sock.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def sections(text):
    result, current = defaultdict(list), None
    for line in text.splitlines():
        if line.startswith("@@"):
            current = line[2:].strip()
        elif current:
            result[current].append(line)
    return result


UNITS = {"b": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12,
         "kib": 1024, "mib": 1024**2, "gib": 1024**3, "tib": 1024**4}


def human_bytes(s):
    m = re.match(r"([\d.]+)\s*([a-zA-Z]*)", s.strip())
    if not m:
        return 0.0
    return float(m.group(1)) * UNITS.get(m.group(2).lower() or "b", 1)


def num(s, default=0.0):
    try:
        return float(s)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# Snapshot metrics: rebuilt from scratch every cycle, so containers, routers and
# services that disappear also disappear from the metrics.
# --------------------------------------------------------------------------

class Snapshot:
    def __init__(self):
        self.lock = threading.Lock()
        self.families = []
        self.slow_families = []
        self.last_ok = 0.0
        self.duration = 0.0
        self.errors = 0

    def collect(self):
        with self.lock:
            fams = list(self.families) + list(self.slow_families)
            last_ok, duration, errors = self.last_ok, self.duration, self.errors
        up = GaugeMetricFamily("server_up", "1 if the last SSH collection succeeded recently", labels=["server"])
        up.add_metric([SERVER], 1.0 if time.time() - last_ok < INTERVAL * 3 else 0.0)
        yield up
        g = GaugeMetricFamily("collector_scrape_duration_seconds", "Time the last SSH collection took", labels=["server"])
        g.add_metric([SERVER], duration)
        yield g
        c = CounterMetricFamily("collector_scrape_errors", "Failed SSH collections", labels=["server"])
        c.add_metric([SERVER], errors)
        yield c
        yield from fams


SNAP = Snapshot()
REGISTRY.register(SNAP)


def fam(kind, name, doc, labels):
    labels = ["server"] + labels
    cls = GaugeMetricFamily if kind == "gauge" else CounterMetricFamily
    return cls(name, doc, labels=labels)


def add(f, labels, value):
    f.add_metric([SERVER] + [str(x) for x in labels], value)


def parse_metrics(sec):
    out = []

    # CPU (cumulative jiffies -> seconds, rate() in Prometheus gives utilisation)
    cpu = fam("counter", "node_cpu_seconds", "CPU time by mode", ["mode"])
    ctx = fam("counter", "node_context_switches", "Context switches", [])
    running = fam("gauge", "node_procs_running", "Runnable processes", [])
    blocked = fam("gauge", "node_procs_blocked", "Processes blocked on IO", [])
    for line in sec["stat"]:
        p = line.split()
        if p[0] == "cpu":
            for mode, v in zip(["user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal"], p[1:9]):
                add(cpu, [mode], num(v) / 100.0)
        elif p[0] == "ctxt":
            add(ctx, [], num(p[1]))
        elif p[0] == "procs_running":
            add(running, [], num(p[1]))
        elif p[0] == "procs_blocked":
            add(blocked, [], num(p[1]))
    out += [cpu, ctx, running, blocked]

    load = fam("gauge", "node_load", "Load average", ["window"])
    if sec["loadavg"]:
        p = sec["loadavg"][0].split()
        for w, v in zip(["1m", "5m", "15m"], p[:3]):
            add(load, [w], num(v))
    out.append(load)

    up = fam("gauge", "node_uptime_seconds", "Server uptime", [])
    if sec["uptime"]:
        add(up, [], num(sec["uptime"][0].split()[0]))
    out.append(up)

    mem = fam("gauge", "node_memory_bytes", "Memory from /proc/meminfo", ["kind"])
    for line in sec["meminfo"]:
        k, _, v = line.partition(":")
        if k in ("MemTotal", "MemFree", "MemAvailable", "Buffers", "Cached", "SwapTotal", "SwapFree", "Shmem", "Dirty"):
            add(mem, [k], num(v.split()[0]) * 1024)
    out.append(mem)

    size = fam("gauge", "node_filesystem_size_bytes", "Filesystem size", ["device", "mount"])
    used = fam("gauge", "node_filesystem_used_bytes", "Filesystem used", ["device", "mount"])
    avail = fam("gauge", "node_filesystem_avail_bytes", "Filesystem available", ["device", "mount"])
    for line in sec["df"]:
        p = line.split()
        if len(p) >= 6:
            add(size, [p[0], p[5]], num(p[1]))
            add(used, [p[0], p[5]], num(p[2]))
            add(avail, [p[0], p[5]], num(p[3]))
    out += [size, used, avail]

    rx = fam("counter", "node_network_receive_bytes", "Bytes received", ["device"])
    tx = fam("counter", "node_network_transmit_bytes", "Bytes sent", ["device"])
    rxe = fam("counter", "node_network_receive_errors", "Receive errors+drops", ["device"])
    for line in sec["netdev"]:
        dev, _, rest = line.partition(":")
        dev, p = dev.strip(), rest.split()
        if dev == "lo" or dev.startswith("veth") or len(p) < 16:
            continue
        add(rx, [dev], num(p[0]))
        add(tx, [dev], num(p[8]))
        add(rxe, [dev], num(p[2]) + num(p[3]))
    out += [rx, tx, rxe]

    rd = fam("counter", "node_disk_read_bytes", "Disk bytes read", ["device"])
    wr = fam("counter", "node_disk_written_bytes", "Disk bytes written", ["device"])
    io = fam("counter", "node_disk_io_time_seconds", "Time disk was busy", ["device"])
    for line in sec["diskstats"]:
        p = line.split()
        add(rd, [p[2]], num(p[5]) * 512)
        add(wr, [p[2]], num(p[9]) * 512)
        add(io, [p[2]], num(p[12]) / 1000.0)
    out += [rd, wr, io]

    sock = fam("gauge", "node_sockets", "Sockets from /proc/net/sockstat", ["kind"])
    for line in sec["sockstat"]:
        if line.startswith("TCP:"):
            p = line.split()
            add(sock, ["tcp_inuse"], num(p[2]))
            add(sock, ["tcp_timewait"], num(p[6]))
        elif line.startswith("UDP:"):
            add(sock, ["udp_inuse"], num(line.split()[2]))
    out.append(sock)

    tcp = fam("gauge", "node_tcp_connections", "TCP connections by state", ["state"])
    for line in sec["tcpstates"]:
        p = line.split()
        if len(p) == 2:
            add(tcp, [p[1]], num(p[0]))
    out.append(tcp)

    procs = fam("gauge", "node_processes", "Number of processes", [])
    if sec["procs"]:
        add(procs, [], num(sec["procs"][0]))
    out.append(procs)

    who = fam("gauge", "node_logged_in_sessions", "Interactive login sessions (who)", ["user", "from"])
    counts = defaultdict(int)
    for line in sec["who"]:
        p = line.split("|")
        if len(p) == 3:
            counts[(p[0], p[2].strip("()"))] += 1
    for k, v in counts.items():
        add(who, list(k), v)
    out.append(who)

    listen = fam("gauge", "node_listening_port", "Listening sockets (1 per socket)", ["proto", "address", "port", "exposure", "service"])
    seen = set()
    for line in sec["listen"]:
        proto, _, addr = line.partition("|")
        host, _, port = addr.rpartition(":")
        if proto == "udp" and port.isdigit() and 49160 <= int(port) <= 49200:
            continue  # coturn relay range, one socket per port is just noise
        exposure = "local" if host.startswith(("127.", "[::1]", "::1")) or "%lo" in host else \
                   "tailscale" if host.startswith("100.") or "tailscale" in host else \
                   "private" if host.startswith("10.") else "public"
        key = (proto, host, port)
        if key not in seen:
            seen.add(key)
            what = PORT_OWNERS.get((proto, port)) or WELL_KNOWN.get((proto, port)) or guess_port(proto, port)
            add(listen, [proto, host, port, exposure, what], 1)
    out.append(listen)

    svc = fam("gauge", "systemd_unit_active", "1 if the systemd service is active", ["unit", "state"])
    failed = fam("gauge", "systemd_units_failed", "Number of failed services", [])
    nfailed = 0
    for line in sec["services"]:
        p = line.split("|")
        if len(p) < 4 or p[1] != "loaded":
            continue
        add(svc, [p[0].removesuffix(".service"), p[3]], 1 if p[2] == "active" else 0)
        nfailed += p[2] == "failed"
    add(failed, [], nfailed)
    out += [svc, failed]

    restarts = fam("counter", "systemd_unit_restarts", "Automatic restarts of watched services", ["unit"])
    for line in sec["restarts"]:
        u, _, n = line.partition("|")
        if n:
            add(restarts, [u], num(n))
    out.append(restarts)

    # Containers
    state = fam("gauge", "container_info", "Container state/health (value 1)", ["name", "state", "health", "image"])
    healthy = fam("gauge", "container_healthy", "1 healthy/running-without-check, 0 unhealthy or stopped", ["name"])
    crest = fam("counter", "container_restarts", "Docker restart count", ["name"])
    started = fam("gauge", "container_started_seconds", "Unix time the container started", ["name"])
    oom = fam("gauge", "container_oom_killed", "1 if last exit was an OOM kill", ["name"])
    for line in sec["docker_inspect"]:
        p = line.split("|")
        if len(p) < 7:
            continue
        name = p[0].lstrip("/")
        add(state, [name, p[1], p[3], p[6]], 1)
        add(healthy, [name], 1 if p[1] == "running" and p[3] in ("healthy", "none") else 0)
        add(crest, [name], num(p[2]))
        oom_flag = 1 if p[5] == "true" else 0
        add(oom, [name], oom_flag)
        try:
            ts = datetime.fromisoformat(p[4][:26].rstrip("Z") + "+00:00").timestamp() if p[1] == "running" else 0
        except ValueError:
            ts = 0
        add(started, [name], ts)
    out += [state, healthy, crest, started, oom]

    ccpu = fam("gauge", "container_cpu_percent", "Container CPU % (100 = one core)", ["name"])
    cmem = fam("gauge", "container_memory_bytes", "Container memory usage", ["name"])
    cmemp = fam("gauge", "container_memory_percent", "Container memory % of its limit", ["name"])
    crx = fam("counter", "container_network_receive_bytes", "Container network in", ["name"])
    ctx_ = fam("counter", "container_network_transmit_bytes", "Container network out", ["name"])
    cbr = fam("counter", "container_block_read_bytes", "Container disk reads", ["name"])
    cbw = fam("counter", "container_block_write_bytes", "Container disk writes", ["name"])
    cpids = fam("gauge", "container_pids", "Processes in the container", ["name"])
    for line in sec["docker_stats"]:
        p = line.split("|")
        if len(p) < 7:
            continue
        n = p[0]
        add(ccpu, [n], num(p[1].rstrip("%")))
        add(cmem, [n], human_bytes(p[2].split("/")[0]))
        add(cmemp, [n], num(p[3].rstrip("%")))
        net = p[4].split("/")
        blk = p[5].split("/")
        add(crx, [n], human_bytes(net[0]))
        add(ctx_, [n], human_bytes(net[1]) if len(net) > 1 else 0)
        add(cbr, [n], human_bytes(blk[0]))
        add(cbw, [n], human_bytes(blk[1]) if len(blk) > 1 else 0)
        add(cpids, [n], num(p[6]))
    out += [ccpu, cmem, cmemp, crx, ctx_, cbr, cbw, cpids]

    out += parse_radius(sec["radius"])
    out += parse_business(sec["radius"])
    out += parse_postgres(sec["radius"] + sec["pgcontainers"] + sec["pglocal"])
    out += parse_apps(sec["apps"])
    out += parse_backups(sec["backups"])
    out += parse_redis(sec["redis"])
    out += parse_top_procs(sec["top_procs"])
    return out


def parse_redis(lines):
    up = fam("gauge", "redis_up", "1 if Redis responded to INFO", ["redis"])
    mem = fam("gauge", "redis_memory_bytes", "Redis used memory in bytes", ["redis"])
    cli = fam("gauge", "redis_clients", "Redis connected clients", ["redis"])
    ops = fam("gauge", "redis_ops_per_sec", "Redis instantaneous operations per second", ["redis"])
    hits = fam("counter", "redis_keyspace_hits", "Redis keyspace cache hits", ["redis"])
    miss = fam("counter", "redis_keyspace_misses", "Redis keyspace cache misses", ["redis"])
    rdb = fam("gauge", "redis_rdb_ok", "1 if the last Redis background save succeeded", ["redis"])
    for line in lines:
        p = line.split("|")
        if len(p) < 8:
            continue
        inst = p[0]
        add(up, [inst], num(p[1]))
        add(mem, [inst], num(p[2]))
        add(cli, [inst], num(p[3]))
        add(ops, [inst], num(p[4]))
        add(hits, [inst], num(p[5]))
        add(miss, [inst], num(p[6]))
        add(rdb, [inst], num(p[7]))
    return [up, mem, cli, ops, hits, miss, rdb]


def _proc_label(user, comm, args):
    if "-Dserver.port=8089" in args:
        return "wifi-worker (AirPairy JVM)"
    if "-Dserver.port=8081" in args:
        return "wifi-backend-green (AirPairy JVM)"
    if "-Dserver.port=8080" in args:
        return "wifi-backend-blue (AirPairy JVM)"
    if "/srv/portal/portal.jar" in args:
        return "ecu-portal-demo (JVM)"
    if comm == "java":
        if user == "caddy" or "identity" in args:
            return "school-identity-backend (Synergy JVM)"
        if "app.jar" in args:
            return "thewton-pay-backend (JVM)"
        return f"java ({user})"
    if comm.startswith("next-server"):
        return "next-server (Next.js frontends)"
    if comm == "postgres":
        return "postgresql (all databases)"
    return comm


def parse_top_procs(lines):
    mem = fam("gauge", "node_top_process_memory_bytes", "Resident memory of top host processes (grouped by service)", ["process"])
    cpu = fam("gauge", "node_top_process_cpu_percent", "CPU percent of top host processes (grouped by service)", ["process"])
    mem_by, cpu_by = defaultdict(float), defaultdict(float)
    for line in lines:
        p = line.strip().split(None, 4)
        if len(p) < 5:
            continue
        rss_kb, pcpu, user, comm, args = p
        label = _proc_label(user, comm, args)
        mem_by[label] += num(rss_kb) * 1024.0
        cpu_by[label] += num(pcpu)
    for label, val in sorted(mem_by.items(), key=lambda kv: kv[1], reverse=True)[:12]:
        add(mem, [label], val)
        add(cpu, [label], cpu_by[label])
    return [mem, cpu]


# Running WiFi traffic total. Each pass sees the byte counts of sessions that can still change and adds
# only their growth, so increase() over any time range gives the traffic used in that range. The first
# pass after a start only records a baseline (otherwise every open session would be counted again).
_traffic = {"seen": None, "upload": 0.0, "download": 0.0}
_traffic_lock = threading.Lock()


def count_traffic(rows):
    with _traffic_lock:
        seen = _traffic["seen"]
        if seen is not None:
            for rid, (up, down) in rows.items():
                old_up, old_down = seen.get(rid, (0, 0))
                _traffic["upload"] += max(0, up - old_up)
                _traffic["download"] += max(0, down - old_down)
        _traffic["seen"] = rows  # sessions closed over 2h ago never change again, so they can be forgotten
        return _traffic["upload"], _traffic["download"]


def parse_radius(lines):
    ok = fam("gauge", "radius_db_up", "1 if the RADIUS database queries succeeded", [])
    sess = fam("gauge", "radius_open_sessions", "Open accounting sessions per NAS", ["nas"])
    users = fam("gauge", "radius_online_users_by_nas", "Distinct online users per NAS", ["nas"])
    stale = fam("gauge", "radius_stale_sessions", "Open sessions with no accounting update for 1h", ["nas"])
    sin = fam("gauge", "radius_open_session_input_bytes", "Upload bytes of currently open sessions", ["nas"])
    sout = fam("gauge", "radius_open_session_output_bytes", "Download bytes of currently open sessions", ["nas"])
    online = fam("gauge", "radius_online_users", "Distinct users online right now", [])
    auth = fam("gauge", "radius_auth_results", "Auth results in the window", ["reply", "window"])
    started = fam("gauge", "radius_sessions_started", "Sessions started in the window", ["window"])
    ended = fam("gauge", "radius_sessions_ended_24h", "Sessions ended in the last 24h by cause", ["cause"])
    avgdur = fam("gauge", "radius_session_avg_duration_seconds", "Average duration of sessions ended in 24h", ["cause"])
    traffic = fam("gauge", "radius_traffic_24h_bytes", "User traffic of sessions active in the last 24h", ["direction"])
    top = fam("gauge", "radius_top_user_bytes", "Top 10 users by traffic in their open session", ["username", "nas"])
    topdur = fam("gauge", "radius_top_user_session_seconds", "Session time of the top-10 users", ["username", "nas"])
    rej = fam("gauge", "radius_top_rejected_user", "Rejected logins in the last hour (top 10)", ["username"])
    rup = fam("gauge", "router_online", "1 if the router reports online", ["router", "status"])
    rusers = fam("gauge", "router_active_users", "Active users reported by the router", ["router"])
    rcpu = fam("gauge", "router_cpu_percent", "Router CPU load", ["router"])
    rmem = fam("gauge", "router_memory_percent", "Router memory usage", ["router"])
    rseen = fam("gauge", "router_last_seen_seconds", "Seconds since the router last checked in", ["router"])
    rinfo = fam("gauge", "router_info", "Router name for each RADIUS NAS short name (the billing app names NAS 'rtr-<router id>')", ["router", "nas"])
    total = fam("counter", "radius_traffic_bytes", "WiFi user traffic counted since the collector started", ["direction"])
    sessbytes = {}

    errors = 0
    for line in lines:
        p = line.split("|")
        k = p[0]
        if k == "err" or k.startswith("ERROR"):
            errors += 1
            log.warning("radius query: %s", line)
        elif k == "open" and len(p) >= 7:
            add(sess, [p[1]], num(p[2])); add(users, [p[1]], num(p[3]))
            add(sin, [p[1]], num(p[4])); add(sout, [p[1]], num(p[5])); add(stale, [p[1]], num(p[6]))
        elif k == "online_users":
            add(online, [], num(p[1]))
        elif k == "auth" and len(p) >= 5:
            for w, v in zip(["5m", "1h", "24h"], p[2:5]):
                add(auth, [p[1], w], num(v))
        elif k == "started":
            add(started, ["1h"], num(p[1])); add(started, ["24h"], num(p[2]))
        elif k == "ended" and len(p) >= 4:
            add(ended, [p[1]], num(p[2])); add(avgdur, [p[1]], num(p[3]))
        elif k == "traffic24h":
            add(traffic, ["upload"], num(p[1])); add(traffic, ["download"], num(p[2]))
        elif k == "sessbytes" and len(p) >= 4:
            sessbytes[p[1]] = (num(p[2]), num(p[3]))
        elif k == "topuser" and len(p) >= 5:
            add(top, [p[1], p[2]], num(p[3])); add(topdur, [p[1], p[2]], num(p[4]))
        elif k == "topreject" and len(p) >= 3:
            add(rej, [p[1]], num(p[2]))
        elif k == "router" and len(p) >= 7:
            add(rup, [p[1], p[2]], 1 if p[2].lower() == "online" else 0)
            add(rusers, [p[1]], num(p[3])); add(rcpu, [p[1]], num(p[4]))
            add(rmem, [p[1]], num(p[5])); add(rseen, [p[1]], num(p[6]))
            if len(p) >= 8:
                add(rinfo, [p[1], f"rtr-{p[7]}"], 1)
    if not lines:  # this server has no RADIUS/billing database configured
        return []
    add(ok, [], 1 if errors == 0 else 0)
    if errors == 0:
        up, down = count_traffic(sessbytes)
        add(total, ["upload"], up); add(total, ["download"], down)
    return [ok, sess, users, stale, sin, sout, online, auth, started, ended, avgdur, traffic, total,
            top, topdur, rej, rup, rusers, rcpu, rmem, rseen, rinfo]


NON_HTTP_IMAGES = re.compile(r"postgres|redis|mysql|mariadb|mongo|coturn|memcached|rabbitmq", re.I)


LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]", "0.0.0.0")


def nginx_routes(conf):
    """server_name -> set of backend (host, port), following upstream blocks. Crude but enough for proxy configs."""
    upstreams, routes = {}, defaultdict(set)
    for m in re.finditer(r"upstream\s+(\S+)\s*\{([^}]*)\}", conf):
        upstreams[m.group(1)] = {(h, int(p)) for h, p in re.findall(r"server\s+([^\s;:]+):(\d+)", m.group(2))}
    # split into server blocks by brace matching
    for m in re.finditer(r"\bserver\s*\{", conf):
        depth, i = 1, m.end()
        while depth and i < len(conf):
            depth += {"{": 1, "}": -1}.get(conf[i], 0)
            i += 1
        block = conf[m.end():i]
        names = [n for sn in re.findall(r"server_name\s+([^;]+);", block) for n in sn.split()
                 if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", n)]
        ports = set()
        for target in re.findall(r"proxy_pass\s+https?://([^/;\s]+)", block):
            host, _, port = target.partition(":")
            if port.isdigit():
                ports.add((host, int(port)))
            elif host in upstreams:
                ports |= upstreams[host]
        for n in names:
            routes[n] |= ports
    return routes


def discover_apps(sec):
    """Every HTTP app on the server: nginx backends, systemd services with ports, and published containers."""
    routes = nginx_routes("\n".join(sec["nginxconf"]))
    sites_by_port, remote = defaultdict(set), {}
    for site, backends in routes.items():
        if site in PROBE_EXCLUDE:
            continue
        for host, p in backends:
            sites_by_port[p].add(site)
            if host not in LOCAL_HOSTS:
                remote[p] = host  # backend on another machine; checked there from this server
    owner, kind = {}, {}
    for line in sec["listeners"]:
        addr, unit, pname, proto = (line.split("|") + ["", "", ""])[:4]
        port = addr.rpartition(":")[2]
        if proto == "tcp" and port.isdigit() and unit.strip().endswith(".service") and unit.strip() not in ("cron.service",):
            owner[int(port)], kind[int(port)] = unit.strip().removesuffix(".service"), "service"
    for line in sec["dockerports"]:
        name, image, ports = (line.split("|") + ["", ""])[:3]
        if NON_HTTP_IMAGES.search(image):
            continue
        for host_port in re.findall(r"(?:[\d.]+|\[::\]):(\d+)->\d+/tcp", ports):
            owner.setdefault(int(host_port), name)
            kind.setdefault(int(host_port), "container")
    PORT_OWNERS.clear()
    for line in sec["listeners"]:
        addr, unit, pname, proto = (line.split("|") + ["", "", ""])[:4]
        port = addr.rpartition(":")[2]
        if unit.strip().endswith(".service") and unit.strip() != "cron.service":
            PORT_OWNERS[(proto, port)] = unit.strip().removesuffix(".service")
        elif pname:
            PORT_OWNERS[(proto, port)] = {"cloudflared": "Cloudflare tunnel"}.get(pname, pname)
    for line in sec["dockerports"]:
        name, _, ports = (line.split("|") + ["", ""])[:3]
        for host_port, proto in re.findall(r"(?:[\d.]+|\[::\]):(\d+)(?:-\d+)?->\d+(?:-\d+)?/(tcp|udp)", ports):
            PORT_OWNERS[(proto, host_port)] = f"{name} (container)"
    apps = {}
    for port in sorted(set(owner) | set(sites_by_port)):
        sites = sorted(sites_by_port.get(port, []))
        name = owner.get(port) or (f"{sites[0]}:{port}" if sites else f"port-{port}")
        if name in apps:  # one container publishing several ports: keep the one nginx uses, else the first
            if port not in sites_by_port:
                continue
        host = remote.get(port, "127.0.0.1")
        apps[name] = {"url": f"http://{host}:{port}/", "port": str(port),
                      "sites": ", ".join(sorted(sites_by_port.get(port, []))) or "-",
                      "routed": "live" if port in sites_by_port else "internal",
                      "kind": kind.get(port, "remote backend" if port in remote else "nginx backend")}
    return apps


def parse_backups(lines):
    when = fam("gauge", "backup_last_timestamp_seconds", "When the newest backup file was written", ["backup", "copy"])
    size = fam("gauge", "backup_last_size_bytes", "Size of the newest backup file", ["backup", "copy"])
    for line in lines:
        p = line.split("|")
        if len(p) == 3:
            add(when, [p[0], "server"], num(p[1]))
            add(size, [p[0], "server"], num(p[2]))
    root = Path(OFFSITE_BACKUPS) if OFFSITE_BACKUPS else None
    for d in sorted(root.iterdir()) if root and root.is_dir() else []:
        files = [f for f in d.iterdir() if f.is_file() and not f.name.startswith(".")] if d.is_dir() else []
        if files:
            f = max(files, key=lambda f: f.stat().st_mtime)
            add(when, [d.name, "pc"], f.stat().st_mtime)
            add(size, [d.name, "pc"], f.stat().st_size)
    return [when, size]


def parse_apps(lines):
    up = fam("gauge", "app_up", "1 if the app answered without a server error (checked on the server)", ["app", "port", "kind", "routed", "sites"])
    code = fam("gauge", "app_http_status", "HTTP status of the last internal check", ["app"])
    total = fam("gauge", "app_response_seconds", "Total response time of the internal check", ["app"])
    ttfb = fam("gauge", "app_time_to_first_byte_seconds", "Time until the app started answering", ["app"])
    for line in lines:
        p = line.split("|")
        if len(p) < 5 or p[0] not in APPS:
            continue
        a = APPS[p[0]]
        status = int(num(p[1]))
        add(up, [p[0], a["port"], a["kind"], a["routed"], a["sites"]], 1 if 0 < status < 500 else 0)
        add(code, [p[0]], status)
        add(ttfb, [p[0]], num(p[3]))
        add(total, [p[0]], num(p[4]))
    return [up, code, total, ttfb]


def parse_business(lines):
    tx = fam("gauge", "billing_transactions", "Payment transactions by status in the window", ["status", "window"])
    rev = fam("gauge", "billing_revenue", "Successful payment amount in the window", ["currency", "window"])
    revday = fam("gauge", "billing_revenue_by_day", "Successful payment amount per day (last 7 days)", ["day"])
    txday = fam("gauge", "billing_payments_by_day", "Successful payments per day (last 7 days)", ["day"])
    net_ok = fam("gauge", "billing_network_success_24h", "Successful payments per mobile network (24h)", ["network"])
    net_fail = fam("gauge", "billing_network_failed_24h", "Failed payments per mobile network (24h)", ["network"])
    net_rev = fam("gauge", "billing_network_revenue_24h", "Revenue per mobile network (24h)", ["network"])
    rrev = fam("gauge", "billing_router_revenue_today", "Revenue today per router", ["router"])
    stuck = fam("gauge", "billing_stuck_pending", "Payments PENDING for over 15 minutes that may need action (last 7 days)", [])
    abandoned = fam("gauge", "billing_abandoned_checkouts", "PENDING payments the provider never received, re-checks used up (last 7 days)", [])
    last = fam("gauge", "billing_last_payment_seconds", "Seconds since the last successful payment", [])
    wh = fam("gauge", "billing_webhook_events", "Payment webhook events by status", ["status", "window"])
    vch = fam("gauge", "billing_vouchers", "Vouchers by status", ["status"])
    vused = fam("gauge", "billing_vouchers_used_today", "Vouchers first used today", [])
    inc = fam("gauge", "noc_open_incidents", "Open NOC incidents", ["severity"])
    stuck_row = fam("gauge", "billing_stuck_payment_age_seconds", "Age of each stuck PENDING payment",
                    ["reference", "amount", "network", "router"])
    inc_row = fam("gauge", "noc_incident_open_seconds", "How long each open NOC incident has been open",
                  ["id", "severity", "type", "title", "router"])
    for line in lines:
        p = line.split("|")
        k = p[0]
        if k == "tx" and len(p) >= 5:
            for w, v in zip(["1h", "24h", "today"], p[2:5]):
                add(tx, [p[1], w], num(v))
        elif k == "revenue" and len(p) >= 5:
            for w, v in zip(["today", "24h", "1h"], p[2:5]):
                add(rev, [p[1], w], num(v))
        elif k == "revday" and len(p) >= 4:
            add(revday, [p[1]], num(p[2])); add(txday, [p[1]], num(p[3]))
        elif k == "network" and len(p) >= 5:
            add(net_ok, [p[1]], num(p[2])); add(net_fail, [p[1]], num(p[3])); add(net_rev, [p[1]], num(p[4]))
        elif k == "routerrev" and len(p) >= 3:
            add(rrev, [p[1]], num(p[2]))
        elif k == "stuck":
            add(stuck, [], num(p[1]))
            if len(p) >= 3:
                add(abandoned, [], num(p[2]))
        elif k == "lastpay":
            add(last, [], num(p[1]))
        elif k == "webhook" and len(p) >= 4:
            add(wh, [p[1], "1h"], num(p[2])); add(wh, [p[1], "24h"], num(p[3]))
        elif k == "vouchers" and len(p) >= 3:
            add(vch, [p[1]], num(p[2]))
        elif k == "vouchers_used_today":
            add(vused, [], num(p[1]))
        elif k == "incidents" and len(p) >= 3:
            add(inc, [p[1]], num(p[2]))
        elif k == "stuckrow" and len(p) >= 6:
            add(stuck_row, [p[1], p[2], p[3], p[5]], num(p[4]))
        elif k == "incident" and len(p) >= 7:
            add(inc_row, [p[1], p[2], p[3], p[4], p[6]], num(p[5]))
    return [tx, rev, revday, txday, net_ok, net_fail, net_rev, rrev, stuck, abandoned, last, wh, vch, vused, inc, stuck_row, inc_row]


def parse_postgres(lines):
    maxc = fam("gauge", "pg_max_connections", "max_connections setting", ["cluster"])
    conns = fam("gauge", "pg_connections", "Open connections", ["cluster"])
    active = fam("gauge", "pg_active_queries", "Queries running right now (host Postgres)", ["cluster"])
    locked = fam("gauge", "pg_waiting_on_lock", "Sessions waiting on a lock (host Postgres)", ["cluster"])
    longest = fam("gauge", "pg_longest_query_seconds", "Longest running query (host Postgres)", ["cluster"])
    idle_tx = fam("gauge", "pg_idle_in_transaction", "Sessions idle inside a transaction (host Postgres)", ["cluster"])
    size = fam("gauge", "pg_database_size_bytes", "Database size", ["cluster", "database"])
    backends = fam("gauge", "pg_database_connections", "Connections per database", ["cluster", "database"])
    commits = fam("counter", "pg_transactions_committed", "Committed transactions", ["cluster", "database"])
    rollbacks = fam("counter", "pg_transactions_rolled_back", "Rolled-back transactions", ["cluster", "database"])
    hit = fam("counter", "pg_blocks_hit", "Blocks served from cache", ["cluster", "database"])
    read = fam("counter", "pg_blocks_read", "Blocks read from disk", ["cluster", "database"])
    dead = fam("counter", "pg_deadlocks", "Deadlocks", ["cluster", "database"])
    temp = fam("counter", "pg_temp_bytes", "Bytes written to temp files by big sorts/joins", ["cluster", "database"])
    for line in lines:
        p = line.split("|")
        k = p[0]
        if k == "pgconn" and len(p) >= 7:
            inst = "host"
            add(maxc, [inst], num(p[1])); add(conns, [inst], num(p[2])); add(active, [inst], num(p[3]))
            add(locked, [inst], num(p[4])); add(longest, [inst], num(p[5])); add(idle_tx, [inst], num(p[6]))
        elif k == "pgconnh" and len(p) >= 8:
            inst = p[1]
            add(maxc, [inst], num(p[2])); add(conns, [inst], num(p[3])); add(active, [inst], num(p[4]))
            add(locked, [inst], num(p[5])); add(longest, [inst], num(p[6])); add(idle_tx, [inst], num(p[7]))
        elif k == "pgconnc" and len(p) >= 4:
            add(maxc, [p[1]], num(p[2])); add(conns, [p[1]], num(p[3]))
        elif k == "pgdb" and len(p) >= 11:
            lab = [p[1], p[2]]
            add(size, lab, num(p[3])); add(backends, lab, num(p[4])); add(commits, lab, num(p[5]))
            add(rollbacks, lab, num(p[6])); add(hit, lab, num(p[7])); add(read, lab, num(p[8]))
            add(dead, lab, num(p[9])); add(temp, lab, num(p[10]))
    return [maxc, conns, active, locked, longest, idle_tx, size, backends, commits, rollbacks, hit, read, dead, temp]


# --------------------------------------------------------------------------
# Website checks: from this PC over the public internet, i.e. what customers see.
# --------------------------------------------------------------------------

PROBE_INTERVAL = int(os.environ.get("PROBE_INTERVAL", "60"))
# Names nginx knows about that are not websites (or never resolve); skipped by the web checks.
PROBE_EXCLUDE = {d.strip() for d in os.environ.get("PROBE_EXCLUDE", "").split(",") if d.strip()}
RELAY_HOST = os.environ.get("RELAY_HOST", "")
RELAY_PORTS = []  # WinBox relay ports seen listening on the server (TCP 30000-30099)
RELAY_UP = Gauge("relay_port_reachable", "1 if the WinBox relay port accepts connections from the internet", ["server", "port"])
RELAY_TIME = Gauge("relay_connect_seconds", "Time to open a TCP connection to the relay port", ["server", "port"])
PROBE_UP = Gauge("probe_success", "1 if the site answered without a server error", ["server", "site"])
PROBE_STATUS = Gauge("probe_http_status", "HTTP status code of the last check", ["server", "site"])
PROBE_TIME = Gauge("probe_duration_seconds", "Total time for the last check", ["server", "site"])
PROBE_LAST = Gauge("probe_last_check_timestamp", "Unix time of the last check", ["server", "site"])
DOMAINS = []
CERT_DAYS = {}  # domain -> days until its certificate expires, from the last slow pass


def probes_loop():
    session = requests.Session()
    session.headers["User-Agent"] = "server-monitor/1.0 (uptime check)"
    while True:
        for port in list(RELAY_PORTS) if RELAY_HOST else []:
            t0 = time.time()
            try:
                socket.create_connection((RELAY_HOST, int(port)), timeout=5).close()
                ok = 1
            except OSError:
                ok = 0
            RELAY_UP.labels(SERVER, port).set(ok)
            RELAY_TIME.labels(SERVER, port).set(time.time() - t0)
        for d in [d for d in DOMAINS if d not in PROBE_EXCLUDE]:
            url = f"https://{d}/"
            t0 = time.time()
            try:
                r = session.get(url, timeout=15, allow_redirects=True)
                code, ok = r.status_code, r.status_code < 500
            except requests.RequestException:
                code, ok = 0, False
            PROBE_TIME.labels(SERVER, d).set(time.time() - t0)
            PROBE_STATUS.labels(SERVER, d).set(code)
            PROBE_UP.labels(SERVER, d).set(1 if ok else 0)
            PROBE_LAST.labels(SERVER, d).set(time.time())
        time.sleep(PROBE_INTERVAL)


def check_cert(domain):
    """Days until the TLS certificate nginx serves for `domain` expires (asked over Tailscale)."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((HOST, 443), timeout=5) as s:
        with ctx.wrap_socket(s, server_hostname=domain) as t:
            der = t.getpeercert(binary_form=True)
    pem = ssl.DER_cert_to_PEM_cert(der)
    out = subprocess.run(["openssl", "x509", "-noout", "-enddate"], input=pem, capture_output=True, text=True)
    end = out.stdout.strip().split("=", 1)[1]
    expiry = datetime.strptime(end, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    return (expiry - datetime.now(timezone.utc)).total_seconds() / 86400


def parse_slow(sec):
    out = []
    upd = fam("gauge", "node_pending_updates", "Pending apt updates", ["kind"])
    if sec["apt"] and ";" in sec["apt"][0]:
        a, s = sec["apt"][0].split(";")[:2]
        add(upd, ["all"], num(a)); add(upd, ["security"], num(s))
    out.append(upd)
    pkg = fam("gauge", "node_pending_update", "One series per upgradable package", ["package", "source", "version", "current", "security"])
    for line in sec["aptlist"]:
        q = line.split("|")
        if len(q) >= 4:
            add(pkg, [q[0], q[1].split(",")[0], q[2], q[3], "yes" if "security" in q[1] else "no"], 1)
    out.append(pkg)
    rb = fam("gauge", "node_reboot_required", "1 if the server wants a reboot", [])
    add(rb, [], num(sec["reboot"][0]) if sec["reboot"] else 0)
    out.append(rb)
    kern = fam("gauge", "node_kernel_info", "Running kernel", ["release"])
    if sec["kernel"]:
        add(kern, [sec["kernel"][0]], 1)
    out.append(kern)
    cert = fam("gauge", "tls_cert_expiry_days", "Days until the certificate served by nginx expires", ["domain"])
    if sec["domains"]:
        DOMAINS[:] = sec["domains"]
        for d in PROBE_EXCLUDE:
            for g in (PROBE_UP, PROBE_STATUS, PROBE_TIME, PROBE_LAST):
                try:
                    g.remove(SERVER, d)
                except KeyError:
                    pass
    relay = sorted({line.split("|")[0].rpartition(":")[2] for line in sec["listeners"]
                    if line.endswith("|tcp") and line.split("|")[0].rpartition(":")[2].isdigit()
                    and 30000 <= int(line.split("|")[0].rpartition(":")[2]) <= 30099}, key=int)
    if relay:
        RELAY_PORTS[:] = relay
    if sec["nginxconf"] or sec["dockerports"]:
        found = discover_apps(sec)
        if found:
            APPS.clear(); APPS.update(found)
            log.info("discovered %d apps: %s", len(APPS), ", ".join(APPS))
    # Domains only arrive on the slow pass; keep the last answers so the series don't go stale in between.
    if sec["domains"]:
        for d in [d for d in sec["domains"] if d not in PROBE_EXCLUDE]:
            try:
                CERT_DAYS[d] = check_cert(d)
            except Exception as e:  # noqa: BLE001 - one bad domain should not hide the rest
                log.info("cert check %s failed: %s", d, e)
        for d in [d for d in CERT_DAYS if d not in sec["domains"]]:
            del CERT_DAYS[d]
    for d, days in CERT_DAYS.items():
        add(cert, [d], days)
    out.append(cert)
    return out


def metrics_loop():
    last_slow = 0.0
    while True:
        t0 = time.time()
        try:
            if time.time() - last_slow > SLOW_INTERVAL:
                slow = parse_slow(sections(run_remote("slow.sh", timeout=120)))
                with SNAP.lock:
                    SNAP.slow_families = slow
                last_slow = time.time()
            text = run_remote("metrics.sh", timeout=max(INTERVAL * 2, 30))
            sec = sections(text)
            if "\n@@end" not in text:
                raise RuntimeError("incomplete output from server")
            fams = parse_metrics(sec)
            with SNAP.lock:
                SNAP.families = fams
                SNAP.last_ok = time.time()
                SNAP.duration = time.time() - t0
        except Exception as e:  # noqa: BLE001 - keep collecting after network blips
            log.warning("collection failed: %s", e)
            with SNAP.lock:
                SNAP.errors += 1
        time.sleep(max(1.0, INTERVAL - (time.time() - t0)))


# --------------------------------------------------------------------------
# Logs: one long-lived SSH stream; lines go to Loki and feed security counters.
# --------------------------------------------------------------------------

LOG_LINES = Counter("log_lines", "Log lines shipped", ["server", "source"])
SSH_FAIL = Counter("security_ssh_failed_logins", "Failed SSH logins", ["server", "kind"])
SSH_OK = Counter("security_ssh_accepted_logins", "Accepted SSH logins", ["server", "method", "user"])
SUDO = Counter("security_sudo_commands", "sudo commands run", ["server", "user"])
SU_ROOT = Counter("security_root_sessions", "Sessions opened for root", ["server", "service", "actor"])
F2B = Counter("security_fail2ban_events", "fail2ban events", ["server", "jail", "action"])
UFW = Counter("security_firewall_blocks", "UFW blocked packets", ["server", "proto"])
NGX_REQ = Counter("nginx_requests", "nginx requests", ["server", "status", "method"])
NGX_BYTES = Counter("nginx_response_bytes", "nginx response bytes", ["server"])
SITE_REQ = Counter("nginx_site_requests", "Requests per site (needs host= in the nginx log format)", ["server", "site", "status"])
SITE_TIME = Counter("nginx_site_response_seconds", "Total response time per site (needs rt= in the nginx log format)", ["server", "site"])
SITE_TIMED = Counter("nginx_site_timed_requests", "Requests with a response time per site", ["server", "site"])
SITE_FIELDS = re.compile(r"host=(\S+) rt=([\d.]+)")
NGX_SUS = Counter("security_suspicious_requests", "Requests matching scanner/attack patterns", ["server", "pattern"])
NGX_ERR = Counter("nginx_error_log_lines", "nginx error.log lines", ["server", "level"])
RAD_LOG = Counter("radius_log_lines", "radius.log lines", ["server", "level"])
JOURNAL_ERR = Counter("journal_error_lines", "Journal lines at priority err or worse", ["server", "unit"])
CONTAINER_ERR = Counter("container_error_lines", "Container log lines that look like errors", ["server", "name"])
OOM = Counter("kernel_oom_kills", "Kernel OOM kills", ["server"])
PAY_ERR = Counter("billing_provider_errors", "Payment problems logged by the WiFi billing app", ["server", "kind"])
LOG_STREAM_UP = Gauge("log_stream_up", "1 while the log stream is connected", ["server"])
LOG_SOURCES = frozenset({"auth", "nginx_access", "nginx_error", "radius", "fail2ban", "ufw", "journal", "kernel"})
CONTAINER_LOG_SOURCE = re.compile(r"container:[A-Za-z0-9][A-Za-z0-9_.-]{0,254}")
LOG_FRAMES_DROPPED = Counter("collector_log_frames_dropped", "Malformed lines in the SSH log stream", ["server"])
LOKI_LINES_DROPPED = Counter("collector_loki_lines_dropped", "Log lines dropped when the Loki batch is full", ["server"])
MAX_LOKI_BATCH_LINES = 4096
MAX_LOKI_BATCH_CHARS = 4_000_000

NGINX_RE = re.compile(r'^(\S+) \S+ \S+ \[[^\]]+\] "(\S+) ([^ "]*)[^"]*" (\d{3}) (\d+)')
QUERY_RE = re.compile(r'\?[^ "]*')
PATH_SECRET_RE = re.compile(r"(tok_|key_|sk_|pk_)?[A-Za-z0-9_-]{24,}")  # tokens embedded in URL paths
SUSPICIOUS = {
    "php_probe": re.compile(r"\.php|wp-(login|admin|content|includes)|xmlrpc", re.I),
    "secrets_probe": re.compile(r"/\.env|/\.git|/\.aws|config\.(json|yml|yaml)|/\.ssh|id_rsa", re.I),
    "admin_probe": re.compile(r"phpmyadmin|/admin\.|/manager/html|/actuator|/solr|/boaform|/HNAP1", re.I),
    "path_traversal": re.compile(r"\.\./|%2e%2e|/etc/passwd", re.I),
    "injection": re.compile(r"union(\s|%20|\+)+select|<script|%3cscript|\$\{jndi|/bin/sh|cmd=", re.I),
    "shell_upload": re.compile(r"/cgi-bin/|shell\.|/shell|eval-stdin", re.I),
}
# Lines the WiFi billing app (wifi-backend-*, wifi-worker) logs when payments go wrong (PaymentService).
PAYMENT_PROBLEMS = {
    "credentials_rejected": re.compile(r"Invalid API credentials|Unauthori[sz]ed|\b401\b.*(MarzPay|provider)", re.I),
    "voucher_failed": re.compile(r"Failed to generate voucher for successful transaction"),
    "dispatch_uncertain": re.compile(r"collection dispatch uncertain"),
    "recheck_failed": re.compile(r"Provider recheck for \S+ failed"),
    "reconcile_failed": re.compile(r"Reconciliation step failed"),
    "callback_unmatched": re.compile(r"callback (for unknown reference|without reference)"),
}
for _kind in PAYMENT_PROBLEMS:  # start every series at 0, so the first problem already shows as an increase
    PAY_ERR.labels(SERVER, _kind)
ERRORISH = re.compile(r"\b(ERROR|FATAL|CRITICAL|Exception|panic|Traceback)\b")


def classify(source, line):
    """Update security counters and return (labels, line_to_store)."""
    labels = {"server": SERVER, "source": source}
    if source.startswith("container:"):
        labels["source"], labels["container"] = "container", source.split(":", 1)[1]
        if ERRORISH.search(line):
            CONTAINER_ERR.labels(SERVER, labels["container"]).inc()
            labels["level"] = "error"
        return labels, line

    if source in ("journal", "kernel"):
        try:
            j = json.loads(line)
        except ValueError:
            return labels, line
        msg = j.get("MESSAGE", "")
        if isinstance(msg, list):  # binary messages arrive as byte arrays
            msg = bytes(msg).decode(errors="replace")
        unit = (j.get("_SYSTEMD_UNIT") or j.get("SYSLOG_IDENTIFIER") or "kernel").removesuffix(".service")
        prio = int(j.get("PRIORITY", 6))
        labels["unit"] = unit
        labels["level"] = "error" if prio <= 3 else "warn" if prio == 4 else "info"
        if prio <= 3:
            JOURNAL_ERR.labels(SERVER, unit).inc()
        if unit.startswith("wifi-backend") or unit == "wifi-worker":
            for kind, rx in PAYMENT_PROBLEMS.items():
                if rx.search(msg):
                    PAY_ERR.labels(SERVER, kind).inc()
                    break
        if source == "kernel":
            if "Out of memory" in msg or "oom-kill" in msg:
                OOM.labels(SERVER).inc()
            if "[UFW BLOCK]" in msg:
                m = re.search(r"PROTO=(\w+)", msg)
                UFW.labels(SERVER, m.group(1) if m else "?").inc()
        return labels, msg

    if source == "auth":
        if "Failed password" in line or "authentication failure" in line:
            SSH_FAIL.labels(SERVER, "bad_password").inc()
        elif "Invalid user" in line:
            SSH_FAIL.labels(SERVER, "invalid_user").inc()
        elif "Connection closed by authenticating user" in line or "Disconnected from authenticating user" in line:
            SSH_FAIL.labels(SERVER, "preauth_disconnect").inc()
        elif "maximum authentication attempts exceeded" in line:
            SSH_FAIL.labels(SERVER, "too_many_attempts").inc()
        elif m := re.search(r"Accepted (\S+) for (\S+) from", line):
            SSH_OK.labels(SERVER, m.group(1), m.group(2)).inc()
        elif m := re.search(r"sudo:\s+(\S+) : .*COMMAND=", line):
            SUDO.labels(SERVER, m.group(1)).inc()
        elif m := re.search(r"pam_unix\((\S+?):session\): session opened for user root(?:\(uid=0\))? by (\S*?)\(uid=(\d+)\)", line):
            # uid >= 1000 is a person; lower uids are service accounts (e.g. the winbox relay's sudo calls)
            SU_ROOT.labels(SERVER, m.group(1), "human" if int(m.group(3)) >= 1000 else "system").inc()
        return labels, line

    if source == "nginx_access":
        line = QUERY_RE.sub("?…", line)  # query strings can carry tokens; never store them
        req_end = line.find('" ', line.find('"') + 1)
        if req_end > 0:  # mask long token-like path segments in the request line only
            line = PATH_SECRET_RE.sub(lambda m: (m.group(1) or "") + "…", line[:req_end]) + line[req_end:]
        m = NGINX_RE.match(line)
        if m:
            status = m.group(4)
            NGX_REQ.labels(SERVER, status[0] + "xx", m.group(2)[:8]).inc()
            NGX_BYTES.labels(SERVER).inc(int(m.group(5)))
            labels["status"] = status[0] + "xx"
            if f := SITE_FIELDS.search(line):
                site = f.group(1).lower()[:100]
                SITE_REQ.labels(SERVER, site, status[0] + "xx").inc()
                SITE_TIME.labels(SERVER, site).inc(float(f.group(2)))
                SITE_TIMED.labels(SERVER, site).inc()
            for name, rx in SUSPICIOUS.items():
                if rx.search(m.group(3)):
                    NGX_SUS.labels(SERVER, name).inc()
                    labels["suspicious"] = name
                    break
        return labels, line

    if source == "nginx_error":
        m = re.search(r"\[(\w+)\]", line)
        level = m.group(1) if m else "unknown"
        NGX_ERR.labels(SERVER, level).inc()
        labels["level"] = level
        return labels, line

    if source == "radius":
        level = "error" if ": Error:" in line else "warn" if ": Warning:" in line else "info"
        RAD_LOG.labels(SERVER, level).inc()
        labels["level"] = level
        return labels, line

    if source == "fail2ban":
        if m := re.search(r"\[(\S+)\] (Ban|Unban|Found) ", line):
            F2B.labels(SERVER, m.group(1), m.group(2).lower()).inc()
        return labels, line

    if source == "ufw" and "[UFW BLOCK]" in line:
        m = re.search(r"PROTO=(\w+)", line)
        UFW.labels(SERVER, m.group(1) if m else "?").inc()
    return labels, line


class LokiShipper:
    def __init__(self):
        self.lock = threading.Lock()
        self.buf = defaultdict(list)
        self.line_count = 0
        self.char_count = 0
        self.last_ts = 0
        threading.Thread(target=self.flush_loop, daemon=True).start()

    def add(self, labels, line):
        if not LOKI_URL:  # alert-only mode: logs are counted, not stored
            return
        line = line[:16000]
        with self.lock:
            if self.line_count >= MAX_LOKI_BATCH_LINES or self.char_count + len(line) > MAX_LOKI_BATCH_CHARS:
                LOKI_LINES_DROPPED.labels(SERVER).inc()
                return
            ts = max(time.time_ns(), self.last_ts + 1)  # keep strictly increasing per process
            self.last_ts = ts
            self.buf[tuple(sorted(labels.items()))].append([str(ts), line])
            self.line_count += 1
            self.char_count += len(line)

    def flush_loop(self):
        while True:
            time.sleep(2)
            with self.lock:
                buf, self.buf = self.buf, defaultdict(list)
                self.line_count = 0
                self.char_count = 0
            if not buf:
                continue
            body = {"streams": [{"stream": dict(k), "values": v} for k, v in buf.items()]}
            try:
                r = requests.post(LOKI_URL, json=body, timeout=10)
                if r.status_code >= 300:
                    log.warning("loki push %s: %s", r.status_code, r.text[:200])
            except requests.RequestException as e:
                log.warning("loki push failed: %s", e)


def logs_loop():
    shipper = LokiShipper()
    script = remote_env() + (REMOTE / "logs.sh").read_text()
    b64 = base64.b64encode(script.encode()).decode()
    # The script is passed as an argument so the channel's stdin stays free: the
    # server-side script watches it and cleans up when we disconnect.
    cmd = SSH + [f"bash -c \"$(echo {b64} | base64 -d)\""]
    while True:
        log.info("starting log stream")
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True, errors="replace", bufsize=1)
        LOG_STREAM_UP.labels(SERVER).set(1)
        for raw in proc.stdout:
            source, separator, line = raw.rstrip("\n").partition("\t")
            # Concurrent log followers can produce a partial or interleaved line.
            # Never use an unrecognized prefix as a Prometheus or Loki label.
            if not separator or (source not in LOG_SOURCES and not CONTAINER_LOG_SOURCE.fullmatch(source)):
                LOG_FRAMES_DROPPED.labels(SERVER).inc()
                continue
            if not line:
                continue
            try:
                labels, stored = classify(source, line)
            except Exception as e:  # noqa: BLE001 - never drop the stream over one odd line
                log.debug("classify failed: %s", e)
                labels, stored = {"server": SERVER, "source": source}, line
            LOG_LINES.labels(SERVER, labels["source"]).inc()
            shipper.add(labels, stored)
        proc.kill()
        LOG_STREAM_UP.labels(SERVER).set(0)
        log.warning("log stream ended, reconnecting in 10s")
        time.sleep(10)


if __name__ == "__main__":
    start_http_server(9877)
    threading.Thread(target=metrics_loop, daemon=True).start()
    threading.Thread(target=probes_loop, daemon=True).start()
    logs_loop()
