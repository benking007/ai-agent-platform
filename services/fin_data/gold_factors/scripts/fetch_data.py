#!/usr/bin/env python3
"""Download research snapshots without importing service code or writing its database."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import shlex
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT.parent
TZ = timezone(timedelta(hours=8))
SPECS = {
    "etf_share_size": ("etf/share-size", "518880.SH", "2013-07-01", "trade_date"),
    "etf_daily": ("etf/daily", "518880.SH", "2013-07-29", "trade_date"),
    "etf_nav": ("fund/nav", "518880.SH", "2013-07-18", "nav_date"),
    "au9999": ("spot/gold/daily", "Au99.99", "2002-10-01", "trade_date"),
    "xauusd": ("fx/daily", "XAUUSD.FXCM", "2001-09-01", "trade_date"),
}


def now():
    return datetime.now(TZ).isoformat(timespec="seconds")


def iso(value):
    value = str(value)[:10]
    return date.fromisoformat(value).isoformat()


def shift(value, days):
    return (date.fromisoformat(value) + timedelta(days=days)).isoformat()


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def write_json(path, value):
    atomic(path, json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n")


def read_rows(path):
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def rank(row):
    # Revised NAV first, then latest announcement, then the most complete record.
    return (
        str(row.get("update_flag") or "0"),
        str(row.get("ann_date") or ""),
        sum(v not in (None, "") for v in row.values()),
        json.dumps(row, sort_keys=True, default=str),
    )


def deduplicate(rows):
    result = {}
    duplicates = 0
    conflicts = set()
    for row in rows:
        key = row["date"]
        if key in result:
            duplicates += 1
            if row != result[key]:
                conflicts.add(key)
            result[key] = max(result[key], row, key=rank)
        else:
            result[key] = row
    return [result[k] for k in sorted(result)], duplicates, sorted(conflicts)


class Client:
    def __init__(self, base_url, pause=0.4):
        self.base_url = base_url.rstrip("/")
        self.pause = pause
        self.last_end = 0.0
        self.requests = []

    def get(self, endpoint, params):
        url = self.base_url + "/api/v1/tushare/" + endpoint + "?" + urlencode(params)
        errors = []
        for attempt in range(4):  # initial attempt + three backoff retries
            time.sleep(max(0, self.last_end + self.pause - time.monotonic()))
            try:
                with urlopen(url, timeout=90) as response:
                    payload = json.load(response)
                if (
                    not isinstance(payload, dict)
                    or payload.get("success") is False
                    or payload.get("error")
                    or not isinstance(payload.get("items"), list)
                ):
                    raise ValueError(
                        "API error or missing items: " + str(payload)[:300]
                    )
                rows = payload["items"]
                if payload.get("count", len(rows)) != len(rows):
                    raise ValueError("count differs from items length")
                self.requests.append(
                    {
                        "endpoint": endpoint,
                        "params": params,
                        "rows": len(rows),
                        "source": payload.get("source"),
                        "collected_at": now(),
                        "retries": errors,
                    }
                )
                return rows
            except Exception as exc:  # noqa: BLE001 - retry transport and malformed JSON
                detail = (
                    f"HTTP {exc.code}"
                    if isinstance(exc, HTTPError)
                    else f"{type(exc).__name__}: {str(exc)[:350]}"
                )
                errors.append(detail)
                if attempt == 3:
                    self.requests.append(
                        {
                            "endpoint": endpoint,
                            "params": params,
                            "error": errors,
                            "collected_at": now(),
                        }
                    )
                    raise RuntimeError(
                        f"{endpoint}: exhausted three retries: {detail}"
                    ) from None
                print(f"  retry {attempt + 1}/3 {endpoint}: {detail}", flush=True)
                time.sleep(2**attempt)
            finally:
                self.last_end = time.monotonic()


def fetch_window(client, name, start, end):
    endpoint, code, _, date_field = SPECS[name]
    params = {
        "ts_code": code,
        "start_date": start.replace("-", ""),
        "end_date": end.replace("-", ""),
        "limit": 500,
    }
    if name == "etf_nav":
        # Explicit exchange-traded filter bypasses sparse read-through mirror.
        params["market"] = "E"
    rows = client.get(endpoint, params)
    for row in rows:
        row["date"] = iso(row[date_field])
        if not start <= row["date"] <= end or row.get("ts_code") != code:
            raise ValueError(f"{name}: out-of-window date or unexpected instrument")
    if len(rows) >= 500:
        if start == end:
            raise ValueError(f"{name}: single-day response truncated")
        midpoint = (
            date.fromisoformat(start)
            + (date.fromisoformat(end) - date.fromisoformat(start)) // 2
        ).isoformat()
        return fetch_window(client, name, start, midpoint) + fetch_window(
            client, name, shift(midpoint, 1), end
        )
    return rows


def fetch_http(client, name, start, end):
    rows = []
    if name == "etf_share_size":
        cursor = end
        while cursor >= start:
            endpoint, code, _, date_field = SPECS[name]
            batch = client.get(
                endpoint,
                {
                    "ts_code": code,
                    "start_date": start.replace("-", ""),
                    "end_date": cursor.replace("-", ""),
                    "limit": 500,
                },
            )
            if not batch:
                break
            for row in batch:
                row["date"] = iso(row[date_field])
                if not start <= row["date"] <= cursor or row.get("ts_code") != code:
                    raise ValueError("share-size: pagination did not respect date/code")
            dates = [r["date"] for r in batch]
            if dates != sorted(dates, reverse=True):
                raise ValueError("share-size: source is no longer descending")
            rows.extend(batch)
            cursor = shift(min(dates), -1)
            print(f"  {name}: {len(batch)} rows, oldest {min(dates)}", flush=True)
        return rows
    cursor = start
    while cursor <= end:
        window_end = min(shift(cursor, 179), end)
        batch = fetch_window(client, name, cursor, window_end)
        rows.extend(batch)
        print(f"  {name}: {cursor}..{window_end}, {len(batch)} rows", flush=True)
        cursor = shift(window_end, 1)
    return rows


def db_settings(config_file):
    # Confirmed in core/db_config.py and db_inventory.md. Never import core.db:
    # its connection/initialization helpers can execute database writes.
    settings = {k: v for k, v in os.environ.items() if k.startswith("DB_")}
    for path in (SERVICE / ".env", config_file):
        if path.is_file():
            for line in path.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    if key.strip().startswith("DB_"):
                        settings[key.strip()] = " ".join(
                            shlex.split(value, comments=True)
                        )
    # The explicitly selected service env file wins over stale shell credentials.
    return settings


def fetch_gld(start, end, config_file):
    settings = db_settings(config_file)
    for attempt in range(4):
        connection = None
        try:
            if settings.get("DB_TYPE", "sqlite") == "sqlite":
                path = Path(
                    settings.get("DB_SQLITE_PATH", str(SERVICE / "data/fin_data.db"))
                )
                if not path.is_absolute():
                    path = SERVICE / path
                if Path(str(path) + "-wal").exists():
                    raise ValueError(
                        "SQLite has a WAL; require a stable standalone snapshot"
                    )
                connection = sqlite3.connect(
                    path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
                )
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA query_only=ON")
                connection.execute("BEGIN")
                cursor = connection.cursor()
                placeholder = "?"
                source = f"sqlite read-only: {path}"
            else:
                import pymysql

                connection = pymysql.connect(
                    host=settings["DB_HOST"],
                    port=int(settings.get("DB_PORT", 3306)),
                    user=settings["DB_USER"],
                    password=settings["DB_PASSWORD"],
                    database=settings["DB_NAME"],
                    charset=settings.get("DB_CHARSET", "utf8mb4"),
                    cursorclass=pymysql.cursors.DictCursor,
                    autocommit=False,
                    connect_timeout=15,
                    read_timeout=60,
                )
                cursor = connection.cursor()
                cursor.execute("SET SESSION TRANSACTION READ ONLY")
                cursor.execute("START TRANSACTION READ ONLY")
                placeholder = "%s"
                source = (
                    "fin-data configured MySQL / gold_etf_holdings_history (READ ONLY)"
                )
            cursor.execute(
                f"SELECT COUNT(*) AS n, MIN(trade_date) AS first_date, MAX(trade_date) AS last_date FROM gold_etf_holdings_history WHERE product={placeholder}",
                ("GLD",),
            )
            stats = dict(cursor.fetchone())
            cursor.execute(
                f"SELECT * FROM gold_etf_holdings_history WHERE product={placeholder} AND trade_date>={placeholder} AND trade_date<={placeholder} ORDER BY trade_date",
                ("GLD", start, end),
            )
            rows = [dict(r) for r in cursor.fetchall()]
            for row in rows:
                row["date"] = iso(row["trade_date"])
            return rows, {
                "source": source,
                "config_file": str(config_file),
                "table_stats": stats,
                "retries": attempt,
            }
        except Exception as exc:  # noqa: BLE001 - retry DB drivers without leaking secrets
            if attempt == 3:
                # Do not include connector exceptions that may expose credentials.
                raise RuntimeError(
                    f"GLD read-only query failed after three retries ({type(exc).__name__})"
                ) from None
            time.sleep(2**attempt)
        finally:
            if connection is not None:
                connection.rollback()
                connection.close()


def save_raw(path, rows):
    columns = ["date"] + sorted({key for row in rows for key in row} - {"date"})
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
    content = stream.getvalue()
    if not path.exists() or path.read_bytes() != content.encode():
        atomic(path, content)
    return hashlib.sha256(content.encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument(
        "--end-date", default=datetime.now(TZ).date().isoformat(), type=iso
    )
    parser.add_argument("--db-env", type=Path, default=Path("/etc/fin-data-prod.env"))
    parser.add_argument("--only", nargs="+", choices=[*SPECS, "gld"])
    args = parser.parse_args()
    began = time.monotonic()
    client = Client(args.base_url)
    results = {}
    raw = ROOT / "data/raw"
    raw.mkdir(parents=True, exist_ok=True)
    for name in args.only or [*SPECS, "gld"]:
        path = raw / f"{name}.csv"
        meta_path = path.with_suffix(".meta.json")
        old = read_rows(path)
        previous = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        first = SPECS[name][2] if name in SPECS else "2004-11-18"
        # Untrusted/unfinished snapshot is refetched, never treated as full history.
        complete = previous.get("history_complete", False)
        if (
            old
            and complete
            and previous.get("sha256") != hashlib.sha256(path.read_bytes()).hexdigest()
        ):
            complete = False
            print(
                f"{name}: local checksum changed; revalidate complete history",
                flush=True,
            )
        start = shift(max(r["date"] for r in old), 1) if old and complete else first
        request_index = len(client.requests)
        collected = now()
        try:
            if name == "gld":
                fresh, source = fetch_gld(start, args.end_date, args.db_env)
            else:
                fresh = (
                    fetch_http(client, name, start, args.end_date)
                    if start <= args.end_date
                    else []
                )
                source = {
                    "endpoint": client.base_url + "/api/v1/tushare/" + SPECS[name][0],
                    "pagination": "end_date backwards; do not stop on short pages"
                    if name == "etf_share_size"
                    else "180 calendar-day windows; recursively split at 500 rows",
                }
                # Repair missing core values (e.g. latest share row's delayed size).
                required = {
                    "etf_share_size": ["total_share", "total_size"],
                    "etf_daily": ["close"],
                    "etf_nav": ["unit_nav"],
                    "au9999": ["close"],
                    "xauusd": ["bid_close"],
                }[name]
                for row in old if complete else []:
                    if row["date"] <= args.end_date and any(
                        row.get(k) in (None, "") for k in required
                    ):
                        fresh.extend(
                            fetch_window(client, name, row["date"], row["date"])
                        )
            # The ETF route can return a partial local cache even in a short
            # window. Use the share dates to find and fetch the missing interior.
            if name in ("etf_daily", "etf_nav", "au9999"):
                reference = read_rows(raw / "etf_share_size.csv")
                present = {r["date"] for r in old + fresh}
                missing = sorted(
                    {
                        r["date"]
                        for r in reference
                        if first <= r["date"] <= args.end_date
                    }
                    - present
                )
                if missing:
                    print(
                        f"  {name}: repair {len(missing)} interior calendar gaps",
                        flush=True,
                    )
                    groups = []
                    for day in missing:
                        if groups and day <= shift(groups[-1][-1], 4):
                            groups[-1].append(day)
                        else:
                            groups.append([day])
                    for group in groups:
                        batch = fetch_window(client, name, group[0], group[-1])
                        fresh.extend(batch)
                        received = {r["date"] for r in batch}
                        for day in group:
                            if day not in received and len(group) > 1:
                                fresh.extend(fetch_window(client, name, day, day))
            fresh, duplicates, conflicts = deduplicate(fresh)
            merged = {r["date"]: r for r in old}
            added = sum(r["date"] not in merged for r in fresh)
            updated = 0
            for row in fresh:
                if row["date"] in merged:
                    original = merged[row["date"]]
                    row = {
                        **original,
                        **{
                            k: v
                            for k, v in row.items()
                            if v not in (None, "") or original.get(k) in (None, "")
                        },
                    }
                    updated += any(
                        str(v if v is not None else "") != str(original.get(k, ""))
                        for k, v in row.items()
                    )
                merged[row["date"]] = row
            rows = [merged[k] for k in sorted(merged)]
            digest = save_raw(path, rows)
            run = {
                "collected_at": collected,
                "requested_start": start,
                "requested_end": args.end_date,
                "added": added,
                "updated": updated,
                "source_duplicate_rows": duplicates,
                "conflicting_dates": conflicts,
                "requests": client.requests[request_index:],
            }
            meta = {
                **previous,
                "series": name,
                "source": source,
                "first_collected_at": previous.get("first_collected_at", collected),
                "last_checked_at": now(),
                "history_complete": True,
                "history_requested_start": first,
                "history_requested_end": args.end_date,
                "row_count": len(rows),
                "date_min": rows[0]["date"] if rows else None,
                "date_max": rows[-1]["date"] if rows else None,
                "sha256": digest,
                "runs": previous.get("runs", []) + [run],
            }
            for key in ("last_error", "last_error_at", "failed_requests"):
                meta.pop(key, None)
            write_json(meta_path, meta)
            results[name] = {"rows": len(rows), "added": added, "updated": updated}
            print(
                f"{name}: {len(rows)} rows; "
                + (f"新增 {added}, 更新 {updated}" if added or updated else "无新增"),
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001 - preserve other series and record failure
            error = f"{type(exc).__name__}: {exc}"
            write_json(
                meta_path,
                {
                    **previous,
                    "series": name,
                    "last_error": error,
                    "last_error_at": now(),
                    "failed_requests": client.requests[request_index:],
                },
            )
            results[name] = {"error": error}
            print(f"{name}: FAILED {error}", flush=True)
    elapsed = round(time.monotonic() - began, 3)
    log = ROOT / "data/fetch_runs.json"
    history = json.loads(log.read_text()) if log.exists() else []
    history.append(
        {"finished_at": now(), "elapsed_seconds": elapsed, "results": results}
    )
    write_json(log, history)
    print(f"fetch elapsed: {elapsed:.3f}s", flush=True)
    return int(any("error" in result for result in results.values()))


if __name__ == "__main__":
    sys.exit(main())
