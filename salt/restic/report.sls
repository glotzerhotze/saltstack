# -*- coding: utf-8 -*-
# vim: ft=sls
#
# Show the latest snapshots of a client:
#   salt '*' state.apply restic.report
# or those of another machine whose password this host has (source.jinja):
#   salt rpi-02 state.apply restic.report pillar='{"restic": {"restore": {"from": "rpi-01"}}}'
{%- set tplroot = tpldir.split('/')[0] %}
{%- from tplroot ~ "/map.jinja" import restic with context %}
{%- from tplroot ~ "/source.jinja" import source with context %}
{%- set cmd = [restic.wrapper] + source.args + ['snapshots', '--compact', '--latest', '5'] %}

restic-report:
  cmd.run:
    - name: {{ cmd | map('quote') | join(' ') | json }}
    - cwd: {{ restic.user.home }}
{%- if source.foreign %}
    - stdin: {{ source.password | json }}
{%- else %}
    - runas: {{ restic.user.name }}
{%- endif %}
