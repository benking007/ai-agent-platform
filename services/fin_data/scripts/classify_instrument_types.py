#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给 core_instruments 打 instrument_type / governance_flag。

规则与 migrations/20261001_instrument_type_governance.sql 一致，供本机 SQLite
和单测使用。默认不连库。

  python3 scripts/classify_instrument_types.py --sqlite /tmp/instruments.db --apply

MySQL 只接受本机地址，且必须同时给 --allow-local-mysql。没有 --apply 时只打印计划。
本脚本不删除行，也不改 exchange。生产分类走上面的 SQL 迁移，不要指到远程库。
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections import Counter
from typing import Any

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.symbol_utils import plan_instrument_updates  # noqa: E402

_LOCAL_HOSTS = ("127.", "localhost", "::1")


def _rows_from_sqlite(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], set[str]]:
    conn.row_factory = sqlite3.Row
    instruments = [
        dict(row)
        for row in conn.execute(
            "SELECT id, symbol, code, market, is_index, asset_type, "
            "instrument_type, governance_flag, list_board FROM core_instruments"
        )
    ]
    etf_symbols: set[str] = set()
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    if "etf_basic" in tables:
        etf_symbols = {
            str(row[0]).strip().upper()
            for row in conn.execute("SELECT ts_code FROM etf_basic")
            if row[0]
        }
    if "hk_basic" in tables:
        hints = {
            str(row["ts_code"]).strip().upper(): row["list_board"]
            for row in conn.execute(
                "SELECT ts_code, list_board FROM hk_basic "
                "WHERE list_board IS NOT NULL AND list_board <> ''"
            )
        }
        for item in instruments:
            hint = hints.get(str(item.get("symbol") or "").strip().upper())
            if hint:
                item["list_board_hint"] = hint
    return instruments, etf_symbols


def _apply_sqlite(conn: sqlite3.Connection, updates: list[dict[str, Any]]) -> int:
    fields = ("instrument_type", "governance_flag", "asset_type", "list_board")
    n = 0
    for item in updates:
        sets = []
        params: list[Any] = []
        for field in fields:
            if field in item:
                sets.append(f"{field}=?")
                params.append(item[field])
        if not sets:
            continue
        params.append(item["id"])
        conn.execute(
            f"UPDATE core_instruments SET {', '.join(sets)} WHERE id=?",
            params,
        )
        n += 1
    conn.commit()
    return n


def summarize(updates: list[dict[str, Any]]) -> dict[str, int]:
    types = Counter(str(item.get("instrument_type") or "-") for item in updates if "instrument_type" in item)
    flags = Counter(str(item.get("governance_flag") or "-") for item in updates if "governance_flag" in item)
    out = {f"type:{key}": value for key, value in sorted(types.items())}
    out.update({f"flag:{key}": value for key, value in sorted(flags.items())})
    out["updates"] = len(updates)
    return out


def _run_sqlite(path: str, apply: bool) -> dict[str, int]:
    conn = sqlite3.connect(path)
    try:
        rows, etf_symbols = _rows_from_sqlite(conn)
        before = conn.execute("SELECT COUNT(*) FROM core_instruments").fetchone()[0]
        updates = plan_instrument_updates(rows, etf_symbols)
        if apply:
            _apply_sqlite(conn, updates)
            after = conn.execute("SELECT COUNT(*) FROM core_instruments").fetchone()[0]
            if after != before:
                raise RuntimeError(f"row count changed {before} -> {after}")
        return summarize(updates)
    finally:
        conn.close()


def _assert_local_mysql() -> None:
    from core.db_config import DB_HOST, DB_TYPE

    host = (DB_HOST or "").strip().lower()
    if DB_TYPE != "mysql" or not host.startswith(_LOCAL_HOSTS):
        raise RuntimeError(
            "classify_instrument_types 拒绝非本机 MySQL。"
            "生产请执行 migrations/20261001_instrument_type_governance.sql，不要用本脚本。"
        )


def _run_local_mysql(apply: bool) -> dict[str, int]:
    _assert_local_mysql()
    from core.db_connection import get_connection

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, symbol, code, market, is_index, asset_type, "
            "instrument_type, governance_flag, list_board FROM core_instruments"
        )
        rows = [dict(row) for row in cur.fetchall()]
        etf_symbols: set[str] = set()
        try:
            cur.execute("SELECT ts_code FROM etf_basic")
            etf_symbols = {str(row["ts_code"]).strip().upper() for row in cur.fetchall() if row.get("ts_code")}
        except Exception:
            conn.rollback()
        try:
            cur.execute(
                "SELECT ts_code, list_board FROM hk_basic "
                "WHERE list_board IS NOT NULL AND list_board <> ''"
            )
            hints = {
                str(row["ts_code"]).strip().upper(): row["list_board"]
                for row in cur.fetchall()
            }
            for item in rows:
                hint = hints.get(str(item.get("symbol") or "").strip().upper())
                if hint:
                    item["list_board_hint"] = hint
        except Exception:
            conn.rollback()
        before_row = None
        cur.execute("SELECT COUNT(*) AS n FROM core_instruments")
        before_row = cur.fetchone()
        before = int(before_row["n"] if isinstance(before_row, dict) else before_row[0])
        updates = plan_instrument_updates(rows, etf_symbols)
        if apply:
            for item in updates:
                sets = []
                params: list[Any] = []
                for field in ("instrument_type", "governance_flag", "asset_type", "list_board"):
                    if field in item:
                        sets.append(f"`{field}`=%s")
                        params.append(item[field])
                if not sets:
                    continue
                params.append(item["id"])
                cur.execute(
                    f"UPDATE `core_instruments` SET {', '.join(sets)} WHERE id=%s",
                    params,
                )
            conn.commit()
            cur.execute("SELECT COUNT(*) AS n FROM core_instruments")
            after_row = cur.fetchone()
            after = int(after_row["n"] if isinstance(after_row, dict) else after_row[0])
            if after != before:
                raise RuntimeError(f"row count changed {before} -> {after}")
        return summarize(updates)
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="分类 core_instruments，不删除行")
    parser.add_argument("--sqlite", help="本机 SQLite 文件")
    parser.add_argument(
        "--allow-local-mysql",
        action="store_true",
        help="使用当前 MySQL 配置，且主机必须是 127.0.0.1/localhost",
    )
    parser.add_argument("--apply", action="store_true", help="写入。缺省只打印计划")
    args = parser.parse_args(argv)
    if bool(args.sqlite) == bool(args.allow_local_mysql):
        print(
            "指定 --sqlite PATH，或 --allow-local-mysql（仅本机）。"
            "生产分类用 migrations/20261001_instrument_type_governance.sql。",
            file=sys.stderr,
        )
        return 2
    summary = _run_sqlite(args.sqlite, args.apply) if args.sqlite else _run_local_mysql(args.apply)
    mode = "applied" if args.apply else "dry-run"
    print(f"{mode} {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
