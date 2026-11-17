#!/usr/bin/env bash
# myfund 测试入口：用 services/invstbot/run_tests.sh 在本目录逐模块运行（同一测试库、锁与环境）。
# 用法: ./run_tests.sh [tests/test_x.py ...]
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
invstbot="$(cd "${here}/../invstbot" && pwd)"
if [ $# -eq 0 ]; then
  set -- "${here}"/tests/test_*.py
  set -- "${@#"${here}/"}"
fi
export PYTHONPATH="${here}:${invstbot}${PYTHONPATH:+:${PYTHONPATH}}"
RUN_TESTS_CWD="$here" exec "${invstbot}/run_tests.sh" "$@"
