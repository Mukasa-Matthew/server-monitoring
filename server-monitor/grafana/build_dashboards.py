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

CORE_UNITS = "freeradius|nginx|postgresql@16-main|docker|fail2ban|ssh|tailscaled|cloudflared|wifi-worker|wifi-backend-blue|wifi-backend-green|wifi-frontend-blue|wifi-frontend-green|airpairy-winbox-relay|cron|rsyslog|postgresql@18-main"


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
    r'(?<![\w"$.])((?:node|container|systemd|app|probe|radius|router|billing|pg|redis|nginx|security|tls|log|kernel|'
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


CATEGORY_FOR = {
    "srv-overview": ("01 · Operations & Infrastructure", "cat-overview"),
    "srv-host": ("01 · Operations & Infrastructure", "cat-infra"),
    "srv-containers": ("01 · Operations & Infrastructure", "cat-infra"),
    "srv-databases": ("01 · Operations & Infrastructure", "cat-infra"),
    "srv-websites": ("02 · Apps & Traffic", "cat-apps"),
    "srv-api": ("02 · Apps & Traffic", "cat-apps"),
    "srv-live": ("02 · Apps & Traffic", "cat-apps"),
    "srv-logs": ("02 · Apps & Traffic", "cat-apps"),
    "srv-radius": ("03 · AirPairy & Business", "cat-business"),
    "srv-business": ("03 · AirPairy & Business", "cat-business"),
    "srv-payments": ("03 · AirPairy & Business", "cat-business"),
    "srv-finance": ("03 · AirPairy & Business", "cat-business"),
    "srv-forecast": ("03 · AirPairy & Business", "cat-forecast"),
    "srv-security": ("04 · Security", "cat-security"),
}


class Board:
    def __init__(self, uid, title, tags=(), refresh="15s", time_from="now-6h", servers_from="server_up", time_to="now"):
        # servers_from: metric whose servers fill the picker (boards for things only some servers run)
        self.uid, self.title = uid, title
        _, cat_tag = CATEGORY_FOR.get(uid, ("01 · Operations & Infrastructure", "cat-infra"))
        self.tags = [cat_tag, *tags]
        self.servers_from = servers_from
        self.refresh, self.time_from, self.time_to = refresh, time_from, time_to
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
            fc = p.get("fieldConfig", {})
            if fc.get("defaults", {}).get("unit") == UGX:
                fc["defaults"]["decimals"] = 2
            for o in fc.get("overrides", []):
                props = o.get("properties", [])
                if any(x.get("id") == "unit" and x.get("value") == UGX for x in props):
                    props[:] = [x for x in props if x.get("id") != "decimals"] + [{"id": "decimals", "value": 2}]
            for t in p.get("targets", []):
                if t.get("datasource", {}).get("type") == "loki":
                    t["expr"] = scope_logs(t["expr"])
                elif "expr" in t:
                    t["expr"] = scope(t["expr"])
        return {
            "uid": self.uid, "title": self.title, "tags": self.tags, "schemaVersion": 41,
            "time": {"from": self.time_from, "to": self.time_to}, "refresh": self.refresh, "timezone": "Africa/Kampala",
            "graphTooltip": 1, "editable": True, "fiscalYearStartMonth": 0,
            # Clean single-row categorized navigation bar across every dashboard.
            "links": [
                {"type": "link", "title": "Overview", "url": "/d/srv-overview/server-overview", "icon": "dashboard",
                 "includeVars": True, "keepTime": self.uid != "srv-forecast"},
                {"type": "dashboards", "tags": ["cat-infra"], "asDropdown": True,
                 "title": "Infrastructure", "includeVars": True, "keepTime": self.uid != "srv-forecast"},
                {"type": "dashboards", "tags": ["cat-apps"], "asDropdown": True,
                 "title": "Apps & Traffic", "includeVars": True, "keepTime": self.uid != "srv-forecast"},
                {"type": "dashboards", "tags": ["cat-business"], "asDropdown": True,
                 "title": "AirPairy & Business", "includeVars": True, "keepTime": self.uid != "srv-forecast"},
                {"type": "link", "title": "Sales Forecast", "url": "/d/srv-forecast/sales-forecast", "icon": "bolt",
                 "includeVars": True, "keepTime": False},
                {"type": "link", "title": "Security", "url": "/d/srv-security/security", "icon": "shield",
                 "includeVars": True, "keepTime": self.uid != "srv-forecast"},
            ],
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


SWAP = '(node_memory_bytes{kind="SwapTotal"} - on(server) node_memory_bytes{kind="SwapFree"}) / on(server) clamp_min(node_memory_bytes{kind="SwapTotal"}, 1) * 100'
CORE_APPS_UP = ('count(app_up{app=~"wifi-backend-green|wifi-frontend-green|wifi-worker|school-identity-backend-1|school-identity-frontend-1"} == 1) '
                'or vector(0)')


def overview():
    b = Board("srv-overview", "Server Overview")

    b.row("$server · Executive Status")
    b.add(kpi("Server", "server_up", th=thresholds((None, CRIT), (1, GOOD)), mappings=up_down("● Online", "● Unreachable"),
              desc="Can this PC reach the server over SSH right now?"), 4, 4)
    b.add(kpi("Core apps (AirPairy + Synergy)", CORE_APPS_UP,
              th=thresholds((None, CRIT), (5, GOOD)),
              desc="Live core services running: AirPairy backend, frontend & worker + Synergy backend & frontend (5 = all healthy).",
              links=link("Sites & Apps", "srv-websites")), 4, 4)
    b.add(kpi("WiFi users online", "radius_online_users", trend=True, links=link("WiFi & RADIUS", "srv-radius")), 4, 4)
    b.add(kpi("Revenue today (UGX)", 'sum(billing_revenue{window="today"}) or vector(0)', "locale",
              links=link("Business", "srv-business")), 4, 4)
    b.add(kpi("Active alerts", 'count(ALERTS{alertstate="firing", severity!="info"}) or vector(0)',
              th=thresholds((None, "text"), (1, WARN)), desc="Details in the table at the bottom."), 4, 4)
    b.add(kpi("Server uptime", "node_uptime_seconds", "dtdurations", decimals=0,
              desc="Time since Contabo last rebooted. A sudden drop to minutes means an unexpected reboot.",
              links=link("Server Health", "srv-host")), 4, 4)

    b.row("Resources & Capacity")
    calm = thresholds((None, BLUE), (70, WARN), (90, CRIT))
    b.add(gauge("CPU", CPU, th=calm, links=link("Server Health", "srv-host")), 5, 6)
    b.add(gauge("Memory", MEM, th=calm, links=link("Server Health", "srv-host")), 5, 6)
    b.add(gauge("Disk (/)", DISK, th=thresholds((None, BLUE), (75, WARN), (85, CRIT))), 5, 6)
    b.add(gauge("Swap used", SWAP, th=thresholds((None, BLUE), (40, WARN), (75, CRIT)),
                desc="High swap usage is an early warning of memory pressure before the Linux OOM killer triggers."), 4, 6)
    b.add(gauge("Load (1 min)", 'node_load{window="1m"}', "none", thresholds((None, BLUE), (5, WARN), (8, CRIT)), 0, 12, 2,
                desc="6 cores: sustained load above ~6 means work is queueing."), 5, 6)

    b.row("AirPairy & Synergy · API Traffic")
    api_base = '{source="nginx_access"} |= `/api/` |~ `host=(app|schools)\\.airpairy\\.com`'
    api_overview = ts("AirPairy & Synergy API requests", [
        loki(f'sum(rate({api_base} |~ `host=app\\.` != `/api/router/` != `/api/internal/winbox/` [$__auto])) or vector(0)',
             ref="A", legend="AirPairy · Portal, Payments & Dashboard"),
        loki(f'sum(rate({api_base} |~ `host=app\\.` |~ `/api/(router|internal/winbox)/` [$__auto])) or vector(0)',
             ref="B", legend="AirPairy · Router & WinBox Sync"),
        loki(f'sum(rate({api_base} |~ `host=schools\\.` [$__auto])) or vector(0)',
             ref="C", legend="Synergy · School Identity API"),
        loki('sum(rate({source="nginx_access", status="5xx"} |= `/api/` |~ `host=(app|schools)\\.airpairy\\.com` [$__auto])) or vector(0)',
             ref="D", legend="API Server Errors (5xx)")],
        "reqps", fill=14,
        legend_mode="table", legend_calcs=["lastNotNull", "mean", "max"],
        overrides=[
            col("AirPairy · Portal, Payments & Dashboard", color=fixed(BLUE)),
            col("AirPairy · Router & WinBox Sync", color=fixed(AQUA), custom__fillOpacity=6),
            col("Synergy · School Identity API", color=fixed(VIOLET)),
            col("API Server Errors (5xx)", color=fixed(CRIT), custom__fillOpacity=0)],
        desc=("Live /api/* traffic across your two core platforms:\n"
              "• AirPairy (app.airpairy.com) — split between real user/captive-portal/payment calls "
              "and background MikroTik router + WinBox relay heartbeats so human traffic spikes stand out clearly.\n"
              "• Synergy (schools.airpairy.com) — school IT admin, student/staff/visitor APIs, and public registration.\n"
              "• API Server Errors (5xx) — any /api/* request that failed on the backend (should stay at 0).\n"
              "Click the panel link (↗) to open the full API Traffic dashboard."))
    api_overview["links"] = link("Open API Traffic dashboard", "srv-api")
    b.add(api_overview, 15, 9)

    api_lat = line("API response time (p95, true speed)", [
        loki(f'quantile_over_time(0.95, {api_base} |~ `host=app\\.` != `management.rsc` | regexp `rt=(?P<rt>[0-9.]+)` | rt != `` | unwrap rt [$__auto]) by (server)',
             ref="A", legend="AirPairy API (p95)"),
        loki(f'quantile_over_time(0.95, {api_base} |~ `host=schools\\.` | regexp `rt=(?P<rt>[0-9.]+)` | rt != `` | unwrap rt [$__auto]) by (server)',
             ref="B", legend="Synergy API (p95)")],
        "s", th=thresholds((None, BLUE), (1, WARN), (3, CRIT)),
        legend_mode="table", legend_calcs=["lastNotNull", "mean", "max"],
        overrides=[col("AirPairy API (p95)", color=fixed(BLUE)), col("Synergy API (p95)", color=fixed(VIOLET))],
        desc=("95th-percentile API latency: 95% of real API calls finish faster than this line.\n"
              "• Under 0.5s = snappy  • 1s+ (amber) = noticeable delay  • 3s+ (red) = slow.\n"
              "• MikroTik management.rsc (?wait=8) long-poll requests are intentionally excluded so their 8-second hold time "
              "never distorts true user and payment API speed."))
    api_lat["links"] = link("Open API Traffic dashboard", "srv-api")
    b.add(api_lat, 9, 9)

    b.row("System Trends & Top Memory Consumers")
    b.add(line("CPU and memory", [prom(CPU, "CPU", ref="A"), prom(MEM, "Memory", ref="B")], "percent", max_=100,
               overrides=[col("CPU", color=fixed(BLUE)), col("Memory", color=fixed(VIOLET))]), 12, 8)
    b.add(bargauge("Top processes & JVMs by RAM (now)", "node_top_process_memory_bytes", "{{process}}", "bytes",
                   thresholds((None, BLUE), (600_000_000, WARN), (1_000_000_000, CRIT)), mode="basic",
                   desc="Live resident memory (RSS) of the heaviest processes on Contabo—including systemd Java services (AirPairy worker/backend) AND Docker containers."), 12, 8)
    b.add(area("WiFi users online", [prom("radius_online_users", "Users online")], color=VIOLET, fill=15,
               links=link("WiFi & RADIUS", "srv-radius")), 12, 8)
    b.add(line("Network throughput", [prom('sum(rate(node_network_receive_bytes_total{device!~"docker.*|br-.*"}[$__rate_interval]))', "In", ref="A"),
                                      prom('sum(rate(node_network_transmit_bytes_total{device!~"docker.*|br-.*"}[$__rate_interval]))', "Out", ref="B")],
               "Bps", overrides=[col("In", color=fixed(BLUE)), col("Out", color=fixed(AQUA))]), 12, 8)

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
    b = Board("srv-host", "Server Health & Processes")
    b.row("Top Processes & JVMs (Systemd + Containers)")
    b.add(bargauge("Top processes & JVMs by RAM", "node_top_process_memory_bytes", "{{process}}", "bytes",
                   thresholds((None, BLUE), (600_000_000, WARN), (1_000_000_000, CRIT)), mode="basic",
                   desc="Live resident memory (RSS) across both systemd services (AirPairy JVMs, Postgres, Docker) and containers. Shows immediately what is eating server RAM."), 12, 9)
    b.add(bargauge("Top processes & JVMs by CPU", "node_top_process_cpu_percent", "{{process}}", "percent",
                   thresholds((None, BLUE), (50, WARN), (100, CRIT)), mode="basic",
                   desc="Current CPU % per process group (100% = 1 full core; Contabo has 6 cores)."), 12, 9)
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


# ---------------------------------------------------------------- Hotspot Finances & Sales Forecast
# Sales of the hotspot businesses (successful payments only) from the monitor.sales view: amounts, fees,
# net, router, package, business and a plain customer number. No phone numbers, names or references.
# Days and months are counted in Kampala time.
TZ = "'Africa/Kampala'"
UGX = "currency:UGX "   # Grafana groups this as UGX 3.52M / UGX 9.50K
IN_BIZ = "business IN ($business)"
CUR = f"$__timeFilter(paid_at) AND {IN_BIZ}"
# the same length of time just before the picked range, for "vs previous period"
PREV = (f"paid_at >= $__timeFrom()::timestamptz - ($__timeTo()::timestamptz - $__timeFrom()::timestamptz) "
        f"AND paid_at < $__timeFrom()::timestamptz AND {IN_BIZ}")
TODAY = f"(now() AT TIME ZONE {TZ})::date"
DAY = f"date_trunc('day', paid_at, {TZ})"
FEES = "gateway_fee"   # mobile money charge; the old platform_fee column is not taken off net (app ignores it)


def biz_var():
    return {"type": "query", "name": "business", "label": "Business", "datasource": WIFIDB,
            "query": "SELECT DISTINCT business FROM monitor.sales ORDER BY 1", "definition": "SELECT DISTINCT business FROM monitor.sales ORDER BY 1",
            "refresh": 1, "includeAll": True, "multi": True, "sort": 1,
            "current": {"text": ["All"], "value": ["$__all"]}}


def num_var(name):
    """A typed number box as SQL: anything that isn't a plain number counts as 0."""
    return (f"(CASE WHEN ${{{name}:sqlstring}} ~ '^-?[0-9]+(\\.[0-9]+)?$' "
            f"THEN ${{{name}:sqlstring}}::numeric ELSE 0 END)")


def fin_stat(title, query, unit=UGX, desc="", decimals=0, th=NEUTRAL, compare=True, invert=False):
    """Number for the picked period. compare=True: query is an aggregate over monitor.sales, shown with the
    % change from the period before (green up, red down; invert for costs)."""
    if compare:
        query = f"""
SELECT $__timeFrom()::timestamptz AS time, ({query}) AS "{title}" FROM monitor.sales WHERE {PREV}
UNION ALL
SELECT $__timeTo()::timestamptz, ({query}) FROM monitor.sales WHERE {CUR}
ORDER BY 1""".strip()
    p = sql_stat(title, query, unit, th, decimals=decimals, desc=desc)
    if compare:
        p["targets"][0]["format"] = "time_series"
        p["options"]["showPercentChange"] = True
        p["options"]["percentChangeColorMode"] = "inverted" if invert else "standard"
        p["description"] = (desc + " " if desc else "") + "The % compares with the same length of time just before."
    p["options"]["text"] = {"titleSize": 13, "valueSize": 26}
    return p


def daily_ts(title, query, unit=UGX, bars=True, **kw):
    p = sql_ts(title, query, unit, bars=bars, **kw)
    p.pop("maxDataPoints", None)
    p["interval"] = "1d"
    return p


def bars_by(title, query, xfield, unit=UGX, desc="", color=BLUE):
    return {
        "type": "barchart", "title": title, "description": desc, "datasource": WIFIDB, "targets": [sql(query)],
        "fieldConfig": {"defaults": {"unit": unit, "decimals": 0, "color": fixed(color), "min": 0,
                                     "custom": {"fillOpacity": 80, "lineWidth": 0, "gradientMode": "none",
                                                "axisBorderShow": False}}, "overrides": []},
        "options": {"xField": xfield, "orientation": "vertical", "showValue": "never", "barWidth": 0.8,
                    "groupWidth": 0.7, "barRadius": 0.1, "stacking": "none", "xTickLabelRotation": 0, "xTickLabelSpacing": 60,
                    "legend": {"showLegend": False, "displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "single", "sort": "none"}},
    }


def money_cols(*names):
    return [col(n, unit=UGX, decimals=0) for n in names]


def growth_col(name):
    return col(name, unit="percent", decimals=0, custom__cellOptions={"type": "color-text"},
               thresholds=thresholds((None, CRIT), (0, GOOD)))


def share_col(name):
    return col(name, unit="percent", decimals=0, max=100,
               custom__cellOptions={"type": "gauge", "mode": "basic", "valueDisplayMode": "text"},
               color=fixed(BLUE))


def finance():
    b = Board("srv-finance", "Hotspot Finances", servers_from="radius_online_users", time_from="now-30d", refresh="5m")
    b.vars.append(biz_var())

    b.row("Selected period (the % compares with the same length of time just before)")
    b.add(fin_stat("Gross sales", "coalesce(sum(amount), 0)",
                   desc="Everything customers paid for WiFi in the period (successful payments)."), 4, 4)
    b.add(fin_stat("Net to businesses", "coalesce(sum(net_amount), 0)",
                   desc="What the businesses keep after gateway and platform fees."), 4, 4)
    b.add(fin_stat("Fees", f"coalesce(sum({FEES}), 0)", invert=True,
                   desc="Payment gateway fees plus platform fees taken from the sales."), 4, 4)
    b.add(fin_stat("Fees % of sales", f"100.0 * sum({FEES}) / nullif(sum(amount), 0)", "percent", decimals=1, invert=True,
                   desc="Share of every shilling that goes to fees."), 4, 4)
    b.add(fin_stat("Number of sales", "count(*)", "none"), 4, 4)
    b.add(fin_stat("Average sale", "avg(amount)", desc="Average amount per successful payment."), 4, 4)
    b.add(fin_stat("Paying customers", "count(DISTINCT customer_no)", "none",
                   desc="Different customers (phone or device) who paid at least once in the period."), 4, 4)
    b.add(fin_stat("New customers", "count(*) FILTER (WHERE first_purchase)", "none",
                   desc="Customers whose first ever purchase was in the period."), 4, 4)
    b.add(fin_stat("Sales from returning customers", "100.0 * count(*) FILTER (WHERE NOT first_purchase) / nullif(count(*), 0)",
                   "percent", decimals=0,
                   desc="Share of sales made by customers who had bought before. Higher means customers come back."), 4, 4)
    b.add(fin_stat("Revenue per customer", "sum(amount) / nullif(count(DISTINCT customer_no), 0)",
                   desc="Gross sales divided by paying customers in the period."), 4, 4)
    b.add(fin_stat("Sales per day", "sum(amount) / greatest(1, extract(epoch FROM $__timeTo()::timestamptz - $__timeFrom()::timestamptz) / 86400)",
                   desc="Average gross sales per day in the period."), 4, 4)
    b.add(fin_stat("Revenue per router per day",
                   "sum(amount) / nullif(count(DISTINCT router), 0) / greatest(1, extract(epoch FROM $__timeTo()::timestamptz - $__timeFrom()::timestamptz) / 86400)",
                   desc="Average daily sales of one router that made at least one sale in the period."), 4, 4)

    b.row("This month (calendar month, whatever the time picker says)")
    month = f"paid_at >= date_trunc('month', now(), {TZ}) AND {IN_BIZ}"
    last_month_so_far = (f"paid_at >= date_trunc('month', now(), {TZ}) - interval '1 month' "
                         f"AND paid_at < now() - interval '1 month' AND {IN_BIZ}")
    days_in = f"extract(day FROM (date_trunc('month', now(), {TZ}) + interval '1 month' - interval '1 day') AT TIME ZONE {TZ})"
    days_gone = f"(extract(epoch FROM now() - date_trunc('month', now(), {TZ})) / 86400)"
    target = f"(SELECT nullif(sum(monthly_target), 0) FROM monitor.businesses WHERE {IN_BIZ})"
    y = b.y
    b.at(fin_stat("Sales so far this month", f"SELECT coalesce(sum(amount), 0) FROM monitor.sales WHERE {month}", compare=False), 0, y, 5, 4)
    b.at(fin_stat("Same point last month", f"SELECT coalesce(sum(amount), 0) FROM monitor.sales WHERE {last_month_so_far}", compare=False,
                  desc="Sales from the 1st of last month up to the same day and hour."), 0, y + 4, 5, 4)
    b.at(fin_stat("Projected month end", f"SELECT coalesce(sum(amount), 0) / greatest({days_gone}, 0.5) * {days_in} FROM monitor.sales WHERE {month}",
                  compare=False, desc="If the rest of the month sells at the same daily pace as so far."), 5, y, 5, 4)
    b.at(fin_stat("Monthly target", f"SELECT {target}", compare=False,
                  desc="Sum of the monthly sales targets the businesses set in the billing app."), 5, y + 4, 5, 4)
    b.panels[-1]["fieldConfig"]["defaults"]["noValue"] = "Not set in the billing app"
    g = gauge("Projected vs target", "", "percent", th=thresholds((None, CRIT), (80, WARN), (100, GOOD)), max_=150,
              desc="Projected month-end sales as a % of the monthly target.")
    g.update(datasource=WIFIDB, targets=[sql(f"SELECT 100.0 * coalesce(sum(amount), 0) / greatest({days_gone}, 0.5) * {days_in} / {target} "
                                             f"FROM monitor.sales WHERE {month}")])
    g["fieldConfig"]["defaults"]["noValue"] = "No target set"
    b.at(g, 10, y, 4, 8)
    pace = daily_ts("This month vs last month (running total)", f"""
WITH s AS (
  SELECT {DAY} AS day, sum(amount) AS y FROM monitor.sales
   WHERE {IN_BIZ} AND paid_at >= date_trunc('month', now(), {TZ}) - interval '1 month' GROUP BY 1)
SELECT d AS time,
       CASE WHEN d <= now() THEN (SELECT coalesce(sum(y), 0) FROM s
                                   WHERE day >= date_trunc('month', now(), {TZ}) AND day <= d) END AS "This month",
       (SELECT coalesce(sum(y), 0) FROM s
         WHERE day < date_trunc('month', now(), {TZ}) AND day <= d - interval '1 month') AS "Last month"
  FROM generate_series(date_trunc('month', now(), {TZ}), date_trunc('month', now(), {TZ}) + interval '1 month' - interval '1 day', interval '1 day') d
 ORDER BY 1""".strip(), bars=False, legend_mode="list",
                    overrides=[col("This month", color=fixed(BLUE)),
                               col("Last month", color=fixed(MUTED), custom__lineStyle={"fill": "dash", "dash": [6, 4]})],
                    desc="Running total of sales day by day: are we ahead of or behind last month?")
    pace["timeFrom"] = "now/M"
    pace["hideTimeOverride"] = True
    pace["fieldConfig"]["defaults"]["custom"]["lineInterpolation"] = "stepAfter"
    pace["fieldConfig"]["defaults"]["custom"]["spanNulls"] = False
    b.at(pace, 14, y, 10, 8)
    b.y, b.row_h = y, 8

    b.row("Trends")
    b.add(daily_ts("Daily sales: net and fees", f"""
SELECT {DAY} AS time, sum(net_amount) AS "Net to businesses", sum({FEES}) AS "Fees"
  FROM monitor.sales WHERE {CUR} GROUP BY 1 ORDER BY 1""".strip(), stack=True, legend_mode="table", legend_calcs=["sum", "mean"],
                   overrides=[col("Net to businesses", color=fixed(BLUE)), col("Fees", color=fixed(ORANGE))],
                   desc="Each bar is one day's gross sales, split into what the businesses keep and the fees."), 16, 9)
    avg7 = daily_ts("7-day average sales", f"""
WITH s AS (
  SELECT {DAY} AS day, sum(amount) AS y FROM monitor.sales
   WHERE {IN_BIZ} AND paid_at >= date_trunc('day', $__timeFrom()::timestamptz, {TZ}) - interval '6 days'
     AND paid_at <= $__timeTo() GROUP BY 1),
d AS (
  SELECT g AS day, coalesce(s.y, 0) AS gross
    FROM generate_series(date_trunc('day', $__timeFrom()::timestamptz, {TZ}) - interval '6 days',
                         date_trunc('day', $__timeTo()::timestamptz, {TZ}), interval '1 day') g LEFT JOIN s ON s.day = g)
SELECT day AS time, avg(gross) OVER (ORDER BY day ROWS 6 PRECEDING) AS "7-day average"
  FROM d ORDER BY 1 OFFSET 6""".strip(), bars=False, overrides=[col("7-day average", color=fixed(BLUE))],
                    desc="Smooths out busy and quiet days to show the real direction of sales.")
    b.add(avg7, 8, 9)
    b.add(daily_ts("Weekly sales", f"""
SELECT date_trunc('week', paid_at, {TZ}) AS time, sum(amount) AS "Gross sales"
  FROM monitor.sales WHERE {CUR} GROUP BY 1 ORDER BY 1""".strip(), overrides=[col("Gross sales", color=fixed(BLUE))],
                   desc="Weeks start on Monday. The first and last week may be partly outside the time range."), 8, 8)
    growth = daily_ts("Week-on-week growth", f"""
WITH w AS (
  SELECT date_trunc('week', paid_at, {TZ}) AS wk, sum(amount) AS gross FROM monitor.sales
   WHERE {IN_BIZ} AND paid_at >= $__timeFrom()::timestamptz - interval '7 days' AND paid_at < $__timeTo()::timestamptz
   GROUP BY 1)
SELECT wk AS time, 100.0 * (gross - lag(gross) OVER (ORDER BY wk)) / nullif(lag(gross) OVER (ORDER BY wk), 0) AS "Growth"
  FROM w WHERE wk < date_trunc('week', now(), {TZ}) ORDER BY 1 OFFSET 1""".strip(), "percent",
                      th=thresholds((None, CRIT), (0, GOOD)),
                      desc="How much each full week's sales grew compared with the week before. The current week is left out until it ends.")
    growth["fieldConfig"]["defaults"]["color"] = {"mode": "thresholds"}
    growth["fieldConfig"]["defaults"]["custom"]["thresholdsStyle"] = {"mode": "off"}
    growth["fieldConfig"]["defaults"]["custom"]["axisSoftMin"] = None
    b.add(growth, 8, 8)
    b.add(daily_ts("New vs returning customers per week", f"""
SELECT date_trunc('week', paid_at, {TZ}) AS time,
       count(DISTINCT customer_no) FILTER (WHERE first_purchase) AS "New",
       count(DISTINCT customer_no) - count(DISTINCT customer_no) FILTER (WHERE first_purchase) AS "Returning"
  FROM monitor.sales WHERE {CUR} GROUP BY 1 ORDER BY 1""".strip(), "none", stack=True,
                   overrides=[col("New", color=fixed(AQUA)), col("Returning", color=fixed(BLUE))],
                   desc="Different customers who paid each week: first-timers vs people who had bought before."), 8, 8)
    b.add(table("Month by month", [sql(f"""
WITH m AS (
  SELECT date_trunc('month', paid_at, {TZ}) AS mo, sum(amount) AS gross, sum(net_amount) AS net, sum({FEES}) AS fees,
         count(*) AS n, count(DISTINCT customer_no) AS customers, count(*) FILTER (WHERE first_purchase) AS new_c
    FROM monitor.sales WHERE {IN_BIZ} GROUP BY 1)
SELECT to_char(mo, 'YYYY Mon') AS "Month", gross AS "Gross sales", net AS "Net to businesses", fees AS "Fees",
       n AS "Sales", round(gross / n) AS "Average sale", customers AS "Customers", new_c AS "New customers",
       100.0 * (gross - gross_before) / nullif(gross_before, 0) AS "Growth"
  FROM (SELECT m.*, CASE WHEN mo = date_trunc('month', now(), {TZ})
                         -- running month: compare with the same days of last month, not all of it
                         THEN (SELECT coalesce(sum(amount), 0) FROM monitor.sales WHERE {IN_BIZ}
                                AND paid_at >= mo - interval '1 month' AND paid_at < now() - interval '1 month')
                         ELSE lag(gross) OVER (ORDER BY mo) END AS gross_before FROM m) m
 ORDER BY mo DESC""")], ds=WIFIDB, merge=False,
                desc="All months since the first sale, whatever the time picker says. Growth for the running month compares with the same days of last month.",
                overrides=money_cols("Gross sales", "Net to businesses", "Fees", "Average sale") + [growth_col("Growth")]), 24, 7)

    b.row("Where the money comes from")
    biz = f"""
WITH cur AS (SELECT business, sum(amount) AS gross, sum(net_amount) AS net, sum({FEES}) AS fees, count(*) AS n,
                    count(DISTINCT customer_no) AS customers, count(DISTINCT router) AS routers
               FROM monitor.sales WHERE {CUR} GROUP BY 1),
     prev AS (SELECT business, sum(amount) AS gross FROM monitor.sales WHERE {PREV} GROUP BY 1),
     mtd AS (SELECT business, sum(amount) AS gross FROM monitor.sales WHERE {month} GROUP BY 1)
SELECT c.business AS "Business", c.gross AS "Gross sales", c.net AS "Net", c.fees AS "Fees", c.n AS "Sales",
       round(c.gross / c.n) AS "Average sale", c.customers AS "Customers", c.routers AS "Routers",
       100.0 * (c.gross - p.gross) / nullif(p.gross, 0) AS "Growth",
       100.0 * c.gross / nullif(sum(c.gross) OVER (), 0) AS "Share",
       100.0 * coalesce(m.gross, 0) / nullif(t.monthly_target, 0) AS "Month target"
  FROM cur c LEFT JOIN prev p USING (business) LEFT JOIN mtd m USING (business)
  LEFT JOIN monitor.businesses t ON t.business = c.business
 ORDER BY 2 DESC"""
    b.add(table("By business", [sql(biz)], ds=WIFIDB, merge=False,
                desc="Growth compares with the same length of time just before. Month target = sales so far this calendar month as a % of the business's monthly target.",
                overrides=money_cols("Gross sales", "Net", "Fees", "Average sale") + [growth_col("Growth"), share_col("Share"),
                          col("Month target", unit="percent", decimals=0, custom__cellOptions={"type": "color-text"},
                              thresholds=thresholds((None, WARN), (100, GOOD)))]), 24, 7)
    b.add(table("By router", [sql(f"""
SELECT router AS "Router", business AS "Business", sum(amount) AS "Gross sales", count(*) AS "Sales",
       count(DISTINCT customer_no) AS "Customers",
       sum(amount) / greatest(1, extract(epoch FROM $__timeTo()::timestamptz - greatest($__timeFrom()::timestamptz, min(r.created_at))) / 86400) AS "Per day",
       100.0 * sum(amount) / nullif(sum(sum(amount)) OVER (), 0) AS "Share"
  FROM monitor.sales s LEFT JOIN (SELECT router AS rname, min(created_at) AS created_at FROM monitor.routers GROUP BY 1) r ON r.rname = s.router
 WHERE {CUR.replace('paid_at', 's.paid_at').replace('business IN', 's.business IN')} GROUP BY 1, 2 ORDER BY 3 DESC""")], ds=WIFIDB, merge=False,
                desc="Per day counts only the days since the router was added, so new routers aren't made to look weak.",
                overrides=money_cols("Gross sales", "Per day") + [share_col("Share")]), 12, 8)
    b.add(table("By package", [sql(f"""
SELECT package AS "Package", max(package_price) AS "Price", count(*) AS "Sales", sum(amount) AS "Gross sales",
       100.0 * sum(amount) / nullif(sum(sum(amount)) OVER (), 0) AS "Share"
  FROM monitor.sales WHERE {CUR} GROUP BY 1 ORDER BY 4 DESC""")], ds=WIFIDB, merge=False,
                overrides=money_cols("Price", "Gross sales") + [share_col("Share")]), 12, 8)
    b.add(table("By mobile money network", [sql(f"""
SELECT network AS "Network", count(*) AS "Sales", sum(amount) AS "Gross sales", sum({FEES}) AS "Fees",
       100.0 * sum({FEES}) / nullif(sum(amount), 0) AS "Fees %",
       100.0 * sum(amount) / nullif(sum(sum(amount)) OVER (), 0) AS "Share"
  FROM monitor.sales WHERE {CUR} GROUP BY 1 ORDER BY 3 DESC""")], ds=WIFIDB, merge=False,
                overrides=money_cols("Gross sales", "Fees") + [col("Fees %", unit="percent", decimals=1), share_col("Share")]), 8, 7)
    b.add(bars_by("Average sales by hour of day", f"""
SELECT lpad(h::text, 2, '0') || ':00' AS "Hour",
       coalesce((SELECT sum(amount) FROM monitor.sales WHERE {CUR} AND extract(hour FROM paid_at AT TIME ZONE {TZ}) = h), 0)
       / greatest(1, extract(epoch FROM $__timeTo()::timestamptz - $__timeFrom()::timestamptz) / 86400) AS "Average sales"
  FROM generate_series(0, 23) h ORDER BY h""", "Hour",
                  desc="Average sales in each hour of the day (Kampala time) over the period: when customers buy."), 8, 7)
    b.add(bars_by("Average sales by weekday", f"""
SELECT to_char(date '2024-01-01' + (d - 1), 'Dy') AS "Day",
       coalesce((SELECT sum(amount) FROM monitor.sales WHERE {CUR} AND extract(isodow FROM paid_at AT TIME ZONE {TZ}) = d), 0)
       / greatest(1, (SELECT count(*) FROM generate_series(date_trunc('day', $__timeFrom()::timestamptz, {TZ}),
                                                           $__timeTo()::timestamptz - interval '1 second', interval '1 day') g
                       WHERE extract(isodow FROM g AT TIME ZONE {TZ}) = d)) AS "Average sales"
  FROM generate_series(1, 7) d ORDER BY d""", "Day",
                  desc="Average sales on each day of the week over the period."), 8, 7)

    b.row("Cash: wallets and withdrawals")
    wallet = f"FROM monitor.wallets WHERE {IN_BIZ}"
    b.add(fin_stat("Available in wallets", f"SELECT coalesce(sum(available_balance), 0) {wallet}", compare=False,
                   desc="Money the businesses can withdraw now."), 6, 4)
    b.add(fin_stat("Pending", f"SELECT coalesce(sum(pending_balance), 0) {wallet}", compare=False,
                   desc="Collected but not yet released to the wallets."), 6, 4)
    b.add(fin_stat("Reserved", f"SELECT coalesce(sum(reserved_balance), 0) {wallet}", compare=False,
                   desc="Held for withdrawals that are being paid out."), 6, 4)
    b.add(fin_stat("Withdrawn in period",
                   f"SELECT coalesce(sum(amount), 0) FROM monitor.withdrawals WHERE status = 'COMPLETED' AND $__timeFilter(completed_at) AND {IN_BIZ}",
                   compare=False, desc="Money paid out to the businesses in the time range."), 6, 4)
    b.add(daily_ts("Withdrawals", f"""
SELECT date_trunc('day', completed_at, {TZ}) AS time, sum(amount) AS "Paid out", sum(fee) AS "Withdrawal fees"
  FROM monitor.withdrawals WHERE status = 'COMPLETED' AND $__timeFilter(completed_at) AND {IN_BIZ}
 GROUP BY 1 ORDER BY 1""".strip(), stack=True, overrides=[col("Paid out", color=fixed(BLUE)), col("Withdrawal fees", color=fixed(ORANGE))],
                   legend_mode="table", legend_calcs=["sum"]), 12, 8)
    b.add(table("Wallets by business", [sql(f"""
SELECT business AS "Business", available_balance AS "Available", pending_balance AS "Pending", reserved_balance AS "Reserved",
       total_collected AS "Collected (all time)", total_fees AS "Fees (all time)", total_withdrawn AS "Withdrawn (all time)"
  {wallet} ORDER BY 2 DESC""")], ds=WIFIDB, merge=False,
                overrides=money_cols("Available", "Pending", "Reserved", "Collected (all time)", "Fees (all time)", "Withdrawn (all time)")), 12, 8)
    return b


def forecast():
    b = Board("srv-forecast", "Sales Forecast", servers_from="radius_online_users", time_from="now-60d", time_to="now+90d", refresh="1h")
    b.vars += [
        biz_var(),
        {"type": "custom", "name": "lookback", "label": "Learn from last", "query": "14 days : 14,28 days : 28,42 days : 42,56 days : 56",
         "current": {"text": "28 days", "value": "28"}, "options": []},
        {"type": "textbox", "name": "growth", "label": "Your guess: monthly growth %", "query": "10", "current": {"text": "10", "value": "10"}},
        {"type": "textbox", "name": "price", "label": "Price change %", "query": "0", "current": {"text": "0", "value": "0"}},
        {"type": "textbox", "name": "routers", "label": "Extra routers", "query": "0", "current": {"text": "0", "value": "0"}},
    ]
    # Daily sales over the learning window (zero for days with no sales), the straight-line trend through
    # them, a weekday pattern measured against that trend, and how far real days strayed from it.
    model = f"""
WITH s AS (
  SELECT {DAY}::date AS day, sum(amount) AS y FROM monitor.sales
   WHERE {IN_BIZ} AND paid_at >= ({TODAY} - ${{lookback}}::int)::timestamp AT TIME ZONE {TZ}
     AND paid_at < {TODAY}::timestamp AT TIME ZONE {TZ} GROUP BY 1),
d AS (
  SELECT g::date AS day, (g::date - {TODAY}) AS x, coalesce(s.y, 0) AS y
    FROM generate_series({TODAY} - ${{lookback}}::int, {TODAY} - 1, interval '1 day') g LEFT JOIN s ON s.day = g::date),
fit AS (SELECT regr_intercept(y, x) AS a, regr_slope(y, x) AS b, avg(y) AS mean FROM d),
wk AS (SELECT extract(isodow FROM d.day) AS dow,
              coalesce(avg(d.y / nullif(f.a + f.b * d.x, 0)) FILTER (WHERE f.a + f.b * d.x > 0), 1) AS f
         FROM d, fit f GROUP BY 1),
err AS (SELECT coalesce(stddev_samp(d.y - greatest(0, f.a + f.b * d.x) * w.f), 0) AS sd
          FROM d, fit f, wk w WHERE w.dow = extract(isodow FROM d.day)),
routers AS (SELECT greatest(1, count(DISTINCT router)) AS n FROM monitor.sales
             WHERE {IN_BIZ} AND paid_at >= ({TODAY} - ${{lookback}}::int) AT TIME ZONE {TZ}),
future AS (
  SELECT ({TODAY} + i) AS day, i,
         greatest(0, f.a + f.b * i) * coalesce(w.f, 1) AS trend,
         coalesce(nullif(greatest(f.a, 0), 0), f.mean) * coalesce(w.f, 1) * power(1 + {num_var('growth')} / 100, i / 30.0)
           * (1 + {num_var('price')} / 100) * (1 + {num_var('routers')} / r.n) AS scenario,
         e.sd
    FROM generate_series(0, 90) i CROSS JOIN fit f CROSS JOIN err e CROSS JOIN routers r
    LEFT JOIN wk w ON w.dow = extract(isodow FROM {TODAY} + i))"""

    b.row("Next 30 and 90 days")
    def total(title, col_, days, desc):
        return fin_stat(title, f"{model}\nSELECT sum({col_}) FROM future WHERE i < {days}", compare=False, desc=desc)
    b.add(total("Next 30 days (trend)", "trend", 30,
                "Sales expected over the next 30 days if the recent trend carries on, with the usual weekday pattern."), 4, 4)
    b.add(total("Next 90 days (trend)", "trend", 90, "Same, for the next 90 days. The further out, the less certain."), 4, 4)
    b.add(total("Next 30 days (your scenario)", "scenario", 30,
                "Starts from today's daily sales level (the trend line today), then grows by your monthly growth %, adjusted for your price change and extra routers."), 4, 4)
    b.add(total("Next 90 days (your scenario)", "scenario", 90, "Same, for the next 90 days."), 4, 4)
    b.add(fin_stat("Projected this month", f"""{model}
SELECT (SELECT coalesce(sum(amount), 0) FROM monitor.sales WHERE {IN_BIZ} AND paid_at >= date_trunc('month', now(), {TZ}))
     + coalesce((SELECT sum(trend) FROM future WHERE i > 0 AND day < (date_trunc('month', {TODAY}) + interval '1 month')::date), 0)
     + (SELECT trend FROM future WHERE i = 0) * (1 - extract(epoch FROM now() - date_trunc('day', now(), {TZ})) / 86400)""",
                   compare=False, desc="Sales so far this month plus the trend forecast for the rest of the month."), 4, 4)
    b.add(fin_stat("Trend growth per month", f"""{model}
SELECT 100.0 * f.b * 30 / nullif(f.a, 0) FROM fit f""", "percent", decimals=0, compare=False,
                   th=thresholds((None, CRIT), (0, GOOD)),
                   desc="How fast the straight-line trend is rising, as a % of today's trend level per 30 days."), 4, 4)

    chart = sql_ts("Daily sales: actual, trend forecast and your scenario", "", UGX, bars=False)
    chart.pop("maxDataPoints", None)
    chart["interval"] = "1d"
    chart["targets"] = [
        dict(sql(f"""
WITH s AS (
  SELECT {DAY} AS day, sum(amount) AS y FROM monitor.sales
   WHERE {IN_BIZ} AND paid_at >= date_trunc('day', $__timeFrom()::timestamptz, {TZ}) AND paid_at < date_trunc('day', now(), {TZ})
   GROUP BY 1)
SELECT g AS time, coalesce(s.y, 0) AS "Actual"
  FROM generate_series(date_trunc('day', $__timeFrom()::timestamptz, {TZ}), date_trunc('day', now(), {TZ}) - interval '1 day', interval '1 day') g
  LEFT JOIN s ON s.day = g
 ORDER BY 1""", "A"), format="time_series"),
        dict(sql(f"""{model}
SELECT day::timestamp AT TIME ZONE {TZ} AS time, trend AS "Trend forecast",
       greatest(0, trend - 1.28 * sd) AS "Low", trend + 1.28 * sd AS "High", scenario AS "Your scenario"
  FROM future ORDER BY 1""", "B"), format="time_series"),
    ]
    chart["description"] = ("Actual daily sales (bars), the trend forecast with its likely range (shaded: 8 days out of 10 should "
                            "land inside it) and your scenario from the boxes at the top. The model learns from the last N days "
                            "picked at the top, so a short history gives a rough forecast.")
    chart["fieldConfig"]["overrides"] = [
        col("Actual", color=fixed(BLUE), custom__drawStyle="bars", custom__fillOpacity=70),
        col("Trend forecast", color=fixed(VIOLET), custom__lineWidth=2),
        col("High", color=fixed(VIOLET), custom__lineWidth=0, custom__fillOpacity=15, custom__fillBelowTo="Low",
            custom__hideFrom={"legend": True, "tooltip": False, "viz": False}),
        col("Low", color=fixed(VIOLET), custom__lineWidth=0, custom__fillOpacity=0,
            custom__hideFrom={"legend": True, "tooltip": False, "viz": False}),
        col("Your scenario", color=fixed(ORANGE), custom__lineStyle={"fill": "dash", "dash": [8, 6]}),
    ]
    chart["fieldConfig"]["defaults"]["custom"]["fillOpacity"] = 0
    chart["fieldConfig"]["defaults"]["custom"]["gradientMode"] = "none"
    b.add(chart, 24, 11)

    b.row("By business")
    b.add(table("Forecast by business (trend)", [sql(f"""
WITH biz AS (SELECT DISTINCT business FROM monitor.sales WHERE {IN_BIZ}),
d AS (
  SELECT z.business, (g::date - {TODAY}) AS x, coalesce(s.y, 0) AS y
    FROM biz z CROSS JOIN generate_series({TODAY} - ${{lookback}}::int, {TODAY} - 1, interval '1 day') g
    LEFT JOIN (SELECT business, {DAY}::date AS day, sum(amount) AS y FROM monitor.sales
                WHERE {IN_BIZ} AND paid_at >= ({TODAY} - ${{lookback}}::int)::timestamp AT TIME ZONE {TZ}
                  AND paid_at < {TODAY}::timestamp AT TIME ZONE {TZ} GROUP BY 1, 2) s
           ON s.business = z.business AND s.day = g::date),
fit AS (SELECT business, regr_intercept(y, x) AS a, regr_slope(y, x) AS b, sum(y) AS learned FROM d GROUP BY 1)
SELECT business AS "Business", learned AS "Sales in learning window",
       (SELECT sum(greatest(0, a + b * i)) FROM generate_series(0, 29) i) AS "Next 30 days",
       (SELECT sum(greatest(0, a + b * i)) FROM generate_series(0, 89) i) AS "Next 90 days",
       100.0 * b * 30 / nullif(a, 0) AS "Trend per month"
  FROM fit ORDER BY 3 DESC""")], ds=WIFIDB, merge=False,
                desc="Each business's own straight-line trend over the learning window, projected forward. Businesses with only a few days of sales get unreliable numbers.",
                overrides=money_cols("Sales in learning window", "Next 30 days", "Next 90 days") + [growth_col("Trend per month")]), 24, 7)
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

    b.row("Redis (Synergy sessions, rate limits & Thewton Pay cache)")
    b.add(table("Redis instances", [
        prom("max by (redis) (redis_up)", instant=True, fmt="table", ref="A"),
        prom("max by (redis) (redis_memory_bytes)", instant=True, fmt="table", ref="B"),
        prom("max by (redis) (redis_clients)", instant=True, fmt="table", ref="C"),
        prom("max by (redis) (redis_ops_per_sec)", instant=True, fmt="table", ref="D"),
        prom("max by (redis) (redis_rdb_ok)", instant=True, fmt="table", ref="E")],
        rename={"redis": "Redis", "Value #A": "Status", "Value #B": "Memory", "Value #C": "Clients",
                "Value #D": "Ops/sec", "Value #E": "RDB Save"},
        overrides=[col("Status", custom__cellOptions={"type": "color-text"}, mappings=up_down("● Up", "● Down")),
                   col("Memory", unit="bytes", decimals=1),
                   col("RDB Save", custom__cellOptions={"type": "color-text"}, mappings=up_down("● OK", "● Failed"))],
        key="redis", sort=("Redis", False),
        desc="Live health of Redis containers on Contabo (Synergy admin sessions/rate-limits/nonce store and Thewton Pay)."), 12, 7)
    b.add(line("Redis memory & operations", [
        prom("redis_memory_bytes", "{{redis}} memory", ref="A")],
        "bytes", desc="Memory footprint of each Redis container over time."), 12, 7)

    b.row("Backups — AirPairy (radius_db, 02:00) & Synergy (school_identity_db, 02:15); PC pulls at 07:00")
    b.add(kpi("AirPairy backup (server)", 'time() - backup_last_timestamp_seconds{backup="radius_db", copy="server"}', "dtdurations",
              th=thresholds((None, "text"), (26 * 3600, CRIT)), desc="Nightly at 02:00, kept 14 days in /var/backups/radius_db."), 4, 4)
    b.add(kpi("AirPairy copy (this PC)", 'time() - backup_last_timestamp_seconds{backup="radius_db", copy="pc"}', "dtdurations",
              th=thresholds((None, "text"), (50 * 3600, WARN)), desc="Pulled daily at 07:00, kept 30 days on this PC."), 4, 4)
    b.add(kpi("AirPairy backup size", 'backup_last_size_bytes{backup="radius_db", copy="server"}', "bytes", decimals=1,
              desc="Compressed dump size. A sudden drop (>50%) triggers BackupShrank."), 4, 4)
    b.add(kpi("Synergy backup (server)", 'time() - backup_last_timestamp_seconds{backup="school_identity_db", copy="server"}', "dtdurations",
              th=thresholds((None, "text"), (26 * 3600, CRIT)), desc="Nightly at 02:15, kept 14 days in /home/matthew/backups/school_identity_db."), 4, 4)
    b.add(kpi("Synergy copy (this PC)", 'time() - backup_last_timestamp_seconds{backup="school_identity_db", copy="pc"}', "dtdurations",
              th=thresholds((None, "text"), (50 * 3600, WARN)), desc="Pulled daily at 07:00, kept 30 days on this PC."), 4, 4)
    b.add(kpi("Synergy backup size", 'backup_last_size_bytes{backup="school_identity_db", copy="server"}', "bytes", decimals=1,
              desc="Compressed dump size of Synergy School Identity Postgres."), 4, 4)
    return b


# ---------------------------------------------------------------- Websites
def websites():
    b = Board("srv-websites", "Sites & Apps")
    b.row("Core Production Platforms — AirPairy & Synergy")
    b.add(kpi("AirPairy Backend", 'max(app_up{app=~"wifi-backend-green|wifi-backend-blue", routed="live"}) or vector(0)',
              th=thresholds((None, CRIT), (1, GOOD)), mappings=up_down("● Up", "● Down"),
              desc="Active live Spring Boot slot serving AirPairy APIs.", links=link("API Traffic", "srv-api")), 5, 4)
    b.add(kpi("AirPairy Frontend", 'max(app_up{app=~"wifi-frontend-green|wifi-frontend-blue", routed="live"}) or vector(0)',
              th=thresholds((None, CRIT), (1, GOOD)), mappings=up_down("● Up", "● Down"),
              desc="Active live Next.js slot serving app.airpairy.com.", links=link("API Traffic", "srv-api")), 5, 4)
    b.add(kpi("AirPairy Worker", 'max(app_up{app="wifi-worker"}) or vector(0)',
              th=thresholds((None, CRIT), (1, GOOD)), mappings=up_down("● Up", "● Down"),
              desc="Dedicated background worker for voucher lifecycle, payment reconciliation, and router telemetry."), 4, 4)
    b.add(kpi("Synergy Backend", 'max(app_up{app="school-identity-backend-1"}) or vector(0)',
              th=thresholds((None, CRIT), (1, GOOD)), mappings=up_down("● Up", "● Down"),
              desc="School WiFi Identity Spring Boot API container.", links=link("API Traffic", "srv-api")), 5, 4)
    b.add(kpi("Synergy Frontend", 'max(app_up{app="school-identity-frontend-1"}) or vector(0)',
              th=thresholds((None, CRIT), (1, GOOD)), mappings=up_down("● Up", "● Down"),
              desc="School WiFi Identity Next.js admin & self-registration portal (schools.airpairy.com).", links=link("API Traffic", "srv-api")), 5, 4)

    b.row("Nginx (Reverse Proxy, Traffic & Logs)")
    b.add(kpi("Nginx service", 'max(systemd_unit_active{unit="nginx"}) or vector(0)',
              th=thresholds((None, CRIT), (1, GOOD)), mappings=up_down("● Running", "● Down"),
              desc="Whether the nginx systemd service is currently active on Contabo."), 4, 4)
    b.add(kpi("Nginx restarts", 'max(systemd_unit_restarts_total{unit="nginx"}) or vector(0)',
              th=thresholds((None, "text"), (1, WARN)), decimals=0,
              desc="Number of times systemd automatically restarted nginx."), 4, 4)
    b.add(kpi("Nginx requests / s", "sum(rate(nginx_requests_total[1m])) or vector(0)", "reqps", decimals=1, trend=True,
              desc="Total incoming HTTP/HTTPS requests per second handled by nginx across all sites."), 4, 4)
    b.add(kpi("Nginx bandwidth out", "rate(nginx_response_bytes_total[1m]) or vector(0)", "Bps", decimals=0, trend=True,
              desc="Total response bytes per second served by nginx."), 4, 4)
    b.add(kpi("Nginx 5xx (1h)", 'sum(increase(nginx_requests_total{status="5xx"}[1h])) or vector(0)',
              th=OK_IF_ZERO, decimals=0,
              desc="Total HTTP 500/502/503/504 responses returned by nginx in the last hour. Should be 0."), 4, 4)
    b.add(kpi("Nginx error.log (1h)", 'sum(increase(nginx_error_log_lines_total{level=~"error|crit|alert|emerg"}[1h])) or vector(0)',
              th=OK_IF_ZERO_WARN, decimals=0,
              desc="Error/critical lines written to /var/log/nginx/error.log in the last hour (upstream timeouts, 502s, SSL issues)."), 4, 4)
    b.add(ts("Nginx requests by HTTP status", [
        prom("sum by (status) (rate(nginx_requests_total[$__rate_interval]))", "{{status}}")],
        "reqps", bars=True, stack=True, overrides=HTTP_CLASS_COLORS,
        legend_mode="table", legend_calcs=["lastNotNull", "mean", "max"],
        desc="All nginx HTTP traffic grouped by status class (2xx OK, 3xx redirect, 4xx client error/scanner, 5xx backend failure)."), 12, 8)
    b.add(ts("Nginx error.log by level", [
        prom("sum by (level) (increase(nginx_error_log_lines_total[$__rate_interval]))", "{{level}}")],
        bars=True, stack=True,
        overrides=[col("crit", color=fixed(CRIT)), col("error", color=fixed(CRIT)),
                   col("warn", color=fixed(WARN)), col("notice", color=fixed(BLUE))],
        desc="Lines written to /var/log/nginx/error.log grouped by severity level."), 12, 8)
    b.add(logs("Nginx error.log (live)", '{source="nginx_error"}',
               desc="Live stream of /var/log/nginx/error.log (newest first). Shows upstream timeouts, refused connections, and config/SSL errors."), 12, 11)
    ngx_err_access = logs(
        "Nginx access.log — 4xx & 5xx (live)",
        f'{{source="nginx_access", status=~"4xx|5xx"}} {NGINX_PARSE} | line_format `{{{{.code}}}}  {{{{.method}}}}  {{{{.host}}}}{{{{.path}}}}   {{{{if .rt}}}}{{{{.rt}}}}s{{{{end}}}}   from {{{{.ip}}}}`',
        desc="Live 4xx and 5xx requests from /var/log/nginx/access.log (newest first).")
    ngx_err_access["options"]["wrapLogMessage"] = False
    b.add(ngx_err_access, 12, 11)

    b.row("All apps on the server (found automatically from nginx, Docker and systemd; checked every 15s)")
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


# ---------------------------------------------------------------- API Traffic (AirPairy & Synergy)
def loki_kpi(title, expr, unit="none", th=NEUTRAL, decimals=0, desc="", links=None):
    p = kpi(title, "", unit=unit, th=th, decimals=decimals, desc=desc, links=links)
    p["datasource"] = LOKI
    p["targets"] = [loki(expr, instant=True)]
    return p


def loki_metric_table(title, expr, rename, value_name="Requests", value_unit="none", decimals=0, th=BLUE_ONLY, desc="", sort_desc=True):
    p = table(title, [loki(expr, instant=True)], ds=LOKI, merge=False, desc=desc,
              overrides=[col(value_name, unit=value_unit, decimals=decimals,
                             **({"custom__cellOptions": {"type": "color-text"}, "thresholds": th} if th != BLUE_ONLY else {}))])
    p["transformations"] = [
        {"id": "labelsToFields", "options": {"mode": "columns"}},
        {"id": "merge", "options": {}},
        {"id": "organize", "options": {"excludeByName": {"Time": True, "server": True, "source": True},
                                       "renameByName": {**rename, "Value": value_name, "Value #A": value_name}}},
        {"id": "sortBy", "options": {"sort": [{"field": value_name, "desc": sort_desc}]}}]
    return p


def api_traffic():
    b = Board("srv-api", "API Traffic", refresh="15s", time_from="now-6h")
    b.vars += [
        {"type": "custom", "name": "app_host", "label": "Application", "includeAll": False, "multi": False,
         "query": ("All (AirPairy + Synergy) : (app|schools)\\.airpairy\\.com,"
                   "AirPairy (app.airpairy.com) : app\\.airpairy\\.com,"
                   "Synergy (schools.airpairy.com) : schools\\.airpairy\\.com"),
         "options": [
             {"text": "All (AirPairy + Synergy)", "value": "(app|schools)\\.airpairy\\.com", "selected": True},
             {"text": "AirPairy (app.airpairy.com)", "value": "app\\.airpairy\\.com", "selected": False},
             {"text": "Synergy (schools.airpairy.com)", "value": "schools\\.airpairy\\.com", "selected": False}],
         "current": {"text": "All (AirPairy + Synergy)", "value": "(app|schools)\\.airpairy\\.com"}},
        {"type": "custom", "name": "traffic_filter", "label": "Traffic Type", "includeAll": False, "multi": False,
         "query": ("All API traffic : __none__,"
                   "Users, Portal & Payments only (hide router/WinBox polls) : /api/(router|internal/winbox)/"),
         "options": [
             {"text": "All API traffic", "value": "__none__", "selected": True},
             {"text": "Users, Portal & Payments only (hide router/WinBox polls)", "value": "/api/(router|internal/winbox)/", "selected": False}],
         "current": {"text": "All API traffic", "value": "__none__"}},
        {"type": "custom", "name": "status", "label": "HTTP Status", "includeAll": True, "multi": True, "allValue": ".+",
         "query": "2xx,3xx,4xx,5xx", "current": {"text": "All", "value": "$__all"}},
    ]

    all_api = '{source="nginx_access"} |= `/api/` |~ `host=(app|schools)\\.airpairy\\.com`'
    scoped = '{source="nginx_access", status=~"$status"} |= `/api/` |~ `host=$app_host` !~ `$traffic_filter`'

    b.row("AirPairy & Synergy · API Summary (selected time window)")
    b.add(loki_kpi("AirPairy API calls",
                   f'sum(count_over_time({all_api} |~ `host=app\\.` [$__range])) or vector(0)', "locale",
                   desc="Total /api/* requests served by AirPairy (app.airpairy.com) during the selected time window."), 4, 4)
    b.add(loki_kpi("Synergy API calls",
                   f'sum(count_over_time({all_api} |~ `host=schools\\.` [$__range])) or vector(0)', "locale",
                   desc="Total /api/* requests served by Synergy School Identity (schools.airpairy.com) during the selected time window."), 4, 4)
    b.add(loki_kpi("Live API rate (1m)",
                   f'sum(rate({scoped} [1m])) or vector(0)', "reqps", decimals=2,
                   desc="Current API requests per second over the last 1 minute (respects the Application and Traffic Type filters above)."), 4, 4)
    b.add(loki_kpi("True API p95 latency",
                   f'quantile_over_time(0.95, {scoped} != `management.rsc` | regexp `rt=(?P<rt>[0-9.]+)` | rt != `` | unwrap rt [$__range]) by (server) or vector(0)',
                   "s", th=thresholds((None, GOOD), (1, WARN), (3, CRIT)), decimals=3,
                   desc="95% of real API calls finished within this time. Excludes MikroTik management.rsc (?wait=8) long-poll holds so true user speed is shown."), 4, 4)
    b.add(loki_kpi("Client errors (4xx)",
                   'sum(count_over_time({source="nginx_access", status="4xx"} |= `/api/` |~ `host=$app_host` !~ `$traffic_filter` [$__range])) or vector(0)',
                   "locale", th=thresholds((None, "text"), (50, WARN)),
                   desc="400/401/403/404/429/499 responses: invalid input, expired session tokens, wrong PIN attempts, rate-limited requests, or a mobile user closing the tab early (499)."), 4, 4)
    b.add(loki_kpi("Server errors (5xx)",
                   'sum(count_over_time({source="nginx_access", status="5xx"} |= `/api/` |~ `host=$app_host` !~ `$traffic_filter` [$__range])) or vector(0)',
                   "locale", th=OK_IF_ZERO,
                   desc="500/502/503/504 responses: unhandled backend crashes or upstream timeouts. Should always be 0 (green); check Sentry if red."), 4, 4)

    b.row("Request Volume & HTTP Outcomes Over Time")
    b.add(ts("API Request Rate by Application & Purpose", [
        loki(f'sum(rate({all_api} |~ `host=app\\.` != `/api/router/` != `/api/internal/winbox/` [$__auto])) or vector(0)',
             ref="A", legend="AirPairy · Portal, Payments & Dashboard"),
        loki(f'sum(rate({all_api} |~ `host=app\\.` |= `/api/router/` [$__auto])) or vector(0)',
             ref="B", legend="AirPairy · MikroTik Router Sync"),
        loki(f'sum(rate({all_api} |~ `host=app\\.` |= `/api/internal/winbox/` [$__auto])) or vector(0)',
             ref="C", legend="AirPairy · WinBox Relay Checks"),
        loki(f'sum(rate({all_api} |~ `host=schools\\.` [$__auto])) or vector(0)',
             ref="D", legend="Synergy · School Identity & Registration")],
        "reqps", fill=14,
        legend_mode="table", legend_calcs=["lastNotNull", "mean", "max"],
        overrides=[
            col("AirPairy · Portal, Payments & Dashboard", color=fixed(BLUE)),
            col("AirPairy · MikroTik Router Sync", color=fixed(AQUA), custom__fillOpacity=6),
            col("AirPairy · WinBox Relay Checks", color=fixed(MUTED), custom__fillOpacity=0),
            col("Synergy · School Identity & Registration", color=fixed(VIOLET))],
        desc=("Separates real human & mobile-money API calls from automated background polling:\n"
              "• AirPairy Portal, Payments & Dashboard — hotspot voucher/checkout calls, MarzPay webhooks, and tenant/superadmin actions.\n"
              "• AirPairy MikroTik Router Sync — routers fetching management.rsc / config.rsc and reporting active hosts.\n"
              "• AirPairy WinBox Relay Checks — internal health checks for remote router WinBox tunnels.\n"
              "• Synergy School Identity — IT admin operations (/api/admin/*) and student/visitor self-registration (/api/public/registration/*).")), 14, 9)

    b.add(ts("API Responses by HTTP Status Class", [
        loki(f'sum by (status) (rate({scoped} [$__auto]))', legend="{{status}}")],
        "reqps", bars=True, stack=True, overrides=HTTP_CLASS_COLORS,
        legend_mode="table", legend_calcs=["mean", "max"],
        desc=("How the server answered API requests (follows the filters at the top):\n"
              "• 2xx (Green) — Succeeded normally.\n"
              "• 3xx (Blue) — Redirect or not-modified cache hit.\n"
              "• 4xx (Amber) — Client error (wrong password/PIN, expired JWT, validation error, or 499 client disconnect).\n"
              "• 5xx (Red) — Server failure or upstream timeout during a deploy or bug.")), 10, 9)

    b.row("API Latency & Direct Backend Health")
    b.add(line("User-Facing API Latency (p50 typical vs p95 tail)", [
        loki(f'quantile_over_time(0.50, {all_api} |~ `host=app\\.` != `management.rsc` | regexp `rt=(?P<rt>[0-9.]+)` | rt != `` | unwrap rt [$__auto]) by (server)',
             ref="A", legend="AirPairy · p50 (typical)"),
        loki(f'quantile_over_time(0.95, {all_api} |~ `host=app\\.` != `management.rsc` | regexp `rt=(?P<rt>[0-9.]+)` | rt != `` | unwrap rt [$__auto]) by (server)',
             ref="B", legend="AirPairy · p95 (slowest 5%)"),
        loki(f'quantile_over_time(0.50, {all_api} |~ `host=schools\\.` | regexp `rt=(?P<rt>[0-9.]+)` | rt != `` | unwrap rt [$__auto]) by (server)',
             ref="C", legend="Synergy · p50 (typical)"),
        loki(f'quantile_over_time(0.95, {all_api} |~ `host=schools\\.` | regexp `rt=(?P<rt>[0-9.]+)` | rt != `` | unwrap rt [$__auto]) by (server)',
             ref="D", legend="Synergy · p95 (slowest 5%)")],
        "s", th=thresholds((None, BLUE), (1, WARN), (3, CRIT)),
        legend_mode="table", legend_calcs=["lastNotNull", "mean", "max"],
        overrides=[
            col("AirPairy · p50 (typical)", color=fixed(AQUA)),
            col("AirPairy · p95 (slowest 5%)", color=fixed(BLUE)),
            col("Synergy · p50 (typical)", color=fixed(ORANGE)),
            col("Synergy · p95 (slowest 5%)", color=fixed(VIOLET))],
        desc=("End-to-end Nginx response time (rt=) for real API requests:\n"
              "• p50 (median) = what a typical user experiences.\n"
              "• p95 = 19 out of 20 requests finish faster than this; catches slow SQL queries or payment provider delays.\n"
              "• Excludes MikroTik management.rsc (?wait=8) long-poll holds.")), 12, 8)

    b.add(line("Direct Backend Probe Speed (local loopback every 15s)", [
        prom('max by (app) (app_response_seconds{app=~"wifi-backend-green|wifi-backend-blue|wifi-frontend-green|school-identity-backend-1|school-identity-frontend-1"} and on (app) app_up == 1)',
             "{{app}}")],
        "s", th=thresholds((None, BLUE), (0.5, WARN), (2, CRIT)),
        legend_mode="table", legend_calcs=["lastNotNull", "mean", "max"],
        desc=("Raw response time measured directly against each running Spring Boot / Next.js port on 127.0.0.1 every 15s.\n"
              "If User-Facing API Latency spikes while Direct Backend Probe stays flat (<50ms), the delay is in an external API "
              "(e.g. MarzPay/Brevo) or slow client upload rather than JVM/CPU overload.")), 12, 8)

    b.row("Endpoint Leaderboard — Busiest, Slowest & Failing Routes")
    route_parse = '| regexp `"(?P<method>\\S+) (?P<route>/api/[^? "]+)[^"]*" (?P<code>\\d{3}).*host=(?P<host>\\S+) rt=(?P<rt>[0-9.]+)` | host != ``'
    b.add(loki_metric_table(
        "Busiest API Endpoints",
        f'topk(15, sum by (host, method, route) (count_over_time({scoped} {route_parse} [$__range])))',
        {"host": "Site", "method": "Method", "route": "Endpoint"},
        value_name="Requests", value_unit="locale",
        desc="Top 15 /api/* routes by request count in the selected time range (long tokens in paths are automatically masked)."), 8, 10)

    b.add(loki_metric_table(
        "Slowest API Endpoints (p95)",
        f'topk(15, quantile_over_time(0.95, {scoped} != `management.rsc` {route_parse} | unwrap rt [$__range]) by (host, method, route))',
        {"host": "Site", "method": "Method", "route": "Endpoint"},
        value_name="p95 Latency", value_unit="s", decimals=3,
        th=thresholds((None, "text"), (1, WARN), (3, CRIT)),
        desc="Top 15 slowest /api/* endpoints by 95th-percentile latency (excludes management.rsc 8s router long-polls)."), 8, 10)

    b.add(loki_metric_table(
        "Failed API Endpoints (4xx & 5xx)",
        'topk(15, sum by (host, code, method, route) (count_over_time({source="nginx_access", status=~"4xx|5xx"} |= `/api/` |~ `host=$app_host` !~ `$traffic_filter` '
        f'{route_parse} [$__range])))',
        {"host": "Site", "code": "HTTP", "method": "Method", "route": "Endpoint"},
        value_name="Failures", value_unit="locale",
        th=thresholds((None, WARN), (20, CRIT)),
        desc="Endpoints returning 4xx or 5xx in the selected time window (401/403 auth rejections, 404 bad URLs, 499 client disconnects, or 500 server bugs)."), 8, 10)

    b.row("Live API Request Stream (newest first)")
    api_logs = logs(
        "Live /api/* Requests",
        f'{scoped} {NGINX_PARSE} | line_format `{{{{.code}}}}  {{{{.method}}}}  {{{{.host}}}}{{{{.path}}}}   {{{{if .rt}}}}{{{{.rt}}}}s{{{{end}}}}   from {{{{.ip}}}}   {{{{.ua}}}}`',
        desc="Every /api/* call matching the Application, Traffic Type, and HTTP Status filters at the top. Click any line to inspect full metadata.")
    api_logs["options"]["wrapLogMessage"] = False
    b.add(api_logs, 24, 13)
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
    ("srv-overview", "Core apps (AirPairy + Synergy)"): ("srv-websites", "Apps"),
    ("srv-overview", "Active alerts"): ("srv-overview", "Active alerts"),
    ("srv-overview", "Server uptime"): ("srv-host", None),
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
    ("srv-websites", "Nginx error.log by level"): "✓ No nginx error.log entries",
    ("srv-payments", "Provider problems"): "✓ No payment provider problems",
    ("srv-api", "Failed API Endpoints (4xx & 5xx)"): "✓ No 4xx/5xx API failures in this window",
    ("srv-api", "Slowest API Endpoints (p95)"): "No timed API calls in this window",
    ("srv-api", "Busiest API Endpoints"): "No API calls in this window",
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
    # Remove old flat JSONs and stale folder JSONs before regenerating
    for old in out.rglob("*.json"):
        old.unlink()
    built = [(name, fn().json()) for name, fn in [
        ("overview", overview), ("api", api_traffic), ("host", host), ("containers", containers), ("radius", radius), ("security", security),
        ("logs", logs_board), ("business", business), ("databases", databases), ("websites", websites),
        ("live", live), ("payments", payments), ("finance", finance), ("forecast", forecast)]]
    add_drilldowns([d for _, d in built])
    add_empty_text([d for _, d in built])
    for name, d in built:
        folder, _ = CATEGORY_FOR.get(d["uid"], ("01 · Operations & Infrastructure", "cat-infra"))
        dest = out / folder
        dest.mkdir(parents=True, exist_ok=True)
        (dest / f"{name}.json").write_text(json.dumps(d, indent=1))
        print("wrote", f"{folder}/{name}.json")
