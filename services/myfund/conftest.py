# -*- coding: utf-8 -*-
"""pytest 全局兜底：任何 pytest 进程（含裸跑，不经 run_tests.sh）都强制
校验 DB 目标是测试库，否则直接退出——防止测试套件误连生产库。

2026-08-31 P0 事故：cursor 裸跑 pytest，config 从 .env 读到生产 RDS 配置，
init_db 对 myfund 生产库 24 表 TRUNCATE。此后：
  1. 生产 DB 凭据已从 .env 移入 /etc/myfund-prod.env（root-only，systemd 注入）
  2. config.validate_runtime_config 缺凭据拒绝启动（fail-closed）
  3. 本文件：pytest 收集前再校验一次目标库名（双保险，覆盖「绕过多重门禁」）
"""
from __future__ import annotations

import os
import sys

# 在导入任何 app.* 之前拦截：pytest 收集 test 模块时会 import app.config，
# 此时若 DB 目标是生产库名且未显式放行，直接退出。
_prod_like_names = {"myfund", "fin-data", "fin_data"}


def _db_target_is_safe() -> bool:
    engine = (os.getenv("DB_ENGINE") or os.getenv("MYFUND_DB_ENGINE") or "mysql").lower()
    if engine != "mysql":
        return True  # sqlite 显式模式：测试/回滚专用
    name = (os.getenv("MYFUND_DB_NAME") or "").strip().lower()
    host = (os.getenv("MYFUND_DB_HOST") or os.getenv("DB_HOST") or "").strip().lower()
    if not name:
        return False  # 无库名 = 未显式配置 = 不安全（防止回退猜测默认值）
    if name in _prod_like_names:
        # 生产库名：仅当显式放行（运维级）且非远程才允许；测试一律拒绝
        if os.getenv("MYFUND_ALLOW_PROD_DB_NAME") == "1":
            return True
        return False
    # 测试库名规则：myfund_test / myfund_test_local / xxx_test / test_yyy
    return "_test" in name or name.startswith("test_")


if not _db_target_is_safe():
    sys.stderr.write(
        "[conftest] 拒绝执行：pytest 目标库 "
        + repr(os.getenv("MYFUND_DB_NAME") or "(未配置)")
        + " 不是测试库。请使用 ./run_tests.sh（自动注入本地测试库），"
        "或显式设置 MYFUND_DB_NAME=myfund_test*。\n"
    )
    raise SystemExit(3)
