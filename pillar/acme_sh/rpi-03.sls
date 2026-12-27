# acme_sh on rpi-03: no certificates at the moment. Account and Gandi DNS
# settings are the same as in server-01.sls; see acme_sh/defaults.yaml for
# all defaults.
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

    # Moved to rpi-02 with Pi-hole. absent: true removes it from acme.sh
    # here, so rpi-03 stops renewing it; delete the entry once applied.
    ph-02.mgmt.gz.klessen.cloud:
      absent: true
      files:
        key: null
        cert: null
        ca: null
        fullchain: null
