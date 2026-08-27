#!/usr/bin/env bash
# myfund 测试入口：逐文件子进程运行，隔离各模块的 env 与 DB（unittest discover 全量
# 加载会导致 os.environ["DB_PATH"] 在 import 期竞争、共享同一临时库）。
# 用法: ./run_tests.sh [单文件路径，默认 tests/ 下全部]
set -u
cd "$(dirname "$0")"
PY=.venv/bin/python
if [ $# -gt 0 ]; then
  files=("$@")
else
  files=(tests/test_*.py app/tests/test_*.py)
fi
failed=0
total=0
for f in "${files[@]}"; do
  mod="${f%.py}"
  mod="${mod//\//.}"
  # 只跑一次性安装/校验模块内的 test_*
  total=$((total + 1))
  if ! "$PY" -m unittest "$mod" -q >/tmp/myfund-test-$$.log 2>&1; then
    echo "FAIL: $mod"
    tail -12 /tmp/myfund-test-$$.log
    failed=$((failed + 1))
  else
    echo "OK:   $mod"
  fi
done
rm -f /tmp/myfund-test-$$.log
echo "----"
echo "modules: $total, failed: $failed"
exit $((failed > 0 ? 1 : 0))
