{#- chrony on every minion, see salt/chrony/README.md.

    rpi-01 and rpi-02 are the time servers of the home networks: they sync
    from the Debian pool and answer NTP requests from every network in
    ipam.yaml (chrony/rpi-01.sls, chrony/rpi-02.sls). Every other minion
    syncs from both of them over mgmt, by address so time doesn't depend
    on DNS (the Pi-holes run on the Pis).
    Servers handed out by DHCP (/run/chrony-dhcp) are still used. -#}
{%- from 'ipam.jinja' import ip %}
chrony:
  pools:
    2.debian.pool.ntp.org: false
  servers:
    {{ ip('hosts:rpi-01:mgmt:ipv4') }}: [iburst]
    {{ ip('hosts:rpi-02:mgmt:ipv4') }}: [iburst]
