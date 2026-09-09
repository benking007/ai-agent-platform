"""执行 migrations/20260909_screen_badcase.sql（幂等）。

本脚本只提供迁移入口，不会被服务启动流程自动调用。生产执行前须人工确认：
  ./.venv/bin/python3 scripts/apply_screen_badcase.py
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
_SQL = os.path.join(_FINDATA_ROOT, "migrations", "20260909_screen_badcase.sql")
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db_config import DB_HOST, DB_NAME, DB_USER, is_mysql
from core.db_connection import get_connection


def _split_sql(path: str) -> list[str]:
    statements: list[str] = []
    buffer: list[str] = []
    with open(path, encoding="utf-8") as sql_file:
        for line in sql_file:
            stripped = line.strip()
            if not stripped or stripped.startswith("--"):
                continue
            buffer.append(line)
            if stripped.endswith(";"):
                statements.append("".join(buffer).strip())
                buffer = []
    if buffer:
        statements.append("".join(buffer).strip())
    return statements


def main() -> int:
    if not is_mysql():
        print(f"DB_TYPE is not mysql, abort. host={DB_HOST} db={DB_NAME}")
        return 1
    if not os.path.isfile(_SQL):
        print(f"missing {_SQL}")
        return 1

    conn = get_connection(connect_timeout=15, read_timeout=60, write_timeout=60)
    try:
        cur = conn.cursor()
        for statement in _split_sql(_SQL):
            cur.execute(statement)
        conn.commit()

        cur.execute(
            "SELECT TABLE_NAME FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
            (DB_NAME, "screen_badcase"),
        )
        if not cur.fetchone():
            print("MISSING TABLE screen_badcase")
            return 2

        cur.execute("SHOW FULL COLUMNS FROM `screen_badcase`")
        columns = {row["Field"] for row in cur.fetchall()}
        expected = {
            "id",
            "created_at",
            "user_id",
            "surface",
            "trace_id",
            "raw_query",
            "stage",
            "fail_code",
            "reason",
            "parsed_contract",
            "upstream_response",
            "reviewed",
            "review_note",
        }
        missing = expected - columns
        if missing:
            print("MISSING COLUMNS:", sorted(missing))
            return 2
        print(f"applied {_SQL} on {DB_HOST}/{DB_NAME} as {DB_USER}; columns ok")
        return 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
