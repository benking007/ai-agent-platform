#!/bin/bash
# ============================================================
# InvstBot API 部署单元（同机部署，复用 services/myfund 的代码、venv 与 .env）
# 用法: bash deploy.sh [start|stop|restart|status|health|systemd-install|cutover|rollback]
#
# 同一数据库只能跑一个后端实例：启动时的孤儿回收会把其它实例在跑的
# 自动化/对话任务当作孤儿收口。所以 InvstBot 单元是「替换」myfund 进程，
# 不是与它并行；start/cutover 会拒绝在 myfund 仍在运行时启动。
# ============================================================

set -euo pipefail

INVSTBOT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="${INVSTBOT_APP_DIR:-$(cd "${INVSTBOT_DIR}/../myfund" && pwd)}"
VENV_DIR="${INVSTBOT_VENV_DIR:-${APP_DIR}/.venv}"
PID_FILE="${INVSTBOT_DIR}/.invstbot.pid"
LOG_DIR="${INVSTBOT_DIR}/logs"
LOG_FILE="${LOG_DIR}/uvicorn.log"
HOST="${INVSTBOT_HOST:-${MYFUND_HOST:-0.0.0.0}}"
# 与 myfund 同端口：切换后 Nginx 无需改上游。
PORT="${INVSTBOT_PORT:-${MYFUND_PORT:-80}}"
SERVICE_NAME="invstbot-api"
LEGACY_SERVICE="myfund"
LEGACY_PID_FILE="${APP_DIR}/.myfund.pid"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC} $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*"; }

_ensure_venv() {
    if [ ! -x "${VENV_DIR}/bin/uvicorn" ]; then
        error "未找到 ${VENV_DIR}/bin/uvicorn，请先在 services/myfund 运行: bash deploy.sh install"
        exit 1
    fi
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
    _refuse_if_legacy_running
    if pid=$(_get_pid); then
        warn "InvstBot API 已在运行 (PID: ${pid})"
        return 0
    fi
    mkdir -p "$LOG_DIR"
    cd "$APP_DIR"
    # shellcheck disable=SC2046
    PYTHONPATH="${INVSTBOT_DIR}:${APP_DIR}" nohup "${VENV_DIR}/bin/uvicorn" $(_uvicorn_args) \
        >> "$LOG_FILE" 2>&1 &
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
    local url="http://127.0.0.1:${PORT}/api/health"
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
    cat > "$service_file" <<UNIT
[Unit]
Description=InvstBot API
After=network.target
Conflicts=${LEGACY_SERVICE}.service
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
Type=simple
User=root
WorkingDirectory=${APP_DIR}
ExecStart=${VENV_DIR}/bin/uvicorn $(_uvicorn_args)
Restart=always
RestartSec=5
Environment=PYTHONPATH=${INVSTBOT_DIR}:${APP_DIR}
EnvironmentFile=-${APP_DIR}/.env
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
    command -v systemctl >/dev/null 2>&1 || { error "rollback 需要 systemd"; exit 1; }
    systemctl stop "$SERVICE_NAME" 2>/dev/null || true
    systemctl disable "$SERVICE_NAME" 2>/dev/null || true
    systemctl enable "$LEGACY_SERVICE"
    systemctl start "$LEGACY_SERVICE"
    info "已回滚到 ${LEGACY_SERVICE}"
}

case "${1:-}" in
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
