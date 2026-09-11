#!/usr/bin/env python3
"""Download stage-4 macro snapshots; never imports service code or writes its database."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
TZ = timezone(timedelta(hours=8))

# ICE DXY official weights (same formula as fin-data gold-extra).
DXY_BASE = 50.14348112
DXY_WEIGHTS = (
    ("eurusd", -0.576),
    ("usdjpy", 0.136),
    ("gbpusd", -0.119),
    ("usdcad", 0.091),
    ("usdsek", 0.042),
    ("usdchf", 0.036),
)
DXY_PAIRS = {
    "eurusd": ("EURUSD.FXCM", "2001-09-01"),
    "usdjpy": ("USDJPY.FXCM", "2001-09-01"),
    "gbpusd": ("GBPUSD.FXCM", "2001-09-01"),
    "usdcad": ("USDCAD.FXCM", "2001-09-01"),
    "usdsek": ("USDSEK.FXCM", "2006-01-01"),
    "usdchf": ("USDCHF.FXCM", "2001-09-01"),
}

# HTTP series. first = request start (actual start is measured).
# kind: rate / fx / fut_daily / wsr / holding / snapshot / cot / macro
SPECS = {
    "tips_10y": {
        "kind": "rate",
        "path": "tushare/rate/us-trycr",
        "first": "2003-01-01",
        "params": {"fields": "date,y10"},
        "date_field": "date",
        "note": "US TIPS 10Y real yield (us_trycr.y10), percent",
    },
    "us_10y": {
        "kind": "rate",
        "path": "tushare/rate/us-tycr",
        "first": "1990-01-01",
        "params": {"fields": "date,y10"},
        "date_field": "date",
        "note": "US Treasury 10Y nominal yield (us_tycr.y10), percent",
    },
    "usdcnh": {
        "kind": "fx",
        "path": "tushare/fx/daily",
        "first": "2012-01-01",
        "code": "USDCNH.FXCM",
        "date_field": "trade_date",
        "note": "Offshore USD/CNH; FXCM GMT labels",
    },
    "xagusd": {
        "kind": "fx",
        "path": "tushare/fx/daily",
        "first": "2001-09-01",
        "code": "XAGUSD.FXCM",
        "date_field": "trade_date",
        "note": "London silver USD/oz; FXCM GMT labels",
    },
    "gold_snapshot": {
        "kind": "snapshot",
        "path": "composite/gold-snapshot",
        "first": "2023-01-01",
        "date_field": "trade_date",
        "note": "gold_pm_daily_snapshot; dxy/gsr/tips from 2023, short",
    },
    "cftc": {
        "kind": "cot",
        "path": "composite/gold-cot-history",
        "first": "2023-01-01",
        "date_field": "date",
        "note": "CFTC COMEX gold noncomm net, weekly; observation",
    },
    "dxy_fred": {
        "kind": "macro",
        "path": "composite/macro-series",
        "first": "2006-01-01",
        "date_field": "date",
        "params": {"country": "us", "indicator": "dxy_fred", "limit": "1200"},
        "note": "FRED DTWEXBGS broad dollar; API cap 1200, not ICE DXY",
    },
    "au_oi": {
        "kind": "fut_daily",
        "path": "tushare/fut/daily",
        "first": "2008-01-01",
        "code": "AUL.SHF",
        "date_field": "trade_date",
        "note": "SHFE gold continuous AUL.SHF open interest",
    },
    "au_wsr": {
        "kind": "wsr",
        "path": "tushare/fut/wsr",
        "first": "2014-01-01",
        "symbol": "AU",
        "date_field": "trade_date",
        "note": "SHFE gold warehouse receipts, kg; may have multiple warehouses",
    },
    "au_holding": {
        "kind": "holding",
        "path": "tushare/fut/holding",
        "first": "2018-01-01",
        "symbol": "AU",
        "date_field": "trade_date",
        "note": "SHFE gold broker long/short ranking; date+broker grain",
    },
}


def now():
    return datetime.now(TZ).isoformat(timespec="seconds")


def iso(value):
    value = str(value)[:10]
    if len(value) == 8 and value.isdigit():
        value = f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    return date.fromisoformat(value).isoformat()


def shift(value, days):
    return (date.fromisoformat(value) + timedelta(days=days)).isoformat()


def ymd(value):
    return value.replace("-", "")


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


def row_key(row, grain):
    if grain == "broker":
        return row["date"] + "|" + str(row.get("broker") or "")
    if grain == "warehouse":
        return row["date"] + "|" + str(row.get("warehouse") or "")
    return row["date"]


def rank(row):
    return (
        sum(v not in (None, "") for v in row.values()),
        json.dumps(row, sort_keys=True, default=str),
    )


def deduplicate(rows, grain="date"):
    result = {}
    duplicates = 0
    conflicts = set()
    for row in rows:
        key = row_key(row, grain)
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
        url = self.base_url + "/api/v1/" + endpoint + "?" + urlencode(params)
        errors = []
        for attempt in range(4):
            time.sleep(max(0, self.last_end + self.pause - time.monotonic()))
            try:
                with urlopen(url, timeout=90) as response:
                    payload = json.load(response)
                if not isinstance(payload, dict) or payload.get("success") is False:
                    raise ValueError("API error: " + str(payload)[:300])
                if payload.get("error"):
                    raise ValueError("API error: " + str(payload.get("error"))[:300])
                if isinstance(payload.get("items"), list):
                    rows = payload["items"]
                elif isinstance(payload.get("points"), list):
                    rows = payload["points"]
                else:
                    raise TypeError("missing items/points: " + str(payload)[:300])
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
            except Exception as exc:  # noqa: BLE001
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


def attach_dates(rows, date_field, start, end, code=None, code_field="ts_code"):
    out = []
    for row in rows:
        if date_field not in row or row[date_field] in (None, ""):
            continue
        row = dict(row)
        row["date"] = iso(row[date_field])
        if not start <= row["date"] <= end:
            continue
        if code and row.get(code_field) not in (None, "", code):
            raise ValueError(f"unexpected instrument {row.get(code_field)}")
        out.append(row)
    return out


def fetch_windows(client, endpoint, start, end, params, date_field, limit=500):
    rows = []
    cursor = start
    while cursor <= end:
        window_end = min(shift(cursor, 179), end)
        query = {
            **params,
            "start_date": ymd(cursor) if "composite/" not in endpoint else cursor,
            "end_date": ymd(window_end) if "composite/" not in endpoint else window_end,
            "limit": limit,
        }
        batch = client.get(endpoint, query)
        if len(batch) >= limit:
            if cursor == window_end:
                raise ValueError(f"{endpoint}: single-day response truncated")
            midpoint = (
                date.fromisoformat(cursor)
                + (date.fromisoformat(window_end) - date.fromisoformat(cursor)) // 2
            ).isoformat()
            batch = fetch_windows(
                client, endpoint, cursor, midpoint, params, date_field, limit
            ) + fetch_windows(
                client,
                endpoint,
                shift(midpoint, 1),
                window_end,
                params,
                date_field,
                limit,
            )
            rows.extend(batch)
        else:
            rows.extend(batch)
        print(f"  {endpoint}: {cursor}..{window_end}, {len(batch)} rows", flush=True)
        cursor = shift(window_end, 1)
    return rows


def fetch_series(client, name, start, end):
    spec = SPECS[name]
    kind = spec["kind"]
    path = spec["path"]
    date_field = spec["date_field"]
    if kind == "rate":
        raw = fetch_windows(client, path, start, end, spec["params"], date_field, 2000)
        return attach_dates(raw, date_field, start, end)
    if kind == "fx":
        raw = fetch_windows(
            client, path, start, end, {"ts_code": spec["code"]}, date_field, 500
        )
        return attach_dates(raw, date_field, start, end, spec["code"])
    if kind == "fut_daily":
        raw = fetch_windows(
            client, path, start, end, {"ts_code": spec["code"]}, date_field, 500
        )
        return attach_dates(raw, date_field, start, end, spec["code"])
    if kind == "wsr":
        raw = fetch_windows(
            client, path, start, end, {"symbol": spec["symbol"]}, date_field, 2000
        )
        return attach_dates(raw, date_field, start, end)
    if kind == "holding":
        raw = fetch_windows(
            client, path, start, end, {"symbol": spec["symbol"]}, date_field, 2000
        )
        return attach_dates(raw, date_field, start, end)
    if kind == "snapshot":
        raw = fetch_windows(client, path, start, end, {}, date_field, 500)
        return attach_dates(raw, date_field, start, end)
    if kind == "cot":
        raw = client.get(path, {"days": 500})
        return attach_dates(raw, date_field, start, end)
    if kind == "macro":
        raw = client.get(path, spec["params"])
        return attach_dates(raw, date_field, start, end)
    raise ValueError(name)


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


def merge_rows(old, fresh, grain="date"):
    fresh, duplicates, conflicts = deduplicate(fresh, grain)
    merged = {row_key(r, grain): r for r in old}
    added = 0
    updated = 0
    for row in fresh:
        key = row_key(row, grain)
        if key not in merged:
            added += 1
            merged[key] = row
            continue
        original = merged[key]
        combined = {
            **original,
            **{
                k: v
                for k, v in row.items()
                if v not in (None, "") or original.get(k) in (None, "")
            },
        }
        updated += any(
            str(v if v is not None else "") != str(original.get(k, ""))
            for k, v in combined.items()
        )
        merged[key] = combined
    rows = [merged[k] for k in sorted(merged)]
    return rows, added, updated, duplicates, conflicts


def persist(name, rows, previous, start, end, collected, requests, extra_source=None):
    raw = ROOT / "data/raw"
    path = raw / f"{name}.csv"
    meta_path = path.with_suffix(".meta.json")
    spec = SPECS.get(name, {})
    grain = (
        "broker"
        if name == "au_holding"
        else "warehouse"
        if name == "au_wsr"
        else "date"
    )
    old = read_rows(path)
    rows, added, updated, duplicates, conflicts = merge_rows(old, rows, grain)
    digest = save_raw(path, rows)
    run = {
        "collected_at": collected,
        "requested_start": start,
        "requested_end": end,
        "added": added,
        "updated": updated,
        "source_duplicate_rows": duplicates,
        "conflicting_dates": conflicts,
        "requests": requests,
    }
    meta = {
        **previous,
        "series": name,
        "source": extra_source
        or {
            "endpoint": spec.get("path"),
            "note": spec.get("note"),
            "pagination": "180 calendar-day windows; split at limit",
        },
        "first_collected_at": previous.get("first_collected_at", collected),
        "last_checked_at": now(),
        "history_complete": True,
        "history_requested_start": spec.get("first") or start,
        "history_requested_end": end,
        "row_count": len(rows),
        "date_min": rows[0]["date"] if rows else None,
        "date_max": rows[-1]["date"] if rows else None,
        "sha256": digest,
        "runs": previous.get("runs", []) + [run],
    }
    for key in ("last_error", "last_error_at", "failed_requests"):
        meta.pop(key, None)
    write_json(meta_path, meta)
    return {"rows": len(rows), "added": added, "updated": updated}


def fail_meta(name, previous, error, requests):
    path = ROOT / "data/raw" / f"{name}.meta.json"
    write_json(
        path,
        {
            **previous,
            "series": name,
            "last_error": error,
            "last_error_at": now(),
            "failed_requests": requests,
        },
    )


def to_float(value):
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def build_dxy_ice(end):
    frames = {}
    for key, (code, first) in DXY_PAIRS.items():
        rows = read_rows(ROOT / "data/raw" / f"fx_{key}.csv")
        mapping = {}
        for row in rows:
            price = to_float(row.get("bid_close"))
            if price is not None:
                mapping[row["date"]] = price
        frames[key] = mapping
        if not mapping:
            raise ValueError(f"dxy_ice: missing pair fx_{key} ({code})")
    common = None
    for mapping in frames.values():
        keys = set(mapping)
        common = keys if common is None else common & keys
    rows = []
    for day in sorted(common or []):
        if day > end:
            continue
        components = {key: frames[key][day] for key in DXY_PAIRS}
        value = DXY_BASE
        for key, weight in DXY_WEIGHTS:
            value *= components[key] ** weight
        row = {
            "date": day,
            "dxy": f"{value:.6f}",
            "formula": "ICE_DXY_official_weights",
        }
        for key, price in components.items():
            row[key] = f"{price:.6f}"
        rows.append(row)
    return rows


def fetch_dxy_pairs(client, only, end):
    results = {}
    for key, (code, first) in DXY_PAIRS.items():
        name = f"fx_{key}"
        if only and name not in only and "dxy_ice" not in only:
            continue
        spec = {
            "kind": "fx",
            "path": "tushare/fx/daily",
            "first": first,
            "code": code,
            "date_field": "trade_date",
            "note": f"ICE DXY component {code}",
        }
        SPECS[name] = spec
        path = ROOT / "data/raw" / f"{name}.csv"
        meta_path = path.with_suffix(".meta.json")
        previous = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        old = read_rows(path)
        complete = previous.get("history_complete", False)
        if (
            old
            and complete
            and previous.get("sha256") != hashlib.sha256(path.read_bytes()).hexdigest()
        ):
            complete = False
        start = shift(max(r["date"] for r in old), 1) if old and complete else first
        request_index = len(client.requests)
        collected = now()
        try:
            fresh = fetch_series(client, name, start, end) if start <= end else []
            result = persist(
                name,
                fresh,
                previous,
                start,
                end,
                collected,
                client.requests[request_index:],
                {
                    "endpoint": client.base_url + "/api/v1/" + spec["path"],
                    "note": spec["note"],
                    "pagination": "180 calendar-day windows; recursively split at 500 rows",
                },
            )
            results[name] = result
            print(
                f"{name}: {result['rows']} rows; "
                + (
                    f"新增 {result['added']}, 更新 {result['updated']}"
                    if result["added"] or result["updated"]
                    else "无新增"
                ),
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            fail_meta(name, previous, error, client.requests[request_index:])
            results[name] = {"error": error}
            print(f"{name}: FAILED {error}", flush=True)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument(
        "--end-date", default=datetime.now(TZ).date().isoformat(), type=iso
    )
    names = [*SPECS, *[f"fx_{k}" for k in DXY_PAIRS], "dxy_ice"]
    parser.add_argument("--only", nargs="+", choices=names)
    args = parser.parse_args()
    began = time.monotonic()
    client = Client(args.base_url)
    raw = ROOT / "data/raw"
    raw.mkdir(parents=True, exist_ok=True)
    results = {}
    wanted = set(args.only) if args.only else set(names)
    for name in SPECS:
        if name not in wanted:
            continue
        path = raw / f"{name}.csv"
        meta_path = path.with_suffix(".meta.json")
        previous = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        old = read_rows(path)
        first = SPECS[name]["first"]
        complete = previous.get("history_complete", False)
        if (
            old
            and complete
            and previous.get("sha256") != hashlib.sha256(path.read_bytes()).hexdigest()
        ):
            complete = False
            print(f"{name}: local checksum changed; refetch history", flush=True)
        start = shift(max(r["date"] for r in old), 1) if old and complete else first
        if name in {"cftc", "dxy_fred"}:
            start = first
        request_index = len(client.requests)
        collected = now()
        try:
            fresh = (
                fetch_series(client, name, start, args.end_date)
                if start <= args.end_date
                else []
            )
            if name in {"cftc", "dxy_fred"}:
                # Full-history endpoints: drop stale local dates not in the fresh pull.
                fresh, *_ = deduplicate(fresh)
                if fresh:
                    digest = save_raw(path, fresh)
                    meta = {
                        **previous,
                        "series": name,
                        "source": {
                            "endpoint": client.base_url
                            + "/api/v1/"
                            + SPECS[name]["path"],
                            "note": SPECS[name]["note"],
                        },
                        "first_collected_at": previous.get(
                            "first_collected_at", collected
                        ),
                        "last_checked_at": now(),
                        "history_complete": True,
                        "history_requested_start": first,
                        "history_requested_end": args.end_date,
                        "row_count": len(fresh),
                        "date_min": fresh[0]["date"],
                        "date_max": fresh[-1]["date"],
                        "sha256": digest,
                        "runs": previous.get("runs", [])
                        + [
                            {
                                "collected_at": collected,
                                "requested_start": start,
                                "requested_end": args.end_date,
                                "added": None,
                                "updated": None,
                                "requests": client.requests[request_index:],
                            }
                        ],
                    }
                    for key in ("last_error", "last_error_at", "failed_requests"):
                        meta.pop(key, None)
                    write_json(meta_path, meta)
                    results[name] = {"rows": len(fresh), "added": None, "updated": None}
                    print(
                        f"{name}: {len(fresh)} rows {fresh[0]['date']}..{fresh[-1]['date']}",
                        flush=True,
                    )
                    continue
            result = persist(
                name,
                fresh,
                previous,
                start,
                args.end_date,
                collected,
                client.requests[request_index:],
                {
                    "endpoint": client.base_url + "/api/v1/" + SPECS[name]["path"],
                    "note": SPECS[name]["note"],
                    "pagination": "single pull"
                    if name in {"cftc", "dxy_fred"}
                    else "180 calendar-day windows; split at limit",
                },
            )
            results[name] = result
            print(
                f"{name}: {result['rows']} rows; "
                + (
                    f"新增 {result['added']}, 更新 {result['updated']}"
                    if result["added"] or result["updated"]
                    else "无新增"
                ),
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            fail_meta(name, previous, error, client.requests[request_index:])
            results[name] = {"error": error}
            print(f"{name}: FAILED {error}", flush=True)
    pair_results = fetch_dxy_pairs(client, wanted, args.end_date)
    results.update(pair_results)
    if "dxy_ice" in wanted and not any(
        "error" in pair_results.get(f"fx_{k}", {}) for k in DXY_PAIRS
    ):
        collected = now()
        path = raw / "dxy_ice.csv"
        meta_path = path.with_suffix(".meta.json")
        previous = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        try:
            rows = build_dxy_ice(args.end_date)
            digest = save_raw(path, rows)
            write_json(
                meta_path,
                {
                    **previous,
                    "series": "dxy_ice",
                    "source": {
                        "formula": "50.14348112 * EURUSD^-0.576 * USDJPY^0.136 * GBPUSD^-0.119 * USDCAD^0.091 * USDSEK^0.042 * USDCHF^0.036",
                        "components": [f"fx_{k}" for k in DXY_PAIRS],
                        "note": "ICE DXY; only dates with all six FXCM bid_close>0",
                    },
                    "first_collected_at": previous.get("first_collected_at", collected),
                    "last_checked_at": now(),
                    "history_complete": True,
                    "history_requested_end": args.end_date,
                    "row_count": len(rows),
                    "date_min": rows[0]["date"] if rows else None,
                    "date_max": rows[-1]["date"] if rows else None,
                    "sha256": digest,
                },
            )
            results["dxy_ice"] = {"rows": len(rows), "added": None, "updated": None}
            print(
                f"dxy_ice: {len(rows)} rows {rows[0]['date'] if rows else '—'}.."
                f"{rows[-1]['date'] if rows else '—'}",
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            fail_meta("dxy_ice", previous, error, [])
            results["dxy_ice"] = {"error": error}
            print(f"dxy_ice: FAILED {error}", flush=True)
    elapsed = round(time.monotonic() - began, 3)
    log = ROOT / "data/macro_fetch_runs.json"
    history = json.loads(log.read_text()) if log.exists() else []
    history.append(
        {"finished_at": now(), "elapsed_seconds": elapsed, "results": results}
    )
    write_json(log, history)
    print(f"fetch_macro elapsed: {elapsed:.3f}s", flush=True)
    return int(any("error" in result for result in results.values()))


if __name__ == "__main__":
    sys.exit(main())
