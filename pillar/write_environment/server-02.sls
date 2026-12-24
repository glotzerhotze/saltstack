########################################################################
# Example pillar data for the write_environment formula.
#
# Each key under write_environment is an arbitrary identifier - it is
# only used to name the generated Salt states and to build the
# contents_pillar lookup path (write_environment:<name>:config).
#
# Supported keys per entry:
#   path        (required) - full path to the file to manage
#   enabled     (default: False) - True creates/updates the file,
#                                  False (or omitted) removes it
#   createpath  (default: False) - True creates the parent directory
#                                  if it does not already exist
#   owner       (default: root)
#   group       (default: root)
#   dir_mode    (default: '700')
#   file_mode   (default: '600')
#   config      - literal file contents (only needed when enabled: True)
#
# If write_environment is not present in pillar at all, the formula
# takes no action.
#
# IMPORTANT: always quote dir_mode/file_mode, e.g. dir_mode: '0755'.
# YAML 1.1 (what PyYAML/Salt parses) treats an unquoted leading-zero
# number as octal, so `file_mode: 0600` silently becomes the integer
# 384, not the string "0600" -- the file ends up with the wrong
# permissions instead of erroring. Quoting it as '0600' avoids this
# entirely.
########################################################################

# Files for the musicbrainz pod (pillar/quadlets/server-02.sls). A changed
# file restarts nothing; each entry says what to restart.

write_environment:

  # haproxy in the musicbrainz pod: plain http on port 80 in front of the
  # web server. Read at start: a change needs
  # `systemctl restart musicbrainz-haproxy`.
  musicbrainz-haproxy:
    enabled: true
    path: /mnt/archive-1/stuff/musicbrainz/haproxy/haproxy.cfg
    createpath: true
    owner: root
    group: root
    dir_mode: '0755'
    file_mode: '0644'
    config: |
      # Mounted into the container at /usr/local/etc/haproxy/haproxy.cfg

      global
          log stdout format raw local0
          # started as root (User=root in the quadlet) to bind 80, then
          # switches to the image's unprivileged user
          user haproxy
          group haproxy

      defaults
          mode http
          log global
          option httplog
          # MUSICBRAINZ_USE_PROXY=1: the server takes the client's address
          # from X-Forwarded-For
          option forwardfor
          timeout connect 5s
          timeout http-request 10s
          timeout client 5m
          timeout server 5m

      frontend http
          # IPv4 and IPv6
          bind [::]:80 v4v6
          default_backend musicbrainz

      backend musicbrainz
          # the web server in the same pod
          server musicbrainz 127.0.0.1:5000

  # sir's configuration, bind-mounted into the indexer as /code/config.ini.
  # sir fills in the ${...} values from its environment. A change needs
  # `systemctl restart musicbrainz-indexer`.
  musicbrainz-indexer-config:
    enabled: true
    path: /etc/musicbrainz/indexer.ini
    createpath: true
    owner: root
    group: root
    dir_mode: '0755'
    file_mode: '0644'
    config: |
      [database]
      dbname = musicbrainz_db
      host = ${MUSICBRAINZ_POSTGRES_SERVER}
      password = ${POSTGRES_PASSWORD}
      port = 5432
      user = ${POSTGRES_USER}

      [solr]
      uri = http://${MUSICBRAINZ_SEARCH_SERVER}
      batch_size = 200

      [sir]
      import_threads = 8
      index_limit = 200000
      live_index_batch_size = 100
      max_retries = 4
      poll_interval = 5
      process_delay = 15
      query_batch_size = 5000
      wscompat = on

      [sentry]
      dsn =

  # Build context of the indexer image, which musicbrainz-indexer-build.service
  # builds when its tag is missing. The versions come from its build
  # arguments (musicbrainz_python_version and musicbrainz_sir_release in the
  # quadlets pillar), not from the ARG defaults here. A change here builds
  # nothing by itself: remove the image and restart musicbrainz-indexer, as
  # the quadlets pillar describes.
  musicbrainz-indexer-containerfile:
    enabled: true
    path: /etc/musicbrainz/indexer/Containerfile
    createpath: true
    owner: root
    group: root
    dir_mode: '0755'
    file_mode: '0644'
    config: |
      # From build/sir/Dockerfile in https://github.com/metabrainz/musicbrainz-docker (v-2026-12-03.0).
      # The only change: the base image has its full name, because Podman does not assume docker.io.

      ARG PYTHON_VERSION=3.13
      ARG BASE_IMAGE_DATE=20261106
      FROM docker.io/metabrainz/python:$PYTHON_VERSION-$BASE_IMAGE_DATE

      ARG PYTHON_VERSION
      ARG BASE_IMAGE_DATE

      LABEL org.metabrainz.based-on-image="metabrainz/python:${PYTHON_VERSION}-${BASE_IMAGE_DATE}"

      ARG DEBIAN_FRONTEND=noninteractive

      #######################
      # From metabrainz/sir #
      #######################

      RUN apt-get update \
          && apt-get install --no-install-recommends -qy \
            ca-certificates \
            cron \
            gcc \
            git \
            libc6-dev \
            # TODO: check if this is actually needed
            libffi-dev \
            # required for connections of pip packages
            libssl-dev \
            # required for psycopg2. Installs without it but links against a wrong .so.
            libpq-dev \
            # required by lxml from mb-rngpy
            libxslt1-dev \
            libz-dev \
          && rm -rf /var/lib/apt/lists/*

      ##################
      # Installing sir #
      ##################

      ARG SIR_VERSION=5.0.0-rc.3
      ARG SIR_BRANCH="v${SIR_VERSION}"
      LABEL org.metabrainz.sir.version="${SIR_VERSION}"

      # hadolint ignore=DL3003
      RUN git clone --depth=1 --branch "$SIR_BRANCH" https://github.com/metabrainz/sir.git /code \
          && cd /code \
          && pip install -r requirements.txt \
          && rm -f /code/config.ini \
          && touch /etc/consul-template.conf

      WORKDIR /code

      ENV MUSICBRAINZ_POSTGRES_SERVER=db \
          MUSICBRAINZ_POSTGRES_READONLY_SERVER=db \
          MUSICBRAINZ_SEARCH_SERVER=search:8983/solr

      ENV POSTGRES_USER=musicbrainz
      ENV POSTGRES_PASSWORD=musicbrainz

  # `mb-run <command>`: runs a command in a temporary MusicBrainz Server
  # container in the musicbrainz pod, the equivalent of
  # `docker compose run --rm musicbrainz <command>`. For createdb.sh and the
  # other admin scripts (first run in the quadlets pillar).
  musicbrainz-mb-run:
    enabled: true
    path: /usr/local/sbin/mb-run
    owner: root
    group: root
    file_mode: '0755'
    config: |
      #!/bin/sh
      # Run a command in a temporary MusicBrainz Server container in the
      # musicbrainz pod: the equivalent of
      # "docker compose run --rm musicbrainz <command>".
      # Example: mb-run createdb.sh -fetch
      # Managed by Salt (write_environment, pillar/write_environment/server-02.sls).
      set -eu

      if [ $# -eq 0 ]; then
        echo "Usage: $0 <command> [<args>]" >&2
        exit 64
      fi

      # Image and environment of the musicbrainz container, as the quadlets
      # formula wrote them into its unit. The formula doubles % and $ in
      # Environment= values for systemd; undo that. Values with " or \ are
      # not handled (the pillar has none).
      unit=/etc/containers/systemd/musicbrainz/musicbrainz.container
      image=$(sed -n 's/^Image=//p' "$unit")
      [ -n "$image" ] || { echo "$0: no Image= in $unit" >&2; exit 1; }
      env=$(mktemp)
      trap 'rm -f "$env"' EXIT
      sed -n 's/^Environment="\(.*\)"$/\1/p' "$unit" \
        | sed -e 's/%%/%/g' -e 's/\$\$/$/g' > "$env"

      # The pod's own services, which the command talks to as db and valkey
      systemctl start musicbrainz-db.service musicbrainz-valkey.service

      tty=
      if [ -t 0 ]; then tty=--tty; fi

      podman run --rm --interactive $tty \
        --pod musicbrainz \
        --env-file "$env" \
        --volume /mnt/archive-1/stuff/musicbrainz/dbdump:/media/dbdump \
        "$image" "$@"
