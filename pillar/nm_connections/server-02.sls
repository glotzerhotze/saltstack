# NetworkManager profiles for server-02 (nm_connections formula)
# Addresses: pillar/ipam.yaml
{%- from 'ipam.jinja' import ip, ips, cidr %}

nm_connections:
  purge: true

  connections:

    # Management LAN - the interface Salt talks over, so never set activate
    # here. Same profile, UUID included, as the one
    # scripts/netboot.xyz/assets/scripts/network.sh writes at install time.
    schnorchel-mgmt:
      settings:
        connection.type: ethernet
        connection.uuid: c1c77320-1ecf-36e7-8d1f-eeac1c1a8b96
        connection.interface-name: enp3s0
        connection.autoconnect: true
        connection.autoconnect-priority: 100
        ipv4.method: manual
        ipv4.address1: {{ cidr('server-02', 'mgmt') }}
        ipv4.gateway: {{ ip('networks:mgmt:ipv4:gateway') }}
        ipv4.dns: {{ ips('dns') }}
        ipv4.dns-search: [mgmt.gz.klessen.cloud]
        ipv4.ignore-auto-dns: true
        ipv4.may-fail: false
        ipv6.method: auto
        ipv6.addr-gen-mode: default

    # macvlan shim so the host can reach containers on the macvlan network
    macvlan-shim:
      settings:
        connection.type: macvlan
        connection.uuid: 8c423272-6e8b-3528-ba1d-5c42f49a7ecc
        connection.interface-name: macvlan-shim
        macvlan.mode: 2              # 2 = bridge
        macvlan.parent: enp3s0
        ipv4.method: manual
        ipv4.address1: {{ ip('hosts:server-02:shim:ipv4') }}/32
        ipv4.route1: {{ ip('hosts:server-02:apps:musicbrainz:ipv4') }}/32       # musicbrainz
        ipv6.method: auto
        ipv6.addr-gen-mode: default
        ipv6.ip6-privacy: 0
