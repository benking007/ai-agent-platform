#!/usr/bin/env python3
"""Import Stooq's US daily ASCII archive into a local, explicitly adjusted table.

This is a personal-development bootstrapper. It never downloads data, extracts
archive members to disk, writes to the Tushare-compatible mirror_us_daily table,
or starts a service. Stooq's close is described as adjusted in the cited source;
the provider's precise OHLC/dividend/volume adjustment basis is not established.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from core.db_config import DB_SQLITE_PATH, DB_TYPE  # noqa: E402
from core.db_connection import get_connection  # noqa: E402

TABLE = "mirror_us_daily_stooq_adjusted"
STOCK_DIRS = {"nasdaq stocks", "nyse stocks", "nysemkt stocks"}
SOURCE_URL = "https://stooq.com/db/d/?b=d_us_txt"
SOURCE_PAGE = "https://stooq.com/db/h/"
TERMS_URL = "https://stooq.com/terms.html"
SOURCE_LABEL = "stooq.com d_us_txt"
ADJUSTMENT_BASIS = (
    "Stooq close is reported as adjusted in the cited technical note; exact "
    "adjustment methodology (including dividends) and open/high/low treatment "
    "are not established by Stooq's archive page. Keep separate from unadjusted bars."
)
VOLUME_BASIS = (
    "Stooq VOL field copied as provided; exact units and split-adjustment treatment "
    "are not independently established."
)
COLUMNS = (
    "ts_code, trade_date, close, open, high, low, pre_close, pct_change, vol, "
    "amount, vwap, currency, source, adjustment_basis, volume_basis, fetched_at, as_of"
)
INSERT_SQL = (
    f"INSERT OR REPLACE INTO {TABLE} ({COLUMNS}) "
    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)
DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    ts_code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    close REAL,
    open REAL,
    high REAL,
    low REAL,
    pre_close REAL,
    pct_change REAL,
    vol REAL,
    amount REAL,
    vwap REAL,
    currency TEXT NOT NULL DEFAULT 'USD',
    source TEXT NOT NULL,
    adjustment_basis TEXT NOT NULL,
    volume_basis TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    as_of TEXT,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, trade_date)
)
"""


def _symbol_from_member(name: str) -> str | None:
    stem = PurePosixPath(name).stem.upper()
    if not stem.endswith(".US"):
        return None
    symbol = stem[:-3]
    if not symbol or not re.fullmatch(r"[A-Z0-9^._-]+", symbol):
        return None
    return symbol


def _stock_members(zf: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, str]]:
    members: list[tuple[zipfile.ZipInfo, str]] = []
    symbols: dict[str, str] = {}
    for info in zf.infolist():
        if info.is_dir() or not info.filename.lower().endswith(".txt"):
            continue
        path = PurePosixPath(info.filename)
        parts = path.parts
        if len(parts) < 5 or tuple(p.lower() for p in parts[:3]) != ("data", "daily", "us"):
            continue
        if parts[3].lower() not in STOCK_DIRS:
            continue
        symbol = _symbol_from_member(info.filename)
        if symbol is None or info.file_size == 0:
            continue
        if symbol in symbols:
            raise ValueError(
                f"duplicate symbol file {symbol}: {symbols[symbol]!r} and {info.filename!r}; "
                "refusing ambiguous overwrite"
            )
        symbols[symbol] = info.filename
        members.append((info, symbol))
    members.sort(key=lambda item: item[1])
    return members


def _float_or_none(value: str) -> float | None:
    value = value.strip()
    if value in ("", "-", "NA", "N/A", "null", "None"):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _read_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    expected_symbol: str,
    start_date: str | None,
    end_date: str | None,
    fetched_at: str,
) -> tuple[list[tuple[Any, ...]], dict[str, Any]]:
    parsed: dict[str, tuple[float, float, float, float, float | None]] = {}
    bad_rows = duplicate_dates = skipped_periods = 0
    with zf.open(info, "r") as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace", newline="")
        reader = csv.reader(text)
        try:
            header = next(reader)
        except StopIteration:
            return [], {"bad_rows": 0, "duplicate_dates": 0, "skipped_periods": 0}
        normalized = [cell.strip().strip("<>").upper() for cell in header]
        index = {name: i for i, name in enumerate(normalized)}
        required = {"TICKER", "PER", "DATE", "OPEN", "HIGH", "LOW", "CLOSE", "VOL"}
        if not required.issubset(index):
            raise ValueError(f"unexpected header in {info.filename}: {header!r}")
        for row in reader:
            if not row or not any(cell.strip() for cell in row):
                continue
            try:
                if len(row) <= max(index[k] for k in required):
                    raise ValueError("short row")
                ticker = row[index["TICKER"]].strip().upper()
                if ticker != f"{expected_symbol}.US":
                    raise ValueError(f"ticker {ticker!r} does not match member symbol")
                if row[index["PER"]].strip().upper() != "D":
                    skipped_periods += 1
                    continue
                day = row[index["DATE"]].strip()
                if not re.fullmatch(r"\d{8}", day):
                    raise ValueError("invalid date")
                datetime.strptime(day, "%Y%m%d")
                op = _float_or_none(row[index["OPEN"]])
                hi = _float_or_none(row[index["HIGH"]])
                lo = _float_or_none(row[index["LOW"]])
                close = _float_or_none(row[index["CLOSE"]])
                vol = _float_or_none(row[index["VOL"]])
                if any(v is None or v <= 0 for v in (op, hi, lo, close)):
                    raise ValueError("missing/non-positive OHLC")
                if vol is not None and vol < 0:
                    raise ValueError("negative volume")
                tolerance = max(1e-8, float(hi) * 1e-8)
                if float(hi) + tolerance < max(float(op), float(close)):
                    raise ValueError("high below open/close")
                if float(lo) - tolerance > min(float(op), float(close)):
                    raise ValueError("low above open/close")
                if day in parsed:
                    duplicate_dates += 1
                parsed[day] = (float(op), float(hi), float(lo), float(close), vol)
            except (ValueError, IndexError, OverflowError):
                bad_rows += 1

    if not parsed:
        return [], {"bad_rows": bad_rows, "duplicate_dates": duplicate_dates, "skipped_periods": skipped_periods}
    days = sorted(parsed)
    as_of = days[-1]
    rows: list[tuple[Any, ...]] = []
    previous_close: float | None = None
    for day in days:
        op, hi, lo, close, vol = parsed[day]
        pre_close = previous_close
        pct_change = ((close / pre_close) - 1.0) * 100.0 if pre_close else None
        if (start_date is None or day >= start_date) and (end_date is None or day <= end_date):
            rows.append((
                expected_symbol, day, close, op, hi, lo, pre_close, pct_change, vol,
                None, None, "USD", SOURCE_LABEL, ADJUSTMENT_BASIS, VOLUME_BASIS,
                fetched_at, as_of,
            ))
        previous_close = close
    return rows, {"bad_rows": bad_rows, "duplicate_dates": duplicate_dates, "skipped_periods": skipped_periods}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _resolve_db_path(value: str | None) -> Path:
    raw = value or DB_SQLITE_PATH
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = SERVICE_ROOT / path
    return path.resolve()


def _write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(temp, 0o600)
    temp.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=Path("/home/ubuntu/d_us_txt.zip"))
    parser.add_argument("--db", help="SQLite path; default follows fin-data .env")
    parser.add_argument("--tickers", help="comma-separated Stooq symbols (e.g. AAPL,MSFT); default imports all US stock folders")
    parser.add_argument("--start-date", help="inclusive YYYYMMDD filter; default is full provider history")
    parser.add_argument("--end-date", help="inclusive YYYYMMDD filter; default is full provider history")
    parser.add_argument("--batch-rows", type=int, default=50000)
    parser.add_argument("--max-files", type=int, help="development/testing cap")
    parser.add_argument("--manifest", type=Path, help="manifest path; default is data/stooq_us_daily_import_manifest.json")
    parser.add_argument("--dry-run", action="store_true", help="parse and validate without writing a database")
    parser.add_argument("--accept-personal-use-only-terms", action="store_true", help="acknowledge Stooq personal-use-only and no-redistribution terms")
    args = parser.parse_args()
    if not args.accept_personal_use_only_terms:
        parser.error("Stooq's personal-use-only/no-redistribution terms must be acknowledged")
    if DB_TYPE != "sqlite":
        parser.error(f"refusing non-local database: DB_TYPE={DB_TYPE!r}; configure SQLite first")
    if args.batch_rows < 1:
        parser.error("--batch-rows must be positive")
    for label, value in (("--start-date", args.start_date), ("--end-date", args.end_date)):
        if value and not re.fullmatch(r"\d{8}", value):
            parser.error(f"{label} must use YYYYMMDD")
        if value:
            try:
                datetime.strptime(value, "%Y%m%d")
            except ValueError:
                parser.error(f"{label} is not a valid date")
    if args.start_date and args.end_date and args.start_date > args.end_date:
        parser.error("--start-date must not be after --end-date")

    archive = args.archive.expanduser().resolve()
    if not archive.is_file():
        parser.error(f"archive not found: {archive}")
    fetched_at = datetime.fromtimestamp(archive.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
    ticker_filter = None
    if args.tickers:
        ticker_filter = {t.strip().upper().removesuffix(".US") for t in args.tickers.split(",") if t.strip()}
        if not ticker_filter:
            parser.error("--tickers did not contain any symbols")

    stats: Counter[str] = Counter()
    stats["bad_rows"] = 0
    stats["duplicate_dates"] = 0
    stats["skipped_periods"] = 0
    min_day: str | None = None
    max_day: str | None = None
    imported_symbols: set[str] = set()
    batch: list[tuple[Any, ...]] = []
    db_path = _resolve_db_path(args.db)
    manifest_path = args.manifest.expanduser().resolve() if args.manifest else SERVICE_ROOT / "data" / "stooq_us_daily_import_manifest.json"
    conn = None
    cursor = None
    if not args.dry_run:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = get_connection(db_path=str(db_path))
        cursor = conn.cursor()
        cursor.execute(DDL)
        cursor.execute(f"CREATE INDEX IF NOT EXISTS idx_{TABLE}_trade_date ON {TABLE}(trade_date)")
        conn.commit()

    def flush() -> None:
        if not batch or cursor is None or conn is None:
            return
        cursor.executemany(INSERT_SQL, batch)
        conn.commit()
        stats["rows_written"] += len(batch)
        batch.clear()

    try:
        with zipfile.ZipFile(archive, "r") as zf:
            members = _stock_members(zf)
            if ticker_filter is not None:
                members = [item for item in members if item[1] in ticker_filter]
                absent = ticker_filter - {symbol for _info, symbol in members}
                if absent:
                    print(f"warning: tickers not found: {','.join(sorted(absent))}", file=sys.stderr)
            if args.max_files is not None:
                members = members[:max(0, args.max_files)]
            if not members:
                raise ValueError("no matching US stock files in archive")
            print(f"archive={archive} bytes={archive.stat().st_size} files={len(members)} dry_run={args.dry_run}")
            for pos, (info, symbol) in enumerate(members, start=1):
                rows, file_stats = _read_member(zf, info, symbol, args.start_date, args.end_date, fetched_at)
                stats.update(file_stats)
                stats["files_processed"] += 1
                if rows:
                    stats["symbols_with_rows"] += 1
                    imported_symbols.add(symbol)
                    dates = [row[1] for row in rows]
                    min_day = min(min_day, min(dates)) if min_day else min(dates)
                    max_day = max(max_day, max(dates)) if max_day else max(dates)
                    stats["rows_parsed"] += len(rows)
                    if not args.dry_run:
                        batch.extend(rows)
                        if len(batch) >= args.batch_rows:
                            flush()
                if pos % 500 == 0 or pos == len(members):
                    print(f"progress={pos}/{len(members)} symbols={len(imported_symbols)} parsed_rows={stats['rows_parsed']} rejected_rows={stats['bad_rows']}", flush=True)
            flush()
    except Exception:
        if conn is not None:
            conn.rollback()
        raise
    finally:
        if conn is not None:
            conn.close()

    if stats["bad_rows"]:
        ratio = stats["bad_rows"] / max(1, stats["rows_parsed"] + stats["bad_rows"])
        if ratio > 0.001:
            raise RuntimeError(f"refusing to mark import complete: rejected-row ratio {ratio:.3%} exceeds 0.1%")
    summary = {
        "status": "validated_only" if args.dry_run else "completed",
        "archive": str(archive),
        "archive_bytes": archive.stat().st_size,
        "archive_sha256": _sha256(archive),
        "archive_mtime_utc": fetched_at,
        "source": "Stooq US daily ASCII bulk archive",
        "source_url": SOURCE_URL,
        "source_page": SOURCE_PAGE,
        "terms_url": TERMS_URL,
        "use_restriction": "personal use only; commercial use prohibited; redistribution requires Stooq consent",
        "target_table": TABLE,
        "target_database": str(db_path) if not args.dry_run else None,
        "asset_scope": "US stock folders only (Nasdaq/NYSE/NYSE MKT); ETF folders excluded",
        "price_basis": ADJUSTMENT_BASIS,
        "volume_basis": VOLUME_BASIS,
        "amount_and_vwap": "NULL; not present in source archive",
        "derived_fields": "pre_close and pct_change calculated from preceding available provider close; pct_change in percent points",
        "date_filter": {"start_inclusive": args.start_date, "end_inclusive": args.end_date},
        "data_min_date": min_day,
        "data_max_date": max_day,
        "symbols_with_rows": len(imported_symbols),
        "files_processed": stats["files_processed"],
        "rows_parsed": stats["rows_parsed"],
        "rows_written": stats["rows_written"],
        "bad_rows": stats["bad_rows"],
        "duplicate_dates_replaced": stats["duplicate_dates"],
        "skipped_non_daily_rows": stats["skipped_periods"],
        "imported_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "limitations": [
            "Provider does not guarantee error-free data.",
            "Close is described as adjusted by the cited secondary technical note; exact dividend and other OHLCV adjustment methodology is unverified.",
            "This is not point-in-time constituent history; delisted-symbol coverage and survivorship limitations remain.",
            "This table is intentionally separate from the unadjusted Tushare-compatible mirror_us_daily and is not wired to public API reads.",
        ],
    }
    if not args.dry_run:
        _write_manifest(manifest_path, summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if not args.dry_run:
        print(f"manifest={manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
