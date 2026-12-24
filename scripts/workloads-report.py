#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTML report of every machine in the fleet and the workloads it runs.

    scripts/workloads-report.py                  # -> report/workloads.html
    scripts/workloads-report.py -o /tmp/fleet.html

The machines are the hosts in pillar/ipam.yaml. For each one the script
renders that host's real pillar (pillar/top.sls) with a local salt-call, as
scripts/test.sh renders states, and reads:

- quadlets       apps, their containers, images and pinned tags
- acme_sh        certificate names. A certificate's files or reload_cmd
                 name the podman volume it goes into, which ties it to the
                 app owning that volume; its name becomes the app's https URL
- samba, restic, telegraf
                 services that run on the host itself

Addresses in pillar/ipam.yaml that no rendered app uses are listed as
reserved (an app that is commented out, like a disabled one). Notes on
Renovate come from renovate.json and the comments in pillar/quadlets/.

1Password is never read: a stub onepassword module returns "stub" for every
secret during the render, and the report shows only images, addresses,
names and paths, never other pillar values.

What a workload offers in a browser (a path, a port, an API) is not in the
pillar. It comes from IMAGES below, keyed by image repository. An image
missing there is still listed, with a warning on stderr: add an entry for
every new image.

Versions are the tags pinned in the repo, not what runs on the hosts.
Needs salt-call on PATH, at /opt/salt/salt-call, or in $SALT_CALL. The page
layout is scripts/workloads-report.html.
"""

import argparse
import concurrent.futures as cf
import datetime
import fnmatch
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = Path(__file__).resolve().with_suffix(".html")
DEFAULT_OUT = ROOT / "report" / "workloads.html"
VOLUMES = "/var/lib/containers/storage/volumes/"
# Hosts named like this render with productname "Raspberry Pi", which is
# what the pillar branches on, and are labelled as such in the report.
RPI_PREFIX = "rpi-"

# What each image offers, keyed by repository (no registry, no tag).
#   name    label of its web UI on the board
#   ui      web UI: a path behind the app's certificate name, or a URL
#           with {ip} for an app without a certificate
#   api     like ui, for an API without a UI (a link, but not on the board)
#   links   more (label, URL with {ip}) pairs, not on the board
#   access  how else to reach it
#   note    shown under the image
#   master  the Salt master
#   helper  a supporting container, never the app's main one
IMAGES = {
    "glotzerhotze/docker-salt-master": dict(name="SaltGUI", ui="/", access="Salt on 4505/4506", master=True),
    "glotzerhotze/ansible-controller": dict(access="No web UI: podman exec on the host"),
    "pihole/pihole": dict(name="Pi-hole", ui="/admin/", access="DNS on port 53"),
    "klutchell/unbound": dict(access="DNS on port 5335, no web UI"),
    "netbootxyz/netbootxyz": dict(name="netboot.xyz", ui="http://{ip}:3000/",
                                  links=[("Asset mirror", "http://{ip}/")], access="TFTP on 69/udp"),
    "grafana/grafana": dict(name="Grafana", ui="/"),
    "grafana/grafana-dev": dict(name="Grafana", ui="/", note="nightly build"),
    "paperless-ngx/paperless-ngx": dict(name="Paperless-ngx", ui="/"),
    "library/influxdb": dict(name="InfluxDB", ui="/"),
    "immich-app/immich-server": dict(name="Immich", ui="/"),
    "navidrome/navidrome": dict(name="Navidrome", ui="/", access="Subsonic API for music apps at the same URL"),
    "netboxcommunity/netbox": dict(name="NetBox", ui="/"),
    "metabrainz/musicbrainz-docker-musicbrainz": dict(name="MusicBrainz", ui="http://{ip}/",
                                                      access="Web server also on port 5000"),
    "metabrainz/musicbrainz-docker-db": dict(helper=True),
    "metabrainz/mb-solr": dict(helper=True),
    "musicbrainz-indexer": dict(helper=True, note="built on the host"),
    "library/postgres": dict(helper=True),
    "library/registry": dict(api="/v2/_catalog"),
    "1password/connect-api": dict(api="/v1/vaults", access="REST API for op and the SDKs, with a token"),
    "1password/connect-sync": dict(helper=True),
    "library/haproxy": dict(helper=True),
    "library/redis": dict(helper=True),
    "valkey/valkey": dict(helper=True),
    "gotenberg/gotenberg": dict(helper=True),
    "apache/tika": dict(helper=True),
    "immich-app/immich-machine-learning": dict(helper=True),
    "immich-app/postgres": dict(helper=True),
}

STUB = '''"""Stand-in for modules/modules/onepassword.py while
scripts/workloads-report.py renders pillar: never reads 1Password."""


def read(reference):
    return "stub"


def get(vault, item, field="password", section=None):
    return "stub"


def item(vault, item):
    return {}
'''


def warn(msg):
    print(f"workloads-report: {msg}", file=sys.stderr)


# --------------------------------------------------------------------------
# Rendering with salt-call
# --------------------------------------------------------------------------

class Salt:
    def __init__(self, work, salt_call):
        self.work, self.salt_call = work, salt_call
        mods = work / "ext" / "modules"
        mods.mkdir(parents=True)
        (mods / "onepassword.py").write_text(STUB)
        (work / "empty").mkdir()
        # the grains scripts/test.sh renders with: Debian trixie
        self.grains = [line for line in (ROOT / "test/grains/default.yaml").read_text().splitlines()
                       if line.strip() and not line.lstrip().startswith("#")
                       and not line.startswith("productname:")]

    def call(self, name, minion_id, fun, *args, pillar=True):
        d = self.work / name
        d.mkdir()
        product = "Raspberry Pi" if minion_id.startswith(RPI_PREFIX) else "Generic PC"
        conf = [
            f"id: {minion_id}", "file_client: local", f"root_dir: '{d}'",
            f"log_file: '{d}/minion.log'", "log_level_logfile: warning",
            f"user: '{getpass.getuser()}'",
            "pillar_roots:", "  base:", f"    - '{ROOT / 'pillar' if pillar else self.work / 'empty'}'",
            "module_dirs:", f"  - '{self.work / 'ext'}'",
            "grains:", *("  " + line for line in self.grains), f"  productname: {product}",
        ]
        (d / "minion").write_text("\n".join(conf) + "\n")
        p = subprocess.run([self.salt_call, "--local", f"--config-dir={d}", "--log-level=error",
                            "--out=json", fun, *args], capture_output=True, text=True)
        try:
            out = json.loads(p.stdout)["local"]
        except (ValueError, KeyError, TypeError):
            sys.exit(f"workloads-report: salt-call {fun} for {minion_id} failed:\n{p.stdout}{p.stderr}")
        if p.returncode or (isinstance(out, dict) and out.get("_errors")):
            errors = out.get("_errors") if isinstance(out, dict) else out
            sys.exit(f"workloads-report: salt-call {fun} for {minion_id} failed:\n"
                     + "\n".join(map(str, errors if isinstance(errors, list) else [errors])))
        return out


def collect(salt_call, jobs):
    with tempfile.TemporaryDirectory(prefix="workloads-report.") as tmp, \
            cf.ThreadPoolExecutor(max_workers=jobs) as pool:
        salt = Salt(Path(tmp), salt_call)
        render = lambda name, path: pool.submit(salt.call, name, "report", "slsutil.renderer",
                                                f"path={path}", pillar=False)
        ipam_f = render("ipam", ROOT / "pillar/ipam.yaml")
        defaults_f = {f: render(f"defaults-{f}", ROOT / "salt" / f / "defaults.yaml")
                      for f in ("restic", "acme_sh")}
        ipam = ipam_f.result()
        # pillar.raw: the pillar salt-call compiled at start, as is. pillar.items
        # renders it a second time and, on Salt 3008, printed images as
        # "**********".
        pillar_f = {h: pool.submit(salt.call, f"pillar-{h}", h, "pillar.raw") for h in ipam["hosts"]}
        return (ipam, {f: x.result().get(f, {}) for f, x in defaults_f.items()},
                {h: x.result() for h, x in pillar_f.items()})


# --------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------

def parse_image(ref):
    """docker.io/library/haproxy:3.4.8 -> registry, repo, tag, digest."""
    ref, _, digest = str(ref).partition("@")
    first, _, rest = ref.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        registry, path = first, rest
    else:
        registry, path = "docker.io", ref
    if ":" in path.rsplit("/", 1)[-1]:
        path, _, tag = path.rpartition(":")
    else:
        tag = "latest"
    if registry == "docker.io" and "/" not in path:
        path = "library/" + path
    return dict(registry=registry, repo=path, tag=tag, digest=bool(digest))


def quadlets_role(host):
    """The 'Quadlets on <host>: ...' sentence at the top of its pillar file."""
    f = ROOT / "pillar/quadlets" / f"{host}.sls"
    if not f.exists():
        return ""
    words = []
    for line in f.read_text().splitlines():
        text = line.lstrip("#").strip()
        if not line.startswith("#") or (words and (not text or re.match(r"\w+: ", text))):
            if words:
                break
            continue
        if words or text.startswith(f"Quadlets on {host}:"):
            words.append(text)
    role = re.sub(rf"^Quadlets on {re.escape(host)}:\s*", "", " ".join(words))
    return role[:1].upper() + role[1:]


def cert_volumes(pillar):
    """volume name -> certificate names written into it."""
    out = defaultdict(list)
    for name, cfg in ((pillar.get("acme_sh") or {}).get("certificates") or {}).items():
        if (cfg or {}).get("absent"):
            continue
        for vol in sorted(set(re.findall(re.escape(VOLUMES) + r"([^/\"'\s]+)/", json.dumps(cfg)))):
            out[vol].append(name)
    return out


def build_app(host, key, app, defaults, certs):
    state = "absent" if app.get("absent") else "stopped" if app.get("running") is False else "running"
    ip = app.get("ip") or ""
    containers = []
    for cname, c in (app.get("containers") or {}).items():
        img = parse_image(c.get("image", ""))
        entry = IMAGES.get(img["repo"])
        if entry is None:
            warn(f"{host}: {key}: no entry for image {img['repo']} in IMAGES; listed without access details")
        notes = [n for n in ((entry or {}).get("note"), "pinned by digest" if img["digest"] else None) if n]
        containers.append(dict(name=cname, **img, note=", ".join(notes), entry=entry or {},
                               auto_update=c.get("auto_update", defaults.get("auto_update"))))
    main = (next((c for c in containers if c["name"] == key), None)
            or next((c for c in containers if c["entry"] and not c["entry"].get("helper")), None)
            or (containers[0] if containers else dict(entry={})))
    entry = main["entry"]
    names = sorted({n for vkey, v in (app.get("volumes") or {}).items()
                    for n in certs.get((v or {}).get("volume_name") or f"{key}-{vkey}", [])})
    urls = []
    for cert in names:
        if entry.get("api"):
            urls.append(dict(h=f"https://{cert}{entry['api']}", ui=False))
        else:
            path = entry.get("ui", "/")
            urls.append(dict(t=entry.get("name", key), h=f"https://{cert}{path if path.startswith('/') else '/'}", ui=True))
    if not names and entry.get("ui", "").startswith("http"):
        urls.append(dict(t=entry.get("name", key), h=entry["ui"].format(ip=ip), ui=True))
    for label, url in entry.get("links", []):
        urls.append(dict(label=label, h=url.format(ip=ip), ui=False))
    return dict(key=key, name=key, desc=app.get("description", ""), ip=ip, ip6=app.get("ip6", ""),
                state=state, urls=urls, plain=entry.get("access", ""), master=bool(entry.get("master")),
                containers=containers)


def one_or_each(values):
    """{host: text} -> the text if all hosts agree, else 'host: text; ...'."""
    if len(set(values.values())) == 1:
        return next(iter(values.values()))
    return "; ".join(f"{h}: {v}" for h, v in values.items())


def build(ipam, defaults, pillars):
    machines, fleet_on = [], defaultdict(dict)
    for host, hdata in ipam["hosts"].items():
        p = pillars[host]
        q = p.get("quadlets") or {}
        certs = cert_volumes(p)
        apps = [build_app(host, k, a or {}, q.get("container_defaults") or {}, certs)
                for k, a in (q.get("apps") or {}).items()]
        used = {a["key"] for a in apps}
        for key, addr in (hdata.get("apps") or {}).items():
            if key not in used:
                apps.append(dict(key=key, name=key, desc="", ip=addr.get("ipv4", ""), ip6=addr.get("ipv6", ""),
                                 state="reserved", urls=[], containers=[], master=False,
                                 plain="In pillar/ipam.yaml, not in the rendered pillar"))
        host_ip = (hdata.get("mgmt") or {}).get("ipv4", "")
        restic = p.get("restic") or {}
        restic_version = str(restic.get("version") or defaults["restic"].get("version", "?"))
        shares = [s for s in (((p.get("samba") or {}).get("conf") or {}).get("sections") or {}) if s != "global"]
        if "samba" in p:
            apps.append(dict(key="samba", name="Samba", host=True, state="running", ip=host_ip, ip6="",
                             desc="Shares " + ", ".join(shares) if shares else "", urls=[],
                             plain=f"SMB: smb://{host_ip}", master=False,
                             containers=[dict(name="samba", registry="", repo="Debian package", tag="", note="")]))
        if "server" in restic:
            apps.append(dict(key="restic-server", name="Restic repository", host=True, state="running",
                             ip=host_ip, ip6="", urls=[], master=False, plain="SFTP over SSH",
                             desc=f"Backup target, repositories in {restic.get('repo_base', '?')}",
                             containers=[dict(name="restic", registry="github.com", repo="restic/restic",
                                              tag=restic_version, note="")]))
        if "client" in restic:
            cl, sched = restic["client"], restic["client"].get("schedule") or {}
            keep = ", ".join(f"{k} {v}" for k, v in ((cl.get("forget") or {}).get("keep") or {}).items())
            fleet_on["restic client"][host] = (restic_version, (
                f"Backs up {', '.join(cl.get('paths') or [])} to {(cl.get('sftp') or {}).get('host', '?')} "
                f"over SFTP at `{sched.get('on_calendar', '?')}` (up to {sched.get('randomized_delay', '0s')} later)"
                + (f"; keeps {keep}." if keep else ".")))
        if "telegraf" in p:
            t = p["telegraf"]
            out = ((t.get("agent") or {}).get("output") or {}).get("influxdb_v2") or {}
            repo = re.search(r"https?://\S+", str((t.get("repo") or {}).get("name", "")))
            fleet_on["telegraf"][host] = (str(t.get("version") or "not pinned"), (
                f"Sends metrics every {(t.get('agent') or {}).get('interval', '?')} to "
                f"{', '.join(out.get('urls') or ['?'])}, bucket {out.get('bucket', '?')}"
                + (f"; package from {repo.group(0)}." if repo else ".")))
        if "acme_sh" in p:
            a = p["acme_sh"]
            prov = (((a.get("cert_defaults") or {}).get("challenge") or {}).get("provider", "?"))
            fleet_on["acme.sh"][host] = (str(a.get("version") or defaults["acme_sh"].get("version", "?")), (
                f"Let's Encrypt certificates over DNS (`{prov}`), renewed by "
                f"{(a.get('renewal') or {}).get('method', '?')}; restarts the service that serves each one."))
        machines.append(dict(id=host, ip=host_ip, kind="Raspberry Pi" if host.startswith(RPI_PREFIX) else "",
                             role=quadlets_role(host), apps=apps, network=q.get("network") or {}))

    hosts = list(ipam["hosts"])
    master = next(((m["id"], a["ip"]) for m in machines for a in m["apps"] if a.get("master")), None)
    fleet = []
    for name, per_host in fleet_on.items():
        only = "" if len(per_host) == len(hosts) else f" Only on {', '.join(per_host)}."
        fleet.append(dict(name=name, version=one_or_each({h: v for h, (v, _) in per_host.items()}),
                          desc=one_or_each({h: d for h, (_, d) in per_host.items()}) + only))
    if master:
        fleet.append(dict(name="salt-minion", version="not pinned in the repo",
                          desc=f"Applies the highstate from the Salt master on {master[0]}, "
                               f"which listens on 4505/4506 at {master[1]}."))
    net = next((m["network"] for m in machines if m["network"]), {})
    subnets = net.get("subnet") or []
    fleet_text = ("Apps run as rootful Podman quadlets on one shared macvlan network "
                  f"({' and '.join(subnets if isinstance(subnets, list) else [subnets])}), "
                  "each with its own address and MAC." if net else "")
    return machines, fleet, fleet_text


def notes_for(machines):
    notes = []
    running = [(m, a) for m in machines for a in m["apps"] if a["state"] == "running" and not a.get("host")]

    tags = defaultdict(lambda: defaultdict(set))
    for m, a in running:
        for c in a["containers"]:
            tags[c["repo"]][c["tag"]].add(m["id"])
    for repo, by_tag in sorted(tags.items()):
        if len(by_tag) > 1:
            notes.append(f"`{repo}` runs under {len(by_tag)} tags: "
                         + "; ".join(f"`{t}` on {', '.join(sorted(h))}" for t, h in sorted(by_tag.items())) + ".")

    auto = []
    for m in machines:
        cs = [(a, c) for a in m["apps"] if a["state"] == "running" and not a.get("host") for c in a["containers"]]
        on = [f"{a['key']}/{c['name']}" for a, c in cs if c.get("auto_update")]
        if on:
            auto.append(f"{m['id']} ({'every container' if len(on) == len(cs) else ', '.join(on)})")
    if auto:
        notes.append("podman auto-update runs on " + "; ".join(auto) + ". It only pulls rebuilds of the pinned "
                     "tag, never a newer version; a changed tag is pulled and restarted on the next highstate.")

    refs = sorted({f"{c['registry']}/{c['repo']}" for _, a in running for c in a["containers"]})
    rules = json.loads((ROOT / "renovate.json").read_text()).get("packageRules", [])
    for rule in rules:
        pats = [p.replace("**", "*") for p in rule.get("matchPackageNames", [])]
        hit = [r for r in refs if any(fnmatch.fnmatchcase(r, p) for p in pats)]
        if not hit:
            continue
        what = ", ".join(f"`{r}`" for r in hit)
        why = rule.get("description", "").rstrip(".")
        if rule.get("enabled") is False:
            kinds = " and ".join(rule.get("matchUpdateTypes", []))
            notes.append(f"Renovate does not update {what}{f' to new {kinds} versions' if kinds else ''}: {why}.")
        elif rule.get("allowedVersions"):
            notes.append(f"Renovate keeps {what} at `{rule['allowedVersions']}`: {why}.")

    for f in sorted((ROOT / "pillar/quadlets").glob("*.sls")):
        lines = f.read_text().splitlines()
        for i, line in enumerate(lines):
            m = re.match(r"\{%-?\s*set\s+(\w+_version)\s*=", line)
            if m and not (i and "renovate:" in lines[i - 1]):
                notes.append(f"`{m.group(1)}` in pillar/quadlets/{f.name} has no renovate comment above it, "
                             "so Renovate never updates it.")

    reserved = [f"`{a['key']}` on {m['id']} ({a['ip']})" for m in machines for a in m["apps"]
                if a["state"] == "reserved"]
    if reserved:
        notes.append("Reserved in pillar/ipam.yaml but not in the rendered pillar (disabled or not set up yet): "
                     + ", ".join(reserved) + ".")
    return notes


def git(*args):
    p = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else ""


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("-o", "--output", type=Path, default=DEFAULT_OUT,
                    help=f"HTML file to write (default: {DEFAULT_OUT.relative_to(ROOT)})")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 2, help="parallel salt-call runs")
    args = ap.parse_args()

    salt_call = os.environ.get("SALT_CALL") or shutil.which("salt-call") or "/opt/salt/salt-call"
    if not os.access(salt_call, os.X_OK):
        sys.exit("workloads-report: salt-call not found, set SALT_CALL")

    ipam, defaults, pillars = collect(salt_call, max(args.jobs, 1))
    machines, fleet, fleet_text = build(ipam, defaults, pillars)
    notes = notes_for(machines)
    for m in machines:
        m.pop("network", None)
        for a in m["apps"]:
            for c in a["containers"]:
                c.pop("entry", None)
                c.pop("auto_update", None)

    when = git("log", "-1", "--format=%cs")
    data = dict(
        generated=dict(
            commit=git("rev-parse", "--short", "HEAD") or "unknown",
            date=datetime.date.fromisoformat(when).strftime("%-d %b %Y") if when else "unknown date",
            dirty=bool(git("status", "--porcelain", "--", "pillar", "renovate.json")),
            generated=datetime.date.today().strftime("%-d %b %Y"),
        ),
        machines=machines, fleet=fleet, fleetText=fleet_text, notes=notes,
    )
    # "<" escaped, so no value can close the <script> element
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    html = TEMPLATE.read_text()
    slot = "const DATA = __DATA__;"
    if html.count(slot) != 1:
        sys.exit(f"workloads-report: {TEMPLATE.name} must contain '{slot}' exactly once")
    html = html.replace(slot, f"const DATA = {payload};")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(html)

    apps = [a for m in machines for a in m["apps"] if a["state"] == "running" and not a.get("host")]
    uis = sum(u["ui"] for a in apps for u in a["urls"])
    print(f"wrote {args.output}: {len(machines)} machines, {len(apps)} apps running, "
          f"{sum(len(a['containers']) for a in apps)} containers, {uis} web UIs, {len(notes)} notes")


if __name__ == "__main__":
    main()
