#!/usr/bin/env python3
"""Backfill missing local Stooq keys into fin-data's standard RDS daily tables.

High-impact operation. The script creates complete production-table snapshots,
then uses INSERT IGNORE only: it never updates or deletes existing production
rows. It deliberately requires an explicit confirmation flag because local Stooq
prices do not have the same documented adjustment semantics as Tushare-style
unadjusted mirrors. Credentials are read from a separate 0600 JSON config file
and are never written to the report.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import pymysql
import pymysql.cursors

DEFAULT_SOURCE_DB = Path("/home/ubuntu/ai-agent-platform/services/fin_data/data/fin_data.db")
IDENT_RE = re.compile(r"^[A-Za-z0-9_-]+$")


@dataclass(frozen=True)
class MarketSpec:
    name: str
    source_table: str
    destination_table: str
    source_columns: tuple[str, ...]
    destination_columns: tuple[str, ...]


SPECS = {
    "us": MarketSpec(
        name="us",
        source_table="mirror_us_daily_stooq_adjusted",
        destination_table="mirror_us_daily",
        source_columns=(
            "ts_code", "trade_date", "close", "open", "high", "low", "pre_close",
            "pct_change", "vol", "amount", "vwap", "source", "fetched_at", "as_of",
        ),
        destination_columns=(
            "ts_code", "trade_date", "close", "open", "high", "low", "pre_close",
            "pct_change", "vol", "amount", "vwap", "source", "fetched_at", "as_of",
        ),
    ),
    "hk": MarketSpec(
        name="hk",
        source_table="mirror_hk_daily_stooq_unverified",
        destination_table="mirror_hk_daily",
        source_columns=(
            "ts_code", "trade_date", "open", "high", "low", "close", "pre_close",
            "change", "pct_chg", "vol", "amount",
        ),
        destination_columns=(
            "ts_code", "trade_date", "open", "high", "low", "close", "pre_close",
            "change", "pct_chg", "vol", "amount",
        ),
    ),
}


def _quoted_ident(value: str) -> str:
    if not IDENT_RE.fullmatch(value):
        raise ValueError(f"unsafe SQL identifier: {value!r}")
    return f"`{value}`"


def _load_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ValueError(f"RDS config does not exist: {path}")
    if path.stat().st_mode & 0o077:
        raise ValueError(f"RDS config must be owner-only (0600): {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    required = ("host", "port", "user", "password")
    missing = [key for key in required if not data.get(key)]
    if missing:
        raise ValueError(f"RDS config missing required keys: {', '.join(missing)}")
    return data


def _ensure_sqlite_source(path: Path, spec: MarketSpec) -> None:
    if not path.is_file():
        raise ValueError(f"local source DB missing: {path}")
    conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    try:
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({_quoted_ident(spec.source_table)})")}
        missing = set(spec.source_columns) - columns
        if missing:
            raise ValueError(f"local source table {spec.source_table} misses columns: {sorted(missing)}")
        count = conn.execute(f"SELECT COUNT(*) FROM {_quoted_ident(spec.source_table)}").fetchone()[0]
        if count == 0:
            raise ValueError(f"local source table is empty: {spec.source_table}")
    finally:
        conn.close()


def _iter_source_rows(path: Path, spec: MarketSpec, batch_size: int) -> Iterator[list[tuple[Any, ...]]]:
    conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        col_list = ", ".join(_quoted_ident(col) for col in spec.source_columns)
        cur = conn.execute(
            f"SELECT {col_list} FROM {_quoted_ident(spec.source_table)} ORDER BY ts_code, trade_date"
        )
        while True:
            rows = cur.fetchmany(batch_size)
            if not rows:
                return
            values: list[tuple[Any, ...]] = []
            for row in rows:
                values.append(_normalise_row(row, spec))
            yield values
    finally:
        conn.close()


def _date_value(value: Any) -> Any:
    if value is None or value == "":
        return None
    text = str(value)
    if re.fullmatch(r"\d{8}", text):
        return datetime.strptime(text, "%Y%m%d").date()
    return datetime.strptime(text[:10], "%Y-%m-%d").date()


def _trade_date_key(value: Any) -> str:
    """Keep fin-data's canonical YYYYMMDD text key unchanged in MySQL VARCHAR."""
    text = str(value)
    if not re.fullmatch(r"\d{8}", text):
        raise ValueError(f"invalid trade_date key: {value!r}")
    datetime.strptime(text, "%Y%m%d")
    return text


def _datetime_value(value: Any) -> Any:
    if value is None or value == "":
        return None
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    return parsed.replace(tzinfo=None)


def _normalise_row(row: sqlite3.Row, spec: MarketSpec) -> tuple[Any, ...]:
    values = [row[col] for col in spec.source_columns]
    # trade_date remains YYYYMMDD because the production table's primary-key
    # column is VARCHAR. The US metadata columns use DATE/DATETIME.
    values[1] = _trade_date_key(values[1])
    if spec.name == "us":
        values[12] = _datetime_value(values[12])
        values[13] = _date_value(values[13])
    return tuple(values)


def _count_rows(cur: pymysql.cursors.Cursor, schema: str, table: str) -> int:
    cur.execute(f"SELECT COUNT(*) FROM {_quoted_ident(schema)}.{_quoted_ident(table)}")
    return int(cur.fetchone()[0])


def _target_columns(cur: pymysql.cursors.Cursor, schema: str, table: str) -> set[str]:
    cur.execute(
        """
        SELECT column_name FROM information_schema.columns
        WHERE table_schema=%s AND table_name=%s
        """,
        (schema, table),
    )
    return {row[0] for row in cur.fetchall()}


def _backup_name(table: str, stamp: str) -> str:
    name = f"{table}_pre_stooq_b_{stamp}"
    if len(name) > 64:
        raise ValueError(f"backup table name too long: {name}")
    return name


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="owner-only JSON with host, port, user, password")
    parser.add_argument("--schema", default="fin-data")
    parser.add_argument("--source-db", type=Path, default=DEFAULT_SOURCE_DB)
    parser.add_argument("--markets", default="us,hk", help="comma-separated: us,hk")
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true", help="validate sources and target schemas without backup or writes")
    parser.add_argument(
        "--confirm-insert-missing-only",
        action="store_true",
        help="acknowledge production table backups and INSERT IGNORE-only backfill",
    )
    args = parser.parse_args()
    if not args.confirm_insert_missing_only:
        parser.error("production writes require --confirm-insert-missing-only")
    if args.batch_size < 1 or args.batch_size > 10000:
        parser.error("--batch-size must be between 1 and 10000")
    _quoted_ident(args.schema)
    market_names = [value.strip().lower() for value in args.markets.split(",") if value.strip()]
    if not market_names or any(name not in SPECS for name in market_names):
        parser.error("--markets accepts only us,hk")
    specs = [SPECS[name] for name in dict.fromkeys(market_names)]
    for spec in specs:
        _ensure_sqlite_source(args.source_db, spec)

    cfg = _load_config(args.config)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report: dict[str, Any] = {
        "status": "dry_run" if args.dry_run else "running",
        "started_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "schema": args.schema,
        "production": {"host": cfg["host"], "port": int(cfg["port"])},
        "source_database": str(args.source_db.resolve()),
        "mode": "backup_then_insert_ignore_missing_keys_only",
        "markets": {},
        "limitations": [
            "No existing production rows are updated or deleted.",
            "Stooq price basis can differ from the unadjusted Tushare-shaped target tables.",
            "Production keys without a local source match are not repaired.",
        ],
    }
    conn = pymysql.connect(
        host=cfg["host"], port=int(cfg["port"]), user=cfg["user"], password=cfg["password"],
        connect_timeout=30, read_timeout=600, write_timeout=600, autocommit=False,
        cursorclass=pymysql.cursors.Cursor, charset="utf8mb4",
    )
    try:
        with conn.cursor() as cur:
            for spec in specs:
                actual_columns = _target_columns(cur, args.schema, spec.destination_table)
                required_columns = set(spec.destination_columns) | {"cached_at"}
                missing = required_columns - actual_columns
                if missing:
                    raise RuntimeError(f"target {spec.destination_table} missing required columns: {sorted(missing)}")
                initial_rows = _count_rows(cur, args.schema, spec.destination_table)
                source_conn = sqlite3.connect(f"file:{args.source_db.resolve()}?mode=ro", uri=True)
                try:
                    source_rows = source_conn.execute(f"SELECT COUNT(*) FROM {_quoted_ident(spec.source_table)}").fetchone()[0]
                finally:
                    source_conn.close()
                report["markets"][spec.name] = {
                    "source_table": spec.source_table,
                    "destination_table": spec.destination_table,
                    "source_rows": source_rows,
                    "destination_rows_before": initial_rows,
                }
            if args.dry_run:
                report["status"] = "completed_dry_run"
                report["completed_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                _write_json(args.report, report)
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return 0

            # Take complete snapshots of both target tables before any source rows
            # are inserted. Refuse to overwrite a prior snapshot name.
            for spec in specs:
                backup = _backup_name(spec.destination_table, stamp)
                cur.execute(
                    "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=%s AND table_name=%s",
                    (args.schema, backup),
                )
                if cur.fetchone()[0]:
                    raise RuntimeError(f"backup table already exists: {backup}")
                cur.execute(
                    f"CREATE TABLE {_quoted_ident(args.schema)}.{_quoted_ident(backup)} "
                    f"LIKE {_quoted_ident(args.schema)}.{_quoted_ident(spec.destination_table)}"
                )
                cur.execute(
                    f"INSERT INTO {_quoted_ident(args.schema)}.{_quoted_ident(backup)} "
                    f"SELECT * FROM {_quoted_ident(args.schema)}.{_quoted_ident(spec.destination_table)}"
                )
                conn.commit()
                backup_rows = _count_rows(cur, args.schema, backup)
                expected_rows = report["markets"][spec.name]["destination_rows_before"]
                if backup_rows != expected_rows:
                    raise RuntimeError(
                        f"backup count mismatch for {spec.destination_table}: {backup_rows} != {expected_rows}"
                    )
                report["markets"][spec.name]["backup_table"] = backup
                report["markets"][spec.name]["backup_rows"] = backup_rows
                _write_json(args.report, report)
                print(f"backup market={spec.name} table={backup} rows={backup_rows}", flush=True)

            for spec in specs:
                columns = ", ".join(_quoted_ident(col) for col in spec.destination_columns)
                values = ", ".join(["%s"] * len(spec.destination_columns))
                sql = (
                    f"INSERT IGNORE INTO {_quoted_ident(args.schema)}.{_quoted_ident(spec.destination_table)} "
                    f"({columns}) VALUES ({values})"
                )
                processed = inserted = 0
                for batch in _iter_source_rows(args.source_db, spec, args.batch_size):
                    cur.executemany(sql, batch)
                    conn.commit()
                    processed += len(batch)
                    inserted += max(0, cur.rowcount)
                    if processed % 100000 == 0 or processed == report["markets"][spec.name]["source_rows"]:
                        print(
                            f"sync market={spec.name} processed={processed}/{report['markets'][spec.name]['source_rows']} "
                            f"inserted={inserted}",
                            flush=True,
                        )
                    report["markets"][spec.name].update({"processed_source_rows": processed, "rows_inserted": inserted})
                    _write_json(args.report, report)
                destination_after = _count_rows(cur, args.schema, spec.destination_table)
                destination_before = report["markets"][spec.name]["destination_rows_before"]
                if destination_after < destination_before + inserted:
                    raise RuntimeError(
                        f"post-sync target count unexpectedly low for {spec.destination_table}: "
                        f"{destination_after} < {destination_before}+{inserted}"
                    )
                report["markets"][spec.name].update(
                    {
                        "destination_rows_after": destination_after,
                        "rows_skipped_existing_or_ignored": processed - inserted,
                    }
                )
                _write_json(args.report, report)
        report["status"] = "completed"
        report["completed_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _write_json(args.report, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except Exception:
        conn.rollback()
        report["status"] = "failed"
        report["failed_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _write_json(args.report, report)
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
