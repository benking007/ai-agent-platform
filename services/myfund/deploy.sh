#!/bin/bash
# ============================================================
# myfund 部署管理脚本（参照 services/fin_data/deploy.sh 风格）
# 用法: bash deploy.sh [install|start|stop|restart|status|health|logs|init-db|systemd-install]
# ============================================================

set -euo pipefail

MYFUND_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV_DIR="${MYFUND_DIR}/.venv"
PID_FILE="${MYFUND_DIR}/.myfund.pid"
LOG_DIR="${MYFUND_DIR}/logs"
LOG_FILE="${LOG_DIR}/uvicorn.log"
HOST="${MYFUND_HOST:-0.0.0.0}"
# 默认端口 80（域名直指）：8002 已被 resonance.service 常驻占用（勿改回 8002）；可用 MYFUND_PORT 覆盖
PORT="${MYFUND_PORT:-80}"
SERVICE_NAME="myfund"

# 颜色输出
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC} $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*"; }

_ensure_venv() {
    if [ ! -d "$VENV_DIR" ]; then
        error "虚拟环境未创建，请先运行: bash deploy.sh install"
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
    if pid=$(_get_listen_pid); then
        echo "$pid" > "$PID_FILE"
        echo "$pid"
        return 0
    fi
    return 1
}

_get_listen_pid() {
    local pid
    pid=$(ss -ltnp "( sport = :${PORT} )" 2>/dev/null | sed -n 's/.*pid=\([0-9]\+\).*/\1/p' | head -n 1)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        echo "$pid"
        return 0
    fi
    return 1
}

# 手动解析 .env（避免 `source .env` 在 value 含 `;` / `$` / 空格时被误解释）
_load_env() {
    if [ -f "${MYFUND_DIR}/.env" ]; then
        info "加载 .env"
        while IFS= read -r _line || [ -n "$_line" ]; do
            _line="${_line#"${_line%%[![:space:]]*}"}"
            _line="${_line%"${_line##*[![:space:]]}"}"
            case "$_line" in
                ''|\#*) continue ;;
                *=*) ;;
                *)       continue ;;
            esac
            _key="${_line%%=*}"
            _val="${_line#*=}"
            case "$_key" in
                ""|*[!A-Za-z0-9_]*|[0-9]*) continue ;;
            esac
            case "$_val" in
                \"*\") _val="${_val#\"}"; _val="${_val%\"}" ;;
                \'*\') _val="${_val#\'}"; _val="${_val%\'}" ;;
            esac
            export "$_key=$_val"
        done < "${MYFUND_DIR}/.env"
        unset _line _key _val
    fi
}

cmd_install() {
    info "开始安装 myfund..."

    if [ ! -d "$VENV_DIR" ]; then
        info "创建 Python 虚拟环境..."
        python3 -m venv "$VENV_DIR"
    fi

    info "安装 Python 依赖..."
    "${VENV_DIR}/bin/pip" install --upgrade pip -q
    "${VENV_DIR}/bin/pip" install -r "${MYFUND_DIR}/requirements.txt" -q

    cmd_init_db

    info "安装完成!"
    echo ""
    info "后续操作:"
    echo "  bash deploy.sh start           # 启动服务 (${PORT})"
    echo "  bash deploy.sh systemd-install # 安装为 systemd 守护服务"
}

cmd_init_db() {
    _ensure_venv
    info "初始化数据库（首次启动也会自动建表）..."
    cd "$MYFUND_DIR"
    "${VENV_DIR}/bin/python3" -c "from app.db import init_db; init_db(); print('数据库初始化完成')"

    local db_path="${MYFUND_DIR}/data/myfund.db"
    if [ -f "$db_path" ]; then
        info "数据库已创建: ${db_path}"
    else
        warn "未找到默认数据库 ${db_path}（若已通过 DB_PATH 覆盖路径属正常）"
    fi
}

# Run under the same non-root account as the sandboxed browser worker/service.
# Deliberately never add --no-sandbox. System packages may need administrator
# installation first: .venv/bin/python -m playwright install-deps chromium.
cmd_install_micro_browser() {
    _ensure_venv
    info "安装微投研自测/网页读取使用的 Chromium..."
    "${VENV_DIR}/bin/python3" -m playwright install chromium
    if [ "$(id -u)" = "0" ] && [ "$(uname -s)" = "Linux" ]; then
        warn "Chromium 沙箱必须由非 root 账号运行；当前 root 服务将拒绝生成，不会绕过沙箱。请参阅 docs/mybot-micro-research.md。"
    fi
}

cmd_start() {
    _ensure_venv
    _load_env

    if pid=$(_get_pid); then
        warn "服务已在运行 (PID: ${pid})"
        return 0
    fi

    mkdir -p "$LOG_DIR"
    info "启动 myfund 服务 (${HOST}:${PORT})..."
    cd "$MYFUND_DIR"

    nohup "${VENV_DIR}/bin/uvicorn" app.main:app \
        --host "$HOST" --port "$PORT" \
        --timeout-graceful-shutdown 15 \
        --log-level info \
        >> "$LOG_FILE" 2>&1 &
    echo $! > "$PID_FILE"
    sleep 2

    if pid=$(_get_pid); then
        info "服务已启动 (PID: ${pid})"
        info "等待 API 就绪..."
        local i=0
        while [ $i -lt 15 ]; do
            if curl -sf "http://127.0.0.1:${PORT}/api/health" > /dev/null 2>&1; then
                if listen_pid=$(_get_listen_pid); then
                    echo "$listen_pid" > "$PID_FILE"
                fi
                info "API 就绪 OK"
                return 0
            fi
            sleep 1
            i=$((i + 1))
        done
        warn "进程已启动但 /api/health 15 秒内未响应，请检查日志: tail -50 ${LOG_FILE}"
    else
        error "启动失败，查看日志: tail -50 ${LOG_FILE}"
        exit 1
    fi
}

cmd_stop() {
    if pid=$(_get_pid); then
        info "停止服务 (PID: ${pid})..."
        kill "$pid"
        local i=0
        while kill -0 "$pid" 2>/dev/null && [ $i -lt 10 ]; do
            sleep 1
            i=$((i + 1))
        done
        if kill -0 "$pid" 2>/dev/null; then
            warn "强制终止..."
            kill -9 "$pid" 2>/dev/null || true
        fi
        rm -f "$PID_FILE"
        info "服务已停止"
    else
        info "服务未在运行"
    fi
}

cmd_restart() {
    cmd_stop
    sleep 1
    cmd_start
}

cmd_status() {
    if pid=$(_get_pid); then
        info "服务运行中 (PID: ${pid})"
        if curl -sf "http://127.0.0.1:${PORT}/api/health" > /dev/null 2>&1; then
            info "健康状态: ok"
        else
            warn "进程存在但 /api/health 不响应"
        fi
    else
        echo "服务未运行"
    fi
}

cmd_health() {
    local http_code
    http_code=$(curl -sf -o /dev/null -w "%{http_code}" "http://127.0.0.1:${PORT}/api/health" 2>/dev/null || echo "000")
    if [ "$http_code" = "200" ]; then
        info "健康状态: ok"
        curl -sf "http://127.0.0.1:${PORT}/api/health" | python3 -m json.tool
    else
        error "无法连接 http://127.0.0.1:${PORT}/api/health (HTTP ${http_code})"
        exit 1
    fi
}

cmd_logs() {
    if [ -f "$LOG_FILE" ]; then
        tail -f "$LOG_FILE"
    else
        error "日志文件不存在: ${LOG_FILE}"
        exit 1
    fi
}

cmd_systemd_install() {
    _ensure_venv
    local service_file="/etc/systemd/system/${SERVICE_NAME}.service"

    info "安装 systemd 服务: ${service_file}"
    cat > "$service_file" <<UNIT
[Unit]
Description=myfund Backend API (自选股/自选基金 + 诊断自动化)
After=network.target
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
Type=simple
User=root
WorkingDirectory=${MYFUND_DIR}
ExecStart=${VENV_DIR}/bin/uvicorn app.main:app --host ${HOST} --port ${PORT} --log-level info --timeout-graceful-shutdown 15
Restart=always
RestartSec=5
Environment=PYTHONPATH=${MYFUND_DIR}
EnvironmentFile=-${MYFUND_DIR}/.env

StandardOutput=append:${MYFUND_DIR}/logs/uvicorn.log
StandardError=append:${MYFUND_DIR}/logs/uvicorn.log

[Install]
WantedBy=multi-user.target
UNIT

    systemctl daemon-reload
    systemctl enable "$SERVICE_NAME"
    info "systemd 服务已安装并启用"
    echo ""
    info "管理命令:"
    echo "  systemctl start ${SERVICE_NAME}"
    echo "  systemctl stop ${SERVICE_NAME}"
    echo "  systemctl restart ${SERVICE_NAME}"
    echo "  systemctl status ${SERVICE_NAME}"
    echo "  journalctl -u ${SERVICE_NAME} -f"
}

# ---- 入口 ----
case "${1:-help}" in
    install)         cmd_install ;;
    install-micro-browser) cmd_install_micro_browser ;;
    init-db)         cmd_init_db ;;
    start)           cmd_start ;;
    stop)            cmd_stop ;;
    restart)         cmd_restart ;;
    status)          cmd_status ;;
    health)          cmd_health ;;
    logs)            cmd_logs ;;
    systemd-install) cmd_systemd_install ;;
    *)
        echo "用法: bash deploy.sh <command>"
        echo ""
        echo "命令:"
        echo "  install          创建虚拟环境、安装依赖、初始化数据库"
        echo "  install-micro-browser 安装微投研无头浏览器（非 root 沙箱运行）"
        echo "  init-db          仅初始化数据库（创建表和目录）"
        echo "  start            启动服务（后台 PID 模式）"
        echo "  stop             停止服务"
        echo "  restart          重启服务"
        echo "  status           查看服务状态"
        echo "  health           检查 API 健康"
        echo "  logs             查看日志（tail -f）"
        echo "  systemd-install  安装为 systemd 守护服务"
        ;;
esac
