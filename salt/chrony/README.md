# chrony

Installs [chrony](https://chrony-project.org/), writes
`/etc/chrony/chrony.conf` from pillar and keeps the `chrony` service running
and enabled.

Without any pillar the file matches Debian's stock `chrony.conf`: the
`2.debian.pool.ntp.org` pool, DHCP-provided servers from `/run/chrony-dhcp`,
`/etc/chrony/sources.d`, `rtcsync`, `makestep 1 3` and so on (see
`defaults.yaml`).

On Debian, chrony and `systemd-timesyncd` both provide `time-daemon` and
conflict with each other: **installing chrony removes systemd-timesyncd**.
A `test=True` run shows only the chrony install, not that removal.

## Files

| File | Purpose |
|---|---|
| `init.sls` | package, `chrony.conf`, service |
| `map.jinja` | merges `defaults.yaml` with the `chrony` pillar, validates it and builds the lines of `chrony.conf` |
| `defaults.yaml` | defaults for every key |
| `pillar.example` | commented example of every key, also the test pillar |

## What a run does

1. `chrony_package` installs `pkg`.
2. `chrony_config` writes `config` (`root:root 0644`). Before the live
   file is replaced, `chronyd -p -f <new file>` parses it, together with
   whatever `confdir` and `include` pull in. A syntax error fails the state
   and the old file stays. The candidate file is written to the directory
   of `config` rather than `/tmp`, because Debian's AppArmor profile for
   chronyd denies it everything outside its own directories, even as root.
3. `chrony_service` keeps `service` running and enabled, and restarts it
   when the file changed (chronyd cannot reload `chrony.conf`).

Bad pillar data stops the render with an error that starts with `chrony:`.
So does a config without any time source left (no pool, server, peer,
`refclock` or `sourcedir`), because chrony would run without complaint
and let the clock drift.

## Pillar

`pillar/top.sls` loads `pillar/chrony/common.sls`, then
`pillar/chrony/<short name>.sls`. Pillar files are merged deeply, so a host
file can add or drop single sources and options. Lists (e.g. `allow`) are
replaced, not merged.

All keys live under `chrony:`. See `pillar.example` for a full example.

| Key | Default | Meaning |
|---|---|---|
| `pkg` | `chrony` | package to install |
| `service` | `chrony` | systemd service |
| `config` | `/etc/chrony/chrony.conf` | the file to write |
| `pools` | `{2.debian.pool.ntp.org: [iburst]}` | `pool` lines, `<host>: <options>` |
| `servers` | `{}` | `server` lines, `<host>: <options>` |
| `peers` | `{}` | `peer` lines, `<host>: <options>` |
| `options` | Debian's stock settings | every other directive, `<directive>: <value>` |

### Sources

`pools`, `servers` and `peers` map a host name or address to its options
(see `chrony.conf(5)`, `server` directive):

```yaml
chrony:
  pools:
    2.debian.pool.ntp.org: false            # drop the default pool
  servers:
    ptbtime1.ptb.de: [iburst, nts]          # a list ...
    ptbtime2.ptb.de: iburst nts             # ... or one string
    192.168.23.254: null                    # no options
```

| Value | Result |
|---|---|
| list | the items joined with spaces: `server ptbtime1.ptb.de iburst nts` |
| string | used as is |
| `null`, `[]`, `true` | the host alone: `server 192.168.23.254` |
| `false` | no line, e.g. to drop a source the defaults or `common.sls` set |

Lines are written as all pools, then all servers, then all peers, each group
sorted by host. Quote a host that YAML would read as a number.

### Options

Everything else in `chrony.conf` goes under `options`, keyed by directive
name:

| Value | Result |
|---|---|
| `true` | the directive alone: `rtcsync` |
| string or number | one line: `makestep 1 3` |
| list | one line per item: `refclock …`, `allow 192.168.23.0/24`, … |
| `false`, `null` | no line, e.g. to drop one of the defaults |

`confdir` and `include` are written first, as in Debian's stock file, so the
files they pull in can be overridden by this one. All other directives
follow, sorted by name. `pool`, `server` and `peer` are not accepted here:
use the keys above.

### Serving time to the LAN

chrony serves nobody until an `allow` line exists. A host that should answer
NTP requests from the mgmt network gets, in `pillar/chrony/<host>.sls`:

```yaml
chrony:
  options:
    allow:
      - 192.168.23.0/24
    # keep answering at stratum 10 when every upstream source is lost
    local: stratum 10 orphan
```

The other hosts can then point at it with `servers: {<host>: [iburst]}`.

## Checking a host

```bash
chronyc -n sources -v     # sources and which one is selected (*)
chronyc tracking          # offset, stratum, leap status
chronyc -N authdata       # NTS: KeyID / NTS state per source
chronyc clients           # hosts that asked this one for time (with allow)
```
