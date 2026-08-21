#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""执行 migrations/20260821_bond_curve_credit.sql（按列幂等）。

用法（在 services/fin_data 下）：
  ./.venv/bin/python3 scripts/apply_bond_curve_credit.py
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
_SQL = os.path.join(_FINDATA_ROOT, "migrations", "20260821_bond_curve_credit.sql")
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
    ("cn_cdb_10y", "DECIMAL(6,4) NULL COMMENT '国开到期 10Y %'"),
    ("cn_mtn_aaa_10y", "DECIMAL(6,4) NULL COMMENT '中票AAA到期 10Y %'"),
    ("cn_mtn_aaplus_5y", "DECIMAL(6,4) NULL COMMENT '中票AA+到期 5Y %'"),
    ("cn_mtn_aa_5y", "DECIMAL(6,4) NULL COMMENT '中票AA到期 5Y %'"),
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

    conn = pymysql.connect(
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
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME='bond_curve_daily'",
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
                f"ALTER TABLE `bond_curve_daily` ADD COLUMN `{name}` {spec}"
            )
            added.append(name)
        conn.commit()
        print(f"applied {_SQL} on {DB_HOST}/{DB_NAME} as {DB_USER}")
        print("added:", added or "(none)")
        print("skipped:", skipped or "(none)")
        cur.execute("SHOW COLUMNS FROM bond_curve_daily")
        cols = [r["Field"] for r in cur.fetchall()]
        print("columns:", cols)
        need = {name for name, _spec in _COLUMNS}
        return 0 if need.issubset(set(cols)) else 2
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
