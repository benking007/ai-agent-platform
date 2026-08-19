#!/bin/sh
# systemd ExecStartPost：等待 API 就绪（避免 unit 行内分号被 systemd 拆成多条指令）
set -eu
PORT="${1:-8000}"
i=0
while [ "$i" -lt 90 ]; do
    if curl -sf "http://127.0.0.1:${PORT}/health" >/dev/null; then
        exit 0
    fi
    sleep 1
    i=$((i + 1))
done
exit 1
