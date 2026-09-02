#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""执行 migrations/20260822_bond_curve_credit.sql（幂等）。

建 bond_curve_credit / bond_macro_daily，并把 cn_* 列 COMMENT 改为「中债到期 %」。
20260821 宽表信用列（cn_cdb_10y 等）若尚未存在则一并补上。

用法（在 services/fin_data 下）：
  ./.venv/bin/python3 scripts/apply_bond_curve_credit.py
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
_SQL = os.path.join(_FINDATA_ROOT, "migrations", "20260822_bond_curve_credit.sql")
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

_WIDE_CREDIT_COLS = (
    ("cn_cdb_10y", "DECIMAL(6,4) NULL COMMENT '国开到期 10Y %'"),
    ("cn_mtn_aaa_10y", "DECIMAL(6,4) NULL COMMENT '中票AAA到期 10Y %'"),
    ("cn_mtn_aaplus_5y", "DECIMAL(6,4) NULL COMMENT '中票AA+到期 5Y %'"),
    ("cn_mtn_aa_5y", "DECIMAL(6,4) NULL COMMENT '中票AA到期 5Y %'"),
)


def _split_sql(path: str) -> list[str]:
    statements: list[str] = []
    buf: list[str] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped or stripped.startswith("--"):
                continue
            buf.append(line)
            if stripped.endswith(";"):
                statements.append("\n".join(buf).strip())
                buf = []
    if buf:
        statements.append("\n".join(buf).strip())
    return statements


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
        read_timeout=180,
        write_timeout=180,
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
        for name, spec in _WIDE_CREDIT_COLS:
            if name in existing:
                skipped.append(name)
                continue
            cur.execute(f"ALTER TABLE `bond_curve_daily` ADD COLUMN `{name}` {spec}")
            added.append(name)
        conn.commit()
        for stmt in _split_sql(_SQL):
            upper = stmt.lstrip().upper()
            if upper.startswith("ALTER TABLE") and "MODIFY COLUMN" in upper:
                # 注释已到位则跳过，避免大表 MODIFY 抢元数据锁
                if "bond_daily_snapshot" in stmt or "bond_curve_daily" in stmt:
                    cur.execute(
                        "SELECT COUNT(*) n FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME IN "
                        "('bond_daily_snapshot','bond_curve_daily') "
                        "AND COLUMN_NAME IN ('cn_1y','cn_10y') "
                        "AND COLUMN_COMMENT LIKE %s",
                        (DB_NAME, "%中债到期%"),
                    )
                    n = int((cur.fetchone() or {}).get("n") or 0)
                    if n >= 2:
                        print("skip MODIFY COMMENT (already 中债到期)")
                        continue
            if upper.startswith("ALTER TABLE") and "COMMENT=" in upper.replace(" ", ""):
                print("skip table COMMENT if already applied (best-effort execute)")
            cur.execute(stmt)
            conn.commit()
        print(f"applied {_SQL} on {DB_HOST}/{DB_NAME} as {DB_USER}")
        print("wide credit added:", added or "(none)")
        print("wide credit skipped:", skipped or "(none)")

        ok = True
        for table in ("bond_curve_credit", "bond_macro_daily"):
            cur.execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
                (DB_NAME, table),
            )
            if not cur.fetchone():
                print(f"MISSING TABLE {table}")
                ok = False
                continue
            cur.execute(f"SHOW FULL COLUMNS FROM `{table}`")
            cols = cur.fetchall()
            print(f"\n=== {table} ===")
            for r in cols:
                print(f"  {r['Field']:16} {r['Type']:16} {r.get('Comment') or ''}")

        for table, cols in (
            ("bond_daily_snapshot", ("cn_1y", "cn_2y", "cn_5y", "cn_10y", "cn_30y")),
            ("bond_curve_daily", ("cn_1y", "cn_2y", "cn_5y", "cn_10y", "cn_30y")),
        ):
            cur.execute(f"SHOW FULL COLUMNS FROM `{table}`")
            by_name = {r["Field"]: r for r in cur.fetchall()}
            print(f"\n=== {table} cn_* comments ===")
            for col in cols:
                comment = str((by_name.get(col) or {}).get("Comment") or "")
                print(f"  {col}: {comment}")
                if "中债到期" not in comment:
                    print(f"  COMMENT FAIL {table}.{col}")
                    ok = False
        return 0 if ok else 2
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
