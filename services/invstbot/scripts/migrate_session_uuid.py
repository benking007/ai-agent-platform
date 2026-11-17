#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""幂等：chat_session 补 session_uuid 并回填；chat_job 按 VARCHAR session_id 重建。

用法:
  .venv/bin/python scripts/migrate_session_uuid.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import (  # noqa: E402  # pylint: disable=wrong-import-position
    ensure_chat_job_table,
    ensure_chat_session_uuid_column,
    get_conn,
    is_mysql,
    table_columns,
)


def main() -> int:
    """对当前配置库执行 uuid 列 + chat_job 重建。"""
    with get_conn() as conn:
        ensure_chat_session_uuid_column(conn)
        ensure_chat_job_table(conn)
        cols = table_columns(conn, "chat_session")
        job_cols = table_columns(conn, "chat_job")
    engine = "mysql" if is_mysql() else "sqlite"
    print(
        f"ok session_uuid migrated ({engine}) "
        f"chat_session_has_uuid={('session_uuid' in cols)} "
        f"chat_job_cols={sorted(job_cols)}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
