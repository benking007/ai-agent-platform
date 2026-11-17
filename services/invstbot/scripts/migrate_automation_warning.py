#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""幂等：automation_run 补 warning TEXT NULL。

MySQL 查询 INFORMATION_SCHEMA.COLUMNS 后 ALTER；SQLite 走 PRAGMA table_info。
可重复执行。

用法:
  .venv/bin/python scripts/migrate_automation_warning.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import (  # noqa: E402  # pylint: disable=wrong-import-position,import-error
    ensure_automation_run_warning_column,
    get_conn,
    is_mysql,
    table_columns,
)


def main() -> int:
    """对当前配置库执行 automation_run.warning 补列。"""
    with get_conn() as conn:
        added = ensure_automation_run_warning_column(conn)
        cols = table_columns(conn, "automation_run")
    engine = "mysql" if is_mysql() else "sqlite"
    print(
        f"ok automation_run.warning ({engine}) "
        f"added={added} has_warning={('warning' in cols)}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
