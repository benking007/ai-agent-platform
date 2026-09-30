#!/usr/bin/env python3
"""Import Stooq HKEX-stock daily ASCII data into a local isolated table.

This personal-development bootstrapper never downloads data, extracts archive
members to disk, writes to fin-data's unadjusted mirror_hk_daily table, or starts
a service. Stooq's exact HK OHLCV adjustment methodology is not established by
the official archive page, so rows are intentionally kept separate.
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
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from core.db_config import DB_SQLITE_PATH, DB_TYPE  # noqa: E402
from core.db_connection import get_connection  # noqa: E402

TABLE = "mirror_hk_daily_stooq_unverified"
STOCK_DIRECTORY = "hkex stocks"
SOURCE_URL = "https://stooq.com/db/d/?b=d_hk_txt"
SOURCE_PAGE = "https://stooq.com/db/h/"
TERMS_URL = "https://stooq.com/terms.html"
SOURCE_LABEL = "stooq.com d_hk_txt"
PRICE_BASIS = (
    "Stooq's official archive page does not establish the HK OHLCV adjustment "
    "methodology. Preserve separately from unadjusted Tushare-compatible bars."
)
VOLUME_BASIS = (
    "Stooq VOL field copied as provided; exact units and corporate-action "
    "adjustment treatment are not independently established."
)
COLUMNS = (
    "ts_code, trade_date, open, high, low, close, pre_close, change, pct_chg, "
    "vol, amount, source, price_basis, volume_basis, fetched_at, as_of"
)
INSERT_SQL = f"INSERT OR REPLACE INTO {TABLE} ({COLUMNS}) VALUES ({','.join('?' for _ in COLUMNS.split(', '))})"
DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    ts_code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    pre_close REAL,
    change REAL,
    pct_chg REAL,
    vol REAL,
    amount REAL,
    source TEXT NOT NULL,
    price_basis TEXT NOT NULL,
    volume_basis TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    as_of TEXT,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, trade_date)
)
"""


def _normalise_ts_code(value: str) -> str | None:
    """Convert a Stooq/HKEX numeric code into fin-data's five-digit ts_code."""
    code = value.strip().upper().removesuffix(".HK")
    if not re.fullmatch(r"\d{1,5}", code):
        return None
    return f"{code.zfill(5)}.HK"


def _symbol_from_member(name: str) -> str | None:
    return _normalise_ts_code(PurePosixPath(name).stem)


def _stock_members(zf: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, str]]:
    """Return nonempty ordinary-HKEX-stock files only, ordered by ts_code."""
    members: list[tuple[zipfile.ZipInfo, str]] = []
    seen: dict[str, str] = {}
    for info in zf.infolist():
        if info.is_dir() or not info.filename.lower().endswith(".txt") or info.file_size == 0:
            continue
        parts = PurePosixPath(info.filename).parts
        if len(parts) < 5 or tuple(p.lower() for p in parts[:3]) != ("data", "daily", "hk"):
            continue
        if parts[3].lower() != STOCK_DIRECTORY:
            continue
        ts_code = _symbol_from_member(info.filename)
        if ts_code is None:
            raise ValueError(f"invalid HKEX stock filename: {info.filename!r}")
        previous = seen.get(ts_code)
        if previous is not None:
            raise ValueError(f"duplicate symbol file {ts_code}: {previous!r} and {info.filename!r}")
        seen[ts_code] = info.filename
        members.append((info, ts_code))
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
    expected_ts_code: str,
    start_date: str | None,
    end_date: str | None,
    fetched_at: str,
) -> tuple[list[tuple[Any, ...]], dict[str, int]]:
    """Parse one Stooq daily file and return validated chronological records."""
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
        max_index = max(index[column] for column in required)
        for row in reader:
            if not row or not any(cell.strip() for cell in row):
                continue
            try:
                if len(row) <= max_index:
                    raise ValueError("short row")
                ticker = _normalise_ts_code(row[index["TICKER"]])
                if ticker != expected_ts_code:
                    raise ValueError(f"ticker {row[index['TICKER']]!r} does not match filename")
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
                if any(value is None or value <= 0 for value in (op, hi, lo, close)):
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
    previous_close: float | None = None
    rows: list[tuple[Any, ...]] = []
    for day in days:
        op, hi, lo, close, vol = parsed[day]
        pre_close = previous_close
        change = close - pre_close if pre_close is not None else None
        pct_chg = (change / pre_close) * 100.0 if pre_close else None
        if (start_date is None or day >= start_date) and (end_date is None or day <= end_date):
            rows.append((
                expected_ts_code, day, op, hi, lo, close, pre_close, change, pct_chg, vol,
                None, SOURCE_LABEL, PRICE_BASIS, VOLUME_BASIS, fetched_at, as_of,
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
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def _validate_date_argument(parser: argparse.ArgumentParser, label: str, value: str | None) -> None:
    if value is None:
        return
    if not re.fullmatch(r"\d{8}", value):
        parser.error(f"{label} must use YYYYMMDD")
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError:
        parser.error(f"{label} is not a valid date")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=Path("/home/ubuntu/d_hk_txt.zip"))
    parser.add_argument("--db", help="SQLite path; default follows fin-data .env")
    parser.add_argument("--tickers", help="comma-separated HK numeric codes or ts_codes, e.g. 700,00005.HK")
    parser.add_argument("--start-date", help="inclusive YYYYMMDD filter; default is full provider history")
    parser.add_argument("--end-date", help="inclusive YYYYMMDD filter; default is full provider history")
    parser.add_argument("--batch-rows", type=int, default=50000)
    parser.add_argument("--max-files", type=int, help="development/testing cap")
    parser.add_argument("--manifest", type=Path, help="manifest path; default is data/stooq_hk_daily_import_manifest.json")
    parser.add_argument("--dry-run", action="store_true", help="parse and validate without writing a database")
    parser.add_argument("--accept-personal-use-only-terms", action="store_true", help="acknowledge Stooq personal-use-only and no-redistribution terms")
    args = parser.parse_args()

    if not args.accept_personal_use_only_terms:
        parser.error("Stooq's personal-use-only/no-redistribution terms must be acknowledged")
    if DB_TYPE != "sqlite":
        parser.error(f"refusing non-local database: DB_TYPE={DB_TYPE!r}; configure SQLite first")
    if args.batch_rows < 1:
        parser.error("--batch-rows must be positive")
    _validate_date_argument(parser, "--start-date", args.start_date)
    _validate_date_argument(parser, "--end-date", args.end_date)
    if args.start_date and args.end_date and args.start_date > args.end_date:
        parser.error("--start-date must not be after --end-date")

    archive = args.archive.expanduser().resolve()
    if not archive.is_file():
        parser.error(f"archive not found: {archive}")
    fetched_at = datetime.fromtimestamp(archive.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")

    ticker_filter = None
    if args.tickers:
        ticker_filter = {_normalise_ts_code(value) for value in args.tickers.split(",") if value.strip()}
        if None in ticker_filter or not ticker_filter:
            parser.error("--tickers must contain one or more numeric HK codes of at most five digits")
        ticker_filter = {value for value in ticker_filter if value is not None}

    stats: Counter[str] = Counter({"bad_rows": 0, "duplicate_dates": 0, "skipped_periods": 0})
    min_day: str | None = None
    max_day: str | None = None
    imported_symbols: set[str] = set()
    batch: list[tuple[Any, ...]] = []
    db_path = _resolve_db_path(args.db)
    manifest_path = args.manifest.expanduser().resolve() if args.manifest else SERVICE_ROOT / "data" / "stooq_hk_daily_import_manifest.json"
    conn = cursor = None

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
                absent = ticker_filter - {ts_code for _info, ts_code in members}
                if absent:
                    print(f"warning: tickers not found: {','.join(sorted(absent))}", file=sys.stderr)
            if args.max_files is not None:
                members = members[:max(0, args.max_files)]
            if not members:
                raise ValueError("no matching HKEX stock files in archive")
            print(f"archive={archive} bytes={archive.stat().st_size} files={len(members)} dry_run={args.dry_run}")
            for position, (info, ts_code) in enumerate(members, start=1):
                rows, file_stats = _read_member(zf, info, ts_code, args.start_date, args.end_date, fetched_at)
                stats.update(file_stats)
                stats["files_processed"] += 1
                if rows:
                    stats["symbols_with_rows"] += 1
                    imported_symbols.add(ts_code)
                    dates = [row[1] for row in rows]
                    min_day = min(min_day, min(dates)) if min_day else min(dates)
                    max_day = max(max_day, max(dates)) if max_day else max(dates)
                    stats["rows_parsed"] += len(rows)
                    if not args.dry_run:
                        batch.extend(rows)
                        if len(batch) >= args.batch_rows:
                            flush()
                if position % 500 == 0 or position == len(members):
                    print(
                        f"progress={position}/{len(members)} symbols={len(imported_symbols)} "
                        f"parsed_rows={stats['rows_parsed']} rejected_rows={stats['bad_rows']}",
                        flush=True,
                    )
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
        "source": "Stooq Hong Kong daily ASCII bulk archive",
        "source_url": SOURCE_URL,
        "source_page": SOURCE_PAGE,
        "terms_url": TERMS_URL,
        "use_restriction": "personal use only; commercial use prohibited; redistribution requires Stooq consent",
        "target_table": TABLE,
        "target_database": str(db_path) if not args.dry_run else None,
        "asset_scope": "HKEX stock folder only; ETFs, DWS, CBBCs, DRs, REITs, and bonds excluded",
        "price_basis": PRICE_BASIS,
        "volume_basis": VOLUME_BASIS,
        "amount": "NULL; not present in source archive",
        "derived_fields": "pre_close, change, and pct_chg calculated from preceding available provider close; pct_chg in percent points",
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
            "The official archive page does not establish the HK OHLCV adjustment methodology.",
            "This is not point-in-time constituent history; delisted-symbol coverage and survivorship limitations remain.",
            "This table is intentionally separate from the unadjusted Tushare-compatible mirror_hk_daily and is not wired to public API reads.",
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
