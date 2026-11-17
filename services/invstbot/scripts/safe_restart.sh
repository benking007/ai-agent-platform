#!/usr/bin/env bash
# myfund 安全重启：有活跃 chat job 时等待，避免 systemctl restart 打断运行中任务。
# 路径从本脚本解析，不依赖调用时 cwd。纯 bash + python3 标准库。
#
# 用法:
#   bash scripts/safe_restart.sh                 # 无活跃任务则重启；有则等待后重启
#   bash scripts/safe_restart.sh --check         # 只检查打印，不重启
#   bash scripts/safe_restart.sh --force         # 跳过检查直接重启
#   bash scripts/safe_restart.sh --timeout 600   # 等待活跃任务清空的上限（秒）
#
# 退出码:
#   0  检查通过 / 重启成功
#   1  等待超时仍有活跃任务（未重启）或重启后未就绪
#   2  参数错误
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MYFUND_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
JOBS_DIR="${MYFUND_JOB_DATA_DIR:-$MYFUND_ROOT/data/jobs}"
SERVICE_NAME="myfund"
HEALTH_URL="http://127.0.0.1:8010/api/health"
HEARTBEAT_STALE_SEC=180
DEFAULT_TIMEOUT=600
POLL_INTERVAL=10
READY_RETRIES=20
READY_SLEEP=2

FORCE=0
CHECK=0
TIMEOUT="$DEFAULT_TIMEOUT"

usage() {
  cat <<'EOF'
Usage: safe_restart.sh [--force] [--check] [--timeout N] [--help]

  默认        扫描 data/jobs/*/status.json；无活跃 running 任务则
              systemctl restart myfund 并等待就绪。有活跃任务则列出并
              每 10s 轮询，清空后自动重启；超时仍在跑则警告并退出 1，不重启。
  --check     只检查打印，不重启
  --force     跳过 running job 检查，直接重启
  --timeout N 等待活跃任务结束的上限秒数（默认 600）
  --help      本说明

活跃判定：status=running 且 heartbeat_ts 在 180s 内。
心跳超时的 running 任务视为 stale，单独提示，不阻塞重启。
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --force)
      FORCE=1
      shift
      ;;
    --check)
      CHECK=1
      shift
      ;;
    --timeout)
      if [ $# -lt 2 ] || ! [[ "$2" =~ ^[0-9]+$ ]] || [ "$2" -le 0 ]; then
        echo "ERROR: --timeout 需要正整数秒" >&2
        usage >&2
        exit 2
      fi
      TIMEOUT="$2"
      shift 2
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: 未知参数: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [ "$FORCE" -eq 1 ] && [ "$CHECK" -eq 1 ]; then
  echo "WARN: 同时指定 --force 与 --check，按 --check 处理（不重启）"
  FORCE=0
fi

scan_jobs() {
  python3 - "$JOBS_DIR" "$HEARTBEAT_STALE_SEC" <<'PY'
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

jobs_dir = Path(sys.argv[1])
stale_sec = float(sys.argv[2])
now = datetime.now(timezone.utc)


def parse_ts(raw):
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
        if value > 1e12:
            value /= 1000.0
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def fmt_dur(seconds):
    if seconds is None:
        return "-"
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h{minutes}m{secs}s"
    if minutes:
        return f"{minutes}m{secs}s"
    return f"{secs}s"


def session_of(payload):
    agent_run = payload.get("agent_run")
    if isinstance(agent_run, dict) and agent_run.get("session_id"):
        return str(agent_run.get("session_id"))
    if payload.get("session_id"):
        return str(payload.get("session_id"))
    return "-"


def started_of(payload):
    agent_run = payload.get("agent_run") if isinstance(payload.get("agent_run"), dict) else {}
    return (
        parse_ts(payload.get("started_at"))
        or parse_ts(agent_run.get("created_at_ms"))
        or parse_ts(agent_run.get("created_at"))
        or parse_ts(payload.get("updated_at"))
    )


active = []
stale = []
if jobs_dir.is_dir():
    for status_path in sorted(jobs_dir.glob("*/status.json")):
        try:
            payload = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        if str(payload.get("status") or "").strip().lower() != "running":
            continue
        heartbeat = parse_ts(payload.get("heartbeat_ts"))
        started = started_of(payload)
        elapsed = (now - started).total_seconds() if started else None
        hb_age = (now - heartbeat).total_seconds() if heartbeat else None
        record = {
            "job_id": status_path.parent.name,
            "session": session_of(payload),
            "elapsed": fmt_dur(elapsed),
            "heartbeat": str(payload.get("heartbeat_ts") or "-"),
            "hb_age": fmt_dur(hb_age) if hb_age is not None else "-",
        }
        if heartbeat is None or (hb_age is not None and hb_age > stale_sec):
            stale.append(record)
        else:
            active.append(record)


def emit(kind, rows):
    for row in rows:
        print(
            f"{kind}\t{row['job_id']}\t{row['session']}\t"
            f"{row['elapsed']}\t{row['heartbeat']}\t{row['hb_age']}"
        )


print(f"META\t{len(active)}\t{len(stale)}")
emit("ACTIVE", active)
emit("STALE", stale)
PY
}

print_scan() {
  local line kind job_id session elapsed heartbeat hb_age
  local printed_active=0 printed_stale=0
  ACTIVE_COUNT=0
  STALE_COUNT=0
  while IFS= read -r line; do
    kind="${line%%$'\t'*}"
    rest="${line#*$'\t'}"
    case "$kind" in
      META)
        ACTIVE_COUNT="${rest%%$'\t'*}"
        STALE_COUNT="${rest#*$'\t'}"
        ;;
      ACTIVE)
        if [ "$printed_active" -eq 0 ]; then
          echo "活跃 running 任务："
          printf "  %-40s %-38s %-10s %s\n" "job_id" "session" "elapsed" "heartbeat"
          printed_active=1
        fi
        IFS=$'\t' read -r job_id session elapsed heartbeat hb_age <<<"$rest"
        printf "  %-40s %-38s %-10s %s\n" "$job_id" "$session" "$elapsed" "$heartbeat"
        ;;
      STALE)
        if [ "$printed_stale" -eq 0 ]; then
          echo "stale running 任务（心跳超过 ${HEARTBEAT_STALE_SEC}s，不阻塞重启）："
          printf "  %-40s %-38s %-10s %s\n" "job_id" "session" "elapsed" "heartbeat (stale_age)"
          printed_stale=1
        fi
        IFS=$'\t' read -r job_id session elapsed heartbeat hb_age <<<"$rest"
        printf "  %-40s %-38s %-10s %s (age %s)\n" "$job_id" "$session" "$elapsed" "$heartbeat" "$hb_age"
        ;;
    esac
  done < <(scan_jobs)
}

wait_ready() {
  local i
  for i in $(seq 1 "$READY_RETRIES"); do
    if systemctl is-active --quiet "$SERVICE_NAME"; then
      if curl -fsS --max-time 3 "$HEALTH_URL" >/dev/null 2>&1; then
        echo "就绪：systemctl is-active=$SERVICE_NAME 且 $HEALTH_URL 通过（第 ${i}/${READY_RETRIES} 次）"
        return 0
      fi
    fi
    sleep "$READY_SLEEP"
  done
  echo "ERROR: 重启后未就绪（systemctl is-active 或 $HEALTH_URL 失败）" >&2
  systemctl is-active "$SERVICE_NAME" || true
  curl -fsS --max-time 3 "$HEALTH_URL" || true
  return 1
}

do_restart() {
  echo "执行：systemctl restart $SERVICE_NAME"
  systemctl restart "$SERVICE_NAME"
  wait_ready
}

echo "myfund 安全重启  jobs_dir=$JOBS_DIR  timeout=${TIMEOUT}s  heartbeat_stale=${HEARTBEAT_STALE_SEC}s"

if [ "$FORCE" -eq 1 ]; then
  echo "模式：--force 跳过 running job 检查"
  do_restart
  exit $?
fi

print_scan
echo "扫描结果：active=${ACTIVE_COUNT}  stale=${STALE_COUNT}"

if [ "$CHECK" -eq 1 ]; then
  if [ "${ACTIVE_COUNT:-0}" -eq 0 ]; then
    echo "无活跃 running 任务，可以安全重启（--check 未执行重启）"
  else
    echo "存在活跃 running 任务；--check 未执行重启"
  fi
  exit 0
fi

if [ "${ACTIVE_COUNT:-0}" -eq 0 ]; then
  echo "无活跃 running 任务，开始重启"
  do_restart
  exit $?
fi

echo "等待活跃任务结束（每 ${POLL_INTERVAL}s，上限 ${TIMEOUT}s）…"
start_ts="$(date +%s)"
deadline=$((start_ts + TIMEOUT))
while :; do
  now_ts="$(date +%s)"
  if [ "$now_ts" -ge "$deadline" ]; then
    echo "WARN: 等待 ${TIMEOUT}s 后仍有 ${ACTIVE_COUNT} 个活跃 running 任务，未执行重启"
    echo "请继续等待任务结束，或使用 --force 强制重启（会打断正在跑的 chat）"
    exit 1
  fi
  sleep "$POLL_INTERVAL"
  print_scan
  echo "扫描结果：active=${ACTIVE_COUNT}  stale=${STALE_COUNT}  waited=$(( $(date +%s) - start_ts ))s"
  if [ "${ACTIVE_COUNT:-0}" -eq 0 ]; then
    echo "活跃任务已清空，开始重启"
    do_restart
    exit $?
  fi
done
