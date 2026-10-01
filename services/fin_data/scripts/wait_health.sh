#!/bin/sh
# systemd ExecStartPost：等待 API 就绪（避免 unit 行内分号被 systemd 拆成多条指令）
set -eu
PORT="${1:-8000}"
token_file="${FIN_DATA_TOKEN_FILE:-$HOME/.fin-data/token}"
token=""
if [ -n "${FIN_DATA_TOKEN:-}" ]; then
    token="${FIN_DATA_TOKEN}"
elif [ -f "$token_file" ]; then
    token=$(tr -d '\r\n' < "$token_file" || true)
fi
i=0
while [ "$i" -lt 90 ]; do
    if [ -n "$token" ]; then
        curl -sf -H "X-Fin-Data-Token: ${token}" "http://127.0.0.1:${PORT}/health" >/dev/null
    else
        curl -sf "http://127.0.0.1:${PORT}/health" >/dev/null
    fi && exit 0
    sleep 1
    i=$((i + 1))
done
exit 1
