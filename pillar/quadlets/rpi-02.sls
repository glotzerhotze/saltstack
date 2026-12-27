# -*- coding: utf-8 -*-
# vim: ft=yaml
#
# Quadlets on rpi-02: Pi-hole, Unbound, netboot.xyz, Grafana, 1Password
# Connect and the Ansible control node on the shared macvlan network. NetBox
# is defined but disabled.
# Schema: salt/quadlets/README.md
# Addresses: pillar/ipam.yaml
{%- from 'ipam.jinja' import ip, mac %}
{#- Image tags, pinned to specific versions. Renovate (renovate.json) opens a
    pull request when a newer one is out; the renovate: comment above each
    variable names the image its tag belongs to. A
    changed tag is pulled and its containers restarted on the next highstate;
    raise a version here to upgrade. podman auto-update
    (container_defaults: auto_update: registry) only looks for a newer image
    under the same tag, so it only picks up rebuilds of the pinned version. #}
{#- same version as on rpi-01 #}
{#- renovate: depName=docker.io/pihole/pihole #}
{%- set pihole_version = '2026.11.0' %}
{#- renovate: depName=docker.io/klutchell/unbound #}
{%- set unbound_version = 'v1.26.3' %}
{#- renovate: depName=ghcr.io/netbootxyz/netbootxyz #}
{%- set netbootxyz_version = '0.7.6-nbxyz29' %}
{#- grafana: a nightly build from grafana-dev (what grafana:main pointed to).
    For a stable version switch the image to docker.io/grafana/grafana with
    a release tag. #}
{#- renovate: depName=docker.io/grafana/grafana-dev #}
{%- set grafana_version = '13.1.0-25957875840' %}
{#- renovate: depName=docker.io/library/haproxy #}
{%- set haproxy_version = '3.5.0' %}
{#- ansible-controller: pin a version tag you have validated #}
{#- renovate: depName=hub.klessen.cloud/glotzerhotze/ansible-controller #}
{%- set ansible_controller_version = '2.22.0-1' %}
{#- op-connect: connect-sync uses the same tag as connect-api; 1Password
    releases both together. #}
{#- renovate: depName=docker.io/1password/connect-api #}
{%- set op_connect_version = '1.8.5' %}
{#- netbox is disabled below. Its pod follows the docker-compose.yml of
    netbox-docker (release 5.1.2, postgres 18 and valkey 9.1); compare
    postgres and valkey with the compose file of the matching netbox-docker
    release when raising netbox_version:
    https://github.com/netbox-community/netbox-docker/releases #}
{#- renovate: depName=docker.io/netboxcommunity/netbox #}
{%- set netbox_version = 'v4.7.7' %}
{#- A new major version needs a dump and restore (renovate.json blocks it) #}
{#- renovate: depName=docker.io/library/postgres #}
{%- set netbox_postgres_version = '18.7-alpine' %}
{#- renovate: depName=docker.io/valkey/valkey #}
{%- set netbox_valkey_version = '9.2.2-alpine' %}

---
quadlets:
  network:
    name: macvlan                 # macvlan.network -> podman network "macvlan"
    parent: eth0                  # same as PodmanArgs=--interface-name=eth0
    # dual stack: IPv4 + ULA IPv6
    ipv6: true
    subnet:
      - {{ ip('networks:mgmt:ipv4:subnet') }}
      - {{ ip('networks:mgmt:ipv6:subnet') }}
    gateway:
      - {{ ip('networks:mgmt:ipv4:gateway') }}
      - {{ ip('networks:mgmt:ipv6:gateway') }}
    Network:
      Label: role=public
    recreate_on_change: true

  container_defaults:
    auto_update: registry         # pairs with podman-auto-update.timer

  apps:
    # -> /etc/containers/systemd/pihole/{pihole.container,pihole-*.volume}
    #    pihole.service, container "pihole"
    #    pihole-02, moved here from rpi-03 with its name, addresses and data
    pihole:
      description: Pi-hole DNS
      hostname: pihole-02
      ip: {{ ip('hosts:rpi-02:apps:pihole:ipv4') }}
      ip6: {{ ip('hosts:rpi-02:apps:pihole:ipv6') }}
      mac: "{{ mac('hosts:rpi-02:apps:pihole:mac') }}"
      # podman volumes pihole-etc / pihole-dnsmasq / pihole-logs
      volumes:
        etc:
          Volume: &pihole_volume
            User: 1000
            Group: 1000
            Label: app=pihole
        dnsmasq:
          Volume: *pihole_volume
        logs:
          Volume: *pihole_volume
      # podman secret "pihole", created on the host by the formula
      secrets:
        pihole: {{ salt['onepassword.read']('op://infra/pihole/password') | yaml_dquote }}   # keep quoted
      containers:
        pihole:
          image: docker.io/pihole/pihole:{{ pihole_version }}
          environment:
            TZ: Europe/Berlin
            # name on the Let's Encrypt certificate in /etc/pihole/tls.pem
            # (acme_sh/rpi-02.sls); validity 0 keeps FTL from replacing it
            # with a self-signed one
            FTLCONF_webserver_domain: ph-02.mgmt.gz.klessen.cloud
            FTLCONF_webserver_tls_validity: '0'
          volumes:
            - volume: etc
              target: /etc/pihole
              options: Z
            - volume: dnsmasq
              target: /etc/dnsmasq.d
              options: Z
            - volume: logs
              target: /var/log/pihole
              options: Z
          Container:
            AddCapability: [CAP_NET_BIND_SERVICE, CAP_NET_RAW, CAP_NET_ADMIN, CAP_SYS_NICE, CAP_CHOWN, CAP_SYS_TIME]
            # web UI / API password from the app secret above
            Secret: pihole,type=env,target=FTLCONF_webserver_api_password
            # Has no effect on macvlan (the container answers on its own IP);
            # kept from the original unit.
            PublishPort:
              - 53:53/tcp
              - 53:53/udp
              - 80:80/tcp
              - 443:443/tcp

    # -> /etc/containers/systemd/ansible-controller/{ansible-controller.container,
    #      ansible-controller-{repo,ssh}.volume}
    #    ansible-controller.service, container "ansible-controller". It
    #    reaches rpi-02 itself on the macvlan shim (route2 in
    #    pillar/nm_connections/rpi-02.sls), the other hosts on mgmt.
    ansible-controller:
      description: Ansible control node
      ip: {{ ip('hosts:rpi-02:apps:ansible-controller:ipv4') }}
      ip6: {{ ip('hosts:rpi-02:apps:ansible-controller:ipv6') }}
      mac: "{{ mac('hosts:rpi-02:apps:ansible-controller:mac') }}"
      # The quadlets formula restarts a container whenever its unit changes
      # (a new image tag, say); it has no option to defer that. An Ansible
      # run in progress inside this container would be cut off, so change
      # this app only when no run is going on.
      # podman volumes ansible-controller-repo (the repo, /srv/ansible) and
      # ansible-controller-ssh (known_hosts), owned by the image's user
      volumes:
        repo:
          Volume: &ansible_controller_volume
            User: 1000
            Group: 1000
            Label: app=ansible-controller
        ssh:
          Volume: *ansible_controller_volume
      containers:
        ansible-controller:
          image: hub.klessen.cloud/glotzerhotze/ansible-controller:{{ ansible_controller_version }}
          environment:
            TZ: Europe/Berlin
            # The host this container runs on; reached on its shim address
            # (inventory/group_vars/all/connection.yml)
            ANSIBLE_CONTROLLER_HOST: rpi-02
            # SSH key for root on all hosts, loaded into ssh-agent at start
            # (control-node/entrypoint.sh). Its public key goes into
            # /root/.ssh/authorized_keys on every host (MIGRATION.md).
            # This is the 1Password reference itself, not the key: the
            # entrypoint runs `op read "$ANSIBLE_SSH_KEY_REF"` with the
            # container's own token (ansible-op-token below), so the key never
            # lands in the unit file. Do not resolve it with onepassword.read.
            ANSIBLE_SSH_KEY_REF: 'op://infra/ansible-controller/private-key?ssh-format=openssh'
          volumes:
            - volume: repo
              target: /srv/ansible
              options: Z
            - volume: ssh
              target: /home/ansible/.ssh
              options: Z
          Container:
            # 1Password service account token as /run/secrets/op-token. Created
            # by hand (MIGRATION.md): a run cannot create the secret it needs
            # to read secrets.
            Secret: ansible-op-token,type=mount,target=op-token,uid=1000,gid=1000,mode=0400
          Service:
            # if 1Password is unreachable, retry slowly (rate limit)
            RestartSec: 30

    # -> /etc/containers/systemd/unbound/{unbound.container,unbound-etc.volume}
    #    unbound.service, container "unbound"
    # -> /etc/systemd/system/unbound-root-hints.{service,timer}
    unbound:
      description: Unbound recursive DNS resolver
      ip: {{ ip('hosts:rpi-02:apps:unbound:ipv4') }}
      ip6: {{ ip('hosts:rpi-02:apps:unbound:ipv6') }}
      mac: "{{ mac('hosts:rpi-02:apps:unbound:mac') }}"
      # podman volume unbound-etc
      volumes:
        etc:
          Volume:
            User: 101
            Group: 102
            Label: app=unbound
      # Daily refresh of the DNS root hints into the volume. unbound reads
      # them at start, so a refreshed file takes effect on its next restart.
      units:
        unbound-root-hints.service:
          Unit:
            Description: Download DNS root hints for unbound
            Requires: unbound-etc-volume.service
            After: [unbound-etc-volume.service, network-online.target]
            Wants: network-online.target
          Service:
            Type: oneshot
            # --resolve avoids needing DNS; the temp file keeps a failed
            # download from replacing a good named.root
            ExecStart:
              - >-
                /usr/bin/curl --fail --silent --show-error
                --resolve www.internic.net:443:192.0.46.9
                -o /var/lib/containers/storage/volumes/unbound-etc/_data/named.root.tmp
                https://www.internic.net/domain/named.root
              - >-
                /usr/bin/mv -f
                /var/lib/containers/storage/volumes/unbound-etc/_data/named.root.tmp
                /var/lib/containers/storage/volumes/unbound-etc/_data/named.root
        unbound-root-hints.timer:
          Unit:
            Description: Daily refresh of the unbound root hints
          Timer:
            OnCalendar: daily
            RandomizedDelaySec: 1h
            Persistent: true
          Install:
            WantedBy: timers.target
      containers:
        unbound:
          # Upstream, like rpi-01 and rpi-03. Was hub.klessen.cloud/klutchell/unbound,
          # which that registry no longer has.
          image: docker.io/klutchell/unbound:{{ unbound_version }}
          environment:
            TZ: Europe/Berlin
          volumes:
            - volume: etc
              target: /etc/unbound/custom.conf.d
          Container:
            AddCapability: [CAP_NET_BIND_SERVICE, CAP_NET_RAW, CAP_NET_ADMIN, CAP_SYS_NICE, CAP_CHOWN, CAP_SYS_TIME]
            # Has no effect on macvlan (the container answers on its own IP);
            # kept from the original unit.
            PublishPort:
              - '[::]:5335:5335/tcp'
              - '[::]:5335:5335/udp'
          Unit:
            # fetch the root hints before every start, without blocking it
            Wants: unbound-root-hints.service
            After: unbound-root-hints.service

    # -> /etc/containers/systemd/netbootxyz/{netbootxyz.container,netbootxyz-*.volume}
    #    netbootxyz.service, container "netbootxyz"
    netbootxyz:
      description: netboot.xyz PXE boot server (TFTP, menu editor, asset mirror)
      hostname: netboot
      ip: {{ ip('hosts:rpi-02:apps:netbootxyz:ipv4') }}
      ip6: {{ ip('hosts:rpi-02:apps:netbootxyz:ipv6') }}
      mac: "{{ mac('hosts:rpi-02:apps:netbootxyz:mac') }}"
      # podman volumes netbootxyz-config (menus, web app settings) and
      # netbootxyz-assets (mirrored ISOs/kernels, can grow large)
      volumes:
        config:
          Volume:
            Label: app=netbootxyz
        assets:
          Volume:
            Label: app=netbootxyz
      containers:
        netbootxyz:
          image: ghcr.io/netbootxyz/netbootxyz:{{ netbootxyz_version }}
          environment:
            # TFTP answers from port 69 instead of random high ports. Not
            # needed on macvlan (no NAT), but keeps firewall rules simple.
            TFTPD_OPTS: '--tftp-single-port'
            # pin the netboot.xyz menu release (unset = latest)
            # MENU_VERSION: '2.0.84'
          volumes:
            - volume: config
              target: /config
            - volume: assets
              target: /assets
          # No PublishPort: on macvlan the container answers on its own IP
          # with TFTP 69/udp, web UI 3000/tcp, assets 80/tcp.

    # -> /etc/containers/systemd/grafana/{grafana.pod, grafana.container,
    #      grafana-haproxy.container,
    #      grafana-{data,haproxy,provisioning,dashboards}.volume}
    #    pod "grafana" (grafana-pod.service), containers grafana
    #    (grafana.service) and grafana-haproxy. haproxy terminates TLS on 443
    #    (80 redirects to https) and forwards to grafana on 127.0.0.1:3000 in
    #    the same pod.
    grafana:
      description: Grafana
      ip: {{ ip('hosts:rpi-02:apps:grafana:ipv4') }}
      ip6: {{ ip('hosts:rpi-02:apps:grafana:ipv6') }}
      mac: "{{ mac('hosts:rpi-02:apps:grafana:mac') }}"
      # Has no effect on macvlan (the pod answers on its own IP); kept from
      # the original unit. The web UI is https on port 443 (haproxy below);
      # grafana itself only listens on 127.0.0.1:3000.
      #Pod:
      #  PublishPort: '3000:3000/tcp'
      # podman volumes grafana-data / grafana-haproxy / grafana-provisioning /
      # grafana-dashboards, on the host under
      # /var/lib/containers/storage/volumes/grafana-*/_data
      volumes:
        data:
          Volume:
            Driver: local
            GlobalArgs: --log-level=debug
            User: 472                 # grafana user in the image
            Group: 1000
            Label: app=grafana
        # haproxy.cfg (write_environment) and the TLS certificate (acme_sh),
        # both written on the host and owned by root
        haproxy:
          Volume:
            Driver: local
            Label: app=grafana
        # Dashboard provisioning. provisioning holds the dashboard provider
        # (dashboards.yaml, written by write_environment), which makes
        # grafana load every *.json in the dashboards volume. Put a dashboard
        # JSON into grafana-dashboards/_data on the host and grafana picks it
        # up within 30 s; a subdirectory becomes a folder in grafana. Both
        # are owned by root and mounted read-only.
        provisioning:
          Volume:
            Label: app=grafana
        dashboards:
          Volume:
            Label: app=grafana
      # podman secret "grafana", created on the host by the formula
      secrets:
        grafana: {{ salt['onepassword.read']('op://infra/grafana/password') | yaml_dquote }}   # keep quoted
      containers:
        grafana:
          description: Grafana
          # Nightly build of grafana's main branch, see grafana_version at the
          # top of this file.
          image: docker.io/grafana/grafana-dev:{{ grafana_version }}
          environment:
            # Only read when grafana creates its database on the first start;
            # a new value later does not change the admin password.
            GF_SECURITY_ADMIN_PASSWORD__FILE: /run/secrets/admin_password
            # Only haproxy (same pod) talks to grafana; the LAN gets TLS on
            # 443 and no plain HTTP port.
            GF_SERVER_HTTP_ADDR: 127.0.0.1
            # Public URL behind haproxy, for redirects and links. The name
            # must match the certificate (pillar/acme_sh/rpi-02.sls).
            GF_SERVER_ROOT_URL: https://grafana.mgmt.gz.klessen.cloud/
          volumes:
            - volume: data
              target: /var/lib/grafana
            # only the dashboards subdirectory, so the image's empty
            # datasources/, plugins/, alerting/ directories stay in place
            - volume: provisioning
              target: /etc/grafana/provisioning/dashboards
              options: ro
            # the dashboard JSON files, path in dashboards.yaml
            - volume: dashboards
              target: /etc/grafana/dashboards
              options: ro
          Container:
            AddCapability: [CAP_NET_BIND_SERVICE, CAP_NET_RAW]
            # the app secret above as the file /run/secrets/admin_password
            Secret: grafana,type=mount,target=admin_password

        # TLS in front of the web UI: port 443 (IPv4 and IPv6) on the pod's
        # address -> 127.0.0.1:3000; port 80 redirects to https. haproxy.cfg
        # and the certificate are in the haproxy volume.
        haproxy:
          description: Grafana HAProxy
          image: docker.io/library/haproxy:{{ haproxy_version }}
          # The image runs as the unprivileged user haproxy, which may not
          # bind ports 80 and 443. haproxy starts as root, binds the ports,
          # reads the key and then switches to that user (user/group in
          # haproxy.cfg).
          user: root
          volumes:
            - volume: haproxy
              target: /usr/local/etc/haproxy
              options: [ro, Z]

    # -> /etc/containers/systemd/op-connect/{op-connect.pod,
    #      op-connect-api.container, op-connect-sync.container,
    #      op-connect-{data,tls}.volume}
    #    pod "op-connect" (op-connect-pod.service), containers
    #    op-connect-api (op-connect-api.service) and op-connect-sync. sync
    #    keeps a local copy of the vaults the Connect server may read in the
    #    data volume. api serves it over https on port 443 of the pod's
    #    address as https://op-connect.mgmt.gz.klessen.cloud, with the
    #    certificate acme_sh puts into the tls volume
    #    (pillar/acme_sh/rpi-02.sls). Clients authenticate with an access
    #    token of the server.
    #    The Salt master reads its secrets here first and falls back to the
    #    service account while this server can't be reached
    #    (config/40-onepassword.conf), so it can still render this pillar to
    #    repair it.
    #    api needs the certificate to start: the first time, apply acme_sh
    #    before quadlets (a highstate does).
    op-connect:
      description: 1Password Connect
      ip: {{ ip('hosts:rpi-02:apps:op-connect:ipv4') }}
      ip6: {{ ip('hosts:rpi-02:apps:op-connect:ipv6') }}
      mac: "{{ mac('hosts:rpi-02:apps:op-connect:mac') }}"
      Pod:
        # lets api bind 443 as its unprivileged image user (opuser, 999)
        PodmanArgs: --sysctl=net.ipv4.ip_unprivileged_port_start=443
      # podman volumes op-connect-data, shared by both containers, and
      # op-connect-tls with the certificate and key, owned by opuser. Both
      # containers run as opuser (999:999), whose data directory in the
      # images is 0700.
      volumes:
        data:
          Volume:
            User: 999
            Group: 999
            Label: app=op-connect
        tls:
          Volume:
            Label: app=op-connect
      # podman secret "op-connect-credentials", created on the host by the
      # formula: the server's 1password-credentials.json, a file attached to
      # the item op-connect (its access token is the field credential)
      secrets:
        op-connect-credentials: {{ salt['onepassword.read']('op://infra/op-connect/1password-credentials.json') | yaml_dquote }}   # keep quoted
      # Settings as in 1Password's Helm chart, which also runs both
      # containers in one pod. They share the network namespace, so sync
      # moves its http port off 8080 and the two talk over a bus on
      # localhost with crossed ports instead of finding each other by
      # broadcast.
      containers:
        api:
          description: 1Password Connect API
          image: docker.io/1password/connect-api:{{ op_connect_version }}
          environment:
            OP_SESSION: /home/opuser/.op/1password-credentials.json
            OP_HTTP_PORT: '8080'
            # TLS on 443 with the certificate from the tls volume
            OP_HTTPS_PORT: '443'
            OP_TLS_CERT_FILE: /home/opuser/.op/tls/fullchain.pem
            OP_TLS_KEY_FILE: /home/opuser/.op/tls/key.pem
            OP_BUS_PORT: '11220'
            OP_BUS_PEERS: localhost:11221
          volumes:
            - volume: data
              target: /home/opuser/.op/data
            - volume: tls
              target: /home/opuser/.op/tls
              options: ro
          Container:
            # the app secret above as the file OP_SESSION points to
            Secret: op-connect-credentials,type=mount,target=/home/opuser/.op/1password-credentials.json,uid=999,gid=999,mode=0400
        sync:
          description: 1Password Connect sync
          image: docker.io/1password/connect-sync:{{ op_connect_version }}
          environment:
            OP_SESSION: /home/opuser/.op/1password-credentials.json
            OP_HTTP_PORT: '8081'
            OP_BUS_PORT: '11221'
            OP_BUS_PEERS: localhost:11220
          volumes:
            - volume: data
              target: /home/opuser/.op/data
          Container:
            Secret: op-connect-credentials,type=mount,target=/home/opuser/.op/1password-credentials.json,uid=999,gid=999,mode=0400

    # -> /etc/containers/systemd/netbox/{netbox.pod, netbox.container,
    #      netbox-{worker,database,redis,haproxy}.container,
    #      netbox-{media,reports,scripts,postgres,redis,haproxy}.volume}
    #    pod "netbox" (netbox-pod.service), containers netbox (netbox.service)
    #    / -worker / -database / -redis / -haproxy. They share the pod's
    #    network namespace, so NetBox reaches postgres and valkey on
    #    127.0.0.1, and haproxy reaches NetBox on 127.0.0.1:8080. Only haproxy
    #    (80/443) listens on the pod's address. Built from netbox-docker's
    #    docker-compose.yml, see netbox_version at the top of this file.
    # netbox is disabled. It sits in a Jinja comment instead of YAML "#"
    # comments because Jinja runs the 1Password reads and the ipam lookups
    # inside YAML comments too.
    # Its certificate (pillar/acme_sh/rpi-02.sls) and haproxy.cfg
    # (pillar/write_environment/rpi-02.sls) are switched off as well. To
    # enable it:
    #   1. Create the item "netbox" in the infra vault with the fields
    #      db_password, secret_key and api_token_pepper; secret_key and
    #      api_token_pepper need at least 50 characters.
    #   2. Delete the two Jinja comment marker lines around the app.
    #   3. Set enabled: true on netbox-haproxy in write_environment, and
    #      delete absent: true from netbox.mgmt.gz.klessen.cloud in acme_sh.
    #   4. Make netbox.mgmt.gz.klessen.cloud resolve to the pod's address,
    #      as grafana's name does.
    #   Then, after the first start, create the first user:
    #     podman exec -it netbox /opt/netbox/netbox/manage.py createsuperuser
    netbox:
      description: NetBox
      ip: {{ ip('hosts:rpi-02:apps:netbox:ipv4') }}
      ip6: {{ ip('hosts:rpi-02:apps:netbox:ipv6') }}
      mac: "{{ mac('hosts:rpi-02:apps:netbox:mac') }}"
      # podman volumes netbox-media / -reports / -scripts (uploads, custom
      # reports and scripts), netbox-postgres, netbox-redis (the task queue)
      # and netbox-haproxy (haproxy.cfg from write_environment and the
      # certificate from acme_sh, both written on the host and owned by
      # root). The images set up their own ownership, as upstream.
      volumes:
        media:
          Volume: &netbox_volume
            Label: app=netbox
        reports:
          Volume: *netbox_volume
        scripts:
          Volume: *netbox_volume
        postgres:
          Volume: *netbox_volume
        redis:
          Volume: *netbox_volume
        haproxy:
          Volume: *netbox_volume
      # podman secrets, created on the host by the formula. They are mounted
      # as files in /run/secrets, under the names netbox-docker's
      # configuration.py and the postgres image read.
      # postgres sets the password only when it creates the database:
      # changing db_password in 1Password later locks NetBox out until the
      # role gets the same password (ALTER USER netbox PASSWORD '...'). A
      # new secret_key logs everyone out, a new api_token_pepper invalidates
      # every API token.
      secrets:
        netbox-db-password: {{ salt['onepassword.read']('op://infra/netbox/db_password') | yaml_dquote }}   # keep quoted
        netbox-secret-key: {{ salt['onepassword.read']('op://infra/netbox/secret_key') | yaml_dquote }}   # keep quoted
        netbox-api-token-pepper: {{ salt['onepassword.read']('op://infra/netbox/api_token_pepper') | yaml_dquote }}   # keep quoted
      containers:
        netbox:
          description: NetBox
          image: docker.io/netboxcommunity/netbox:{{ netbox_version }}
          # as upstream: the image's netbox user, group root
          user: netbox
          group: root
          environment: &netbox_environment
            TIME_ZONE: Europe/Berlin
            # postgres and valkey run in the same pod
            DB_HOST: 127.0.0.1
            DB_NAME: netbox
            DB_USER: netbox
            # One valkey: database 0 for the task queue, 1 for the cache.
            # No password, it only listens on 127.0.0.1.
            REDIS_HOST: 127.0.0.1
            REDIS_DATABASE: '0'
            REDIS_CACHE_HOST: 127.0.0.1
            REDIS_CACHE_DATABASE: '1'
            # The public name behind haproxy, which must match the
            # certificate (pillar/acme_sh/rpi-02.sls); configuration.py adds
            # localhost for the health check. haproxy terminates TLS, so
            # Django sees http and needs the https origin for its CSRF check.
            ALLOWED_HOSTS: netbox.mgmt.gz.klessen.cloud
            CSRF_TRUSTED_ORIGINS: https://netbox.mgmt.gz.klessen.cloud
            # No superuser from the environment; create it by hand (above).
            SKIP_SUPERUSER: 'true'
            # Only haproxy (same pod) talks to the web server; the LAN gets
            # TLS on 443 and no plain HTTP port. launch-netbox.sh starts
            # granian with --host "::" and appends GRANIAN_EXTRA_ARGS, and
            # the last --host wins.
            GRANIAN_EXTRA_ARGS: --host=127.0.0.1
            # upstream starts 4 web workers; 2 keep the Pi's memory free
            GRANIAN_WORKERS: '2'
          Container:
            Secret: &netbox_secrets
              - netbox-db-password,type=mount,target=db_password
              - netbox-secret-key,type=mount,target=secret_key
              - netbox-api-token-pepper,type=mount,target=api_token_pepper_1
            # Upstream's health check. Notify=healthy keeps netbox.service
            # starting until it passes, so the worker below starts after the
            # database migrations NetBox runs at start (compose's
            # service_healthy).
            HealthCmd: /opt/netbox/health.sh
            HealthStartPeriod: 90s
            HealthInterval: 15s
            HealthTimeout: 3s
            Notify: healthy
          volumes: &netbox_mounts
            - volume: media
              target: /opt/netbox/netbox/media
            - volume: reports
              target: /opt/netbox/netbox/reports
            - volume: scripts
              target: /opt/netbox/netbox/scripts
          Unit:
            After: [netbox-database.service, netbox-redis.service]
          Service:
            # The entrypoint waits 30 s for postgres, then exits. Spaced
            # restarts stay below systemd's start limit (5 starts in 10 s).
            RestartSec: 10

        # background jobs (scripts, reports, webhooks, housekeeping)
        worker:
          description: NetBox worker
          image: docker.io/netboxcommunity/netbox:{{ netbox_version }}
          user: netbox
          group: root
          command: /opt/netbox/venv/bin/python /opt/netbox/netbox/manage.py rqworker
          environment: *netbox_environment
          Container:
            Secret: *netbox_secrets
          volumes: *netbox_mounts
          Unit:
            After: netbox.service
          Service:
            RestartSec: 10

        database:
          description: NetBox PostgreSQL
          image: docker.io/library/postgres:{{ netbox_postgres_version }}
          # The image's CMD plus listen_addresses: only NetBox (same pod)
          # connects, so port 5432 stays off the pod's address.
          command: postgres -c listen_addresses=127.0.0.1
          environment:
            # First start only (initdb), like the password
            POSTGRES_USER: netbox
            POSTGRES_DB: netbox
            POSTGRES_PASSWORD_FILE: /run/secrets/db_password
          Container:
            Secret: netbox-db-password,type=mount,target=db_password
          volumes:
            # postgres 18 keeps its data in /var/lib/postgresql/18/docker
            - volume: postgres
              target: /var/lib/postgresql

        redis:
          description: NetBox Valkey
          image: docker.io/valkey/valkey:{{ netbox_valkey_version }}
          # Loopback only: the pod's macvlan address is reachable from the
          # LAN. --appendonly keeps queued jobs across restarts, as upstream.
          command: valkey-server --bind 127.0.0.1 --appendonly yes
          volumes:
            - volume: redis
              target: /data

        # TLS in front of the web UI and API: port 443 (IPv4 and IPv6) on the
        # pod's address -> 127.0.0.1:8080; port 80 redirects to https.
        # haproxy.cfg and the certificate are in the haproxy volume.
        haproxy:
          description: NetBox HAProxy
          image: docker.io/library/haproxy:{{ haproxy_version }}
          # The image runs as the unprivileged user haproxy, which may not
          # bind ports 80 and 443. haproxy starts as root, binds the ports,
          # reads the key and then switches to that user (user/group in
          # haproxy.cfg).
          user: root
          volumes:
            - volume: haproxy
              target: /usr/local/etc/haproxy
              options: [ro, Z]
