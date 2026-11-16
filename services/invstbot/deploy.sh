#!/bin/bash
# ============================================================
# InvstBot 独立部署单元；共享处理器源码，split 角色使用自己的 venv/.env。
# 用法: INVSTBOT_SERVICE_ROLE=api|control|gateway bash deploy.sh
#       [install|start|stop|restart|status|health|systemd-install]
#
# API/Gateway 可独立部署；同库仍只允许一个 combined/control 消费者，
# 并由数据库锁保护。combined 保留旧 myfund 切换方式；split 切换需先排空
# 旧实例并显式迁移，不会自动启动第二个 legacy worker。
# ============================================================

set -euo pipefail

INVSTBOT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="${INVSTBOT_APP_DIR:-$(cd "${INVSTBOT_DIR}/../myfund" && pwd)}"
ROLE="${INVSTBOT_SERVICE_ROLE:-combined}"
case "$ROLE" in combined|api|control|gateway) ;; *) echo "Invalid INVSTBOT_SERVICE_ROLE" >&2; exit 1;; esac
if [ "$ROLE" = combined ]; then
    VENV_DIR="${INVSTBOT_VENV_DIR:-${APP_DIR}/.venv}"
else
    VENV_DIR="${INVSTBOT_VENV_DIR:-${INVSTBOT_DIR}/.venv}"
fi
PID_FILE="${INVSTBOT_DIR}/.invstbot-${ROLE}.pid"
LOG_DIR="${INVSTBOT_DIR}/logs"
LOG_FILE="${LOG_DIR}/${ROLE}.log"
if [ "$ROLE" = combined ]; then
    PID_FILE="${INVSTBOT_DIR}/.invstbot.pid"
    LOG_FILE="${LOG_DIR}/uvicorn.log"
fi
HOST="${INVSTBOT_HOST:-${MYFUND_HOST:-0.0.0.0}}"
# 与 myfund 同端口：切换后 Nginx 无需改上游。
PORT="${INVSTBOT_PORT:-${MYFUND_PORT:-80}}"
if [ "$ROLE" = gateway ]; then
    HOST="${INVSTBOT_GATEWAY_HOST:-127.0.0.1}"
    PORT="${INVSTBOT_GATEWAY_PORT:-8092}"
fi
SERVICE_NAME="invstbot-api"
if [ "$ROLE" = control ]; then SERVICE_NAME="invstbot-control"; fi
if [ "$ROLE" = gateway ]; then SERVICE_NAME="invstbot-gateway"; fi
LEGACY_SERVICE="myfund"
LEGACY_PID_FILE="${APP_DIR}/.myfund.pid"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC} $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*"; }

_ensure_venv() {
    if [ ! -x "${VENV_DIR}/bin/python" ]; then
        error "未找到 ${VENV_DIR}/bin/python；split角色请独立安装 services/invstbot/requirements.txt"
        exit 1
    fi
}

cmd_install() {
    python3 -m venv "$VENV_DIR"
    "${VENV_DIR}/bin/python" -m pip install -r "${INVSTBOT_DIR}/requirements.txt"
}

_legacy_running() {
    if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet "$LEGACY_SERVICE" 2>/dev/null; then
        return 0
    fi
    if [ -f "$LEGACY_PID_FILE" ] && kill -0 "$(cat "$LEGACY_PID_FILE")" 2>/dev/null; then
        return 0
    fi
    return 1
}

_refuse_if_legacy_running() {
    if _legacy_running; then
        error "myfund 后端仍在运行；同库只能有一个实例。请用: bash deploy.sh cutover"
        exit 1
    fi
}

_get_pid() {
    if [ -f "$PID_FILE" ]; then
        local pid
        pid=$(cat "$PID_FILE")
        if kill -0 "$pid" 2>/dev/null; then
            echo "$pid"
            return 0
        fi
        rm -f "$PID_FILE"
    fi
    return 1
}

_uvicorn_args() {
    echo "invstbot_api.asgi:app --host ${HOST} --port ${PORT} --log-level info --timeout-graceful-shutdown 15"
}

cmd_start() {
    _ensure_venv
    if [ "$ROLE" = combined ] || [ "$ROLE" = control ]; then _refuse_if_legacy_running; fi
    if pid=$(_get_pid); then
        warn "InvstBot API 已在运行 (PID: ${pid})"
        return 0
    fi
    mkdir -p "$LOG_DIR"
    cd "$APP_DIR"
    if [ "$ROLE" = control ]; then
        INVSTBOT_SERVICE_ROLE=control PYTHONPATH="${INVSTBOT_DIR}:${APP_DIR}" nohup "${VENV_DIR}/bin/python" -m invstbot_api.control >> "$LOG_FILE" 2>&1 &
    elif [ "$ROLE" = gateway ]; then
        INVSTBOT_SERVICE_ROLE=gateway PYTHONPATH="${INVSTBOT_DIR}:${APP_DIR}" nohup "${VENV_DIR}/bin/python" -m invstbot_api.gateway >> "$LOG_FILE" 2>&1 &
    else
        # shellcheck disable=SC2046
        INVSTBOT_SERVICE_ROLE="$ROLE" PYTHONPATH="${INVSTBOT_DIR}:${APP_DIR}" nohup "${VENV_DIR}/bin/uvicorn" $(_uvicorn_args) >> "$LOG_FILE" 2>&1 &
    fi
    echo $! > "$PID_FILE"
    info "InvstBot API 已启动 (PID: $(cat "$PID_FILE"), 端口: ${PORT})"
}

cmd_stop() {
    if pid=$(_get_pid); then
        kill "$pid"
        rm -f "$PID_FILE"
        info "InvstBot API 已停止"
    else
        warn "InvstBot API 未运行"
    fi
}

cmd_status() {
    if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files "${SERVICE_NAME}.service" >/dev/null 2>&1; then
        systemctl status "$SERVICE_NAME" --no-pager || true
    elif pid=$(_get_pid); then
        info "InvstBot API 运行中 (PID: ${pid})"
    else
        warn "InvstBot API 未运行"
    fi
}

cmd_health() {
    if [ "$ROLE" = gateway ]; then
        "${VENV_DIR}/bin/python" -m invstbot_api.gateway --check
        return
    fi
    if [ "$ROLE" = control ]; then
        "${VENV_DIR}/bin/python" -c 'import json,os,sys; p=json.load(open(sys.argv[1])); assert p["role"]=="control" and p["ready"] is True; os.kill(p["pid"],0)' "${INVSTBOT_DIR}/.control-ready.json"
        return
    fi
    local url="http://127.0.0.1:${PORT}/api/health"
    if [ "$ROLE" = api ]; then
        url="http://127.0.0.1:${PORT}/api/health/ready"
    fi
    local attempt
    for attempt in 1 2 3 4 5 6 7 8 9 10; do
        if curl -fsS "$url" >/dev/null 2>&1; then
            info "健康检查通过: ${url}"
            return 0
        fi
        sleep 2
    done
    error "健康检查失败: ${url}"
    return 1
}

cmd_systemd_install() {
    _ensure_venv
    local service_file="/etc/systemd/system/${SERVICE_NAME}.service"
    mkdir -p "$LOG_DIR"
    info "安装 systemd 服务: ${service_file}"
    local exec_start="${VENV_DIR}/bin/uvicorn $(_uvicorn_args)"
    local legacy_env="EnvironmentFile=-${APP_DIR}/.env"
    local conflicts="Conflicts=${LEGACY_SERVICE}.service"
    if [ "$ROLE" = control ]; then exec_start="${VENV_DIR}/bin/python -m invstbot_api.control"; fi
    if [ "$ROLE" = gateway ]; then exec_start="${VENV_DIR}/bin/python -m invstbot_api.gateway"; fi
    if [ "$ROLE" = api ] || [ "$ROLE" = gateway ]; then conflicts=""; fi
    if [ "$ROLE" != combined ]; then legacy_env=""; fi
    cat > "$service_file" <<UNIT
[Unit]
Description=InvstBot API
After=network.target
${conflicts}
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
Type=simple
User=root
WorkingDirectory=${APP_DIR}
ExecStart=${exec_start}
Restart=always
RestartSec=5
Environment=PYTHONPATH=${INVSTBOT_DIR}:${APP_DIR}
Environment=INVSTBOT_SERVICE_ROLE=${ROLE}
Environment=INVSTBOT_ENV_FILE=${INVSTBOT_DIR}/.env
${legacy_env}
EnvironmentFile=-${INVSTBOT_DIR}/.env

StandardOutput=append:${LOG_FILE}
StandardError=append:${LOG_FILE}

[Install]
WantedBy=multi-user.target
UNIT
    systemctl daemon-reload
    info "已安装（未启用）。切换请运行: bash deploy.sh cutover"
}

cmd_cutover() {
    [ "$ROLE" = combined ] || { error "split角色请独立启用api/control单元；先停旧combined/myfund后由数据库Control锁互斥"; exit 1; }
    command -v systemctl >/dev/null 2>&1 || { error "cutover 需要 systemd"; exit 1; }
    [ -f "/etc/systemd/system/${SERVICE_NAME}.service" ] || cmd_systemd_install
    info "停止 ${LEGACY_SERVICE}，启动 ${SERVICE_NAME}"
    systemctl stop "$LEGACY_SERVICE" 2>/dev/null || true
    if [ -f "$LEGACY_PID_FILE" ] && kill -0 "$(cat "$LEGACY_PID_FILE")" 2>/dev/null; then
        kill "$(cat "$LEGACY_PID_FILE")" && rm -f "$LEGACY_PID_FILE"
    fi
    systemctl disable "$LEGACY_SERVICE" 2>/dev/null || true
    systemctl enable "$SERVICE_NAME"
    systemctl start "$SERVICE_NAME"
    if ! cmd_health; then
        error "InvstBot API 未通过健康检查，回滚到 ${LEGACY_SERVICE}"
        cmd_rollback
        exit 1
    fi
    info "切换完成：${SERVICE_NAME} 现在承载全部流量（含 myfund 旧路由，INVSTBOT_MOUNT_MYFUND_LEGACY=0 可关闭）"
}

cmd_rollback() {
    [ "$ROLE" = combined ] || { error "回退前先排空/停止control，再切新admission；不能自动复活旧执行"; exit 1; }
    command -v systemctl >/dev/null 2>&1 || { error "rollback 需要 systemd"; exit 1; }
    systemctl stop "$SERVICE_NAME" 2>/dev/null || true
    systemctl disable "$SERVICE_NAME" 2>/dev/null || true
    systemctl enable "$LEGACY_SERVICE"
    systemctl start "$LEGACY_SERVICE"
    info "已回滚到 ${LEGACY_SERVICE}"
}

case "${1:-}" in
    install) cmd_install ;;
    start) cmd_start ;;
    stop) cmd_stop ;;
    restart) cmd_stop; sleep 2; cmd_start ;;
    status) cmd_status ;;
    health) cmd_health ;;
    systemd-install) cmd_systemd_install ;;
    cutover) cmd_cutover ;;
    rollback) cmd_rollback ;;
    *)
        echo "用法: bash deploy.sh [start|stop|restart|status|health|systemd-install|cutover|rollback]"
        exit 1
        ;;
esac
