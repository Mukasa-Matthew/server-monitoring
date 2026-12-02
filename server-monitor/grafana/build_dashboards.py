"""Generates the Grafana dashboards in ./dashboards. Run: python3 build_dashboards.py

Edit here rather than the JSON, then re-run; Grafana reloads them within ~30s.
"""

import json
import re
from pathlib import Path

PROM = {"type": "prometheus", "uid": "prom"}
LOKI = {"type": "loki", "uid": "loki"}
WIFIDB = {"type": "grafana-postgresql-datasource", "uid": "wifidb"}

# Status colours (reserved for state) and one series colour for single-series stats.
GOOD, WARN, SERIOUS, CRIT, BLUE, MUTED = "#0ca30c", "#fab219", "#ec835a", "#d03b3b", "#3987e5", "#898781"

CORE_UNITS = "freeradius|nginx|postgresql@16-main|docker|fail2ban|ssh|tailscaled|cloudflared|wifi-worker|wifi-backend-blue|wifi-backend-green|wifi-frontend-blue|wifi-frontend-green|airpairy-winbox-relay|cron|rsyslog|caa-recruitment|postgresql@18-main"


def thresholds(*steps):
    """steps: (value, colour) pairs; first value is the base (None)."""
    return {"mode": "absolute", "steps": [{"value": v, "color": c} for v, c in steps]}


OK_IF_ZERO = thresholds((None, GOOD), (1, CRIT))
OK_IF_ZERO_WARN = thresholds((None, GOOD), (1, WARN))
PCT = thresholds((None, BLUE), (70, WARN), (90, CRIT))
BLUE_ONLY = thresholds((None, BLUE))


STATUS = {GOOD, WARN, SERIOUS, CRIT}
# HTTP result classes, the same colours wherever they appear
HTTP_CLASS_COLORS = [{"matcher": {"id": "byName", "options": k}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]}
                     for k, c in (("2xx", GOOD), ("3xx", BLUE), ("4xx", WARN), ("5xx", CRIT))]


def calm(panel):
    """Colour carries meaning only: a number tile whose colour says nothing about state shows its value in
    plain text with a blue sparkline; tiles with warning/critical steps keep colouring their value."""
    if panel.get("type") != "stat":
        return
    d = panel.get("fieldConfig", {}).get("defaults", {})
    steps = d.get("thresholds", {}).get("steps") or []
    if len(steps) == 1 and steps[0]["color"] not in STATUS:
        d["color"] = fixed(BLUE)
        panel["options"]["colorMode"] = "none"
    elif panel["options"].get("colorMode") == "background":
        panel["options"]["colorMode"] = "value"


# Every metric this stack produces starts with one of these; scope() adds server="$server" to each selector.
OUR_METRIC = re.compile(
    r'(?<![\w"$.])((?:node|container|systemd|app|probe|radius|router|billing|pg|nginx|security|tls|log|kernel|'
    r'collector|relay|journal|noc|server)_[A-Za-z0-9_]*|ALERTS)(\{([^}]*)\})?(?![\w(])')


def scope(expr):
    """Limit a PromQL expression to the server picked at the top of the dashboard."""
    def one(m):
        inner = m.group(3)
        if inner is not None and "server=" in inner:
            return m.group(0)
        return f'{m.group(1)}{{server="$server"' + (f", {inner}" if inner else "") + "}"
    return OUR_METRIC.sub(one, expr)


def scope_logs(expr):
    """Same for LogQL stream selectors."""
    expr = expr.replace('{server="contabo", ', "{")
    return re.sub(r'\{(?=\s*(source|level|unit)\s*=~?)', '{server="$server", ', expr)


SERVER_VAR = {"type": "query", "name": "server", "label": "Server", "datasource": {"type": "prometheus", "uid": "prom"},
              "query": {"query": "label_values(server_up, server)", "refId": "server"}, "refresh": 1,
              "current": {"text": "contabo", "value": "contabo"}, "sort": 1, "includeAll": False, "multi": False}


class Board:
    def __init__(self, uid, title, tags=(), refresh="15s", time_from="now-6h", servers_from="server_up"):
        # servers_from: metric whose servers fill the picker (boards for things only some servers run)
        self.uid, self.title, self.tags = uid, title, ["server-monitor", *tags]
        self.servers_from = servers_from
        self.refresh, self.time_from = refresh, time_from
        self.panels, self.vars = [], []
        self.x = self.y = self.row_h = 0
        self.next_id = 1

    def _place(self, w, h):
        if self.x + w > 24:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        pos = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.x += w
        self.row_h = max(self.row_h, h)
        return pos

    def row(self, title):
        self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        self.panels.append({"type": "row", "title": title, "id": self.next_id, "collapsed": False,
                            "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1}, "panels": []})
        self.next_id += 1
        self.y += 1

    def add(self, panel, w, h):
        calm(panel)
        panel["id"] = self.next_id
        self.next_id += 1
        panel["gridPos"] = self._place(w, h)
        self.panels.append(panel)
        return panel

    def at(self, panel, x, y, w, h):
        calm(panel)
        panel["id"] = self.next_id
        self.next_id += 1
        panel["gridPos"] = {"x": x, "y": y, "w": w, "h": h}
        self.panels.append(panel)
        self.y, self.x, self.row_h = max(self.y, y), 0, max(self.row_h, h)
        return panel

    def json(self):
        for p in self.panels:
            for t in p.get("targets", []):
                if t.get("datasource", {}).get("type") == "loki":
                    t["expr"] = scope_logs(t["expr"])
                elif "expr" in t:
                    t["expr"] = scope(t["expr"])
        return {
            "uid": self.uid, "title": self.title, "tags": self.tags, "schemaVersion": 41,
            "time": {"from": self.time_from, "to": "now"}, "refresh": self.refresh, "timezone": "Africa/Kampala",
            "graphTooltip": 1, "editable": True, "fiscalYearStartMonth": 0,
            "links": [{"type": "dashboards", "tags": ["server-monitor"], "asDropdown": False,
                       "title": "Dashboards", "includeVars": True, "keepTime": True}],
            "templating": {"list": [dict(SERVER_VAR, query={"query": f"label_values({self.servers_from}, server)", "refId": "server"})] + self.vars}, "annotations": {"list": []},
            "panels": self.panels,
        }


def sql(query, ref="A"):
    return {"datasource": WIFIDB, "rawSql": query, "rawQuery": True, "editorMode": "code", "format": "table", "refId": ref}


# WiFi data used in the picked time range, from every session in the billing database. A session that
# runs across the start or end of the range counts only the share of its bytes for the time inside it.
WIFI_USED_SQL = """
SELECT coalesce(sum({col} * CASE
         WHEN ended <= started THEN 1
         ELSE greatest(0, extract(epoch FROM least(ended, $__timeTo()::timestamptz) - greatest(started, $__timeFrom()::timestamptz)))
              / extract(epoch FROM ended - started) END), 0) AS "{title}"
  FROM monitor.wifi_traffic
 WHERE started < $__timeTo() AND (ended > $__timeFrom() OR (ended <= started AND started >= $__timeFrom()))
""".strip()


def prom(expr, legend="", instant=False, fmt=None, ref="A"):
    t = {"datasource": PROM, "expr": expr, "legendFormat": legend, "refId": ref}
    if instant:
        t.update(instant=True, range=False)
    if fmt:
        t["format"] = fmt
    return t


def loki(expr, ref="A", instant=False, legend=""):
    t = {"datasource": LOKI, "expr": expr, "refId": ref, "legendFormat": legend}
    if instant:
        t["queryType"] = "instant"
    return t


def stat(title, expr, unit="none", th=BLUE_ONLY, mappings=None, desc="", decimals=None,
         spark=True, color_mode="value", legend="", text_mode="auto", links=None):
    defaults = {"unit": unit, "thresholds": th, "color": {"mode": "thresholds"}, "mappings": mappings or []}
    if decimals is not None:
        defaults["decimals"] = decimals
    p = {
        "type": "stat", "title": title, "description": desc, "datasource": PROM,
        "targets": [prom(expr, legend, instant=not spark)] if isinstance(expr, str) else expr,
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": color_mode, "graphMode": "area" if spark else "none",
                    "textMode": text_mode, "justifyMode": "auto", "orientation": "auto",
                    "wideLayout": True, "showPercentChange": False},
    }
    if links:
        p["links"] = links
    return p


def ts(title, targets, unit="none", stack=False, fill=12, desc="", bars=False, min0=True,
       legend_mode="list", legend_calcs=None, overrides=None, th=None, max_=None):
    custom = {
        "drawStyle": "bars" if bars else "line", "lineWidth": 2, "fillOpacity": 70 if bars else fill,
        "gradientMode": "opacity" if not bars else "none", "showPoints": "never", "pointSize": 8,
        "lineInterpolation": "smooth", "spanNulls": 60000,
        "stacking": {"mode": "normal" if stack else "none", "group": "A"},
        "axisBorderShow": False, "axisSoftMin": 0 if min0 else None,
        "thresholdsStyle": {"mode": "line+area" if th else "off"},
    }
    defaults = {"unit": unit, "custom": custom, "color": {"mode": "palette-classic"}}
    if th:
        defaults["thresholds"] = th
    if max_ is not None:
        defaults["max"] = max_
    return {
        "type": "timeseries", "title": title, "description": desc, "datasource": targets[0]["datasource"],
        "targets": targets, "fieldConfig": {"defaults": defaults, "overrides": overrides or []},
        "options": {"legend": {"displayMode": legend_mode, "placement": "bottom", "showLegend": True,
                               "calcs": legend_calcs or []},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }


def bargauge(title, expr, legend, unit="none", th=BLUE_ONLY, desc="", max_=None, mode="gradient", sort=True):
    defaults = {"unit": unit, "thresholds": th, "color": {"mode": "thresholds"}, "min": 0}
    if max_ is not None:
        defaults["max"] = max_
    targets = [prom(f"sort_desc({expr})" if sort else expr, legend, instant=True)]
    return {
        "type": "bargauge", "title": title, "description": desc, "datasource": PROM, "targets": targets,
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"orientation": "horizontal", "displayMode": mode, "showUnfilled": True,
                    "valueMode": "color", "namePlacement": "left", "sizing": "manual", "minVizHeight": 16,
                    "maxVizHeight": 28, "text": {"titleSize": 13, "valueSize": 14},
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
    }


def table(title, targets, rename=None, hide=(), overrides=None, desc="", sort=None, merge=True, ds=PROM, key=None, no_value=None):
    """key: join the queries' rows on this column (each query should only carry that label + its value)."""
    exclude = {k: True for k in ("Time", "__name__", "server", "job", "instance", *hide)}
    exclude.update({f"Time {i}": True for i in range(1, 10)})
    if key:
        join = [{"id": "joinByField", "options": {"byField": key, "mode": "outer"}}]
    else:
        join = [{"id": "merge", "options": {}}] if merge else []
    transforms = join + [
        {"id": "organize", "options": {"excludeByName": exclude, "renameByName": rename or {}, "indexByName": {}}}]
    if sort:
        transforms.append({"id": "sortBy", "options": {"sort": [{"field": sort[0], "desc": sort[1]}]}})
    return {
        "type": "table", "title": title, "description": desc, "datasource": ds, "targets": targets,
        "transformations": transforms,
        "fieldConfig": {"defaults": {"custom": {"align": "auto", "cellOptions": {"type": "auto"}},
                                     "thresholds": BLUE_ONLY, "color": {"mode": "thresholds"},
                                     **({"noValue": no_value} if no_value else {})},
                        "overrides": overrides or []},
        "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}},
    }


def col(name, **props):
    """Table/field override for one column."""
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": k.replace("__", "."), "value": v} for k, v in props.items()]}


# payment states, the same everywhere
STATUS_COLORS = [col(k, color={"mode": "fixed", "fixedColor": c}) for k, c in (("SUCCESSFUL", GOOD), ("FAILED", CRIT), ("PENDING", WARN))]


def logs(title, expr, desc=""):
    return {
        "type": "logs", "title": title, "description": desc, "datasource": LOKI, "targets": [loki(expr)],
        "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending",
                    "enableLogDetails": True, "dedupStrategy": "none", "prettifyLogMessage": False,
                    "showCommonLabels": False, "showLabels": False, "enableInfiniteScrolling": True},
    }


def up_down(map_true="UP", map_false="DOWN"):
    return [{"type": "value", "options": {"1": {"text": map_true, "color": GOOD, "index": 0},
                                          "0": {"text": map_false, "color": CRIT, "index": 1}}}]


def link(title, uid):
    return [{"title": title, "url": f"/d/{uid}"}]


# Fixed series colours (categorical order from the palette) for single-series charts.
VIOLET, AQUA, ORANGE, MAGENTA = "#9085e9", "#199e70", "#d95926", "#d55181"


def fixed(color):
    return {"mode": "fixed", "fixedColor": color}


def gauge(title, expr, unit="percent", th=PCT, min_=0, max_=100, decimals=0, desc="", legend="", links=None):
    p = {
        "type": "gauge", "title": title, "description": desc, "datasource": PROM,
        "targets": [prom(expr, legend)],
        "fieldConfig": {"defaults": {"unit": unit, "min": min_, "max": max_, "decimals": decimals,
                                     "thresholds": th, "color": {"mode": "thresholds"}}, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "showThresholdMarkers": True, "showThresholdLabels": False, "orientation": "auto",
                    "sizing": "auto", "minVizHeight": 75, "minVizWidth": 75},
    }
    if links:
        p["links"] = links
    return p


def spark(title, expr, color, unit="none", decimals=0, desc="", links=None):
    """Big number on a filled sparkline, tinted with one series colour."""
    p = stat(title, expr, unit, thresholds((None, color)), desc=desc, decimals=decimals, links=links)
    p["fieldConfig"]["defaults"]["color"] = fixed(color)
    return p


def area(title, targets, unit="none", color=None, stack=False, fill=35, links=None, **kw):
    p = ts(title, targets, unit, stack=stack, fill=fill, **kw)
    if links:
        p["links"] = links
    p["fieldConfig"]["defaults"]["custom"]["gradientMode"] = "opacity" if not stack else "none"
    p["fieldConfig"]["defaults"]["custom"]["lineWidth"] = 1 if stack else 2
    if color:
        p["fieldConfig"]["defaults"]["color"] = fixed(color)
    return p


def barchart(title, expr, xfield, unit="none", color=BLUE, desc="", sort=True):
    p = {
        "type": "barchart", "title": title, "description": desc, "datasource": PROM,
        "targets": [prom(f"sort_desc({expr})" if sort else expr, instant=True, fmt="table")],
        "transformations": [{"id": "organize", "options": {"excludeByName": {"Time": True, "server": True, "__name__": True},
                                                           "renameByName": {"Value": title}}}],
        "fieldConfig": {"defaults": {"unit": unit, "color": fixed(color), "min": 0,
                                     "custom": {"fillOpacity": 75, "lineWidth": 0, "gradientMode": "hue",
                                                "axisBorderShow": False}}, "overrides": []},
        "options": {"xField": xfield, "orientation": "vertical", "showValue": "always", "barWidth": 0.7,
                    "groupWidth": 0.7, "barRadius": 0.1, "stacking": "none", "xTickLabelRotation": 0,
                    "legend": {"showLegend": False, "displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "single"}},
    }
    if not sort:
        p["transformations"].append({"id": "sortBy", "options": {"sort": [{"field": xfield, "desc": False}]}})
    return p


CPU = '(1 - sum(rate(node_cpu_seconds_total{mode="idle"}[$__rate_interval])) / sum(rate(node_cpu_seconds_total[$__rate_interval]))) * 100'
MEM = '(1 - node_memory_bytes{kind="MemAvailable"} / on(server) node_memory_bytes{kind="MemTotal"}) * 100'
DISK = 'node_filesystem_used_bytes{mount="/"} / node_filesystem_size_bytes{mount="/"} * 100'


# ---------------------------------------------------------------- Overview
# Calm by design: neutral numbers, colour only when something needs attention,
# and the detail lives on the other dashboards.
NEUTRAL = thresholds((None, "text"))


def kpi(title, expr, unit="none", th=NEUTRAL, decimals=None, mappings=None, desc="", links=None, trend=False):
    p = stat(title, expr, unit, th, mappings=mappings, desc=desc, decimals=decimals, spark=trend, links=links)
    p["options"]["text"] = {"titleSize": 13, "valueSize": 34}
    if trend:
        p["fieldConfig"]["defaults"]["color"] = fixed(BLUE)
    return p


def line(title, targets, unit="none", max_=None, **kw):
    p = ts(title, targets, unit, fill=0, max_=max_, **kw)
    p["fieldConfig"]["defaults"]["custom"].update(lineWidth=2, gradientMode="none", lineInterpolation="smooth")
    return p


def overview():
    b = Board("srv-overview", "Server Overview")

    b.row("$server · status")
    b.add(kpi("Server", "server_up", th=thresholds((None, CRIT), (1, GOOD)), mappings=up_down("● Online", "● Unreachable"),
              desc="Can this PC reach the server over SSH right now?"), 4, 4)
    b.add(kpi("Revenue today (UGX)", 'sum(billing_revenue{window="today"}) or vector(0)', "locale",
              links=link("Business", "srv-business")), 4, 4)
    b.add(kpi("WiFi users online", "radius_online_users", trend=True, links=link("WiFi & RADIUS", "srv-radius")), 4, 4)
    b.add(kpi("Sites & apps down", '(count(probe_success == 0) or vector(0)) + (count(app_up{routed="live"} == 0) or vector(0))',
              th=thresholds((None, "text"), (1, CRIT)), links=link("Sites & Apps", "srv-websites")), 4, 4)
    b.add(kpi("Active alerts", 'count(ALERTS{alertstate="firing", severity!="info"}) or vector(0)',
              th=thresholds((None, "text"), (1, WARN)), desc="Details in the table at the bottom."), 4, 4)
    b.add(kpi("Security updates", 'node_pending_updates{kind="security"}', th=thresholds((None, "text"), (1, WARN)),
              links=link("Server details", "srv-host")), 4, 4)

    b.row("Resources")
    calm = thresholds((None, BLUE), (70, WARN), (90, CRIT))
    b.add(gauge("CPU", CPU, th=calm, links=link("Server details", "srv-host")), 6, 6)
    b.add(gauge("Memory", MEM, th=calm), 6, 6)
    b.add(gauge("Disk", DISK, th=thresholds((None, BLUE), (75, WARN), (85, CRIT))), 6, 6)
    b.add(gauge("Load (1 min)", 'node_load{window="1m"}', "none", thresholds((None, BLUE), (5, WARN), (8, CRIT)), 0, 12, 2,
                desc="6 cores: sustained load above ~6 means work is queueing."), 6, 6)

    b.row("Trends")
    b.add(line("CPU and memory", [prom(CPU, "CPU", ref="A"), prom(MEM, "Memory", ref="B")], "percent", max_=100,
               overrides=[col("CPU", color=fixed(BLUE)), col("Memory", color=fixed(VIOLET))]), 12, 8)
    b.add(area("WiFi users online", [prom("radius_online_users", "Users online")], color=VIOLET, fill=15,
               links=link("WiFi & RADIUS", "srv-radius")), 12, 8)
    b.add(line("Network throughput", [prom('sum(rate(node_network_receive_bytes_total{device!~"docker.*|br-.*"}[$__rate_interval]))', "In", ref="A"),
                                      prom('sum(rate(node_network_transmit_bytes_total{device!~"docker.*|br-.*"}[$__rate_interval]))', "Out", ref="B")],
               "Bps", overrides=[col("In", color=fixed(BLUE)), col("Out", color=fixed(AQUA))]), 12, 8)
    b.add(line("HTTP requests", [prom("sum(rate(nginx_requests_total[$__rate_interval]))", "All", ref="A"),
                                 prom('sum(rate(nginx_requests_total{status="5xx"}[$__rate_interval])) or vector(0)', "Server errors (5xx)", ref="B")],
               "reqps", overrides=[col("All", color=fixed(BLUE)), col("Server errors (5xx)", color=fixed(CRIT))]), 12, 8)

    b.row("Needs attention")
    alerts = table("Active alerts", [prom(
        'label_join(ALERTS{alertstate="firing"}, "affects", " ", "site", "app", "name", "router", "unit", "mount", "domain", "pattern")',
        instant=True, fmt="table")],
        rename={"alertname": "Alert", "affects": "Affects", "severity": "Severity"},
        overrides=[col("Severity", custom__cellOptions={"type": "color-text"},
                       mappings=[{"type": "value", "options": {"critical": {"color": CRIT}, "warning": {"color": WARN}, "info": {"color": BLUE}}}]),
                   col("Affects", noValue="—")],
        desc="Rules live in prometheus/alerts.yml. The same alerts go to Telegram.",
        sort=("Severity", False), no_value="✓ All clear, no alerts firing")
    # keep only the three readable columns, whatever labels an alert carries
    alerts["transformations"].insert(0, {"id": "filterFieldsByName", "options": {"include": {"names": ["alertname", "affects", "severity"]}}})
    next(t for t in alerts["transformations"] if t["id"] == "organize")["options"]["indexByName"] = {
        "alertname": 0, "affects": 1, "severity": 2}
    b.add(alerts, 24, 12)  # room for about a dozen alerts without scrolling
    return b


# ---------------------------------------------------------------- Host details
def host():
    b = Board("srv-host", "Server Details")
    b.row("Services")
    b.add(table("Services", [
        prom(f'max by (unit) (systemd_unit_active{{unit=~"{CORE_UNITS}"}})', instant=True, fmt="table", ref="A"),
        prom(f'avg by (unit) (avg_over_time(systemd_unit_active{{unit=~"{CORE_UNITS}"}}[$__range])) * 100', instant=True, fmt="table", ref="B"),
        prom(f'max by (unit) (ceil(changes(systemd_unit_active{{unit=~"{CORE_UNITS}"}}[$__range]) / 2))', instant=True, fmt="table", ref="C"),
        prom(f'max by (unit) (systemd_unit_restarts_total{{unit=~"{CORE_UNITS}"}}) and on(unit) systemd_unit_active',
             instant=True, fmt="table", ref="D")],
        rename={"unit": "Service", "Value #A": "Now", "Value #B": "Running time (selected period)",
                "Value #C": "Times it stopped", "Value #D": "Auto-restarts"},
        overrides=[col("Now", custom__cellOptions={"type": "color-text"}, mappings=up_down("● Running", "● Stopped")),
                   col("Running time (selected period)", unit="percent", decimals=2, custom__cellOptions={"type": "color-text"},
                       thresholds=thresholds((None, CRIT), (99, WARN), (99.9, GOOD))),
                   col("Times it stopped", decimals=0, custom__cellOptions={"type": "color-text"},
                       thresholds=thresholds((None, "text"), (1, WARN))),
                   col("Auto-restarts", noValue="—", custom__cellOptions={"type": "color-text"},
                       thresholds=thresholds((None, "text"), (1, WARN)))],
        desc="Running time = share of the selected period (top right) the service was up. 100% means it never went down.",
        key="unit", sort=("Service", False)), 24, 17)
    b.row("CPU & load")
    b.add(ts("CPU by mode", [prom('sum by (mode) (rate(node_cpu_seconds_total{mode!="idle"}[$__rate_interval])) / scalar(sum(rate(node_cpu_seconds_total[$__rate_interval]))) * 100', "{{mode}}")],
             "percent", stack=True, max_=100,
             desc="iowait = waiting on disk; steal = the VPS host is giving CPU to other tenants."), 12, 8)
    b.add(ts("Load average", [prom("node_load", "{{window}}")], th=thresholds((None, "transparent"), (6, WARN)),
             desc="Line at 6 = number of cores."), 12, 8)
    b.row("Memory & disk")
    b.add(ts("Memory", [prom('node_memory_bytes{kind="MemTotal"} - on(server) node_memory_bytes{kind="MemAvailable"}', "Used", ref="A"),
                        prom('node_memory_bytes{kind="Cached"} + on(server) node_memory_bytes{kind="Buffers"}', "Cache/buffers", ref="B"),
                        prom('node_memory_bytes{kind="SwapTotal"} - on(server) node_memory_bytes{kind="SwapFree"}', "Swap used", ref="C")],
             "bytes"), 12, 8)
    b.add(ts("Disk throughput", [prom("sum(rate(node_disk_read_bytes_total[$__rate_interval]))", "Read", ref="A"),
                                 prom("sum(rate(node_disk_written_bytes_total[$__rate_interval]))", "Write", ref="B")],
             "Bps"), 12, 8)
    b.add(bargauge("Filesystem usage", "node_filesystem_used_bytes / node_filesystem_size_bytes * 100", "{{mount}}",
                   "percent", thresholds((None, BLUE), (75, WARN), (85, CRIT)), max_=100), 10, 6)
    b.add(stat("Free on /", 'node_filesystem_avail_bytes{mount="/"}', "bytes", decimals=1), 7, 6)
    b.add(stat("Disk busy", 'max(rate(node_disk_io_time_seconds_total[$__rate_interval])) * 100', "percent",
               PCT, decimals=0, desc="Share of time the busiest disk was working. Sustained high values slow everything down."), 7, 6)
    b.row("Network")
    b.add(ts("Traffic per interface (in)", [prom('rate(node_network_receive_bytes_total{device!~"br-.*|docker.*|veth.*|lo"}[$__rate_interval])', "{{device}}")], "Bps"), 12, 8)
    b.add(ts("Traffic per interface (out)", [prom('rate(node_network_transmit_bytes_total{device!~"br-.*|docker.*|veth.*|lo"}[$__rate_interval])', "{{device}}")], "Bps"), 12, 8)
    b.add(ts("TCP connections by state", [prom("node_tcp_connections", "{{state}}")], stack=True), 12, 8)
    b.add(ts("Processes", [prom("node_processes", "Total", ref="A"), prom("node_procs_running", "Running", ref="B"),
                           prom("node_procs_blocked", "Blocked on IO", ref="C")]), 12, 8)
    b.row("Maintenance")
    b.add(stat("Pending updates", 'node_pending_updates{kind="all"}', th=thresholds((None, GOOD), (1, WARN)), spark=False), 4, 4)
    b.add(stat("Security updates", 'node_pending_updates{kind="security"}', th=OK_IF_ZERO, spark=False), 4, 4)
    b.add(stat("Reboot required", "node_reboot_required", th=OK_IF_ZERO_WARN, spark=False,
               mappings=[{"type": "value", "options": {"0": {"text": "No"}, "1": {"text": "Yes"}}}]), 4, 4)
    b.add(stat("Kernel", "node_kernel_info", spark=False, legend="{{release}}", text_mode="name"), 4, 4)
    b.add(stat("Server time to reach", "collector_scrape_duration_seconds", "s", decimals=1,
               desc="How long one SSH collection takes."), 4, 4)
    b.add(table("Pending updates", [prom("node_pending_update", instant=True, fmt="table")], hide=("Value",),
                rename={"package": "Package", "source": "From", "current": "Installed", "version": "Available", "security": "Security fix"},
                overrides=[col("Security fix", custom__cellOptions={"type": "color-text"},
                               mappings=[{"type": "value", "options": {"yes": {"color": WARN, "text": "● yes"}, "no": {"color": MUTED, "text": "no"}}}])],
                desc="Install on the server with: sudo apt update && sudo apt upgrade",
                sort=("Security fix", True)), 24, 10)
    b.add(stat("Collection errors (24h)", "increase(collector_scrape_errors_total[24h])", th=OK_IF_ZERO_WARN,
               decimals=0, spark=False), 4, 4)
    b.add(bargauge("TLS certificate days left", "tls_cert_expiry_days", "{{domain}}", "d",
                   thresholds((None, CRIT), (14, WARN), (30, GOOD)), mode="basic", sort=False), 12, 9)
    b.add(table("Logged-in sessions now", [prom("node_logged_in_sessions", instant=True, fmt="table")],
                rename={"Value": "Sessions", "user": "User", "from": "From"}), 12, 9)
    return b


# ---------------------------------------------------------------- Containers
def containers():
    b = Board("srv-containers", "Containers")
    b.vars.append({"type": "query", "name": "container", "label": "Container", "datasource": PROM,
                   "query": {"query": "label_values(container_info, name)", "refId": "v"},
                   "refresh": 2, "includeAll": True, "multi": True, "current": {"text": "All", "value": "$__all"},
                   "allValue": ".+", "sort": 1})
    b.row("State")
    b.add(stat("Running", 'count(container_info{state="running"})', spark=False), 4, 4)
    b.add(stat("Unhealthy / stopped", "count(container_healthy == 0) or vector(0)", th=OK_IF_ZERO, spark=False,
               color_mode="background"), 4, 4)
    b.add(stat("Restarts (24h)", "sum(increase(container_restarts_total[24h])) or vector(0)", th=OK_IF_ZERO_WARN,
               decimals=0, spark=False), 4, 4)
    b.add(stat("Total container CPU", "sum(container_cpu_percent)", "percent", decimals=0,
               desc="100% = one full core (server has 6)."), 4, 4)
    b.add(stat("Total container memory", "sum(container_memory_bytes)", "bytes", decimals=1), 4, 4)
    b.add(stat("Error log lines (1h)", "sum(increase(container_error_lines_total[1h])) or vector(0)",
               th=thresholds((None, GOOD), (10, WARN), (100, CRIT)), decimals=0), 4, 4)
    health_map = [{"type": "value", "options": {
        "healthy": {"color": GOOD, "text": "● healthy"}, "unhealthy": {"color": CRIT, "text": "● unhealthy"},
        "starting": {"color": WARN, "text": "● starting"}, "none": {"color": MUTED, "text": "no check"},
        "running": {"color": GOOD}, "exited": {"color": CRIT}, "created": {"color": MUTED}, "restarting": {"color": WARN}}}]
    sel = '{name=~"$container"}'
    b.add(table("All containers", [
        prom(f"max by (name, state, health, image) (container_info{sel})", instant=True, fmt="table", ref="A"),
        prom(f"max by (name) (container_cpu_percent{sel})", instant=True, fmt="table", ref="B"),
        prom(f"max by (name) (container_memory_bytes{sel})", instant=True, fmt="table", ref="C"),
        prom(f"max by (name) (container_memory_percent{sel})", instant=True, fmt="table", ref="D"),
        prom(f"max by (name) (container_restarts_total{sel})", instant=True, fmt="table", ref="E"),
        prom(f"max by (name) (time() - (container_started_seconds{sel} > 0))", instant=True, fmt="table", ref="F"),
    ], hide=("Value #A",),
        rename={"name": "Container", "state": "State", "health": "Health", "image": "Image", "Value #B": "CPU",
                "Value #C": "Memory", "Value #D": "Mem % of limit", "Value #E": "Restarts", "Value #F": "Up for"},
        overrides=[col("Health", custom__cellOptions={"type": "color-text"}, mappings=health_map),
                   col("State", custom__cellOptions={"type": "color-text"}, mappings=health_map),
                   col("CPU", unit="percent", decimals=1, custom__cellOptions={"type": "gauge", "mode": "basic"}, max=100,
                       thresholds=PCT),
                   col("Memory", unit="bytes", decimals=0),
                   col("Mem % of limit", unit="percent", decimals=0, custom__cellOptions={"type": "color-text"}, thresholds=PCT),
                   col("Up for", unit="s", decimals=0),
                   col("Restarts", custom__cellOptions={"type": "color-text"}, thresholds=OK_IF_ZERO_WARN)],
        sort=("Container", False), key="name"), 24, 11)
    b.row("Resources")
    b.add(area("CPU per container", [prom(f"container_cpu_percent{sel}", "{{name}}")], "percent", stack=True, fill=60,
               legend_mode="table", legend_calcs=["mean", "max"]), 12, 10)
    b.add(area("Memory per container", [prom(f"container_memory_bytes{sel}", "{{name}}")], "bytes", stack=True, fill=60,
               legend_mode="table", legend_calcs=["lastNotNull", "max"]), 12, 10)
    b.add(bargauge("Memory used of limit", f"container_memory_percent{sel}", "{{name}}", "percent", PCT, max_=100, mode="basic"), 12, 9)
    b.add(bargauge("CPU now", f"container_cpu_percent{sel}", "{{name}}", "percent", PCT, max_=100, mode="basic"), 12, 9)
    b.add(ts("Network in", [prom(f"rate(container_network_receive_bytes_total{sel}[$__rate_interval])", "{{name}}")], "Bps"), 12, 8)
    b.add(ts("Network out", [prom(f"rate(container_network_transmit_bytes_total{sel}[$__rate_interval])", "{{name}}")], "Bps"), 12, 8)
    b.row("Logs")
    b.add(ts("Error-looking log lines", [prom(f"sum by (name) (increase(container_error_lines_total{sel}[$__rate_interval]))", "{{name}}")],
             bars=True, stack=True), 12, 8)
    b.add(ts("Log volume", [loki('sum by (container) (count_over_time({source="container", container=~"$container"}[$__auto]))', legend="{{container}}")],
             bars=True, stack=True), 12, 8)
    # the monitor's own uptime checks would otherwise fill this log
    b.add(logs("Container logs", '{source="container", container=~"$container"} != "server-monitor/1.0 (uptime check)"'), 24, 14)
    return b


# ---------------------------------------------------------------- RADIUS / WiFi
def named(expr):
    """Swap RADIUS NAS short names (rtr-<id>) for the router names people know; unknown ones keep the short name."""
    return (f"({expr} * on (nas) group_left (router) max by (nas, router) (router_info))"
            f' or label_replace({expr} unless on (nas) router_info, "router", "$1", "nas", "(.*)")')


def radius():
    b = Board("srv-radius", "WiFi & RADIUS", servers_from="radius_online_users")
    b.row("Right now")
    b.add(stat("Users online", "radius_online_users", decimals=0), 4, 5)
    b.add(stat("Open sessions", "sum(radius_open_sessions)", decimals=0), 4, 5)
    b.add(stat("Routers online", "sum(router_online)", th=BLUE_ONLY, spark=False), 4, 5)
    b.add(stat("Routers offline", "count(router_online == 0) or vector(0)", th=OK_IF_ZERO_WARN, spark=False,
               color_mode="background"), 4, 5)
    b.add(stat("Stale sessions", "sum(radius_stale_sessions)", th=thresholds((None, GOOD), (1, WARN), (10, CRIT)), spark=False,
               desc="Open sessions with no accounting update for over an hour: the router probably lost them (reboot, power cut) without sending a Stop."), 4, 5)
    b.add(stat("Accounting DB", "radius_db_up", th=thresholds((None, CRIT), (1, GOOD)), mappings=up_down("OK", "FAILING"),
               spark=False, color_mode="background"), 4, 5)

    b.add(stat("Logins accepted (1h)", 'sum(radius_auth_results{reply="Access-Accept", window="1h"}) or vector(0)', th=thresholds((None, GOOD))), 4, 4)
    b.add(stat("Logins rejected (1h)", 'sum(radius_auth_results{reply!="Access-Accept", window="1h"}) or vector(0)',
               th=thresholds((None, GOOD), (10, WARN), (50, CRIT))), 4, 4)
    b.add(stat("Reject rate (24h)",
               'sum(radius_auth_results{reply!="Access-Accept", window="24h"}) / sum(radius_auth_results{window="24h"}) * 100',
               "percent", thresholds((None, GOOD), (20, WARN), (40, CRIT)), decimals=0), 4, 4)
    b.add(stat("Sessions started (1h)", 'radius_sessions_started{window="1h"}'), 4, 4)
    # Follows the time picker, back to the first session on record; decbytes moves through kB, MB, GB,
    # TB, PB and EB as the total grows.
    used = ("WiFi data {} by users in the time range picked at the top, added up from every session in the "
            "billing database (as reported by the routers to RADIUS).")
    for title, column in (("Downloaded", "download"), ("Uploaded", "upload")):
        p = stat(title, [sql(WIFI_USED_SQL.format(col=column, title=title))], "decbytes", decimals=2, spark=False,
                 desc=used.format(title.lower()))
        p["datasource"] = WIFIDB
        b.add(p, 4, 4)

    b.row("Users & sessions")
    b.add(ts("Online users by router", [prom(named("radius_online_users_by_nas"), "{{router}}")], stack=True, fill=40,
             legend_mode="table", legend_calcs=["lastNotNull", "max"]), 16, 10)
    sessions = bargauge("Open sessions per router", named("radius_open_sessions"), "{{router}}", mode="basic")
    sessions["options"]["namePlacement"] = "top"  # router names are long; on the left they get cut off
    b.add(sessions, 8, 10)
    b.add(ts("Logins (last 5 min, rolling)", [prom('radius_auth_results{window="5m"}', "{{reply}}")],
             overrides=[col("Access-Accept", color={"mode": "fixed", "fixedColor": GOOD}),
                        col("Access-Reject", color={"mode": "fixed", "fixedColor": CRIT})]), 12, 8)
    b.add(ts("Live session traffic per router", [prom(named("radius_open_session_output_bytes"), "{{router}}", ref="A")], "bytes",
             desc="Total bytes downloaded so far by the sessions open on each router. Drops when big sessions end."), 12, 8)

    b.row("Routers")
    b.add(table("Routers", [
        prom("max by (router, status) (router_online)", instant=True, fmt="table", ref="A"),
        prom("max by (router) (router_active_users)", instant=True, fmt="table", ref="B"),
        prom("max by (router) (router_cpu_percent)", instant=True, fmt="table", ref="C"),
        prom("max by (router) (router_memory_percent)", instant=True, fmt="table", ref="D"),
        prom("max by (router) (router_last_seen_seconds)", instant=True, fmt="table", ref="E"),
    ], hide=("Value #A",), rename={"router": "Router", "status": "Status", "Value #B": "Active users", "Value #C": "CPU",
                                    "Value #D": "Memory", "Value #E": "Last check-in"},
        overrides=[col("Status", custom__cellOptions={"type": "color-text"},
                       mappings=[{"type": "value", "options": {"online": {"color": GOOD, "text": "● online"},
                                                               "offline": {"color": CRIT, "text": "● offline"}}}]),
                   col("CPU", unit="percent", custom__cellOptions={"type": "gauge", "mode": "basic"}, max=100, thresholds=PCT),
                   col("Memory", unit="percent", custom__cellOptions={"type": "gauge", "mode": "basic"}, max=100, thresholds=PCT),
                   col("Last check-in", unit="s", decimals=0, custom__cellOptions={"type": "color-text"},
                       thresholds=thresholds((None, GOOD), (300, WARN), (900, CRIT)))],
        sort=("Router", False), key="router"), 12, 8)
    # 5-minute average: the raw readings jump around too much to compare routers
    b.add(line("Router CPU (5 min average)", [prom("avg_over_time(router_cpu_percent[5m])", "{{router}}")], "percent", max_=100,
               th=thresholds((None, "transparent"), (70, WARN), (90, CRIT))), 12, 8)

    b.row("Who and why")
    b.add(table("Top users by data (open sessions)", [
        prom(f'max by (username, router) ({named("radius_top_user_bytes")})', instant=True, fmt="table", ref="A"),
        prom("max by (username) (radius_top_user_session_seconds)", instant=True, fmt="table", ref="B")],
        rename={"username": "User", "router": "Router", "Value #A": "Data", "Value #B": "Online for"},
        overrides=[col("Data", unit="bytes", decimals=1, custom__cellOptions={"type": "gauge", "mode": "basic"}),
                   col("Online for", unit="s", decimals=0)],
        sort=("Data", True), key="username"), 10, 9)
    b.add(table("Most rejected logins (1h)", [prom("radius_top_rejected_user", instant=True, fmt="table")],
                rename={"username": "User", "Value": "Rejects"}, sort=("Rejects", True),
                desc="Many rejects for one user = wrong password or someone guessing."), 6, 9)
    b.add(bargauge("Why sessions ended (24h)", "radius_sessions_ended_24h", "{{cause}}",
                   desc="Lost-Service / NAS-Reboot = router-side drops; Session-Timeout = package expired; User-Request = user logged out."), 8, 9)

    b.row("FreeRADIUS logs")
    b.add(ts("radius.log lines", [prom("sum by (level) (increase(radius_log_lines_total[$__rate_interval]))", "{{level}}")],
             bars=True, stack=True, overrides=[col("error", color={"mode": "fixed", "fixedColor": CRIT}),
                                               col("warn", color={"mode": "fixed", "fixedColor": WARN})]), 8, 10)
    b.add(logs("FreeRADIUS log", '{source=~"radius|journal", unit=~"freeradius|"}'), 16, 10)
    return b


# ---------------------------------------------------------------- Security
def security():
    b = Board("srv-security", "Security")
    b.row("Last 24 hours")
    b.add(stat("Failed SSH logins", "sum(increase(security_ssh_failed_logins_total[24h])) or vector(0)",
               th=thresholds((None, GOOD), (20, WARN), (200, CRIT)), decimals=0), 4, 4)
    b.add(stat("Successful SSH logins", "sum(increase(security_ssh_accepted_logins_total[24h])) or vector(0)", decimals=0), 4, 4)
    b.add(stat("fail2ban bans", 'sum(increase(security_fail2ban_events_total{action="ban"}[24h])) or vector(0)', decimals=0), 4, 4)
    b.add(stat("Scanner requests", "sum(increase(security_suspicious_requests_total[24h])) or vector(0)",
               th=thresholds((None, GOOD), (100, WARN), (1000, CRIT)), decimals=0), 4, 4)
    b.add(stat("Root sessions by people", 'sum(increase(security_root_sessions_total{actor="human"}[24h])) or vector(0)', decimals=0,
               desc="sudo/su to root by real users (uid >= 1000). Service accounts like airpairy-winbox are excluded."), 4, 4)
    b.add(stat("Public listening ports", 'count(count by (port, proto) (node_listening_port{exposure="public"}))',
               spark=False, desc="Ports reachable from the internet (not counting the coturn relay range)."), 4, 4)

    b.row("Activity")
    b.add(ts("Failed SSH logins", [prom("sum by (kind) (increase(security_ssh_failed_logins_total[$__rate_interval]))", "{{kind}}")],
             bars=True, stack=True), 12, 8)
    b.add(ts("Scanner / attack requests", [prom("sum by (pattern) (increase(security_suspicious_requests_total[$__rate_interval]))", "{{pattern}}")],
             bars=True, stack=True), 12, 8)
    b.add(ts("HTTP errors", [prom('sum by (status) (rate(nginx_requests_total{status=~"4xx|5xx"}[$__rate_interval]))', "{{status}}")],
             "reqps", overrides=[col("5xx", color={"mode": "fixed", "fixedColor": CRIT}),
                                 col("4xx", color={"mode": "fixed", "fixedColor": WARN})]), 12, 8)
    b.add(ts("Bans, firewall blocks, root sessions", [
        prom('sum(increase(security_fail2ban_events_total{action="ban"}[$__rate_interval]))', "fail2ban bans", ref="A"),
        prom("sum(increase(security_firewall_blocks_total[$__rate_interval]))", "firewall blocks", ref="B"),
        prom('sum(increase(security_root_sessions_total{actor="human"}[$__rate_interval]))', "root sessions (people)", ref="C")], bars=True), 12, 8)

    b.row("Who is knocking")
    ip_table = lambda title, expr: {  # noqa: E731
        **table(title, [loki(expr, instant=True)], ds=LOKI, merge=False,
                rename={"ip": "IP", "Value #A": "Requests"}, hide=("Time",), sort=("Requests", True)),
        "transformations": LOKI_TABLE({"ip": "IP"})}
    b.add(ip_table("Top HTTP clients (1h)",
                   'topk(15, sum by (ip) (count_over_time({source="nginx_access"} | regexp `^(?P<ip>\\S+)` [1h])))'), 8, 10)
    b.add(ip_table("Top scanner IPs (24h)",
                   'topk(15, sum by (ip) (count_over_time({source="nginx_access", suspicious=~".+"} | regexp `^(?P<ip>\\S+)` [24h])))'), 8, 10)
    b.add(ip_table("Top failed-SSH IPs (24h)",
                   'topk(15, sum by (ip) (count_over_time({source="auth"} |~ `Failed password|Invalid user|authenticating user` | regexp `from (?P<ip>[0-9a-fA-F.:]+)` [24h])))'), 8, 10)

    b.row("Exposure")
    b.add(table("Ports reachable from the internet", [prom(
        'max by (proto, port, service) (node_listening_port{exposure="public"})', instant=True, fmt="table")], hide=("Value",),
        rename={"proto": "Protocol", "port": "Port", "service": "What is listening"},
        desc="Every port anyone on the internet can connect to. Anything you don't recognise is worth checking.",
        sort=("Port", False)), 12, 10)
    b.add(logs("Successful logins & privilege use", '{source="auth"} |~ `Accepted|sudo:.*COMMAND|session opened for user root` != `CRON` != `airpairy-winbox` != `uid=995`'), 12, 10)

    b.row("Logs")
    b.add(logs("Scanner / attack requests", '{source="nginx_access", suspicious=~".+"}'), 12, 12)
    b.add(logs("Auth log (no cron)", '{source="auth"} != `CRON` != `pam_unix(cron`'), 12, 12)
    b.add(logs("nginx errors", '{source="nginx_error"} != `upstream response is buffered`'), 12, 10)
    b.add(logs("fail2ban & firewall", '{source=~"fail2ban|ufw"}'), 12, 10)
    return b


# ---------------------------------------------------------------- Business
def business():
    b = Board("srv-business", "Business", servers_from="radius_online_users")
    ok = 'sum(billing_transactions{status="SUCCESSFUL", window="%s"}) or vector(0)'
    allw = 'sum(billing_transactions{window="%s"})'
    b.row("Today")
    b.add(kpi("Revenue today (UGX)", 'sum(billing_revenue{window="today"}) or vector(0)', "locale", trend=True), 4, 4)
    b.add(kpi("Payments today", ok % "today"), 4, 4)
    b.add(kpi("Payment success rate (24h)", f"({ok % '24h'}) / {allw % '24h'} * 100", "percent", decimals=0,
              th=thresholds((None, CRIT), (60, WARN), (85, "text")),
              desc="Successful payments as a share of all payment attempts in the last 24 hours."), 4, 4)
    b.add(kpi("Since last payment", "billing_last_payment_seconds", "s", decimals=0,
              th=thresholds((None, "text"), (7200, WARN), (14400, CRIT))), 4, 4)
    b.add(kpi("Stuck payments", "billing_stuck_pending", th=thresholds((None, "text"), (1, WARN)),
              desc="PENDING for over 15 minutes and possibly paid: customers may have paid without getting access. "
                   "Abandoned checkouts (the provider never received the request) are counted separately below."), 4, 4)
    b.add(kpi("Open NOC incidents", "sum(noc_open_incidents) or vector(0)", th=thresholds((None, "text"), (1, WARN))), 4, 4)

    b.row("Needs follow-up")
    b.add(kpi("Abandoned checkouts (7 days)", "billing_abandoned_checkouts",
              desc="Checkouts the payment provider never received; the app re-checked 40 times and gave up. "
                   "Nobody was charged, so no action is needed. The billing app leaves these as PENDING instead of FAILED."), 4, 8)
    b.add(table("Stuck payments", [prom("billing_stuck_payment_age_seconds", instant=True, fmt="table")],
                rename={"reference": "Payment reference", "amount": "Amount (UGX)", "network": "Network", "router": "Router",
                        "Value": "Waiting for"},
                overrides=[col("Waiting for", unit="s", decimals=0)],
                desc="PENDING for more than 15 minutes (last 7 days) and not abandoned. Check them with the payment provider.",
                sort=("Waiting for", False), no_value="✓ No stuck payments"), 10, 8)
    b.add(table("Open NOC incidents", [prom("noc_incident_open_seconds", instant=True, fmt="table")],
                rename={"id": "#", "severity": "Severity", "type": "Type", "title": "What", "router": "Router", "Value": "Open for"},
                overrides=[col("Open for", unit="s", decimals=0),
                           col("Severity", custom__cellOptions={"type": "color-text"},
                               mappings=[{"type": "value", "options": {"CRITICAL": {"color": CRIT}, "WARNING": {"color": WARN}}}])],
                sort=("Open for", True), no_value="✓ No open incidents"), 10, 8)

    b.row("Revenue")
    b.add(barchart("Revenue by day (UGX)", "billing_revenue_by_day", "day", "locale", color=BLUE, sort=False), 12, 9)
    b.add(area("Revenue today, cumulative (UGX)", [prom('sum(billing_revenue{window="today"})', "Revenue today")],
               "locale", color=BLUE, fill=15), 12, 9)
    rnet = bargauge("Revenue by network (24h, UGX)", "billing_network_revenue_24h", "{{network}}", "locale", mode="basic")
    b.add(rnet, 8, 8)
    b.add(bargauge("Revenue by router (today, UGX)", "billing_router_revenue_today", "{{router}}", "locale", mode="basic"), 8, 8)
    b.add(table("Payments by network (24h)", [
        prom("max by (network) (billing_network_success_24h)", instant=True, fmt="table", ref="A"),
        prom("max by (network) (billing_network_failed_24h)", instant=True, fmt="table", ref="B")],
        rename={"network": "Network", "Value #A": "Successful", "Value #B": "Failed"},
        overrides=[col("Failed", custom__cellOptions={"type": "color-text"}, thresholds=thresholds((None, "text"), (1, WARN)))],
        key="network", sort=("Successful", True)), 8, 8)

    b.row("Payment pipeline")
    b.add(line("Payment attempts (rolling 1h)", [prom('sum by (status) (billing_transactions{window="1h"})', "{{status}}")],
               overrides=STATUS_COLORS), 12, 8)
    b.add(line("Payment webhooks (rolling 1h)", [prom('sum by (status) (billing_webhook_events{window="1h"})', "{{status}}")],
               desc="Callbacks from the payment provider. Anything other than PROCESSED needs a look."), 12, 8)

    b.row("Vouchers")
    b.add(kpi("Vouchers used today", "billing_vouchers_used_today"), 6, 4)
    b.add(kpi("Active vouchers", 'billing_vouchers{status="active"}'), 6, 4)
    b.add(kpi("Unused vouchers in stock", 'billing_vouchers{status="unused"}'), 6, 4)
    b.add(kpi("Expired vouchers", 'billing_vouchers{status="expired"}'), 6, 4)
    return b


# ---------------------------------------------------------------- Payments
# Everything here follows the time picker. Numbers come straight from the billing database (the
# monitor.payments view: no phone numbers, names or references); provider problems come from the app's logs.
PAY_RANGE = "$__timeFilter(created_at)"
# Grafana's time macros can't take an expression with commas, so the paid time gets its own column here.
PAID = ("FROM (SELECT *, coalesce(completed_at, created_at) AS paid_at FROM monitor.payments) p "
        "WHERE status = 'SUCCESSFUL' AND $__timeFilter(paid_at)")
# Abandoned checkouts never reached the provider (nobody was charged), so they are left out of attempts.
ATTEMPTS = f"FROM monitor.payments WHERE {PAY_RANGE} AND NOT abandoned"
PROVIDER_PROBLEMS = [  # (legend, LogQL line filter); same wording the collector counts for the alerts
    ("API key rejected", '|~ "Invalid API credentials"'),
    ("Paid, no voucher", '|= "Failed to generate voucher for successful transaction"'),
    ("Request may not have reached provider", '|= "collection dispatch uncertain"'),
    ("Status check failed", '|~ "Provider recheck for \\\\S+ failed" !~ "Invalid API credentials"'),
    ("Callback not matched", '|~ "callback (for unknown reference|without reference)"'),
]
WIFI_APP = '{unit=~"wifi-backend-.*|wifi-worker"}'


def sql_stat(title, query, unit="none", th=NEUTRAL, decimals=None, desc=""):
    p = stat(title, [sql(query)], unit, th, desc=desc, decimals=decimals, spark=False)
    p["datasource"] = WIFIDB
    p["options"]["text"] = {"titleSize": 13, "valueSize": 28}
    return p


def sql_ts(title, query, unit="none", bars=True, **kw):
    t = sql(query)
    t["format"] = "time_series"
    p = ts(title, [t], unit, bars=bars, **kw)
    p["maxDataPoints"] = 60  # about 60 buckets whatever the range, so a day doesn't become 150 thin spikes
    if p["fieldConfig"]["defaults"]["custom"]["thresholdsStyle"]["mode"] != "off":
        p["fieldConfig"]["defaults"]["custom"]["thresholdsStyle"]["mode"] = "dashed"
    return p


def breakdown(title, by, label, desc=""):
    query = f"""
SELECT {by} AS "{label}", count(*) AS "Attempts",
       count(*) FILTER (WHERE status = 'SUCCESSFUL') AS "Successful",
       count(*) FILTER (WHERE status = 'FAILED') AS "Failed",
       round(100.0 * count(*) FILTER (WHERE status = 'SUCCESSFUL') / nullif(count(*), 0)) AS "Success rate",
       coalesce(sum(amount) FILTER (WHERE status = 'SUCCESSFUL'), 0) AS "Revenue (UGX)"
  {ATTEMPTS} GROUP BY 1 ORDER BY "Revenue (UGX)" DESC, "Attempts" DESC""".strip()
    return table(title, [sql(query)], ds=WIFIDB, merge=False, desc=desc, overrides=[
        col("Success rate", unit="percent", custom__cellOptions={"type": "color-text"},
            thresholds=thresholds((None, CRIT), (60, WARN), (85, GOOD))),
        col("Failed", custom__cellOptions={"type": "color-text"}, thresholds=thresholds((None, "text"), (1, WARN))),
        col("Revenue (UGX)", unit="locale")])


def payments():
    b = Board("srv-payments", "Payments", servers_from="radius_online_users", time_from="now-24h")

    b.row("In the selected time")
    b.add(sql_stat("Attempts", f"SELECT count(*) {ATTEMPTS}",
                   desc="Payments customers started in the time range, not counting abandoned checkouts "
                        "(the provider never received them, so nobody was charged)."), 3, 4)
    b.add(sql_stat("Successful", f"SELECT count(*) {ATTEMPTS} AND status = 'SUCCESSFUL'",
                   th=thresholds((None, GOOD))), 3, 4)
    b.add(sql_stat("Failed", f"SELECT count(*) {ATTEMPTS} AND status = 'FAILED'",
                   th=thresholds((None, "text"), (1, WARN))), 3, 4)
    b.add(sql_stat("Pending", f"SELECT count(*) {ATTEMPTS} AND status = 'PENDING'",
                   th=thresholds((None, GOOD), (1, WARN)),
                   desc="Waiting for the provider. If a payment stays pending for more than 15 minutes it shows "
                        "under Stuck payments on the Business dashboard."), 3, 4)
    b.add(sql_stat("Success rate", f"SELECT 100.0 * count(*) FILTER (WHERE status = 'SUCCESSFUL') / nullif(count(*), 0) {ATTEMPTS}",
                   "percent", thresholds((None, CRIT), (60, WARN), (85, GOOD)), decimals=0,
                   desc="Successful payments as a share of all attempts in the time range."), 3, 4)
    b.add(sql_stat("Revenue (UGX)", f"SELECT coalesce(sum(amount), 0) {PAID}", "locale",
                   desc="Money from successful payments completed in the time range."), 3, 4)
    b.add(sql_stat("Avg payment (UGX)", f"SELECT avg(amount) {PAID}", "locale",
                   decimals=0), 3, 4)
    b.add(sql_stat("Time to pay",
                   f"SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM completed_at - created_at)) "
                   f"{PAID} AND completed_at >= created_at", "s", decimals=0,
                   th=thresholds((None, "text"), (180, WARN), (600, CRIT)),
                   desc="Median time from starting a payment to it succeeding (customer approving on their phone "
                        "plus the provider confirming). Rising times usually mean the provider is slow."), 3, 4)

    b.row("Over time")
    b.add(sql_ts("Payments by status", f"""
SELECT $__timeGroupAlias(created_at, $__interval, 0), status AS metric, count(*) AS value
  {ATTEMPTS} GROUP BY 1, 2 ORDER BY 1""".strip(), stack=True, overrides=STATUS_COLORS,
                 legend_mode="table", legend_calcs=["sum"]), 12, 9)
    b.add(sql_ts("Revenue (UGX)", f"""
SELECT $__timeGroupAlias(paid_at, $__interval, 0), coalesce(sum(amount), 0) AS "Revenue"
  {PAID} GROUP BY 1 ORDER BY 1""".strip(), "locale",
                 legend_mode="table", legend_calcs=["sum", "max"]), 12, 9)
    b.add(sql_ts("Success rate", f"""
SELECT $__timeGroupAlias(created_at, $__interval), 100.0 * count(*) FILTER (WHERE status = 'SUCCESSFUL') / count(*) AS "Success rate"
  {ATTEMPTS} GROUP BY 1 ORDER BY 1""".strip(), "percent", bars=False, max_=100,
                 th=thresholds((None, CRIT), (60, WARN), (85, "transparent")),
                 desc="Dashed lines at 60% (red) and 85% (yellow): below them, too many payments are failing."), 12, 8)
    b.add(sql_ts("Time to pay (median)", f"""
SELECT $__timeGroupAlias(completed_at, $__interval),
       percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM completed_at - created_at)) AS "Median"
  {PAID} AND completed_at >= created_at GROUP BY 1 ORDER BY 1""".strip(), "s",
                 bars=False), 12, 8)

    b.row("Where payments come from")
    b.add(breakdown("By network", "network", "Network"), 12, 7)
    b.add(breakdown("By package", "package", "Package"), 12, 7)
    b.add(breakdown("By router", "router", "Router"), 24, 7)

    b.row("Payment provider")
    b.add(ts("Provider problems", [loki(f"sum(count_over_time({WIFI_APP} {flt} [$__interval]))", ref=chr(65 + i), legend=name)
                                   for i, (name, flt) in enumerate(PROVIDER_PROBLEMS)],
             bars=True, stack=True, legend_mode="table", legend_calcs=["sum"],
             overrides=[col("API key rejected", color=fixed(CRIT)), col("Paid, no voucher", color=fixed(CRIT))],
             desc="Problems the billing app logged while talking to the payment provider. 'API key rejected' or "
                  "'Paid, no voucher' send a Telegram alert. Logs are kept for 14 days."), 12, 9)
    b.add(logs("Provider problem log",
               WIFI_APP + ' |~ "Invalid API credentials|Failed to generate voucher|dispatch uncertain|Provider recheck for|'
                          'callback for unknown reference|callback without reference"'), 12, 9)
    return b


# ---------------------------------------------------------------- Databases
def databases():
    b = Board("srv-databases", "Databases")
    b.vars.append({"type": "query", "name": "cluster", "label": "Database server", "datasource": PROM,
                   "query": {"query": 'label_values(pg_active_queries{server="$server"}, cluster)', "refId": "v"},
                   "refresh": 1, "includeAll": False, "multi": False, "sort": 1})
    b.row("Database server: $cluster")
    # gauge on the left, the six numbers in a 3 x 2 block beside it
    y = b.y
    b.at(gauge("Connections used", 'pg_connections{cluster="$cluster"} / scalar(pg_max_connections{cluster="$cluster"}) * 100',
               th=thresholds((None, BLUE), (70, WARN), (90, CRIT))), 0, y, 6, 6)
    b.at(kpi("Queries running", 'pg_active_queries{cluster="$cluster"}'), 6, y, 6, 3)
    b.at(kpi("Waiting on locks", 'pg_waiting_on_lock{cluster="$cluster"}', th=thresholds((None, "text"), (1, WARN))), 12, y, 6, 3)
    b.at(kpi("Longest running query", 'pg_longest_query_seconds{cluster="$cluster"}', "s", decimals=0,
              th=thresholds((None, "text"), (60, WARN), (300, CRIT))), 18, y, 6, 3)
    b.at(kpi("Idle in transaction", 'pg_idle_in_transaction{cluster="$cluster"}', th=thresholds((None, "text"), (3, WARN)),
              desc="Sessions that opened a transaction and stopped. They hold locks and block cleanup."), 6, y + 3, 6, 3)
    b.at(kpi("Cache hit ratio", 'sum(rate(pg_blocks_hit_total{cluster="$cluster"}[$__rate_interval])) / (sum(rate(pg_blocks_hit_total{cluster="$cluster"}[$__rate_interval])) + sum(rate(pg_blocks_read_total{cluster="$cluster"}[$__rate_interval]))) * 100',
              "percent", decimals=1, th=thresholds((None, WARN), (95, "text")),
              desc="Share of reads served from memory. Below ~95% means the database is hitting disk a lot."), 12, y + 3, 6, 3)
    b.at(kpi("Deadlocks (24h)", 'sum(increase(pg_deadlocks_total{cluster="$cluster"}[24h])) or vector(0)', decimals=0,
              th=thresholds((None, "text"), (1, WARN))), 18, y + 3, 6, 3)
    b.y, b.row_h = y, 6

    b.row("All Postgres instances")
    b.add(table("Instances", [
        prom("max by (cluster) (pg_connections)", instant=True, fmt="table", ref="A"),
        prom("max by (cluster) (pg_max_connections)", instant=True, fmt="table", ref="B"),
        prom("sum by (cluster) (pg_database_size_bytes)", instant=True, fmt="table", ref="C"),
        prom("sum by (cluster) (rate(pg_transactions_committed_total[5m]))", instant=True, fmt="table", ref="D")],
        rename={"cluster": "Instance", "Value #A": "Connections", "Value #B": "Max", "Value #C": "Size", "Value #D": "Transactions/s"},
        overrides=[col("Size", unit="bytes", decimals=1), col("Transactions/s", decimals=1)],
        key="cluster", sort=("Instance", False)), 12, 7)
    b.add(bargauge("Database sizes", 'pg_database_size_bytes{database!="postgres"}', "{{cluster}} / {{database}}", "bytes", mode="basic"), 12, 7)
    b.add(line("Database growth", [prom('pg_database_size_bytes{database!="postgres"}', "{{database}}")], "bytes", min0=False), 12, 8)
    b.add(line("Transactions per second", [prom('sum by (database) (rate(pg_transactions_committed_total{database!="postgres"}[$__rate_interval]))', "{{database}}")], "ops"), 12, 8)
    b.add(line("Connections", [prom("pg_connections", "{{cluster}}")]), 12, 8)
    b.add(line("Rollbacks per second", [prom('sum by (database) (rate(pg_transactions_rolled_back_total{database!="postgres"}[$__rate_interval]))', "{{database}}")], "ops",
               desc="Failed or aborted transactions. A sudden rise usually means application errors."), 12, 8)

    b.row("Backups (WiFi billing database, nightly at 02:00; the PC pulls a copy at 07:00)")
    b.add(kpi("Last backup on server", 'time() - backup_last_timestamp_seconds{backup="radius_db", copy="server"}', "dtdurations",
              th=thresholds((None, "text"), (26 * 3600, CRIT)), desc="Kept on the server for 14 days in /var/backups/radius_db."), 8, 4)
    b.add(kpi("Last copy on this PC", 'time() - backup_last_timestamp_seconds{backup="radius_db", copy="pc"}', "dtdurations",
              th=thresholds((None, "text"), (50 * 3600, WARN)), desc="Kept on the PC for 30 days in /mnt/storage/matthew/backups/contabo."), 8, 4)
    b.add(kpi("Backup size", 'backup_last_size_bytes{backup="radius_db", copy="server"}', "bytes", decimals=1,
              desc="Compressed size of the newest dump. A sudden drop means data may have been deleted."), 8, 4)
    return b


# ---------------------------------------------------------------- Websites
def websites():
    b = Board("srv-websites", "Sites & Apps")
    b.row("Apps on the server (found automatically from nginx, Docker and systemd; checked every 15s)")
    live_desc = "Live = apps that serve your websites (nginx sends visitors to them)."
    standby_desc = ("Standby/internal = apps visitors can't reach directly: the blue copies waiting for the next deploy, "
                    "and backends other apps call.")
    b.add(kpi("Live apps working", 'count(app_up{routed="live"} == 1) or vector(0)', desc=live_desc), 6, 4)
    b.add(kpi("Live apps NOT working", 'count(app_up{routed="live"} == 0) or vector(0)',
              th=thresholds((None, "text"), (1, CRIT)), desc=live_desc), 6, 4)
    b.add(kpi("Standby/internal apps working", 'count(app_up{routed="internal"} == 1) or vector(0)', desc=standby_desc), 6, 4)
    b.add(kpi("Standby/internal apps NOT working", 'count(app_up{routed="internal"} == 0) or vector(0)',
              th=thresholds((None, "text"), (1, WARN)), desc=standby_desc), 6, 4)
    b.add(table("Apps", [
        prom("max by (app, kind, routed, sites, port) (app_up)", instant=True, fmt="table", ref="A"),
        prom("max by (app) (app_http_status)", instant=True, fmt="table", ref="B"),
        prom("max by (app) (app_response_seconds)", instant=True, fmt="table", ref="C"),
        prom("max by (app) (app_time_to_first_byte_seconds)", instant=True, fmt="table", ref="D"),
        prom("avg by (app) (avg_over_time(app_up[24h])) * 100", instant=True, fmt="table", ref="E")],
        rename={"app": "App", "kind": "Runs as", "routed": "Traffic", "sites": "Serves", "port": "Port",
                "Value #A": "Status", "Value #B": "HTTP", "Value #C": "Response", "Value #D": "First byte",
                "Value #E": "Uptime (24h)"},
        overrides=[col("Status", custom__cellOptions={"type": "color-text"}, mappings=up_down("● Up", "● Down")),
                   col("Traffic", custom__cellOptions={"type": "color-text"},
                       mappings=[{"type": "value", "options": {"live": {"color": "#3987e5", "text": "live"},
                                                               "internal": {"color": MUTED, "text": "standby / internal"}}}]),
                   col("Response", unit="s", decimals=3, custom__cellOptions={"type": "color-text"},
                       thresholds=thresholds((None, "text"), (1, WARN), (3, CRIT))),
                   col("First byte", unit="s", decimals=3),
                   col("Uptime (24h)", unit="percent", decimals=2)],
        key="app", sort=("Traffic", False)), 24, 11)
    b.add(bargauge("App response time (now, slowest first)", "app_response_seconds and on (app) app_up == 1", "{{app}}", "s",
                   thresholds((None, BLUE), (1, WARN), (3, CRIT)), mode="basic",
                   desc="How long each working app took to answer the last check from the server itself. Apps that are down are left out."), 12, 9)
    b.add(ts("App errors in logs", [prom(
        'sum by (app) (label_replace(increase(container_error_lines_total[$__rate_interval]), "app", "$1", "name", "(.*)"))'
        ' or sum by (app) (label_replace(increase(journal_error_lines_total[$__rate_interval]), "app", "$1", "unit", "(.*)"))', "{{app}}")],
        bars=True, stack=True, desc="Error-looking log lines per app (containers and systemd services)."), 12, 9)

    b.row("Traffic per site")
    b.add(ts("Requests per site", [prom("sum by (site) (rate(nginx_site_requests_total[$__rate_interval])) and on (site) group by (site) (probe_success)", "{{site}}")],
             "reqps", stack=True, fill=40), 8, 8)
    b.add(line("Average response time per site", [prom(
        "(sum by (site) (rate(nginx_site_response_seconds_total[$__rate_interval])) / sum by (site) (rate(nginx_site_timed_requests_total[$__rate_interval]))) and on (site) group by (site) (probe_success)",
        "{{site}}")], "s"), 8, 8)
    b.add(ts("Errors per site (4xx/5xx)", [prom('sum by (site, status) (rate(nginx_site_requests_total{status=~"4xx|5xx"}[$__rate_interval])) and on (site) group by (site) (probe_success)', "{{site}} {{status}}")],
             "reqps", bars=True, stack=True), 8, 8)

    b.row("WinBox relay (remote access to routers, checked from the internet every minute)")
    b.add(table("Relay ports", [
        prom("max by (port) (relay_port_reachable)", instant=True, fmt="table", ref="A"),
        prom("max by (port) (relay_connect_seconds)", instant=True, fmt="table", ref="B"),
        prom("avg by (port) (avg_over_time(relay_port_reachable[24h])) * 100", instant=True, fmt="table", ref="C")],
        rename={"port": "Port", "Value #A": "Status", "Value #B": "Connect time", "Value #C": "Uptime (24h)"},
        overrides=[col("Status", custom__cellOptions={"type": "color-text"}, mappings=up_down("● Reachable", "● Unreachable")),
                   col("Connect time", unit="s", decimals=3), col("Uptime (24h)", unit="percent", decimals=2)],
        desc="winbox.airpairy.com on each relay port, from the internet. New relay ports are picked up automatically.",
        key="port", sort=("Port", False)), 24, 6)

    b.row("Public sites (checked from this PC every minute, over the internet)")
    b.add(kpi("Sites working", "sum(probe_success)"), 6, 4)
    b.add(kpi("Sites NOT working", "count(probe_success == 0) or vector(0)", th=thresholds((None, "text"), (1, CRIT))), 6, 4)
    b.add(kpi("Slowest response", "max(probe_duration_seconds)", "s", decimals=2, th=thresholds((None, "text"), (2, WARN), (5, CRIT))), 6, 4)
    b.add(kpi("Earliest cert expiry", "min(tls_cert_expiry_days)", "d", decimals=0, th=thresholds((None, CRIT), (14, WARN), (30, "text"))), 6, 4)
    b.add(table("Sites", [
        prom("max by (site) (probe_success)", instant=True, fmt="table", ref="A"),
        prom("max by (site) (probe_http_status)", instant=True, fmt="table", ref="B"),
        prom("max by (site) (probe_duration_seconds)", instant=True, fmt="table", ref="C"),
        prom("avg_over_time(probe_success[24h]) * 100", instant=True, fmt="table", ref="D"),
        prom("max by (site) (label_replace(tls_cert_expiry_days, \"site\", \"$1\", \"domain\", \"(.*)\"))", instant=True, fmt="table", ref="E")],
        hide=("server",),
        rename={"site": "Site", "Value #A": "Status", "Value #B": "HTTP", "Value #C": "Response time",
                "Value #D": "Uptime (24h)", "Value #E": "Cert days left"},
        overrides=[col("Status", custom__cellOptions={"type": "color-text"}, mappings=up_down("● Up", "● Down")),
                   col("Response time", unit="s", decimals=2, custom__cellOptions={"type": "color-text"},
                       thresholds=thresholds((None, "text"), (2, WARN), (5, CRIT))),
                   col("Uptime (24h)", unit="percent", decimals=2),
                   col("Cert days left", decimals=0, custom__cellOptions={"type": "color-text"},
                       thresholds=thresholds((None, CRIT), (14, WARN), (30, "text")))],
        key="site", sort=("Site", False)), 24, 10)
    b.add(line("Response time", [prom("probe_duration_seconds", "{{site}}")], "s"), 24, 9)
    return b


# ---------------------------------------------------------------- Live activity
NGINX_PARSE = ('| regexp `^(?P<ip>\\S+) \\S+ \\S+ \\[[^\\]]+\\] "(?P<method>\\S+) (?P<path>[^ "]*)[^"]*" (?P<code>\\d{3}) '
               '(?P<bytes>\\d+) "(?P<ref>[^"]*)" "(?P<ua>[^"]*)"[^h]*(?:host=(?P<host>\\S+) rt=(?P<rt>\\S+))?`')


def loki_top(title, expr, rename):
    """Table of a Loki topk() query: one row per label set, with its count."""
    p = table(title, [loki(expr, instant=True)], ds=LOKI, merge=False)
    p["transformations"] = LOKI_TABLE(rename)
    return p


def LOKI_TABLE(rename):
    """Instant Loki metric results (one frame per series) -> one table row per label set."""
    return [
        {"id": "labelsToFields", "options": {"mode": "columns"}},
        {"id": "merge", "options": {}},
        {"id": "organize", "options": {"excludeByName": {"Time": True, "server": True, "source": True},
                                       "renameByName": {**rename, "Value": "Requests", "Value #A": "Requests"}}},
        {"id": "sortBy", "options": {"sort": [{"field": "Requests", "desc": True}]}}]


def live():
    b = Board("srv-live", "Live Activity", refresh="5s", time_from="now-15m")
    b.vars += [
        {"type": "textbox", "name": "site", "label": "Site contains", "query": "", "current": {"text": "", "value": ""}},
        {"type": "textbox", "name": "ip", "label": "Visitor IP", "query": "", "current": {"text": "", "value": ""}},
        {"type": "custom", "name": "status", "label": "Result", "includeAll": True, "multi": True, "allValue": ".+",
         "query": "2xx,3xx,4xx,5xx", "current": {"text": "All", "value": "$__all"}},
        {"type": "textbox", "name": "search", "label": "Search", "query": "", "current": {"text": "", "value": ""}},
    ]
    req = (f'{{source="nginx_access", status=~"$status"}} |~ `(?i)$search` {NGINX_PARSE} '
           '| host=~`.*$site.*` | ip=~`$ip.*`')

    b.row("Right now (refreshes every 5 seconds)")
    b.add(kpi("Requests / second", "sum(rate(nginx_requests_total[1m]))", "reqps", decimals=1, trend=True), 4, 4)
    visitors = kpi("Visitors (last 5 min)", "", desc="Distinct IP addresses that made a request in the last 5 minutes.")
    visitors["datasource"] = LOKI
    visitors["targets"] = [loki('count(sum by (ip) (count_over_time({source="nginx_access"} | regexp `^(?P<ip>\\S+)` [5m])))', instant=True)]
    b.add(visitors, 4, 4)
    b.add(kpi("Errors / minute", '(sum(rate(nginx_requests_total{status=~"4xx|5xx"}[1m])) * 60) or vector(0)', decimals=0,
              th=thresholds((None, "text"), (30, WARN), (120, CRIT))), 4, 4)
    b.add(kpi("Attack-looking requests (15 min)", "sum(increase(security_suspicious_requests_total[15m])) or vector(0)",
              decimals=0, th=thresholds((None, "text"), (1, WARN))), 4, 4)
    b.add(kpi("SSH logins (15 min)", 'sum(increase(security_ssh_accepted_logins_total[15m])) or vector(0)', decimals=0), 4, 4)
    b.add(kpi("Failed SSH (15 min)", 'sum(increase(security_ssh_failed_logins_total[15m])) or vector(0)', decimals=0,
              th=thresholds((None, "text"), (1, WARN))), 4, 4)

    b.row("Requests per second (last 15 minutes, live)")
    rps = ts("Requests per second", [
        loki(f'sum(count_over_time({req} [10s])) / 10 or vector(0)', ref="A", legend="All requests"),
        loki(f'sum(count_over_time({req} | code=~`4..` [10s])) / 10 or vector(0)', ref="B", legend="Client errors (4xx)"),
        loki(f'sum(count_over_time({req} | code=~`5..` [10s])) / 10 or vector(0)', ref="C", legend="Server errors (5xx)")],
        "reqps", fill=18,
        overrides=[col("All requests", color=fixed(BLUE)),
                   col("Client errors (4xx)", color=fixed(WARN), custom__fillOpacity=0),
                   col("Server errors (5xx)", color=fixed(CRIT), custom__fillOpacity=0)],
        legend_mode="table", legend_calcs=["lastNotNull", "mean", "max"],
        desc="Counted from every request in the nginx log, in 10-second steps, so short spikes show. Follows the filters at the top.")
    by_site = ts("Requests per second by site", [
        # raw IP addresses as the site name are scanners, not one of the sites
        loki(f'sum by (host) (count_over_time({req} | host!=`` | host!~`[0-9.:]+` [10s])) / 10', legend="{{host}}")], "reqps", fill=0,
        legend_mode="table", legend_calcs=["lastNotNull", "max"],
        desc="One line per site. Requests without a site name (from before per-site logging) are left out.")
    for panel in (rps, by_site):
        panel["timeFrom"] = "15m"          # always the live window, whatever the page range is
        panel["interval"] = "10s"
        panel["maxDataPoints"] = 90
        for t in panel["targets"]:
            t["step"] = "10s"
        # a 10s step with no requests is a real 0, not missing data
        panel["fieldConfig"]["defaults"]["custom"].update(lineInterpolation="linear", lineWidth=2, spanNulls=False,
                                                          insertNulls=False)
        panel["fieldConfig"]["defaults"]["noValue"] = "0"
    b.add(rps, 14, 9)
    b.add(by_site, 10, 9)

    b.row("Every request, as it happens")
    reqs = logs("Live requests", req + ' | line_format `{{.code}}  {{.method}}  {{.host}}{{.path}}   from {{.ip}}   {{if .rt}}{{.rt}}s{{end}}   {{.ua}}`',
                desc="Newest at the top. Result code, method, site + page, visitor IP, time taken, browser/tool. "
                     "Click a line for all its details. Use the filters at the top to narrow it down.")
    reqs["options"]["wrapLogMessage"] = False
    b.add(reqs, 16, 18)
    b.add(loki_top("Busiest visitors (last 5 min)", f'topk(15, sum by (ip) (count_over_time({req} [5m])))',
                   {"ip": "Visitor IP"}), 8, 9)
    b.add(loki_top("Busiest pages (last 5 min)", f'topk(15, sum by (host, path) (count_over_time({req} [5m])))',
                   {"host": "Site", "path": "Page"}), 8, 9)
    b.add(ts("Requests by result", [loki(f'sum by (status) (count_over_time({req} [$__auto]))', legend="{{status}}")],
             bars=True, stack=True, overrides=HTTP_CLASS_COLORS,
             desc="2xx = served fine, 3xx = redirected, 4xx = refused or not found (often scanners), 5xx = the app failed."), 24, 7)

    b.row("People and systems getting in")
    b.add(logs("Server logins, sudo and root access", '{source="auth"} |~ `Accepted|Failed|Invalid user|sudo:.*COMMAND|session opened for user` '
               '!= `CRON` != `pam_unix(cron` != `uid=995` != `airpairy-winbox` != `by (uid=0)` != `session closed`'), 12, 12)
    b.add(logs("Firewall blocks and fail2ban bans", '{source=~"fail2ban|ufw|kernel"} |~ `Ban |Unban |Found |UFW`'), 12, 12)
    b.add(logs("WiFi logins (FreeRADIUS)", '{source=~"radius|journal", unit=~"freeradius|"} |~ `(?i)login|auth|reject|accept|error`'), 12, 12)
    b.add(logs("Router WinBox relay", '{source="journal", unit="airpairy-winbox-relay"} != `pam_unix`'), 12, 12)

    b.row("Apps")
    b.add(logs("App errors (all containers and services)", '{level="error"} != `upstream response is buffered`'), 24, 12)
    return b


# ---------------------------------------------------------------- Log explorer
def logs_board():
    b = Board("srv-logs", "Log Explorer")
    b.vars += [
        {"type": "custom", "name": "source", "label": "Source", "includeAll": True, "multi": True, "allValue": ".+",
         "query": "auth,nginx_access,nginx_error,radius,fail2ban,ufw,journal,kernel,container",
         "current": {"text": "All", "value": "$__all"}},
        {"type": "custom", "name": "level", "label": "Level", "includeAll": True, "allValue": ".*",
         "query": "error,warn,info", "current": {"text": "All", "value": "$__all"}},
        {"type": "textbox", "name": "search", "label": "Search (regex)", "query": "", "current": {"text": "", "value": ""}},
    ]
    sel = '{server="contabo", source=~"$source", level=~"$level"} |~ `(?i)$search`'
    b.add(ts("Log volume", [loki(f"sum by (source) (count_over_time({sel} [$__auto]))", legend="{{source}}")],
             bars=True, stack=True), 24, 7)
    b.add(logs("Logs", sel), 24, 22)
    return b


# (dashboard uid, tile title) -> (dashboard uid, panel that lists the details)
DRILLS = {
    ("srv-overview", "Server"): ("srv-host", None),
    ("srv-overview", "Revenue today (UGX)"): ("srv-business", "Revenue by router (today, UGX)"),
    ("srv-overview", "WiFi users online"): ("srv-radius", "Top users by data (open sessions)"),
    ("srv-overview", "Sites & apps down"): ("srv-websites", "Sites"),
    ("srv-overview", "Active alerts"): ("srv-overview", "Active alerts"),
    ("srv-overview", "Security updates"): ("srv-host", "Pending updates"),
    ("srv-host", "Pending updates"): ("srv-host", "Pending updates"),
    ("srv-host", "Security updates"): ("srv-host", "Pending updates"),
    ("srv-host", "Free on /"): ("srv-host", "Filesystem usage"),
    ("srv-containers", "Running"): ("srv-containers", "All containers"),
    ("srv-containers", "Unhealthy / stopped"): ("srv-containers", "All containers"),
    ("srv-containers", "Restarts (24h)"): ("srv-containers", "All containers"),
    ("srv-containers", "Total container CPU"): ("srv-containers", "CPU per container"),
    ("srv-containers", "Total container memory"): ("srv-containers", "Memory per container"),
    ("srv-containers", "Error log lines (1h)"): ("srv-containers", "Container logs"),
    ("srv-radius", "Users online"): ("srv-radius", "Top users by data (open sessions)"),
    ("srv-radius", "Open sessions"): ("srv-radius", "Open sessions per router"),
    ("srv-radius", "Routers online"): ("srv-radius", "Routers"),
    ("srv-radius", "Routers offline"): ("srv-radius", "Routers"),
    ("srv-radius", "Logins rejected (1h)"): ("srv-radius", "Most rejected logins (1h)"),
    ("srv-radius", "Accounting DB"): ("srv-radius", "FreeRADIUS log"),
    ("srv-security", "Failed SSH logins"): ("srv-security", "Top failed-SSH IPs (24h)"),
    ("srv-security", "Successful SSH logins"): ("srv-security", "Successful logins & privilege use"),
    ("srv-security", "fail2ban bans"): ("srv-security", "fail2ban & firewall"),
    ("srv-security", "Scanner requests"): ("srv-security", "Top scanner IPs (24h)"),
    ("srv-security", "Root sessions by people"): ("srv-security", "Successful logins & privilege use"),
    ("srv-security", "Public listening ports"): ("srv-security", "Ports reachable from the internet"),
    ("srv-business", "Revenue today (UGX)"): ("srv-business", "Revenue by router (today, UGX)"),
    ("srv-business", "Payments today"): ("srv-business", "Payments by network (24h)"),
    ("srv-business", "Stuck payments"): ("srv-business", "Stuck payments"),
    ("srv-business", "Open NOC incidents"): ("srv-business", "Open NOC incidents"),
    ("srv-databases", "Connections used"): ("srv-databases", "Instances"),
    ("srv-websites", "Live apps working"): ("srv-websites", "Apps"),
    ("srv-websites", "Live apps NOT working"): ("srv-websites", "Apps"),
    ("srv-websites", "Standby/internal apps working"): ("srv-websites", "Apps"),
    ("srv-websites", "Standby/internal apps NOT working"): ("srv-websites", "Apps"),
    ("srv-websites", "Sites working"): ("srv-websites", "Sites"),
    ("srv-websites", "Sites NOT working"): ("srv-websites", "Sites"),
    ("srv-websites", "Slowest response"): ("srv-websites", "Sites"),
    ("srv-websites", "Earliest cert expiry"): ("srv-websites", "Sites"),
}


# What a panel says when there is nothing to show, instead of a bare "No data".
EMPTY_TEXT = {
    ("srv-databases", "Last backup on server"): "No backup yet",
    ("srv-databases", "Last copy on this PC"): "No copy yet",
    ("srv-containers", "Error-looking log lines"): "✓ No error-looking log lines",
    ("srv-security", "Failed SSH logins"): "✓ No failed SSH logins",
    ("srv-security", "Top failed-SSH IPs (24h)"): "✓ No failed SSH logins",
    ("srv-websites", "App errors in logs"): "✓ No errors logged",
    ("srv-payments", "Provider problems"): "✓ No payment provider problems",
}


def add_empty_text(boards):
    for b in boards:
        for p in b["panels"]:
            if text := EMPTY_TEXT.get((b["uid"], p["title"])):
                p.setdefault("fieldConfig", {}).setdefault("defaults", {})["noValue"] = text


def add_drilldowns(boards):
    """Clicking a tile's number opens the panel that lists what it counts."""
    ids = {(b["uid"], p["title"]): p["id"] for b in boards for p in b["panels"]}
    for b in boards:
        for p in b["panels"]:
            target = DRILLS.get((b["uid"], p["title"]))
            if not target:
                continue
            uid, title = target
            url = f"/d/{uid}?${{__url_time_range}}&var-server=${{server}}" + (f"&viewPanel=panel-{ids[(uid, title)]}" if title else "")
            label = f"Show {title.lower()}" if title else "Open details"
            p.setdefault("fieldConfig", {}).setdefault("defaults", {})["links"] = [{"title": label, "url": url}]
            p["links"] = [{"title": label, "url": url}]
            p["description"] = (p.get("description") or "") + " Click the number to see the list."


if __name__ == "__main__":
    out = Path(__file__).parent / "dashboards"
    out.mkdir(exist_ok=True)
    built = [(name, fn().json()) for name, fn in [
        ("overview", overview), ("host", host), ("containers", containers), ("radius", radius), ("security", security),
        ("logs", logs_board), ("business", business), ("databases", databases), ("websites", websites),
        ("live", live), ("payments", payments)]]
    add_drilldowns([d for _, d in built])
    add_empty_text([d for _, d in built])
    for name, d in built:
        (out / f"{name}.json").write_text(json.dumps(d, indent=1))
        print("wrote", name)
