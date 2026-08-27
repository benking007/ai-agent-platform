#!/usr/bin/env bash
# myfund 一站式质量门禁（agim quality_gate 对照物）。
# 路径从本脚本解析，不依赖调用时 cwd。
#
# 用法:
#   bash scripts/verify.sh                 # python + web
#   bash scripts/verify.sh --python-only
#   bash scripts/verify.sh --web-only
#   bash scripts/verify.sh --fix           # ruff check --fix + ruff format
#
# 退出码: 任一启用阶段失败则为非零。
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MYFUND_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
WEB_ROOT="$(cd "$MYFUND_ROOT/../../apps/myfund-web" && pwd)"
APP_DIR="$MYFUND_ROOT/app"

# 对齐既有调用：--ignore UP009（utf-8 coding 声明）。
# 另忽略本仓库存量风格债（E402 测试/延迟 import、E501、F401/F841），
# 且钉死 --select E,F：本机 ruff 0.16 默认规则面过宽（UP/B/DTZ 等 500+）。
# 不改应用代码；存量债只报不修。
RUFF_SELECT="E,F"
RUFF_IGNORE="UP009,E402,E501,F401,F841"

PYTHON_ONLY=0
WEB_ONLY=0
FIX=0

usage() {
  cat <<'EOF'
Usage: verify.sh [--python-only] [--web-only] [--fix] [--help]

  --python-only   只跑 ruff + run_tests.sh
  --web-only      只跑 npm run build + node --test src/lib/*.test.js
  --fix           ruff check --fix + ruff format（会改 Python 文件）
  --help          本说明

路径从脚本位置解析。约 2–4 分钟。
EOF
}

for arg in "$@"; do
  case "$arg" in
    --python-only) PYTHON_ONLY=1 ;;
    --web-only) WEB_ONLY=1 ;;
    --fix) FIX=1 ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "unknown flag: $arg" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [ "$PYTHON_ONLY" -eq 1 ] && [ "$WEB_ONLY" -eq 1 ]; then
  echo "不能同时指定 --python-only 与 --web-only" >&2
  exit 2
fi

find_ruff() {
  if [ -x "$MYFUND_ROOT/.venv/bin/ruff" ]; then
    echo "$MYFUND_ROOT/.venv/bin/ruff"
    return 0
  fi
  if command -v ruff >/dev/null 2>&1; then
    command -v ruff
    return 0
  fi
  return 1
}

find_node() {
  if command -v node >/dev/null 2>&1; then
    command -v node
    return 0
  fi
  return 1
}

PHASE_PYTHON="SKIP"
PHASE_WEB="SKIP"
PY_DETAIL=""
WEB_DETAIL=""
OVERALL=0

ts() { date '+%H:%M:%S'; }

run_python() {
  local ruff rc=0
  local check_rc=0 fmt_rc=0 test_rc=0
  if ! ruff="$(find_ruff)"; then
    echo "[$(ts)] FAIL  ruff 未找到（期望 $MYFUND_ROOT/.venv/bin/ruff）"
    PHASE_PYTHON="FAIL"
    PY_DETAIL="ruff missing"
    OVERALL=1
    return
  fi

  echo "[$(ts)] python  ruff=$ruff"
  echo "[$(ts)] ruff check $APP_DIR --select $RUFF_SELECT --ignore $RUFF_IGNORE"
  if [ "$FIX" -eq 1 ]; then
    "$ruff" check "$APP_DIR" --select "$RUFF_SELECT" --ignore "$RUFF_IGNORE" --fix
    check_rc=$?
    echo "[$(ts)] ruff format $APP_DIR"
    "$ruff" format "$APP_DIR"
    fmt_rc=$?
  else
    "$ruff" check "$APP_DIR" --select "$RUFF_SELECT" --ignore "$RUFF_IGNORE"
    check_rc=$?
    echo "[$(ts)] ruff format --check $APP_DIR"
    "$ruff" format --check "$APP_DIR"
    fmt_rc=$?
  fi

  echo "[$(ts)] ./run_tests.sh"
  (
    cd "$MYFUND_ROOT" || exit 1
    ./run_tests.sh
  )
  test_rc=$?

  # format --check：存量约 30+ 文件未对齐。不改应用代码，故默认只报不挡门禁。
  # --fix 时 format 写入失败仍算阶段失败。
  if [ "$fmt_rc" -ne 0 ] && [ "$FIX" -eq 0 ]; then
    echo "[$(ts)] WARN  ruff format --check 失败（仓库既有格式债，只报不改；--fix 才会写入）"
  fi
  PY_DETAIL="ruff_check=$check_rc format=$fmt_rc tests=$test_rc"
  if [ "$check_rc" -eq 0 ] && [ "$test_rc" -eq 0 ] && { [ "$FIX" -eq 0 ] || [ "$fmt_rc" -eq 0 ]; }; then
    PHASE_PYTHON="PASS"
  else
    PHASE_PYTHON="FAIL"
    OVERALL=1
  fi
  echo "[$(ts)] python phase $PHASE_PYTHON  ($PY_DETAIL)"
}

run_web() {
  local node rc_build=0 rc_test=0
  if ! node="$(find_node)"; then
    echo "[$(ts)] FAIL  node 未找到"
    PHASE_WEB="FAIL"
    WEB_DETAIL="node missing"
    OVERALL=1
    return
  fi
  if [ ! -f "$WEB_ROOT/package.json" ]; then
    echo "[$(ts)] FAIL  前端目录不存在: $WEB_ROOT"
    PHASE_WEB="FAIL"
    WEB_DETAIL="web root missing"
    OVERALL=1
    return
  fi

  echo "[$(ts)] web  dir=$WEB_ROOT  node=$node"
  echo "[$(ts)] npm run build"
  (
    cd "$WEB_ROOT" || exit 1
    npm run build
  )
  rc_build=$?

  echo "[$(ts)] node --test src/lib/*.test.js"
  (
    cd "$WEB_ROOT" || exit 1
    # 保持 glob 由 bash 展开；无测试文件则失败
    shopt -s nullglob
    tests=(src/lib/*.test.js)
    if [ "${#tests[@]}" -eq 0 ]; then
      echo "no src/lib/*.test.js" >&2
      exit 1
    fi
    "$node" --test "${tests[@]}"
  )
  rc_test=$?

  WEB_DETAIL="build=$rc_build node_test=$rc_test"
  if [ "$rc_build" -eq 0 ] && [ "$rc_test" -eq 0 ]; then
    PHASE_WEB="PASS"
  else
    PHASE_WEB="FAIL"
    OVERALL=1
  fi
  echo "[$(ts)] web phase $PHASE_WEB  ($WEB_DETAIL)"
}

echo "myfund verify"
echo "  root=$MYFUND_ROOT"
echo "  web=$WEB_ROOT"
echo "  flags: python_only=$PYTHON_ONLY web_only=$WEB_ONLY fix=$FIX"

START_EPOCH="$(date +%s)"

if [ "$WEB_ONLY" -eq 0 ]; then
  echo "==== phase 1 python ===="
  run_python
fi
if [ "$PYTHON_ONLY" -eq 0 ]; then
  echo "==== phase 2 web ===="
  run_web
fi

END_EPOCH="$(date +%s)"
ELAPSED="$((END_EPOCH - START_EPOCH))"

echo "==== phase 3 summary ===="
echo "  python: $PHASE_PYTHON${PY_DETAIL:+  ($PY_DETAIL)}"
echo "  web:    $PHASE_WEB${WEB_DETAIL:+  ($WEB_DETAIL)}"
if [ "$OVERALL" -eq 0 ]; then
  echo "  overall: PASS  ${ELAPSED}s"
else
  echo "  overall: FAIL  ${ELAPSED}s"
fi
exit "$OVERALL"
