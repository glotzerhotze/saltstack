{#- Installs chrony, writes chrony.conf from pillar and keeps chronyd running.
    On Debian the chrony package conflicts with systemd-timesyncd (both
    provide time-daemon), so installing it removes timesyncd. #}
{%- from tpldir ~ '/map.jinja' import chrony with context %}

chrony_package:
  pkg.installed:
    - name: {{ chrony.pkg | tojson }}

{#- chronyd -p parses the candidate file (and whatever confdir/include pull
    in), prints it and exits non-zero on a syntax error; the live file is
    only replaced if it passes. It does not touch the running daemon.
    The candidate is written next to chrony.conf, not to /tmp: Debian's
    AppArmor profile for chronyd only lets it read its own directories, so
    even as root it gets "Permission denied" on a file in /tmp. chronyd
    doesn't read stray files there (only confdir and sourcedir). #}
chrony_config:
  file.managed:
    - name: {{ chrony.config | tojson }}
    - contents: {{ chrony.lines | tojson }}
    - user: root
    - group: root
    - mode: '0644'
    - makedirs: True
    - check_cmd: chronyd -p -f
    - tmp_dir: {{ (chrony.config.rsplit('/', 1)[0] or '/') | tojson }}
    - require:
      - pkg: chrony_package

{#- chronyd has no reload for chrony.conf, so a change restarts it #}
chrony_service:
  service.running:
    - name: {{ chrony.service | tojson }}
    - enable: True
    - require:
      - pkg: chrony_package
    - watch:
      - file: chrony_config
