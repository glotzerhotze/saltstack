# -*- coding: utf-8 -*-
# vim: ft=yaml
#
# Quadlets on server-02: a MusicBrainz mirror (web server, PostgreSQL, Solr,
# search indexer, Valkey and haproxy) in one pod on the shared macvlan
# network.
# Schema: salt/quadlets/README.md
# Addresses: pillar/ipam.yaml
# Files it reads: pillar/write_environment/server-02.sls
{%- from 'ipam.jinja' import ip, mac %}
{#- Image tags, pinned to specific versions. Renovate (renovate.json) opens a
    pull request when a newer one is out; the renovate: comment above each
    variable names the image its tag belongs to. A
    changed tag is pulled and its containers restarted on the next highstate;
    raise a version here to upgrade. #}
{#- MusicBrainz, converted from metabrainz/musicbrainz-docker v-2026-12-03.0.
    The images and the indexer's build arguments below all come from one
    release of that repository, so raise them together (renovate.json groups
    the images). Read the release notes first:
    https://github.com/metabrainz/musicbrainz-docker/releases
      musicbrainz_version         build/musicbrainz-prebuilt/Dockerfile
      musicbrainz_db_version      build/postgres-prebuilt/Dockerfile
      musicbrainz_solr_version    MB_SOLR_VERSION in docker-compose.yml
      musicbrainz_python_version  build/sir/Dockerfile, as
                                  <PYTHON_VERSION>-<BASE_IMAGE_DATE>
      musicbrainz_sir_release     build/sir/Dockerfile, SIR_VERSION #}
{#- renovate: depName=docker.io/metabrainz/musicbrainz-docker-musicbrainz #}
{%- set musicbrainz_version = 'v-2026-12-03.0-build0' %}
{#- A new PostgreSQL major version needs an upgrade of the database
    (renovate.json blocks it) #}
{#- renovate: depName=docker.io/metabrainz/musicbrainz-docker-db #}
{%- set musicbrainz_db_version = '18-build0' %}
{#- When mb-solr moves to Solr 10, rename SOLR_HOST to SOLR_HOST_ADVERTISE in
    the search container below #}
{#- renovate: depName=docker.io/metabrainz/mb-solr #}
{%- set musicbrainz_solr_version = '4.1.0' %}
{#- Base image of the indexer, which is built on the host #}
{#- renovate: depName=docker.io/metabrainz/python #}
{%- set musicbrainz_python_version = '3.13-20261106' %}
{#- sir is a git tag of github.com/metabrainz/sir, not an image, so Renovate
    can't see it: raise it by hand with the images above #}
{%- set musicbrainz_sir_release = '5.0.0-rc.3' %}
{#- Upstream uses valkey:9-alpine; pinned like the other apps #}
{#- renovate: depName=docker.io/valkey/valkey #}
{%- set musicbrainz_valkey_version = '9.2.1-alpine' %}
{#- haproxy serves the web server on port 80 #}
{#- renovate: depName=docker.io/library/haproxy #}
{%- set haproxy_version = '3.5.0' %}
{#- The indexer image is built on the host (musicbrainz-indexer-build.service
    below). Its tag names everything it is built from, so raising one of
    those versions builds a new image. #}
{%- set musicbrainz_python, musicbrainz_python_date = musicbrainz_python_version.split('-') %}
{%- set musicbrainz_indexer_image = 'localhost/musicbrainz-indexer:' ~ musicbrainz_sir_release ~ '-python' ~ musicbrainz_python_version %}
{#- Replication: off until the database is imported and the 1Password item
    exists (first run, step 5 below). While it is off, this file does not
    read 1Password. #}
{%- set musicbrainz_replication = false %}
---
quadlets:
  network:
    name: macvlan                 # macvlan.network -> podman network "macvlan"
    parent: enp3s0                # same as PodmanArgs=--interface-name=enp3s0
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

  apps:
    # -> /etc/containers/systemd/musicbrainz/{musicbrainz.pod,
    #      musicbrainz.container,
    #      musicbrainz-{db,valkey,search,indexer,haproxy}.container,
    #      musicbrainz-{pgdata,dbdump,solrdata,solrdump,haproxy}.volume}
    # -> /etc/systemd/system/musicbrainz-indexer-build.service, and with
    #    replication on musicbrainz-replication.{service,timer}
    #    pod "musicbrainz" (musicbrainz-pod.service), containers musicbrainz
    #    (musicbrainz.service, the web server) / -db / -valkey / -search /
    #    -indexer / -haproxy. Containers, volumes and services keep the
    #    names of the standalone quadlet setup. The containers share the
    #    pod's network namespace. The names they use for each other in
    #    Compose (db, search, valkey) point to 127.0.0.1 in the pod, so the
    #    images' defaults and indexer.ini work unchanged. postgres, Solr and
    #    valkey listen on 127.0.0.1 only. The site is
    #    http://musicbrainz.mgmt.gz.klessen.cloud
    #    (haproxy on port 80 -> 127.0.0.1:5000). The web server listens on
    #    port 5000 of the pod's address too. A full mirror with search
    #    takes about 350 GB of disk and 16 GB of RAM.
    #
    # First run. The first highstate starts everything; the site shows
    # errors until the database is imported.
    #   1. Make musicbrainz.mgmt.gz.klessen.cloud resolve to the pod's
    #      address, as grafana's name does.
    #   2. Import the database. This downloads the full dumps, takes hours
    #      and asks whether your use is commercial. mb-run (write_environment)
    #      runs it in a temporary container in the pod, the equivalent of
    #      `docker compose run --rm musicbrainz`. Use tmux or screen.
    #      Restarting the pod cuts the import off.
    #        mb-run createdb.sh -fetch
    #   3. Optional: build the materialized tables, which make some pages
    #      faster:
    #        mb-run bash -c 'carton exec -- ./admin/BuildMaterializedTables --database=MAINTENANCE all'
    #   4. Fill the search indexes. Either download them (60 GB):
    #        podman exec -it musicbrainz-search fetch-backup-archives
    #        podman exec -it musicbrainz-search load-backup-archives
    #        podman exec -it musicbrainz-search remove-backup-archives
    #      or build them:
    #        podman exec -it musicbrainz-indexer python -m sir reindex
    #   5. Replication: put your MetaBrainz access token into the field
    #      access_token of the item "musicbrainz" in the infra vault, set
    #      musicbrainz_replication to true at the top of this file and
    #      apply. Then catch up right away:
    #        systemctl start musicbrainz-replication
    #
    # Never run `podman volume prune` or `podman system prune --volumes`
    # while the services are stopped. Quadlet removes the containers when
    # they stop, so podman sees musicbrainz-pgdata as unused and deletes it.
    # To free space, run `podman image prune --all` while they are running.
    musicbrainz:
      description: MusicBrainz mirror
      ip: {{ ip('hosts:server-02:apps:musicbrainz:ipv4') }}
      # Pinned like the other apps (see pillar/ipam.yaml). Without it podman
      # picks the first free address of the subnet, which a container on
      # another host may already use.
      ip6: {{ ip('hosts:server-02:apps:musicbrainz:ipv6') }}
      mac: "{{ mac('hosts:server-02:apps:musicbrainz:mac') }}"
      Pod:
        PodmanArgs:
          # The service names from Compose, which are the images' defaults
          # and appear in indexer.ini. All three services run in this pod.
          - --add-host=db:127.0.0.1
          - --add-host=search:127.0.0.1
          - --add-host=valkey:127.0.0.1
          # /dev/shm of the pod. The containers share it (IPC namespace),
          # so it is set here and not on the db container. Upstream gives
          # postgres shm_size: 2g.
          - --shm-size=2g
      # podman volumes musicbrainz-pgdata / -dbdump / -solrdata / -solrdump /
      # -haproxy, on the host under
      # /var/lib/containers/storage/volumes/musicbrainz-*/_data. The images
      # set up their own ownership.
      volumes:
        # postgres data directory
        pgdata:
          Volume: &musicbrainz_volume
            Label: app=musicbrainz
        # the database dumps createdb.sh downloads
        dbdump:
          Volume: *musicbrainz_volume
        # the search indexes
        solrdata:
          Volume: *musicbrainz_volume
        # search index backups (fetch-backup-archives)
        solrdump:
          Volume: *musicbrainz_volume
        # haproxy.cfg (write_environment), written on the host and owned by
        # root
        haproxy:
          Volume: *musicbrainz_volume
{%- if musicbrainz_replication %}
      # podman secret "musicbrainz-access-token", created on the host by the
      # formula: the MetaBrainz access token replication.sh sends
      secrets:
        musicbrainz-access-token: {{ salt['onepassword.read']('op://infra/musicbrainz/access_token') | yaml_dquote }}   # keep quoted
{%- endif %}
      units:
        # Builds the indexer image from /etc/musicbrainz/indexer/Containerfile
        # (write_environment) when the indexer starts and the image with this
        # tag is missing. The build arguments override the Containerfile's
        # ARG defaults. After a change to the Containerfile itself, remove
        # the image (podman rmi {{ musicbrainz_indexer_image }}) and restart
        # musicbrainz-indexer.
        musicbrainz-indexer-build.service:
          Unit:
            Description: Build the MusicBrainz search indexer image
            Wants: network-online.target
            After: network-online.target
          Service:
            # A oneshot has no start timeout, so a slow build is not cut off
            Type: oneshot
            # skips the build (without failing) while the image exists
            ExecCondition: /bin/sh -c '! /usr/bin/podman image exists {{ musicbrainz_indexer_image }}'
            ExecStart: >-
              /usr/bin/podman build
              --build-arg PYTHON_VERSION={{ musicbrainz_python }}
              --build-arg BASE_IMAGE_DATE={{ musicbrainz_python_date }}
              --build-arg SIR_VERSION={{ musicbrainz_sir_release }}
              --tag {{ musicbrainz_indexer_image }}
              /etc/musicbrainz/indexer
{%- if musicbrainz_replication %}
        # Daily replication, instead of upstream's cron job in the container.
        # The output goes to the journal (journalctl -u
        # musicbrainz-replication), not to mirror.log. Check it after the
        # first run: the upstream script reports success even when it fails.
        musicbrainz-replication.service:
          Unit:
            Description: Replicate the latest MusicBrainz data
            Requisite: musicbrainz.service
            After: musicbrainz.service
          Service:
            Type: oneshot
            # By default the script logs to a file inside the container,
            # which is lost when the container restarts
            ExecStart: /usr/bin/podman exec --env MIRROR_LOG=/dev/stdout --env LOGROTATE=true musicbrainz replication.sh
        musicbrainz-replication.timer:
          Unit:
            Description: Replicate MusicBrainz data every day
          Timer:
            OnCalendar: '*-*-* 03:00:00 UTC'
          Install:
            WantedBy: timers.target
{%- endif %}
      containers:
        db:
          description: MusicBrainz PostgreSQL
          image: docker.io/metabrainz/musicbrainz-docker-db:{{ musicbrainz_db_version }}
          # The image's command with more memory, plus listen_addresses:
          # only the containers in this pod connect (as db, 127.0.0.1), so
          # port 5432 stays off the pod's address. Raise shared_buffers if
          # the host has the memory, e.g. 4096MB.
          command: postgres -c shared_buffers=2048MB -c listen_addresses=127.0.0.1
          environment: &musicbrainz_postgres
            # Upstream's defaults, which the indexer image has built in as
            # well. Not a secret here: postgres only listens on 127.0.0.1 in
            # the pod. postgres sets them only when it creates the database.
            POSTGRES_USER: musicbrainz
            POSTGRES_PASSWORD: musicbrainz
          volumes:
            - volume: pgdata
              target: /var/lib/postgresql
          Container:
            # Compose allows 10 seconds. A longer limit lets postgres finish
            # its shutdown checkpoint, so it needs no crash recovery at the
            # next start.
            StopTimeout: 60
          Service:
            RestartSec: 5

        valkey:
          description: MusicBrainz Valkey
          image: docker.io/valkey/valkey:{{ musicbrainz_valkey_version }}
          # The image turns protected mode off, so without --bind valkey
          # would take unauthenticated connections on the pod's address. No
          # volume, as upstream.
          command: valkey-server --bind 127.0.0.1
          Service:
            RestartSec: 5

        search:
          description: MusicBrainz Solr search server
          image: docker.io/metabrainz/mb-solr:{{ musicbrainz_solr_version }}
          environment:
            LOG4J_FORMAT_MSG_NO_LOOKUPS: 'true'
            # Raise this if the host has the memory, e.g. 4g
            SOLR_HEAP: 2g
            # SolrCloud stores its own address in the solrdata volume, by
            # default the container's IP, which is new at every start. Use
            # the fixed name search (127.0.0.1 in the pod). From Solr 10 on,
            # the variable is SOLR_HOST_ADVERTISE.
            SOLR_HOST: search
            # Loopback only: Solr has no authentication, and the pod's
            # address is reachable from the LAN. The image sets 0.0.0.0.
            SOLR_JETTY_HOST: 127.0.0.1
          volumes:
            - volume: solrdata
              target: /var/solr
            - volume: solrdump
              target: /var/cache/musicbrainz/solr-backups
            - volume: dbdump
              target: /media/dbdump
              options: ro
          Service:
            RestartSec: 5
            # Java exits with 143 on a normal stop
            SuccessExitStatus: 143

        musicbrainz:
          description: MusicBrainz Server
          image: docker.io/metabrainz/musicbrainz-docker-musicbrainz:{{ musicbrainz_version }}
          # Written into the .container unit, so a changed value restarts the
          # server. mb-run reads them from there.
          environment:
            <<: *musicbrainz_postgres
            # Host and port as the browser sees them (haproxy, port 80); the
            # server itself always listens on 5000. With anything other than
            # localhost:5000 the image recompiles its web assets in every new
            # container, and Quadlet makes a new one at every start, so each
            # start takes a few minutes longer.
            MUSICBRAINZ_WEB_SERVER_HOST: musicbrainz.mgmt.gz.klessen.cloud
            MUSICBRAINZ_WEB_SERVER_PORT: '80'
            MUSICBRAINZ_SERVER_PROCESSES: '10'
            # behind haproxy, which sends X-Forwarded-For
            MUSICBRAINZ_USE_PROXY: '1'
            MUSICBRAINZ_BASE_DOWNLOAD_URL: https://data.metabrainz.org/pub/musicbrainz
            # Small test server with sample data instead of a mirror; then
            # import with `mb-run createdb.sh -sample -fetch`
            #MUSICBRAINZ_STANDALONE_SERVER: '1'
          # Upstream's solrdump mount is left out on purpose. Nothing in this
          # image uses it, and under Podman it changes the volume's owner, so
          # Solr could no longer download its backups.
          volumes:
            - volume: dbdump
              target: /media/dbdump
{%- if musicbrainz_replication %}
          Container:
            # The app secret above, as /run/secrets/metabrainz_access_token,
            # where replication.sh reads it. A Mapbox token for the maps on
            # area and place pages would be one more app secret, mounted as
            # target=mapbox_access_token.
            Secret: musicbrainz-access-token,type=mount,target=metabrainz_access_token
{%- endif %}
          Unit:
            After: [musicbrainz-db.service, musicbrainz-valkey.service, musicbrainz-search.service]
          Service:
            RestartSec: 5
            # The start script does not handle SIGTERM, so podman kills it
            # after 10 seconds, as Docker does. Count that as a normal stop.
            SuccessExitStatus: 137 143

        # sir, which builds the search indexes from the database; run it with
        # podman exec (first run, step 4)
        indexer:
          description: MusicBrainz search indexer (sir)
          # built on the host by musicbrainz-indexer-build.service
          image: {{ musicbrainz_indexer_image }}
          pull: false
          environment: *musicbrainz_postgres
          # Live indexing (upstream calls it experimental). Read "Live
          # indexing" in upstream's README first; it also changes the
          # replication setup.
          #command: python -m sir live
          volumes:
            # written by write_environment; a change needs
            # `systemctl restart musicbrainz-indexer`
            - source: /etc/musicbrainz/indexer.ini
              target: /code/config.ini
              options: [ro, z]
              create: false
          Unit:
            # build the image first if it is missing
            Requires: musicbrainz-indexer-build.service
            After: [musicbrainz-indexer-build.service, musicbrainz-db.service, musicbrainz-search.service]
          Service:
            RestartSec: 5
            SuccessExitStatus: 137 143

        # Port 80 (IPv4 and IPv6) on the pod's address -> 127.0.0.1:5000. No
        # TLS. haproxy.cfg is in the haproxy volume.
        haproxy:
          description: MusicBrainz HAProxy
          image: docker.io/library/haproxy:{{ haproxy_version }}
          # The image runs as the unprivileged user haproxy, which may not
          # bind port 80. haproxy starts as root, binds the port and then
          # switches to that user (user/group in haproxy.cfg).
          user: root
          volumes:
            - volume: haproxy
              target: /usr/local/etc/haproxy
              options: [ro, Z]
