#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""执行 migrations/20260821_gold_pm_metrics.sql（按列幂等）。

用法（在 services/fin_data 下）：
  ./.venv/bin/python3 scripts/apply_gold_pm_metrics.py
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
_SQL = os.path.join(_FINDATA_ROOT, "migrations", "20260821_gold_pm_metrics.sql")
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db_config import (  # noqa: E402
    DB_CHARSET,
    DB_HOST,
    DB_NAME,
    DB_PORT,
    DB_USER,
    is_mysql,
)

_COLUMNS = (
    ("gsr", "DECIMAL(8,2) NULL COMMENT '金银比 XAU/XAG'"),
    ("xau_usd", "DECIMAL(10,2) NULL COMMENT '伦敦金 USD/oz'"),
    ("xag_usd", "DECIMAL(8,3) NULL COMMENT '伦敦银 USD/oz'"),
    ("tips_10y", "DECIMAL(6,3) NULL COMMENT '美 10Y TIPS 实际利率 %'"),
)


def main() -> int:
    if not is_mysql():
        print(f"DB_TYPE is not mysql, abort. host={DB_HOST} db={DB_NAME}")
        return 1
    if not os.path.isfile(_SQL):
        print(f"missing {_SQL}")
        return 1
    import pymysql
    import pymysql.cursors
    from core.db_config import DB_PASSWORD
    from core.db_connection import get_connection

    conn = get_connection(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset=DB_CHARSET,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=15,
        read_timeout=60,
        write_timeout=60,
    )
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME='gold_pm_daily_snapshot'",
            (DB_NAME,),
        )
        existing = {r["COLUMN_NAME"] for r in cur.fetchall()}
        added: list[str] = []
        skipped: list[str] = []
        for name, spec in _COLUMNS:
            if name in existing:
                skipped.append(name)
                continue
            cur.execute(
                f"ALTER TABLE `gold_pm_daily_snapshot` ADD COLUMN `{name}` {spec}"
            )
            added.append(name)
        conn.commit()
        print(f"applied {_SQL} on {DB_HOST}/{DB_NAME} as {DB_USER}")
        print("added:", added or "(none)")
        print("skipped:", skipped or "(none)")
        cur.execute(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME='gold_pm_daily_snapshot' "
            "AND COLUMN_NAME IN ('gsr','xau_usd','xag_usd','tips_10y') "
            "ORDER BY COLUMN_NAME",
            (DB_NAME,),
        )
        cols = [r["COLUMN_NAME"] for r in cur.fetchall()]
        print("columns:", cols)
        return 0 if len(cols) == 4 else 2
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
