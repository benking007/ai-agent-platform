#!/usr/bin/env bash
set -euo pipefail

if [[ "${1:-}" != "--enable-now" ]]; then
  echo "usage: sudo $0 --enable-now" >&2
  echo "Copies and enables both reviewed rt-snapshot services." >&2
  exit 2
fi

if [[ "${EUID}" -ne 0 ]]; then
  echo "must run as root" >&2
  exit 1
fi

service_dir=/root/workspace/ai-agent-platform/services/fin_data
unit_dir="${service_dir}/install/systemd"

test -f /etc/fin-data-prod.env
test -x "${service_dir}/.venv/bin/python3"
test -f "${service_dir}/docs/rt_snapshot_ddl.sql"

install -m 0644 \
  "${unit_dir}/fin-data-rt-hk-snapshot.service" \
  /etc/systemd/system/fin-data-rt-hk-snapshot.service
install -m 0644 \
  "${unit_dir}/fin-data-rt-snapshot-minute.service" \
  /etc/systemd/system/fin-data-rt-snapshot-minute.service

systemctl daemon-reload
systemctl enable --now \
  fin-data-rt-hk-snapshot.service \
  fin-data-rt-snapshot-minute.service

systemctl --no-pager --full status \
  fin-data-rt-hk-snapshot.service \
  fin-data-rt-snapshot-minute.service
