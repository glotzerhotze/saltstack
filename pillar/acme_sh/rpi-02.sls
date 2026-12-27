# acme_sh on rpi-02: the certificates for Pi-hole, grafana, 1Password Connect
# and NetBox (off while NetBox is disabled). Account and Gandi DNS settings are the same as in
# server-01.sls; see acme_sh/defaults.yaml for all defaults.
acme_sh:
  email: tilo@klessen.cloud
  # version: '3.1.6'

  renewal:
    method: systemd        # systemd | cron | none

  # Settings shared by all certificates (merged into each one)
  cert_defaults:
    server: letsencrypt    # letsencrypt_test while you try things out
    keylength: ec-256
    challenge:
      method: dns
      provider: dns_gandi_livedns
    env:
      GANDI_LIVEDNS_TOKEN: {{ salt['onepassword.read']('op://infra/gandi/token') | yaml_squote }}

  certificates:

    # Pi-hole web UI (FTL's own web server). FTL wants key and certificate
    # in one PEM file (webserver.tls.cert, /etc/pihole/tls.pem in the
    # pihole-etc volume), so reload_cmd builds it from acme.sh's copies and
    # no separate files are installed. FTL reads it only at start.
    ph-02.mgmt.gz.klessen.cloud:
      files:
        key: null
        cert: null
        ca: null
        fullchain: null
      reload_cmd: |
        pem=/var/lib/containers/storage/volumes/pihole-etc/_data/tls.pem
        umask 077
        cat "$CERT_FULLCHAIN_PATH" "$CERT_KEY_PATH" > "$pem.tmp"
        chown 1000:1000 "$pem.tmp"
        mv -f "$pem.tmp" "$pem"
        systemctl try-restart pihole.service

    # grafana web UI, served by haproxy in the grafana pod, which loads the
    # key from <crt>.key next to the certificate
    grafana.mgmt.gz.klessen.cloud:
     # absolute paths are used as given; null skips a file
      files:
        key: /var/lib/containers/storage/volumes/grafana-haproxy/_data/grafana.pem.key
        fullchain: /var/lib/containers/storage/volumes/grafana-haproxy/_data/grafana.pem
        cert: null
        ca: null
      # haproxy reads the certificate only at start
      reload_cmd: systemctl try-restart grafana-haproxy.service

    # 1Password Connect API (op-connect in pillar/quadlets/rpi-02.sls). Its
    # api container serves TLS itself, as opuser (999), so that user owns the
    # files; they go into the volume op-connect-tls, mounted read-only.
    op-connect.mgmt.gz.klessen.cloud:
      files:
        key: /var/lib/containers/storage/volumes/op-connect-tls/_data/key.pem
        fullchain: /var/lib/containers/storage/volumes/op-connect-tls/_data/fullchain.pem
        cert: null
        ca: null
      user: 999
      group: 999
      # Connect reads the certificate only at start. While it restarts, the
      # Salt master reads from the service account (config/40-onepassword.conf).
      reload_cmd: systemctl try-restart op-connect-api.service

    # NetBox web UI and API, served by haproxy in the netbox pod like
    # grafana's. absent: true while netbox is disabled: nothing is issued,
    # and the removal finds nothing to remove. Delete it when you enable the
    # app (pillar/quadlets/rpi-02.sls).
    netbox.mgmt.gz.klessen.cloud:
      absent: false
      files:
        key: /var/lib/containers/storage/volumes/netbox-haproxy/_data/netbox.pem.key
        fullchain: /var/lib/containers/storage/volumes/netbox-haproxy/_data/netbox.pem
        cert: null
        ca: null
      # haproxy reads the certificate only at start
      reload_cmd: systemctl try-restart netbox-haproxy.service
