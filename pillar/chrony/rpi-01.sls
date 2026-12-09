{#- Time server for the home networks, like rpi-02: keep chrony/rpi-01.sls
    and chrony/rpi-02.sls the same. See chrony/common.sls.

    No `local` (orphan mode) on purpose: a Pi without an RTC boots with the
    clock it had at shutdown, and with `local` it would serve that stale
    time to the fleet while the internet is still down. Without it, an
    unsynchronised Pi tells its clients so, and they ignore it. -#}
{%- from 'ipam.jinja' import ip %}
{%- import_yaml 'ipam.yaml' as ipam %}
chrony:
  # upstream: the Debian pool, not the Pis from chrony/common.sls
  pools:
    2.debian.pool.ntp.org: false
    de.pool.ntp.org: [iburst, maxsources 4]
  servers:
    {{ ip('hosts:rpi-01:mgmt:ipv4') }}: false
    {{ ip('hosts:rpi-02:mgmt:ipv4') }}: false
  options:
    # answer NTP requests (UDP 123) from every subnet in ipam.yaml's
    # networks: mgmt, iot and surfer, IPv4 and IPv6. A network added there
    # is allowed after the next highstate. Clients on a network this Pi has
    # no interface on reach it only if the router forwards NTP to it.
    allow:
{%- for net, families in ipam.networks.items() %}
{%- for family in ['ipv4', 'ipv6'] if family in families %}
      - '{{ ip('networks:' ~ net ~ ':' ~ family ~ ':subnet') }}'
{%- endfor %}
{%- endfor %}
