#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""幂等创建 MySQL/SQLite chat_job 表（CREATE TABLE IF NOT EXISTS）。

用法:
  .venv/bin/python scripts/migrate_chat_job.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import ensure_chat_job_table, get_conn, is_mysql  # noqa: E402  # pylint: disable=wrong-import-position


def main() -> int:
    """对当前配置库执行 ensure_chat_job_table。"""
    with get_conn() as conn:
        ensure_chat_job_table(conn)
    engine = "mysql" if is_mysql() else "sqlite"
    print(f"ok chat_job ensured ({engine})", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
