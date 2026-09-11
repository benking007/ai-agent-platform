#!/usr/bin/env python3
"""Apply metal_import_spread only; preflight the name before any DDL."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from core.db_config import require_mysql_production
    from core.db_connection import get_connection

    require_mysql_production("apply_metals_phase3")
    sql = (ROOT / "migrations/20260911_metals_phase3.sql").read_text()
    sql = re.sub(r"^--.*$", "", sql, flags=re.MULTILINE)
    statements = [s.strip() for s in sql.split(";") if s.strip()]
    names = [re.match(r"CREATE TABLE IF NOT EXISTS (\w+)", s)[1] for s in statements]
    assert names == ["metal_import_spread"]
    conn = get_connection(adapt_sql=False, read_timeout=60, write_timeout=60)
    result = []
    try:
        for name, statement in zip(names, statements, strict=True):
            columns = conn.execute(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s ORDER BY ORDINAL_POSITION",
                (name,),
            ).fetchall()
            expected = re.findall(
                r"^  (\w+) (?:VARCHAR|CHAR|DATE|DECIMAL|BIGINT|SMALLINT|INT|BOOLEAN|JSON)",
                statement,
                re.MULTILINE,
            )
            if columns and [r["COLUMN_NAME"] for r in columns] != expected:
                raise RuntimeError(f"Name collision with incompatible schema: {name}")
            result.append(
                {
                    "table": name,
                    "existed_before": bool(columns),
                    "fields": len(expected),
                }
            )
        print(json.dumps({"preflight": result}), flush=True)
        for statement in statements:
            conn.execute(statement)
        conn.commit()
        for entry in result:
            actual = conn.execute(
                "SELECT COUNT(*) AS n FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",
                (entry["table"],),
            ).fetchone()["n"]
            assert actual == entry["fields"]
        print(json.dumps({"created_or_verified": result}), flush=True)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
