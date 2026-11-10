#!/bin/bash
# ============================================================
# fin-data 部署管理脚本
# 用法: bash deploy.sh [install|start|stop|restart|status|logs|init-db|health|systemd-install]
# ============================================================

set -euo pipefail

FIN_DATA_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV_DIR="${FIN_DATA_DIR}/.venv"
PID_FILE="${FIN_DATA_DIR}/.fin-data.pid"
LOG_DIR="${FIN_DATA_DIR}/logs"
LOG_FILE="${LOG_DIR}/uvicorn.log"
# Dashboard (:8001) is the supported browser entry and proxies to this service.
# Bind loopback by default; explicit FIN_DATA_HOST=0.0.0.0 is required for a
# separately TLS-terminated external API deployment.
HOST="${FIN_DATA_HOST:-127.0.0.1}"
PORT="${FIN_DATA_PORT:-8000}"
SERVICE_NAME="fin-data"
# uvicorn 只从这些直连地址采信 X-Forwarded-*。默认仅本机反代；禁止 *，
# 否则任意客户端都能把 client.host 伪造成 127.0.0.1。
FORWARDED_ALLOW_IPS="${FIN_DATA_FORWARDED_ALLOW_IPS:-127.0.0.1}"

# 颜色输出
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC} $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*"; }

case "$FORWARDED_ALLOW_IPS" in
    *\**)
        error "FIN_DATA_FORWARDED_ALLOW_IPS 必须是明确的代理地址列表，不能是 *"
        exit 1
        ;;
esac

_ensure_venv() {
    if [ ! -d "$VENV_DIR" ]; then
        error "虚拟环境未创建，请先运行: bash deploy.sh install"
        exit 1
    fi
}

_curl_api() {
    # 直连 /health 时带上 token。旁路关闭后，无头的 curl 会得到 401。
    local token=""
    local token_file="${FIN_DATA_TOKEN_FILE:-${HOME}/.fin-data/token}"
    local -a auth=()
    if [ -n "${FIN_DATA_TOKEN:-}" ]; then
        token="${FIN_DATA_TOKEN}"
    elif [ -f "$token_file" ]; then
        token="$(tr -d '\r\n' < "$token_file" || true)"
    fi
    if [ -n "$token" ]; then
        auth=(-H "X-Fin-Data-Token: ${token}")
    fi
    curl "${auth[@]}" "$@"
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

cmd_install() {
    info "开始安装 fin-data..."

    # 创建虚拟环境
    if [ ! -d "$VENV_DIR" ]; then
        info "创建 Python 虚拟环境..."
        python3 -m venv "$VENV_DIR"
    fi

    # 安装依赖
    info "安装 Python 依赖..."
    "${VENV_DIR}/bin/pip" install --upgrade pip -q
    "${VENV_DIR}/bin/pip" install -r "${FIN_DATA_DIR}/requirements.txt" -q

    # 初始化数据库和目录
    cmd_init_db

    info "安装完成!"
    echo ""
    info "后续操作:"
    echo "  bash deploy.sh start          # 启动服务"
    echo "  bash deploy.sh systemd-install # 安装为 systemd 守护服务"
}

cmd_init_db() {
    _ensure_venv
    info "初始化数据库和数据目录..."
    cd "$FIN_DATA_DIR"
    "${VENV_DIR}/bin/python3" -c "from core.db import init_db; init_db(); print('数据库初始化完成')"

    # 验证
    local db_path="${FIN_DATA_DIR}/data/fin_data.db"
    if [ -f "$db_path" ]; then
        local table_count
        table_count=$(sqlite3 "$db_path" "SELECT COUNT(*) FROM sqlite_master WHERE type='table';" 2>/dev/null || echo "0")
        info "数据库已创建: ${db_path} (${table_count} 张表)"
    else
        error "数据库创建失败"
        exit 1
    fi
}

cmd_start() {
    _ensure_venv

    if pid=$(_get_pid); then
        warn "服务已在运行 (PID: ${pid})"
        return 0
    fi

    mkdir -p "$LOG_DIR"
    info "启动 fin-data 服务 (${HOST}:${PORT})..."
    cd "$FIN_DATA_DIR"

    # 读取 .env（DB 密码、管理密码、雪球 Cookie 等敏感配置）
    # 采用手动解析，避免 `source .env` 在 value 含 `;` / `$` / 空格时被 shell 误解释成命令
    if [ -f "${FIN_DATA_DIR}/.env" ]; then
        info "加载 .env"
        while IFS= read -r _line || [ -n "$_line" ]; do
            # 去首尾空白
            _line="${_line#"${_line%%[![:space:]]*}"}"
            _line="${_line%"${_line##*[![:space:]]}"}"
            case "$_line" in
                ''|\#*) continue ;;          # 空行或注释
                *=*) ;;
                *)       continue ;;           # 不是 KEY=VALUE 格式
            esac
            _key="${_line%%=*}"
            _val="${_line#*=}"
            # 合法 KEY 限制为 [A-Za-z_][A-Za-z0-9_]*
            case "$_key" in
                ""|*[!A-Za-z0-9_]*|[0-9]*) continue ;;
            esac
            # 去掉外层成对引号（单引号或双引号），不解释内部
            case "$_val" in
                \"*\") _val="${_val#\"}"; _val="${_val%\"}" ;;
                \'*\') _val="${_val#\'}"; _val="${_val%\'}" ;;
            esac
            export "$_key=$_val"
        done < "${FIN_DATA_DIR}/.env"
        unset _line _key _val
    fi

    if [ -z "${FIN_DATA_ADMIN_PASSWORD:-}" ]; then
        warn "未设置 FIN_DATA_ADMIN_PASSWORD，定时任务写操作会被服务端拒绝 (503)"
        warn "请在 .env 中填写 FIN_DATA_ADMIN_PASSWORD=... 后重启"
    fi

    nohup "${VENV_DIR}/bin/uvicorn" app.main:app \
        --host "$HOST" --port "$PORT" \
        --proxy-headers \
        --forwarded-allow-ips "$FORWARDED_ALLOW_IPS" \
        --log-level info \
        >> "$LOG_FILE" 2>&1 &
    echo $! > "$PID_FILE"
    sleep 2

    if pid=$(_get_pid); then
        info "服务已启动 (PID: ${pid})"
        # 等待 /health 可达（最多 15 秒）
        info "等待 API 就绪..."
        local i=0
        while [ $i -lt 15 ]; do
            if _curl_api -sf "http://127.0.0.1:${PORT}/health" > /dev/null 2>&1; then
                if listen_pid=$(_get_listen_pid); then
                    echo "$listen_pid" > "$PID_FILE"
                fi
                info "API 就绪 ✓"
                return 0
            fi
            sleep 1
            i=$((i + 1))
        done
        warn "进程已启动但 /health 15 秒内未响应，请检查日志: tail -50 ${LOG_FILE}"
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
        local resp
        if resp=$(_curl_api -sf "http://127.0.0.1:${PORT}/health" 2>/dev/null); then
            local status
            status=$(echo "$resp" | python3 -c "import sys,json;print(json.load(sys.stdin).get('status','?'))" 2>/dev/null || echo "?")
            if [ "$status" = "ok" ]; then
                info "健康状态: ok ✓"
            else
                warn "健康状态: ${status} (部分组件异常)"
                echo "$resp" | python3 -m json.tool 2>/dev/null || echo "$resp"
            fi
        else
            warn "进程存在但 /health 不响应"
        fi
    else
        echo "服务未运行"
    fi
}

cmd_health() {
    info "检查 fin-data 健康状态..."
    local resp
    local http_code
    http_code=$(_curl_api -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:${PORT}/health" 2>/dev/null || echo "000")
    resp=$(_curl_api -sf "http://127.0.0.1:${PORT}/health" 2>/dev/null || echo "")
    if [ "$http_code" = "200" ]; then
        info "健康状态: ok ✓"
        echo "$resp" | python3 -m json.tool 2>/dev/null || echo "$resp"
    elif [ "$http_code" = "503" ]; then
        warn "服务降级 (503):"
        echo "$resp" | python3 -m json.tool 2>/dev/null || echo "$resp"
        exit 1
    else
        error "无法连接 http://127.0.0.1:${PORT}/health (HTTP ${http_code})"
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
Description=Fin-Data Financial Database API
After=network.target
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
Type=simple
User=root
WorkingDirectory=${FIN_DATA_DIR}
ExecStart=${VENV_DIR}/bin/uvicorn app.main:app --host ${HOST} --port ${PORT} --proxy-headers --forwarded-allow-ips ${FORWARDED_ALLOW_IPS} --log-level info
ExecStartPost=${FIN_DATA_DIR}/scripts/wait_health.sh ${PORT}
Restart=always
RestartSec=5
# 不设 WatchdogSec：需主进程定期 sd_notify(WATCHDOG=1)，否则会被 systemd 杀掉
Environment=PYTHONPATH=${FIN_DATA_DIR}
# 从 ${FIN_DATA_DIR}/.env 读取敏感配置（FIN_DATA_ADMIN_PASSWORD、DB_PASSWORD 等）
# 若文件不存在 systemd 会忽略（不会启动失败），请确保已执行 cp .env.example .env 并填值
# cron 任务子进程的地址空间上限（RLIMIT_AS）由 cron/cron_store.py 施加，默认 1GiB。
# 只作用于单次任务子进程，不限制本服务父进程。未写入环境变量时用代码里的默认值。
# 覆盖：在 EnvironmentFile 中设置 FIN_DATA_CRON_MEMORY_MAX（字节，或 K/M/G 后缀，1024 进制），例如 1536M。
EnvironmentFile=-${FIN_DATA_DIR}/.env

StandardOutput=append:${FIN_DATA_DIR}/logs/uvicorn.log
StandardError=append:${FIN_DATA_DIR}/logs/uvicorn.log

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
        echo "  init-db          仅初始化数据库（创建表和目录）"
        echo "  start            启动服务（前台 PID 模式）"
        echo "  stop             停止服务"
        echo "  restart          重启服务"
        echo "  status           查看服务状态"
        echo "  health           检查 API 健康"
        echo "  logs             查看日志（tail -f）"
        echo "  systemd-install  安装为 systemd 守护服务"
        ;;
esac
