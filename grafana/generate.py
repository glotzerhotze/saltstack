#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Grafana dashboards for the telegraf inputs in pillar/telegraf/linux-template.sls.

One dashboard per input (/etc/telegraf/telegraf.d/input-<name>.conf), written
to grafana/telegraf-<name>.json. The JSON files are generated: change this
script and run it again instead of editing them.

    python3 grafana/generate.py

All dashboards query InfluxDB 2 with Flux:

- `DS`      data source dropdown (any InfluxDB data source in Flux mode)
- `bucket`  hidden constant, `telegraf` (pillar telegraf:agent:output)
- `host`    the `host` tag of every machine that sent data for this input in
            the selected time range. Pick a host to see only that machine;
            the other dashboards keep host and time range when opened from
            the "Telegraf" link menu at the top.

Some dashboards add their own filters (disk devices, interfaces, containers,
units, socket protocols); they default to "All".

Provisioned on rpi-02: copy the JSON files into the volume grafana-dashboards
(/var/lib/containers/storage/volumes/grafana-dashboards/_data/telegraf/, the
subdirectory becomes the folder "telegraf"); see grafana-dashboard-provider in
pillar/write_environment/rpi-02.sls. Elsewhere: Dashboards > New > Import >
upload the JSON file.
"""

import json
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent
PILLAR = "pillar/telegraf/linux-template.sls"
DS = {"type": "influxdb", "uid": "${DS}"}
SCHEMA_VERSION = 41
# telegraf's [agent] interval; no panel asks for finer windows than this
MIN_INTERVAL = "10s"


def jl(items):
    """A Flux array literal."""
    return json.dumps(list(items))


# --------------------------------------------------------------------------
# Flux building blocks. Each returns a list of lines; flux() joins them.
# --------------------------------------------------------------------------

RANGE = "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)"
# The last minute of the selected range, for "current state" tables. Needs
# imports=("date",).
RANGE_END = "  |> range(start: date.sub(d: 1m, from: v.timeRangeStop), stop: v.timeRangeStop)"


def src(measurement, fields=None, where=None, range_=RANGE):
    lines = [
        'from(bucket: "${bucket}")',
        range_,
        f'  |> filter(fn: (r) => r._measurement == "{measurement}" and r.host == "${{host}}")',
    ]
    if fields:
        cond = " or ".join(f'r._field == "{f}"' for f in fields)
        lines.append(f"  |> filter(fn: (r) => {cond})")
    if where:
        lines.append(f"  |> filter(fn: (r) => {where})")
    return lines


def regroup(by):
    """Merge series that differ only in tags we don't care about
    (container status, unit state, ...) and restore time order."""
    return [f"  |> group(columns: {jl(by)})", '  |> sort(columns: ["_time"])']


def window(fn="mean", time_src=None):
    src_ = f', timeSrc: "{time_src}"' if time_src else ""
    return [f"  |> aggregateWindow(every: v.windowPeriod, fn: {fn}{src_}, createEmpty: false)"]


# Counter -> per-second rate. nonNegative drops the dip after a reboot.
RATE = window("last") + ["  |> derivative(unit: 1s, nonNegative: true)"]


def scale(factor):
    """Multiply _value by a Flux float literal (e.g. "8.0")."""
    return [f"  |> map(fn: (r) => ({{r with _value: float(v: r._value) * {factor}}}))"]


def keep(*cols):
    return [f"  |> keep(columns: {jl(['_time', '_value', *cols])})"]


def flux(*parts, imports=()):
    lines = [f'import "{i}"' for i in imports]
    if imports:
        lines.append("")
    for p in parts:
        lines.extend(p)
    return "\n".join(lines)


def series(measurement, fields=None, where=None, *, fn="mean", rate=False,
           factor=None, by=None, tags=(), post=()):
    """A time series per field (and per tag in `tags`), one point per window.

    Grafana names each series after its _field and puts the kept tags into
    labels, which panels use in their display names.
    """
    parts = [src(measurement, fields, where)]
    if by:
        parts.append(regroup(by))
    parts.append(RATE if rate else window(fn))
    if factor:
        parts.append(scale(factor))
    parts.append(list(post))
    parts.append(keep("_field", *tags))
    return flux(*parts)


def tag_values(tag, measurement, with_host=True):
    pred = f'r._measurement == "{measurement}"'
    if with_host:
        pred += ' and r.host == "${host}"'
    return (
        'import "influxdata/influxdb/schema"\n\n'
        f'schema.tagValues(bucket: "${{bucket}}", tag: "{tag}", '
        f"predicate: (r) => {pred}, "
        "start: v.timeRangeStart, stop: v.timeRangeStop)"
    )


def in_var(tag, var):
    """Filter on a multi-value variable."""
    return f"contains(value: r.{tag}, set: ${{{var}:json}})"


# --------------------------------------------------------------------------
# Panels
# --------------------------------------------------------------------------


def thresholds(*steps):
    return {"mode": "absolute",
            "steps": [{"color": c, "value": v} for c, v in steps]}


NEUTRAL = thresholds(("blue", None))


def warn(orange, red):
    return thresholds(("green", None), ("orange", orange), ("red", red))


def value_map(pairs):
    """[(value, text, color), ...] -> Grafana value mappings."""
    return [{"type": "value", "options": {
        str(v): {"text": t, "color": c, "index": i}
        for i, (v, t, c) in enumerate(pairs)}}]


def override(matcher, options, props):
    return {"matcher": {"id": matcher, "options": options},
            "properties": [{"id": k, "value": v} for k, v in props.items()]}


def by_ref(ref, **props):
    return override("byFrameRefID", ref, {k.replace("__", "."): v for k, v in props.items()})


def by_name(name, **props):
    return override("byName", name, {k.replace("__", "."): v for k, v in props.items()})


def rename_regex(regex, pattern):
    return {"id": "renameByRegex", "options": {"regex": regex, "renamePattern": pattern}}


def targets(queries):
    if isinstance(queries, str):
        queries = [queries]
    return [{"refId": chr(65 + i), "datasource": DS, "query": q}
            for i, q in enumerate(queries)]


def _panel(kind, title, queries, options, *, desc="", unit=None, decimals=None,
           min=None, max=None, display=None, steps=None, color=None,
           mappings=(), custom=None, overrides=(), transformations=(),
           no_value=None):
    defaults = {"color": color or {"mode": "palette-classic"},
                "thresholds": steps or NEUTRAL,
                "mappings": list(mappings)}
    for key, val in (("unit", unit), ("decimals", decimals), ("min", min),
                     ("max", max), ("displayName", display),
                     ("custom", custom), ("noValue", no_value)):
        if val is not None:
            defaults[key] = val
    p = {"type": kind, "title": title, "description": desc, "datasource": DS,
         "interval": MIN_INTERVAL, "targets": targets(queries),
         "fieldConfig": {"defaults": defaults, "overrides": list(overrides)},
         "options": options}
    if transformations:
        p["transformations"] = list(transformations)
    return p


def timeseries(title, queries, unit, *, stack=False, legend_calcs=(),
               bars=False, threshold_line=False, **kw):
    custom = {
        "drawStyle": "bars" if bars else "line",
        "lineWidth": 1,
        "fillOpacity": 40 if stack else 10,
        "gradientMode": "none" if stack else "opacity",
        "showPoints": "never",
        "pointSize": 4,
        "lineInterpolation": "linear",
        "spanNulls": False,
        "insertNulls": False,
        "axisPlacement": "auto",
        "axisLabel": "",
        "axisSoftMin": 0,
        "axisBorderShow": False,
        "axisCenteredZero": False,
        "axisColorMode": "text",
        "barAlignment": 0,
        "scaleDistribution": {"type": "linear"},
        "stacking": {"mode": "normal" if stack else "none", "group": "A"},
        "thresholdsStyle": {"mode": "dashed" if threshold_line else "off"},
        "hideFrom": {"legend": False, "tooltip": False, "viz": False},
    }
    options = {
        "legend": {"showLegend": True,
                   "displayMode": "table" if legend_calcs else "list",
                   "placement": "bottom", "calcs": list(legend_calcs)},
        "tooltip": {"mode": "multi", "sort": "desc", "hideZeros": False},
    }
    return _panel("timeseries", title, queries, options, unit=unit, custom=custom, **kw)


def stat(title, query, unit, *, graph=True, colored=False, calc="lastNotNull",
         steps=None, **kw):
    options = {
        "reduceOptions": {"calcs": [calc], "fields": "", "values": False},
        "colorMode": "value" if colored else "none",
        "graphMode": "area" if graph else "none",
        "justifyMode": "auto",
        "orientation": "auto",
        "textMode": "auto",
        "wideLayout": True,
        "showPercentChange": False,
        "percentChangeColorMode": "standard",
    }
    color = {"mode": "thresholds"} if colored else {"mode": "fixed", "fixedColor": "blue"}
    return _panel("stat", title, query, options, color=color,
                  steps=steps or NEUTRAL, **kw)


def bargauge(title, query, unit, *, steps, **kw):
    options = {
        "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
        "orientation": "horizontal",
        "displayMode": "gradient",
        "valueMode": "color",
        "namePlacement": "auto",
        "showUnfilled": True,
        "sizing": "auto",
        "minVizWidth": 8,
        "minVizHeight": 16,
        "maxVizHeight": 300,
        "legend": {"showLegend": False, "displayMode": "list", "placement": "bottom", "calcs": []},
    }
    return _panel("bargauge", title, query, options, unit=unit,
                  color={"mode": "thresholds"}, steps=steps, **kw)


def table(title, queries, *, sort_by=None, **kw):
    options = {
        "showHeader": True,
        "cellHeight": "sm",
        "footer": {"show": False, "reducer": ["sum"], "countRows": False, "fields": ""},
        "sortBy": [{"displayName": sort_by, "desc": False}] if sort_by else [],
    }
    custom = {"align": "auto", "cellOptions": {"type": "auto"},
              "inspect": False, "filterable": True}
    return _panel("table", title, queries, options, custom=custom,
                  color={"mode": "thresholds"}, **kw)


def state_timeline(title, queries, *, mappings, **kw):
    options = {
        "mergeValues": True,
        "showValue": "never",
        "alignValue": "left",
        "rowHeight": 0.85,
        "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
        "tooltip": {"mode": "single", "sort": "none", "hideZeros": False},
    }
    custom = {"lineWidth": 0, "fillOpacity": 80,
              "hideFrom": {"legend": False, "tooltip": False, "viz": False}}
    return _panel("state-timeline", title, queries, options, custom=custom,
                  color={"mode": "thresholds"}, mappings=mappings, **kw)


# Overrides for the usual "A = in/read, B = out/write" pair: B is drawn below
# the axis.
def in_out(label_a, label_b):
    return [by_ref("A", displayName=label_a),
            by_ref("B", displayName=label_b, custom__transform="negative-Y")]


# --------------------------------------------------------------------------
# Dashboard
# --------------------------------------------------------------------------


class Dashboard:
    def __init__(self, name, subtitle, description, host_measurement,
                 time_from="now-6h"):
        self.name = name
        self.subtitle = subtitle
        self.description = description
        self.time_from = time_from
        self.variables = [
            {"type": "datasource", "name": "DS", "label": "Data source",
             "query": "influxdb", "refresh": 1, "regex": "", "hide": 0,
             "current": {}, "options": [], "skipUrlSync": False},
            {"type": "constant", "name": "bucket", "label": "Bucket",
             "query": "telegraf", "hide": 2, "skipUrlSync": False,
             "current": {"text": "telegraf", "value": "telegraf"},
             "options": [{"text": "telegraf", "value": "telegraf", "selected": True}]},
            self._query_var("host", "Host", tag_values("host", host_measurement, with_host=False)),
        ]
        self.panels = []
        self._id = 0
        self._x = self._y = self._line_h = 0
        self._row = None

    @staticmethod
    def _query_var(name, label, query, multi=False, regex=""):
        var = {"type": "query", "name": name, "label": label, "datasource": DS,
               "query": query, "definition": query, "refresh": 2,
               "regex": regex, "sort": 1, "multi": multi,
               "includeAll": multi, "current": {}, "options": [], "hide": 0,
               "skipUrlSync": False}
        if multi:
            var["current"] = {"selected": True, "text": ["All"], "value": ["$__all"]}
        return var

    def filter_var(self, name, label, tag, measurement, regex=""):
        """A multi-value filter on a tag of the selected host, default All."""
        self.variables.append(self._query_var(
            name, label, tag_values(tag, measurement), multi=True, regex=regex))

    def _newline(self):
        self._y += self._line_h
        self._x = self._line_h = 0

    def add(self, panel, w, h):
        if self._x + w > 24:
            self._newline()
        self._id += 1
        panel["id"] = self._id
        panel["gridPos"] = {"h": h, "w": w, "x": self._x, "y": self._y}
        if self._row is not None and self._row["collapsed"]:
            self._row["panels"].append(panel)
        else:
            self.panels.append(panel)
        self._x += w
        self._line_h = max(self._line_h, h)

    def row(self, title, collapsed=False):
        self._newline()
        self._id += 1
        self._row = {"type": "row", "title": title, "collapsed": collapsed,
                     "id": self._id, "panels": [],
                     "gridPos": {"h": 1, "w": 24, "x": 0, "y": self._y}}
        self.panels.append(self._row)
        self._y += 1

    def render(self):
        return {
            "annotations": {"list": [{
                "builtIn": 1,
                "datasource": {"type": "grafana", "uid": "-- Grafana --"},
                "enable": True, "hide": True,
                "iconColor": "rgba(0, 211, 255, 1)",
                "name": "Annotations & Alerts", "type": "dashboard"}]},
            "description": (f"telegraf input `{self.name}` "
                            f"(telegraf.d/input-{self.name}.conf, {PILLAR}). "
                            f"{self.description}").strip(),
            "editable": True,
            "fiscalYearStartMonth": 0,
            "graphTooltip": 1,
            "id": None,
            "links": [{"title": "Telegraf", "type": "dashboards",
                       "tags": ["telegraf"], "asDropdown": True,
                       "includeVars": True, "keepTime": True,
                       "icon": "external link", "targetBlank": False,
                       "tooltip": "", "url": ""}],
            "panels": self.panels,
            "refresh": "1m",
            "schemaVersion": SCHEMA_VERSION,
            "tags": ["telegraf", self.name],
            "templating": {"list": self.variables},
            "time": {"from": self.time_from, "to": "now"},
            "timepicker": {},
            "timezone": "browser",
            "title": f"Telegraf / {self.name} – {self.subtitle}",
            "uid": f"telegraf-{self.name}",
            "version": 1,
            "weekStart": "",
        }


# --------------------------------------------------------------------------
# One function per input
# --------------------------------------------------------------------------


def d_cpu():
    d = Dashboard("cpu", "CPU usage",
                  "percpu and totalcpu; percentages of the time between two samples.",
                  "cpu")
    tot, core = 'r.cpu == "cpu-total"', 'r.cpu != "cpu-total"'
    busy = ["  |> map(fn: (r) => ({r with _value: 100.0 - r._value}))"]

    d.add(stat("Busy", series("cpu", ["usage_idle"], tot, post=busy), "percent",
               colored=True, steps=warn(70, 90), decimals=1,
               desc="100 % minus idle, all cores."), 4, 4)
    d.add(stat("User", series("cpu", ["usage_user"], tot), "percent", decimals=1), 4, 4)
    d.add(stat("System", series("cpu", ["usage_system"], tot), "percent", decimals=1), 4, 4)
    d.add(stat("I/O wait", series("cpu", ["usage_iowait"], tot), "percent",
               colored=True, steps=warn(10, 25), decimals=1), 4, 4)
    d.add(stat("Steal", series("cpu", ["usage_steal"], tot), "percent",
               colored=True, steps=warn(5, 15), decimals=1,
               desc="Time the hypervisor gave to other guests. Always 0 on bare metal."), 4, 4)
    d.add(stat("Cores", flux(src("cpu", ["usage_idle"], core),
                             ["  |> last()", "  |> group()", "  |> count()"]),
               "none", graph=False), 4, 4)

    modes = ["usage_user", "usage_system", "usage_nice", "usage_iowait",
             "usage_irq", "usage_softirq", "usage_steal", "usage_guest",
             "usage_guest_nice"]
    d.add(timeseries("Usage by mode (all cores)", series("cpu", modes, tot), "percent",
                     stack=True, min=0, max=100,
                     transformations=[rename_regex("usage_(.*)", "$1")],
                     desc="Stacked; the rest up to 100 % is idle."), 12, 9)
    d.add(timeseries("Busy per core", series("cpu", ["usage_idle"], core, post=busy, tags=["cpu"]),
                     "percent", min=0, max=100, display="${__field.labels.cpu}"), 12, 9)
    d.add(timeseries("User per core", series("cpu", ["usage_user"], core, tags=["cpu"]),
                     "percent", min=0, display="${__field.labels.cpu}"), 8, 8)
    d.add(timeseries("System per core", series("cpu", ["usage_system"], core, tags=["cpu"]),
                     "percent", min=0, display="${__field.labels.cpu}"), 8, 8)
    d.add(timeseries("I/O wait per core", series("cpu", ["usage_iowait"], core, tags=["cpu"]),
                     "percent", min=0, display="${__field.labels.cpu}"), 8, 8)
    return d


def d_disk():
    d = Dashboard("disk", "Filesystem usage",
                  "Mounted filesystems; tmpfs, devtmpfs, devfs, iso9660, overlay, "
                  "aufs and squashfs are ignored.",
                  "disk")
    path = "${__field.labels.path}"

    d.add(bargauge("Used space", flux(src("disk", ["used_percent"]), ["  |> last()"], keep("_field", "path")),
                   "percent", min=0, max=100, steps=warn(80, 90), display=path), 12, 8)
    d.add(bargauge("Used inodes", flux(src("disk", ["inodes_used_percent"]), ["  |> last()"], keep("_field", "path")),
                   "percent", min=0, max=100, steps=warn(80, 90), display=path,
                   desc="Filesystems without inodes (vfat, btrfs) show 0."), 12, 8)

    fields = ["total", "used", "free", "used_percent", "inodes_used_percent"]
    cols = ["path", "device", "fstype", "mode"]
    q = flux(src("disk", fields, range_=RANGE_END), [
        "  |> last()",
        "  |> toFloat()",
        f"  |> keep(columns: {jl(cols + ['_field', '_value'])})",
        "  |> group()",
        f'  |> pivot(rowKey: {jl(cols)}, columnKey: ["_field"], valueColumn: "_value")',
        '  |> sort(columns: ["path"])',
    ], imports=("date",))
    gauge_cell = {"type": "gauge", "mode": "basic", "valueDisplayMode": "text"}
    d.add(table("Filesystems", q, desc="State at the end of the time range.", overrides=[
        by_name("path", displayName="Mount point"),
        by_name("device", displayName="Device"),
        by_name("fstype", displayName="Type"),
        by_name("mode", displayName="Mode"),
        by_name("total", displayName="Size", unit="bytes"),
        by_name("used", displayName="Used", unit="bytes"),
        by_name("free", displayName="Free", unit="bytes"),
        by_name("used_percent", displayName="Used %", unit="percent", min=0, max=100,
                decimals=1, thresholds=warn(80, 90), custom__cellOptions=gauge_cell),
        by_name("inodes_used_percent", displayName="Inodes used %", unit="percent",
                min=0, max=100, decimals=1, thresholds=warn(80, 90),
                custom__cellOptions=gauge_cell),
    ], transformations=[{"id": "organize", "options": {
        "excludeByName": {},
        "indexByName": {c: i for i, c in enumerate(cols + fields)},
        "renameByName": {}}}]), 24, 7)

    d.add(timeseries("Used space (%)", series("disk", ["used_percent"], tags=["path"]),
                     "percent", min=0, max=100, display=path), 12, 8)
    d.add(timeseries("Free space", series("disk", ["free"], tags=["path"]),
                     "bytes", display=path), 12, 8)
    d.add(timeseries("Used inodes (%)", series("disk", ["inodes_used_percent"], tags=["path"]),
                     "percent", min=0, max=100, display=path), 12, 8)
    d.add(timeseries("Used space", series("disk", ["used"], tags=["path"]),
                     "bytes", display=path), 12, 8)
    return d


def d_diskio():
    d = Dashboard("diskio", "Disk I/O", "Block devices from /proc/diskstats.", "diskio")
    d.filter_var("device", "Device", "name", "diskio", regex="/^(?!loop|ram)/")
    dev = in_var("name", "device")
    name = "${__field.labels.name}"

    def per_dev(field, **kw):
        return series("diskio", [field], dev, tags=["name"], **kw)

    d.add(timeseries("Throughput", [per_dev("read_bytes", rate=True), per_dev("write_bytes", rate=True)],
                     "Bps", overrides=in_out(f"{name} read", f"{name} write"),
                     desc="Reads above, writes below the axis."), 12, 9)
    d.add(timeseries("IOPS", [per_dev("reads", rate=True), per_dev("writes", rate=True)],
                     "iops", overrides=in_out(f"{name} read", f"{name} write"),
                     desc="Completed requests per second; reads above, writes below the axis."), 12, 9)
    d.add(timeseries("Utilization", per_dev("io_util"), "percent", min=0, display=name,
                     desc="Share of time the device had requests in flight (io_util)."), 12, 8)
    d.add(timeseries("Average wait", per_dev("io_await"), "ms", display=name,
                     desc="Average time per request, queueing included (io_await)."), 12, 8)
    d.add(timeseries("Queue size", [per_dev("weighted_io_time", rate=True, factor="0.001"),
                                    per_dev("iops_in_progress")],
                     "short", overrides=[by_ref("A", displayName=f"{name} average"),
                                         by_ref("B", displayName=f"{name} in flight",
                                                custom__lineStyle={"fill": "dash", "dash": [10, 10]})],
                     desc="Average queue length (weighted_io_time per second) and requests "
                          "in flight at sample time (iops_in_progress)."), 12, 8)
    d.add(timeseries("Merged requests", [per_dev("merged_reads", rate=True), per_dev("merged_writes", rate=True)],
                     "ops", overrides=in_out(f"{name} read", f"{name} write"),
                     desc="Adjacent requests the kernel merged into one; reads above, writes below the axis."), 12, 8)
    return d


def d_kernel():
    d = Dashboard("kernel", "Kernel counters", "From /proc/stat and entropy_avail.", "kernel")

    boot = flux(src("kernel", ["boot_time"]), ["  |> last()"], scale("1000.0"), keep())
    d.add(stat("Booted", boot, "dateTimeFromNow", graph=False), 6, 4)
    d.add(stat("Context switches", series("kernel", ["context_switches"], rate=True), "cps",
               decimals=0), 6, 4)
    d.add(stat("Interrupts", series("kernel", ["interrupts"], rate=True), "cps", decimals=0), 6, 4)
    d.add(stat("Processes forked", series("kernel", ["processes_forked"], rate=True), "cps",
               decimals=1), 6, 4)

    d.add(timeseries("Context switches", series("kernel", ["context_switches"], rate=True), "cps"), 12, 8)
    d.add(timeseries("Interrupts", series("kernel", ["interrupts"], rate=True), "cps"), 12, 8)
    d.add(timeseries("Processes forked", series("kernel", ["processes_forked"], rate=True), "cps"), 12, 8)
    d.add(timeseries("Entropy available", series("kernel", ["entropy_avail"]), "short",
                     desc="Since kernel 5.18 this is always 256."), 12, 8)
    return d


def d_mem():
    d = Dashboard("mem", "Memory", "From /proc/meminfo.", "mem")

    def sum_of(*fields):
        expr = " + ".join(f"r.{f}" for f in fields)
        return flux(src("mem", fields), window("mean"), [
            '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")',
            f"  |> map(fn: (r) => ({{r with _value: {expr}}}))",
        ], keep())

    d.add(stat("Total", series("mem", ["total"]), "bytes", graph=False), 4, 4)
    d.add(stat("Used", series("mem", ["used_percent"]), "percent", colored=True,
               steps=warn(80, 90), decimals=1,
               desc="total − free − buffers − cache"), 4, 4)
    d.add(stat("Available", series("mem", ["available"]), "bytes",
               desc="Estimate of memory available for new programs without swapping."), 4, 4)
    d.add(stat("Buffers + cache", sum_of("buffered", "cached"), "bytes"), 4, 4)
    d.add(stat("Dirty", series("mem", ["dirty"]), "bytes"), 4, 4)
    commit = flux(src("mem", ["committed_as", "commit_limit"]), window("mean"), [
        '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")',
        "  |> map(fn: (r) => ({r with _value: r.committed_as / r.commit_limit * 100.0}))",
    ], keep())
    d.add(stat("Committed", commit, "percent", colored=True, steps=warn(90, 100), decimals=0,
               desc="Committed_AS as a share of CommitLimit (RAM + swap under the "
                    "overcommit ratio)."), 4, 4)

    d.add(timeseries("Memory usage", series("mem", ["used", "buffered", "cached", "free"]),
                     "bytes", stack=True,
                     desc="Stacked; adds up to total RAM."), 12, 9)
    d.add(timeseries("Used and available (%)", series("mem", ["used_percent", "available_percent"]),
                     "percent", min=0, max=100), 12, 9)
    d.add(timeseries("Commit", series("mem", ["committed_as", "commit_limit"]), "bytes",
                     overrides=[by_name("commit_limit", custom__lineStyle={"fill": "dash", "dash": [10, 10]},
                                        custom__fillOpacity=0)]), 12, 8)
    d.add(timeseries("Active and inactive", series("mem", ["active", "inactive"]), "bytes"), 12, 8)
    d.add(timeseries("Kernel", series("mem", ["sreclaimable", "sunreclaim", "page_tables", "vmalloc_used"]),
                     "bytes", desc="Slab (reclaimable / unreclaimable), page tables and vmalloc."), 12, 8)
    d.add(timeseries("Dirty and writeback", series("mem", ["dirty", "write_back"]), "bytes"), 12, 8)
    d.add(timeseries("Shared and mapped", series("mem", ["shared", "mapped", "swap_cached"]), "bytes"), 12, 8)
    d.add(timeseries("Huge pages", series("mem", ["huge_pages_total", "huge_pages_free"]), "short"), 12, 8)
    return d


def d_net():
    d = Dashboard("net", "Network interfaces",
                  "Interfaces that are up, except loopback, plus the protocol counters "
                  "from /proc/net/snmp (interface=all).",
                  "net")
    d.filter_var("interface", "Interface", "interface", "net", regex="/^(?!all$)/")
    nic = in_var("interface", "interface")
    name = "${__field.labels.interface}"

    def per_if(field, **kw):
        return series("net", [field], nic, tags=["interface"], **kw)

    d.add(timeseries("Traffic", [per_if("bytes_recv", rate=True, factor="8.0"),
                                 per_if("bytes_sent", rate=True, factor="8.0")],
                     "bps", overrides=in_out(f"{name} in", f"{name} out"),
                     desc="Received above, sent below the axis."), 12, 9)
    d.add(timeseries("Packets", [per_if("packets_recv", rate=True), per_if("packets_sent", rate=True)],
                     "pps", overrides=in_out(f"{name} in", f"{name} out")), 12, 9)
    d.add(timeseries("Errors", [per_if("err_in", rate=True), per_if("err_out", rate=True)],
                     "pps", overrides=in_out(f"{name} in", f"{name} out")), 12, 8)
    d.add(timeseries("Drops", [per_if("drop_in", rate=True), per_if("drop_out", rate=True)],
                     "pps", overrides=in_out(f"{name} in", f"{name} out")), 12, 8)

    fields = ["speed", "bytes_recv", "bytes_sent", "err_in", "err_out", "drop_in", "drop_out"]
    q = flux(src("net", fields, nic, range_=RANGE_END), [
        "  |> last()",
        "  |> toFloat()",
        '  |> keep(columns: ["interface", "_field", "_value"])',
        "  |> group()",
        '  |> pivot(rowKey: ["interface"], columnKey: ["_field"], valueColumn: "_value")',
        '  |> sort(columns: ["interface"])',
    ], imports=("date",))
    d.add(table("Interfaces", q, desc="Counters since boot, at the end of the time range. "
                                      "Speed −1: the driver doesn't report one.",
                overrides=[
                    by_name("interface", displayName="Interface"),
                    by_name("speed", displayName="Speed", unit="Mbits"),
                    by_name("bytes_recv", displayName="Received", unit="bytes"),
                    by_name("bytes_sent", displayName="Sent", unit="bytes"),
                    by_name("err_in", displayName="Errors in"),
                    by_name("err_out", displayName="Errors out"),
                    by_name("drop_in", displayName="Drops in"),
                    by_name("drop_out", displayName="Drops out"),
                ], transformations=[{"id": "organize", "options": {
                    "excludeByName": {},
                    "indexByName": {c: i for i, c in enumerate(["interface"] + fields)},
                    "renameByName": {}}}]), 24, 6)

    d.row("Protocols (all interfaces)", collapsed=True)
    allif = 'r.interface == "all"'

    def proto(title, fields, unit, prefix, rate=True, **kw):
        d.add(timeseries(title, series("net", fields, allif, rate=rate), unit,
                         transformations=[rename_regex(f"{prefix}_(.*)", "$1")], **kw), 12, 8)

    proto("TCP segments", ["tcp_insegs", "tcp_outsegs", "tcp_retranssegs"], "pps", "tcp")
    proto("TCP established", ["tcp_currestab"], "short", "tcp", rate=False)
    proto("TCP connections opened and failed", ["tcp_activeopens", "tcp_passiveopens",
                                                "tcp_attemptfails", "tcp_estabresets"], "ops", "tcp",
          desc="activeopens: outgoing, passiveopens: incoming.")
    proto("TCP errors", ["tcp_inerrs", "tcp_outrsts"], "pps", "tcp")
    proto("UDP datagrams", ["udp_indatagrams", "udp_outdatagrams"], "pps", "udp")
    proto("UDP errors", ["udp_inerrors", "udp_noports", "udp_rcvbuferrors", "udp_sndbuferrors"],
          "pps", "udp")
    proto("ICMP", ["icmp_inmsgs", "icmp_outmsgs", "icmp_inerrors", "icmp_indestunreachs"], "pps", "icmp")
    proto("IP", ["ip_inreceives", "ip_outrequests", "ip_forwdatagrams", "ip_indiscards",
                 "ip_outdiscards", "ip_outnoroutes"], "pps", "ip")
    return d


def d_swap():
    d = Dashboard("swap", "Swap", "", "swap")
    d.add(stat("Total", series("swap", ["total"]), "bytes", graph=False), 6, 4)
    d.add(stat("Used", series("swap", ["used"]), "bytes"), 6, 4)
    d.add(stat("Used %", series("swap", ["used_percent"]), "percent", colored=True,
               steps=warn(50, 80), decimals=1), 6, 4)
    d.add(stat("Free", series("swap", ["free"]), "bytes"), 6, 4)

    d.add(timeseries("Swap usage", series("swap", ["used", "free"]), "bytes", stack=True), 12, 8)
    d.add(timeseries("Swap used (%)", series("swap", ["used_percent"]), "percent", min=0, max=100), 12, 8)
    d.add(timeseries("Swap activity", [series("swap", ["in"], rate=True),
                                       series("swap", ["out"], rate=True)],
                     "Bps", overrides=in_out("swapped in", "swapped out"),
                     desc="Swapped in above, swapped out below the axis."), 24, 8)
    return d


def d_system():
    d = Dashboard("system", "Load and uptime", "", "system")
    d.add(stat("Uptime", series("system", ["uptime"], fn="last"), "dtdurations", graph=False), 4, 4)
    d.add(stat("CPUs", series("system", ["n_cpus"], fn="last"), "none", graph=False), 4, 4)
    d.add(stat("Load 1m", series("system", ["load1"]), "short", decimals=2), 4, 4)
    d.add(stat("Load 5m", series("system", ["load5"]), "short", decimals=2), 4, 4)
    d.add(stat("Load 15m", series("system", ["load15"]), "short", decimals=2), 4, 4)
    d.add(stat("Users", series("system", ["n_users"], fn="last"), "none",
               desc="Logged-in sessions."), 4, 4)

    d.add(timeseries("Load average", [series("system", ["load1", "load5", "load15"]),
                                      series("system", ["n_cpus"], fn="last")],
                     "short", overrides=[by_ref("B", displayName="CPUs", color={"mode": "fixed", "fixedColor": "red"},
                                                custom__lineStyle={"fill": "dash", "dash": [10, 10]},
                                                custom__fillOpacity=0)]), 12, 9)
    per_cpu = flux(src("system", ["load1", "load5", "load15", "n_cpus"]), window("mean"), [
        '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")',
        "  |> map(fn: (r) => ({r with load1: r.load1 / r.n_cpus, load5: r.load5 / r.n_cpus, "
        "load15: r.load15 / r.n_cpus}))",
        '  |> keep(columns: ["_time", "load1", "load5", "load15"])',
    ])
    d.add(timeseries("Load per CPU", per_cpu, "short", decimals=2, threshold_line=True,
                     steps=thresholds(("transparent", None), ("red", 1)),
                     desc="Load average divided by the number of CPUs; above 1 tasks wait for a CPU."),
          12, 9)
    d.add(timeseries("Logged-in users", series("system", ["n_users", "n_unique_users"], fn="max"),
                     "none", transformations=[rename_regex("n_(.*)", "$1")]), 24, 6)
    return d


def d_dns_query():
    d = Dashboard("dns_query", "DNS resolution",
                  "Queries every resolver in `servers` for the NS record of the root zone.",
                  "dns_query")
    server = "${__field.labels.server}"
    d.add(stat("Response time", series("dns_query", ["query_time_ms"], by=["server", "_field"],
                                       tags=["server"]),
               "ms", colored=True, steps=warn(50, 200), decimals=1, display=server), 12, 5)
    ok = flux(src("dns_query", ["result_code"]), [
        '  |> group(columns: ["server"])',
        "  |> map(fn: (r) => ({r with _value: if r._value == 0 then 100.0 else 0.0}))",
        "  |> mean()",
        '  |> keep(columns: ["server", "_value"])',
    ])
    d.add(stat("Successful queries", ok, "percent", graph=False, colored=True, decimals=2,
               steps=thresholds(("red", None), ("orange", 90), ("green", 99.5)), display=server,
               desc="Share of queries in the time range that got an answer."), 12, 5)

    d.add(timeseries("Response time", series("dns_query", ["query_time_ms"], by=["server", "_field"],
                                             tags=["server"]),
                     "ms", display=server, legend_calcs=["mean", "max", "lastNotNull"]), 24, 9)
    result = series("dns_query", ["result_code"], by=["server", "_field"], fn="max", tags=["server"])
    d.add(state_timeline("Result", result, display=server, mappings=value_map([
        (0, "success", "green"), (1, "timeout", "orange"), (2, "error", "red")]),
        desc="Worst result per interval."), 24, 5)

    last = flux(src("dns_query", ["query_time_ms"]), [
        '  |> group(columns: ["server"])',
        '  |> sort(columns: ["_time"])',
        "  |> last()",
        "  |> group()",
        '  |> keep(columns: ["_time", "server", "domain", "record_type", "result", "rcode", "_value"])',
    ])
    d.add(table("Last query", last, overrides=[
        by_name("_time", displayName="Time"),
        by_name("server", displayName="Server"),
        by_name("domain", displayName="Domain"),
        by_name("record_type", displayName="Type"),
        by_name("result", displayName="Result"),
        by_name("rcode", displayName="Rcode"),
        by_name("_value", displayName="Response time", unit="ms", decimals=1),
    ]), 24, 5)
    return d


def d_docker():
    d = Dashboard("docker", "Podman containers",
                  "Read from the Podman socket (Docker-compatible API).",
                  "docker")
    d.filter_var("container", "Container", "container_name", "docker_container_cpu")
    ct = in_var("container_name", "container")
    name = "${__field.labels.container_name}"

    for title, field in (("Running", "n_containers_running"), ("Stopped", "n_containers_stopped"),
                         ("Paused", "n_containers_paused"), ("Images", "n_images")):
        # by _field: one series even if server_version changed in the range
        d.add(stat(title, series("docker", [field], fn="last", by=["_field"]), "none"), 6, 4)

    def at_end(measurement, field, column, where=None, cols=(), factor=None):
        cond = ct if not where else f"{ct} and {where}"
        parts = [src(measurement, [field], cond, range_=RANGE_END), regroup(["container_name"]),
                 ["  |> last()", "  |> group()"]]
        if factor:
            parts.append(scale(factor))
        parts.append([f"  |> keep(columns: {jl(['container_name', *cols, '_value'])})",
                      f'  |> rename(columns: {{_value: "{column}"}})'])
        return flux(*parts, imports=("date",))

    cols = ["container_name", "container_image", "container_version", "container_status",
            "uptime", "cpu", "memory", "memory_percent"]
    d.add(table("Containers", [
        at_end("docker_container_status", "uptime_ns", "uptime",
               cols=["container_image", "container_version", "container_status"], factor="0.000000001"),
        at_end("docker_container_cpu", "usage_percent", "cpu", 'r.cpu == "cpu-total"'),
        at_end("docker_container_mem", "usage", "memory"),
        at_end("docker_container_mem", "usage_percent", "memory_percent"),
    ], desc="Containers seen in the last minute of the time range.", sort_by="Container",
        overrides=[
            by_name("container_name", displayName="Container"),
            by_name("container_image", displayName="Image"),
            by_name("container_version", displayName="Tag"),
            by_name("container_status", displayName="Status"),
            by_name("uptime", displayName="Uptime", unit="dtdurations"),
            by_name("cpu", displayName="CPU", unit="percent", decimals=1),
            by_name("memory", displayName="Memory", unit="bytes"),
            by_name("memory_percent", displayName="Memory % of limit", unit="percent", decimals=1),
        ], transformations=[
            {"id": "merge", "options": {}},
            {"id": "organize", "options": {"excludeByName": {},
                                           "indexByName": {c: i for i, c in enumerate(cols)},
                                           "renameByName": {}}},
        ]), 24, 8)

    def per_ct(measurement, field, where=None, **kw):
        cond = ct if not where else f"{ct} and {where}"
        return series(measurement, [field], cond, by=["container_name", "_field"],
                      tags=["container_name"], **kw)

    d.add(timeseries("CPU", per_ct("docker_container_cpu", "usage_percent", 'r.cpu == "cpu-total"'),
                     "percent", display=name,
                     desc="100 % = one CPU core fully used."), 12, 9)
    d.add(timeseries("Memory", per_ct("docker_container_mem", "usage"), "bytes", display=name), 12, 9)
    net = 'r.network == "total"'
    d.add(timeseries("Network received", per_ct("docker_container_net", "rx_bytes", net, rate=True),
                     "Bps", display=name), 12, 8)
    d.add(timeseries("Network sent", per_ct("docker_container_net", "tx_bytes", net, rate=True),
                     "Bps", display=name), 12, 8)
    blk = 'r.device == "total"'
    d.add(timeseries("Block I/O read", per_ct("docker_container_blkio", "io_service_bytes_recursive_read",
                                              blk, rate=True), "Bps", display=name), 12, 8)
    d.add(timeseries("Block I/O write", per_ct("docker_container_blkio", "io_service_bytes_recursive_write",
                                               blk, rate=True), "Bps", display=name), 12, 8)
    d.add(state_timeline("Health", per_ct("docker_container_health", "health_status", fn="last"),
                         display=name, mappings=value_map([
                             ("healthy", "healthy", "green"), ("starting", "starting", "yellow"),
                             ("unhealthy", "unhealthy", "red"), ("none", "none", "text")]),
                         desc="Only containers with a HEALTHCHECK."), 24, 6)
    return d


def d_linux_cpu():
    d = Dashboard("linux_cpu", "CPU frequency",
                  "cpufreq from sysfs (the plugin's default metrics; thermal throttling "
                  "is not collected). Hosts without cpufreq, such as most VMs, send nothing.",
                  "linux_cpu")
    cpu = "${__field.labels.cpu}"
    khz = "1000.0"  # sysfs reports kHz

    avg = flux(src("linux_cpu", ["scaling_cur_freq"]), regroup(["_field"]), window("mean"),
               scale(khz), keep())
    d.add(stat("Average frequency", avg, "hertz", decimals=2,
               desc="Mean of scaling_cur_freq over all cores."), 6, 4)

    def fixed(field):
        return flux(src("linux_cpu", [field]), ["  |> last()", "  |> group()", "  |> max()"],
                    scale(khz), keep())

    d.add(stat("Hardware minimum", fixed("cpuinfo_min_freq"), "hertz", graph=False, decimals=2), 6, 4)
    d.add(stat("Hardware maximum", fixed("cpuinfo_max_freq"), "hertz", graph=False, decimals=2), 6, 4)
    d.add(stat("Governor maximum", fixed("scaling_max_freq"), "hertz", graph=False, decimals=2,
               desc="Upper limit the cpufreq governor may use (scaling_max_freq)."), 6, 4)

    d.add(timeseries("Frequency per core", series("linux_cpu", ["scaling_cur_freq"], tags=["cpu"],
                                                  factor=khz),
                     "hertz", display=cpu, legend_calcs=["mean", "min", "max"]), 24, 9)
    rel = flux(src("linux_cpu", ["scaling_cur_freq", "cpuinfo_max_freq"]), window("mean"), [
        '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")',
        "  |> map(fn: (r) => ({r with _value: r.scaling_cur_freq / r.cpuinfo_max_freq * 100.0}))",
    ], keep("cpu"))
    d.add(timeseries("Frequency relative to maximum", rel, "percent", min=0, max=100, display=cpu), 12, 8)
    cur = flux(src("linux_cpu", ["scaling_cur_freq"]), ["  |> last()"], scale(khz), keep("_field", "cpu"))
    d.add(bargauge("Current frequency", cur, "hertz", display=cpu, decimals=2,
                   steps=thresholds(("blue", None))), 12, 8)
    return d


def d_linux_sysctl_fs():
    d = Dashboard("linux_sysctl_fs", "Kernel file tables", "From /proc/sys/fs.", "linux_sysctl_fs")

    def one(field, fn="mean"):
        return series("linux_sysctl_fs", [field], fn=fn)

    d.add(stat("Allocated file handles", one("file-nr"), "short"), 4, 4)
    d.add(stat("File handle limit", one("file-max", "last"), "short", graph=False), 4, 4)
    d.add(stat("Inodes", one("inode-nr"), "short", desc="Allocated in-memory inodes."), 4, 4)
    d.add(stat("Free inodes", one("inode-free-nr"), "short"), 4, 4)
    d.add(stat("Dentries", one("dentry-nr"), "short"), 4, 4)
    d.add(stat("AIO requests", one("aio-nr"), "short"), 4, 4)

    def ts(title, fields, desc="", limit=None):
        overrides = []
        if limit:
            overrides = [by_name(limit, custom__lineStyle={"fill": "dash", "dash": [10, 10]},
                                 custom__fillOpacity=0)]
        d.add(timeseries(title, series("linux_sysctl_fs", fields), "short",
                         overrides=overrides, desc=desc), 12, 8)

    ts("File handles", ["file-nr"], "Allocated file handles (first value of file-nr).")
    ts("Inodes", ["inode-nr", "inode-free-nr"])
    ts("Dentries", ["dentry-nr", "dentry-unused-nr"])
    ts("Asynchronous I/O", ["aio-nr", "aio-max-nr"], "Outstanding AIO requests and the limit.",
       limit="aio-max-nr")
    ts("Superblocks", ["super-nr", "super-max"], limit="super-max")
    ts("Disk quota entries", ["dquot-nr", "dquot-max"], limit="dquot-max")
    return d


def d_netstat():
    d = Dashboard("netstat", "Sockets by state", "TCP connections per state and UDP sockets, all addresses.",
                  "netstat")
    for title, field in (("Established", "tcp_established"), ("Listening", "tcp_listen"),
                         ("Time wait", "tcp_time_wait"), ("Close wait", "tcp_close_wait"),
                         ("SYN received", "tcp_syn_recv"), ("UDP sockets", "udp_socket")):
        d.add(stat(title, series("netstat", [field]), "none", decimals=0), 4, 4)

    states = ["tcp_established", "tcp_listen", "tcp_syn_sent", "tcp_syn_recv", "tcp_fin_wait1",
              "tcp_fin_wait2", "tcp_time_wait", "tcp_close", "tcp_close_wait", "tcp_last_ack",
              "tcp_closing"]
    tcp = [rename_regex("tcp_(.*)", "$1")]
    d.add(timeseries("TCP connections by state", series("netstat", states), "none",
                     stack=True, transformations=tcp), 24, 9)
    d.add(timeseries("Established and listening", series("netstat", ["tcp_established", "tcp_listen"]),
                     "none", transformations=tcp), 12, 8)
    d.add(timeseries("Opening", series("netstat", ["tcp_syn_sent", "tcp_syn_recv"]), "none",
                     transformations=tcp,
                     desc="Many syn_recv: clients that don't finish the handshake. "
                          "Many syn_sent: peers that don't answer."), 12, 8)
    d.add(timeseries("Closing", series("netstat", ["tcp_time_wait", "tcp_close_wait", "tcp_fin_wait1",
                                                   "tcp_fin_wait2", "tcp_last_ack", "tcp_closing",
                                                   "tcp_close"]),
                     "none", transformations=tcp,
                     desc="close_wait that keeps growing: a program doesn't close its sockets."), 12, 8)
    d.add(timeseries("UDP sockets", series("netstat", ["udp_socket"]), "none"), 12, 8)
    return d


def d_processes():
    d = Dashboard("processes", "Processes", "Process counts per state from /proc.", "processes")
    for title, field, steps in (("Total", "total", None), ("Running", "running", None),
                                ("Sleeping", "sleeping", None), ("Blocked", "blocked", warn(5, 20)),
                                ("Zombies", "zombies", warn(1, 10)), ("Threads", "total_threads", None)):
        d.add(stat(title, series("processes", [field]), "none", decimals=0,
                   colored=steps is not None, steps=steps), 4, 4)

    states = ["running", "sleeping", "idle", "blocked", "stopped", "zombies", "dead", "paging", "parked"]
    d.add(timeseries("Processes by state", series("processes", states), "none", stack=True,
                     desc="Stacked; adds up to the total."), 12, 9)
    d.add(timeseries("Running and blocked", series("processes", ["running", "blocked"]), "none",
                     desc="Blocked: in uninterruptible sleep, usually waiting for I/O."), 12, 9)
    d.add(timeseries("Processes and threads", series("processes", ["total", "total_threads"]),
                     "none"), 12, 8)
    d.add(timeseries("Zombies and stopped", series("processes", ["zombies", "stopped"]), "none"), 12, 8)
    return d


def d_socketstat():
    d = Dashboard("socketstat", "Socket connections",
                  "One series per socket from `ss` (TCP and UDP, without listening sockets). "
                  "These queries read many series; keep the time range short.",
                  "socketstat", time_from="now-1h")
    d.filter_var("proto", "Protocol", "proto", "socketstat")
    pr = in_var("proto", "proto")

    def count_by(field, tag, where):
        # sockets seen per window: one point per socket and window, then count
        return flux(src("socketstat", [field], where),
                    window("last", time_src="_start"),
                    [f'  |> group(columns: ["{tag}"])', '  |> sort(columns: ["_time"])'],
                    window("count"), keep(tag))

    d.add(stat("TCP sockets", count_by("recv_q", "proto", 'r.proto == "tcp"'), "none"), 8, 4)
    d.add(stat("UDP sockets", count_by("recv_q", "proto", 'r.proto == "udp"'), "none"), 8, 4)
    estab = flux(src("socketstat", ["state"], 'r.proto == "tcp" and r._value == "ESTAB"'),
                 window("last", time_src="_start"),
                 ["  |> map(fn: (r) => ({r with _value: 1}))", '  |> group(columns: ["_field"])',
                  '  |> sort(columns: ["_time"])'], window("count"), keep())
    d.add(stat("Established TCP", estab, "none"), 8, 4)

    d.add(timeseries("Sockets by protocol", count_by("recv_q", "proto", pr), "none",
                     display="${__field.labels.proto}",
                     desc="Sockets seen per interval."), 12, 8)
    by_state = flux(src("socketstat", ["state"], 'r.proto == "tcp"'),
                    window("last", time_src="_start"),
                    ["  |> map(fn: (r) => ({r with state: r._value, _value: 1}))",
                     '  |> group(columns: ["state"])', '  |> sort(columns: ["_time"])'],
                    window("sum"), keep("state"))
    d.add(timeseries("TCP sockets by state", by_state, "none", stack=True,
                     display="${__field.labels.state}"), 12, 8)

    def bytes_by_remote(field):
        return flux(src("socketstat", [field], pr), window("last", time_src="_start"),
                    ["  |> derivative(unit: 1s, nonNegative: true)",
                     '  |> group(columns: ["remote_addr"])', '  |> sort(columns: ["_time"])'],
                    window("sum"), keep("remote_addr"))

    d.add(timeseries("Received by remote address", bytes_by_remote("bytes_received"), "Bps",
                     display="${__field.labels.remote_addr}",
                     desc="bytes_received of all sockets to that address, per second (TCP)."), 12, 9)
    d.add(timeseries("Sent by remote address", bytes_by_remote("bytes_acked"), "Bps",
                     display="${__field.labels.remote_addr}",
                     desc="bytes_acked of all sockets to that address, per second (TCP)."), 12, 9)

    now = flux(src("socketstat", None, pr, range_=RANGE_END), [
        "  |> last()",
        '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")',
        "  |> group()",
        '  |> drop(columns: ["_start", "_stop", "_measurement", "host", "_time"])',
        '  |> sort(columns: ["proto", "local_port", "remote_addr"])',
    ], imports=("date",))
    cols = ["proto", "state", "local_addr", "local_port", "remote_addr", "remote_port",
            "bytes_received", "bytes_acked", "segs_in", "segs_out", "recv_q", "send_q"]
    d.add(table("Sockets", now, desc="Sockets seen in the last minute of the time range.",
                overrides=[
                    by_name("proto", displayName="Proto"),
                    by_name("state", displayName="State"),
                    by_name("local_addr", displayName="Local address"),
                    by_name("local_port", displayName="Local port"),
                    by_name("remote_addr", displayName="Remote address"),
                    by_name("remote_port", displayName="Remote port"),
                    by_name("bytes_received", displayName="Received", unit="bytes"),
                    by_name("bytes_acked", displayName="Sent (acked)", unit="bytes"),
                    by_name("segs_in", displayName="Segments in"),
                    by_name("segs_out", displayName="Segments out"),
                    by_name("recv_q", displayName="Recv-Q"),
                    by_name("send_q", displayName="Send-Q"),
                ], transformations=[{"id": "organize", "options": {
                    "excludeByName": {},
                    "indexByName": {c: i for i, c in enumerate(cols)},
                    "renameByName": {}}}]), 24, 10)
    return d


# systemd active state codes -> severity, so that max() picks the worst
# state of an interval: active 0, reloading 1, activating 2, deactivating 3,
# inactive 4, failed 5
SEVERITY = ("if r._value == 3 then 5 else if r._value == 2 then 4 else if r._value == 5 then 3 "
            "else if r._value == 4 then 2 else r._value")
SEVERITY_MAP = value_map([(0, "active", "green"), (1, "reloading", "blue"),
                          (2, "activating", "yellow"), (3, "deactivating", "orange"),
                          (4, "inactive", "#8e8e8e"), (5, "failed", "red")])


def d_systemd_units():
    d = Dashboard("systemd_units", "systemd services",
                  "Loaded units of type service.", "systemd_units")
    d.filter_var("unit", "Unit", "name", "systemd_units")
    un = in_var("name", "unit")

    def current(where, op="count"):
        return flux(src("systemd_units", ["active_code"], un, range_=RANGE_END),
                    regroup(["name"]), ["  |> last()", "  |> group()"],
                    [f"  |> filter(fn: (r) => {where})"] if where else [],
                    [f"  |> {op}()"], imports=("date",))

    d.add(stat("Units", current(None), "none", graph=False, no_value="0"), 6, 4)
    d.add(stat("Active", current("r._value == 0"), "none", graph=False, no_value="0"), 6, 4)
    d.add(stat("Failed", current("r._value == 3"), "none", graph=False, no_value="0", colored=True,
               steps=thresholds(("green", None), ("red", 1))), 6, 4)
    d.add(stat("Inactive", current("r._value == 2"), "none", graph=False, no_value="0",
               desc="Includes oneshot services between their timer runs."), 6, 4)

    def timeline(select, desc):
        q = "\n".join([
            flux(src("systemd_units", ["active_code"], un), regroup(["name"])),
            "",
            "names = data",
            select,
            '  |> group()',
            '  |> findColumn(fn: (key) => true, column: "name")',
            "",
            "data",
            "  |> filter(fn: (r) => contains(value: r.name, set: names))",
            f"  |> map(fn: (r) => ({{r with _value: {SEVERITY}}}))",
            *window("max"),
            '  |> keep(columns: ["_time", "_value", "name"])',
        ])
        return q.replace('from(bucket: "${bucket}")', 'data = from(bucket: "${bucket}")', 1), desc

    q, desc = timeline("  |> filter(fn: (r) => r._value == 3)\n  |> last()",
                       "Units that were failed at some point in the time range.")
    d.add(state_timeline("Failed units", q, mappings=SEVERITY_MAP, display="${__field.labels.name}",
                         desc=desc, no_value="No failed units"), 24, 6)
    q, desc = timeline("  |> distinct()\n  |> count()\n  |> filter(fn: (r) => r._value > 1)",
                       "Units whose active state changed in the time range; worst state per interval.")
    d.add(state_timeline("Units that changed state", q, mappings=SEVERITY_MAP,
                         display="${__field.labels.name}", desc=desc,
                         no_value="No state changes"), 24, 8)

    by_state = flux(src("systemd_units", ["active_code"], un), window("last", time_src="_start"),
                    ['  |> group(columns: ["active"])', '  |> sort(columns: ["_time"])'],
                    window("count"), keep("active"))
    d.add(timeseries("Units by active state", by_state, "none", display="${__field.labels.active}",
                     desc="Units per active state and interval."), 24, 7)

    table_q = flux(src("systemd_units", ["active_code"], un, range_=RANGE_END), regroup(["name"]), [
        "  |> last()",
        "  |> group()",
        f"  |> map(fn: (r) => ({{r with order: 5 - ({SEVERITY})}}))",
        '  |> sort(columns: ["order", "name"])',
        '  |> keep(columns: ["name", "load", "active", "sub"])',
    ], imports=("date",))
    active_colors = value_map([("active", "active", "green"), ("reloading", "reloading", "blue"),
                               ("activating", "activating", "yellow"),
                               ("deactivating", "deactivating", "orange"),
                               ("inactive", "inactive", "#8e8e8e"), ("failed", "failed", "red")])
    load_colors = value_map([("loaded", "loaded", "text"), ("not-found", "not-found", "orange"),
                             ("bad-setting", "bad-setting", "red"), ("error", "error", "red"),
                             ("masked", "masked", "#8e8e8e")])
    color_text = {"type": "color-text"}
    d.add(table("Units", table_q, desc="State at the end of the time range; failed units first.",
                overrides=[
                    by_name("name", displayName="Unit"),
                    by_name("load", displayName="Load", mappings=load_colors,
                            custom__cellOptions=color_text),
                    by_name("active", displayName="Active", mappings=active_colors,
                            custom__cellOptions=color_text),
                    by_name("sub", displayName="Sub"),
                ]), 24, 10)

    d.row("Details")
    details = ("Only sent with details = true (pillar telegraf:agent:input:systemd_units, "
               "rendered by salt/telegraf/files/local/input/systemd_units.conf).")

    def top(field, select, fn):
        q = "\n".join([
            flux(src("systemd_units", [field], un), regroup(["name"])),
            "",
            "names = data",
            select,
            '  |> group()',
            '  |> findColumn(fn: (key) => true, column: "name")',
            "",
            "data",
            "  |> filter(fn: (r) => contains(value: r.name, set: names))",
            *window(fn),
            '  |> keep(columns: ["_time", "_value", "name"])',
        ])
        return q.replace('from(bucket: "${bucket}")', 'data = from(bucket: "${bucket}")', 1)

    d.add(timeseries("Restarts", top("restarts", "  |> max()\n  |> filter(fn: (r) => r._value > 0)", "max"),
                     "none", display="${__field.labels.name}",
                     desc="Units restarted by systemd (Restart=) at least once. " + details), 12, 8)
    d.add(timeseries("Memory (top 10)", top("mem_current", "  |> mean()\n  |> group()\n  |> top(n: 10)", "mean"),
                     "bytes", display="${__field.labels.name}",
                     desc="The 10 units with the highest average memory. " + details), 12, 8)
    return d


DASHBOARDS = [d_cpu, d_disk, d_diskio, d_kernel, d_mem, d_net, d_swap, d_system,
              d_dns_query, d_docker, d_linux_cpu, d_linux_sysctl_fs, d_netstat,
              d_processes, d_socketstat, d_systemd_units]


def main():
    for build in DASHBOARDS:
        d = build()
        path = OUT_DIR / f"telegraf-{d.name}.json"
        path.write_text(json.dumps(d.render(), indent=2, ensure_ascii=False) + "\n")
        print(path.relative_to(OUT_DIR.parent))


if __name__ == "__main__":
    main()
