#!/usr/bin/env bash
# InvstBot 测试入口：逐文件子进程运行，隔离各模块的 env 与 DB（unittest discover 全量
# 加载会导致 os.environ["DB_PATH"] 在 import 期竞争、共享同一临时库）。
# 用法:
#   ./run_tests.sh                         # 默认本地 MariaDB myfund_test_local
#   MYFUND_TEST_REMOTE=1 ./run_tests.sh    # 远程 RDS myfund_test（最终兼容验证）
#   ./run_tests.sh tests/test_db_mysql.py  # 单文件
#
# MYFUND_TEST_RESET=1（默认）：库缺表才 CREATE；每个测试子进程只清数据（DELETE），
# 不 DROP/重建业务表。schema 在下方预热一次。
#
# RUN_TESTS_CWD 指定运行目录（services/myfund/run_tests.sh 复用本脚本）；默认本目录。
set -u
cd "${RUN_TESTS_CWD:-$(dirname "$0")}"
# 远程/本地测试库都不能并行重置；其它 agent 的 run_tests.sh 会互相污染。
TEST_LOCK_FILE="${TMPDIR:-/tmp}/myfund-run-tests.lock"
TEST_LOCK_DIR=""
TEST_DB_FILE=""

_cleanup_test_lock() {
  if [ -n "$TEST_DB_FILE" ]; then
    rm -f "$TEST_DB_FILE" "${TEST_DB_FILE}-shm" "${TEST_DB_FILE}-wal"
  fi
  if [ -n "$TEST_LOCK_DIR" ] && [ -d "$TEST_LOCK_DIR" ]; then
    rm -f "$TEST_LOCK_DIR/pid"
    rmdir "$TEST_LOCK_DIR" 2>/dev/null || true
  fi
}

if command -v flock >/dev/null 2>&1; then
  exec 9>"$TEST_LOCK_FILE"
  if ! flock -n 9; then
    echo "FAIL: another run_tests.sh holds $TEST_LOCK_FILE" >&2
    exit 1
  fi
else
  # macOS 默认没有 flock；mkdir 是跨平台的原子锁。只有明确的失活 PID 才清理旧锁。
  TEST_LOCK_DIR="${TEST_LOCK_FILE}.d"
  if ! mkdir "$TEST_LOCK_DIR" 2>/dev/null; then
    lock_pid="$(sed -n '1p' "$TEST_LOCK_DIR/pid" 2>/dev/null || true)"
    if [[ "$lock_pid" =~ ^[0-9]+$ ]] && ! kill -0 "$lock_pid" 2>/dev/null; then
      rm -f "$TEST_LOCK_DIR/pid"
      rmdir "$TEST_LOCK_DIR" 2>/dev/null || true
      mkdir "$TEST_LOCK_DIR" 2>/dev/null || {
        echo "FAIL: another run_tests.sh holds $TEST_LOCK_DIR" >&2
        exit 1
      }
    else
      echo "FAIL: another run_tests.sh holds $TEST_LOCK_DIR" >&2
      exit 1
    fi
  fi
  printf '%s\n' "$$" >"$TEST_LOCK_DIR/pid"
fi
trap _cleanup_test_lock EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

_env_val() {
  # 读 .env 键（不覆盖已导出的环境变量）。密码不打印。
  local key="$1"
  K="$key" python3 -c "
from pathlib import Path
import os
key = os.environ['K']
if os.environ.get(key):
    print(os.environ[key], end='')
    raise SystemExit
p = Path('.env')
if not p.is_file():
    raise SystemExit
for line in p.read_text().splitlines():
    line = line.strip()
    if not line or line.startswith('#') or '=' not in line:
        continue
    k, _, v = line.partition('=')
    if k == key:
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ('\"', \"'\"):
            v = v[1:-1]
        print(v, end='')
        break
"
}

# 双库：默认本地 MariaDB；MYFUND_TEST_REMOTE=1 走 .env 里的 RDS + myfund_test。
# 已导出的 MYFUND_DB_* 仍可覆盖（便于临时指向别的库）。
export DB_ENGINE="${DB_ENGINE:-mysql}"
export MYFUND_TEST_RESET="${MYFUND_TEST_RESET:-1}"
export MYFUND_ALLOW_DEV_SECRET="${MYFUND_ALLOW_DEV_SECRET:-1}"
export MYFUND_SCHEDULER_ENABLED="${MYFUND_SCHEDULER_ENABLED:-0}"
# 部分测试会在 FastAPI lifespan 之前直接调用注册接口，因此仅放行弱密钥校验
# 不够：PyJWT 仍拒绝空 HMAC key。未显式提供时使用固定的测试专用密钥。
export JWT_SECRET="${JWT_SECRET:-myfund-test-only-hmac-secret-never-use-in-production}"
if [ "$DB_ENGINE" = sqlite ]; then
  echo "TEST_TARGET: isolated SQLite (one temporary DB per module)"
elif [ "${MYFUND_TEST_REMOTE:-0}" = "1" ]; then
  export MYFUND_DB_NAME="${MYFUND_DB_NAME:-myfund_test}"
  echo "TEST_TARGET: remote RDS  db=${MYFUND_DB_NAME}"
else
  _host="$(_env_val MYFUND_TEST_LOCAL_HOST)"
  _port="$(_env_val MYFUND_TEST_LOCAL_PORT)"
  _user="$(_env_val MYFUND_TEST_LOCAL_USER)"
  _pass="$(_env_val MYFUND_TEST_LOCAL_PASSWORD)"
  _name="$(_env_val MYFUND_TEST_LOCAL_NAME)"
  export MYFUND_DB_HOST="${MYFUND_DB_HOST:-${_host:-127.0.0.1}}"
  export MYFUND_DB_PORT="${MYFUND_DB_PORT:-${_port:-3306}}"
  export MYFUND_DB_USER="${MYFUND_DB_USER:-${_user:-myfund_test}}"
  export MYFUND_DB_PASSWORD="${MYFUND_DB_PASSWORD:-${_pass}}"
  export MYFUND_DB_NAME="${MYFUND_DB_NAME:-${_name:-myfund_test_local}}"
  echo "TEST_TARGET: local MariaDB  host=${MYFUND_DB_HOST} db=${MYFUND_DB_NAME} user=${MYFUND_DB_USER}"
fi
PY=.venv/bin/python
if [ $# -gt 0 ]; then
  files=("$@")
else
  files=(tests/test_*.py app/tests/test_*.py tests/report_regression/test_*.py)
fi

# 预建 schema（幂等，不清数据）；各模块 init_db 再按 RESET 清行。
if [ "$DB_ENGINE" = mysql ]; then
  MYFUND_TEST_RESET=0 "$PY" -c "from app.db import init_db; init_db()" \
    >/tmp/myfund-test-schema-$$.log 2>&1 || {
    echo "WARN: schema warmup failed (will rely on first module init_db)"
    tail -8 /tmp/myfund-test-schema-$$.log || true
  }
  rm -f /tmp/myfund-test-schema-$$.log
fi

failed=0
total=0
suite_start=$(date +%s)
for f in "${files[@]}"; do
  mod="${f%.py}"
  mod="${mod//\//.}"
  # 只跑一次性安装/校验模块内的 test_*
  total=$((total + 1))
  mod_start=$(date +%s)
  test_rc=0
  if [ "$DB_ENGINE" = sqlite ]; then
    # 未显式隔离会写入 data/myfund.db，导致污染开发数据且模块间固定 ID 冲突。
    TEST_DB_FILE="$(mktemp "${TMPDIR:-/tmp}/myfund-test.XXXXXX")"
    DB_PATH="$TEST_DB_FILE" "$PY" -m unittest "$mod" -q \
      >/tmp/myfund-test-$$.log 2>&1 || test_rc=$?
    rm -f "$TEST_DB_FILE" "${TEST_DB_FILE}-shm" "${TEST_DB_FILE}-wal"
    TEST_DB_FILE=""
  else
    "$PY" -m unittest "$mod" -q >/tmp/myfund-test-$$.log 2>&1 || test_rc=$?
  fi
  if [ "$test_rc" -ne 0 ]; then
    elapsed=$(( $(date +%s) - mod_start ))
    echo "FAIL: $mod  ${elapsed}s"
    tail -40 /tmp/myfund-test-$$.log
    failed=$((failed + 1))
  else
    elapsed=$(( $(date +%s) - mod_start ))
    echo "OK:   $mod  ${elapsed}s  $(grep -E '^Ran [0-9]+ tests?' /tmp/myfund-test-$$.log | tail -1 | cut -d' ' -f2) tests $(grep -oE 'skipped=[0-9]+' /tmp/myfund-test-$$.log | tail -1)"
  fi
done
rm -f /tmp/myfund-test-$$.log
suite_elapsed=$(( $(date +%s) - suite_start ))
echo "----"
echo "modules: $total, failed: $failed, elapsed: ${suite_elapsed}s"
exit $((failed > 0 ? 1 : 0))
