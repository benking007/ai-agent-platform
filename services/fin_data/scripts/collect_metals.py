#!/usr/bin/env python3
"""Bounded, resumable metals acquisition. Writes the five phase-2 tables plus metal_import_spread.

Default: last 10 calendar days of futures, full issuer archives, 35 days of FX, same-batch spread.
Backfill: --start 20240901 --end 20260910 --fx-start 20041118 --resume.
Successful units are checkpointed after commit; failures remain retryable.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import logging
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from clients.tushare_client_pool import call
from scripts.metals_store import (
    INSTRUMENTS,
    as_day,
    build_warehouse_rows,
    connect,
    flow_rows,
    metadata,
    positions,
    spread_rows,
    store_holdings,
    upsert,
)
from scripts.probe_global_metals_etf import (
    ISHARES,
    SPDR,
    ishares_history,
    ishares_snapshot,
    spdr_history,
)

LOG = logging.getLogger("metals")


class MembersEndDateLag(Exception):
    """Expected lag: fut_holding for the collection --end date is not published yet."""


def members_missing_is_end_lag(missing, end):
    """True when the only membership gap is the collection --end date."""
    if not missing or end is None:
        return False
    return {str(day) for day in missing} == {str(end)}


def windows(start, end, days=28):
    while start <= end:
        last = min(start + timedelta(days=days - 1), end)
        yield start, last
        start = last + timedelta(days=1)


class Collector:
    def __init__(self, args):
        self.args = args
        self.started = time.monotonic()
        self.state_file = args.state / "checkpoint.json"
        args.state.mkdir(parents=True, exist_ok=True)
        self.state = (
            json.loads(self.state_file.read_text())
            if args.resume and self.state_file.exists()
            else {}
        )
        self.failures = []
        self.soft_failures = []
        self.expired = False

    def save(self):
        temp = self.state_file.with_suffix(".tmp")
        temp.write_text(
            json.dumps(self.state, ensure_ascii=False, default=str, indent=2) + "\n"
        )
        temp.replace(self.state_file)

    def job(self, key, action):
        if (
            self.args.resume
            and self.state.get(key, {}).get("status") == "ok"
            and not key.startswith("flow/")
        ):
            return
        if time.monotonic() - self.started >= self.args.max_seconds:
            self.expired = True
            return
        try:
            count = action()
            self.state[key] = {"status": "ok", "rows": count}
            LOG.info("unit=%s rows=%s status=ok", key, count)
        except MembersEndDateLag:
            # Retryable on --resume; do not fail the process for unpublished --end.
            self.state[key] = {"status": "soft", "error_type": "MembersEndDateLag"}
            self.soft_failures.append(key)
            LOG.warning("unit=%s status=soft type=MembersEndDateLag", key)
        except Exception as exc:  # noqa: BLE001 -- independent upstream jobs must continue
            # Exceptions may embed URLs/credentials: record type, never raw auth text.
            self.state[key] = {"status": "error", "error_type": type(exc).__name__}
            self.failures.append(key)
            LOG.error("unit=%s status=error type=%s", key, type(exc).__name__)
        self.save()

    def fetch(self, api, start, end, cap, **params):
        time.sleep(0.65)  # <= 92 calls/minute, below the existing 100/min pool.
        frame = call(
            api,
            ttl=0,
            start_date=start.strftime("%Y%m%d"),
            end_date=end.strftime("%Y%m%d"),
            **params,
        )
        rows = json.loads(frame.to_json(orient="records", force_ascii=False))
        if len(rows) >= cap:
            if start == end:
                raise ValueError(
                    "Single-day response reached upstream cap; refusing truncation"
                )
            middle = start + (end - start) // 2
            return self.fetch(api, start, middle, cap, **params) + self.fetch(
                api, middle + timedelta(days=1), end, cap, **params
            )
        if any(not start <= date.fromisoformat(r["trade_date"]) <= end for r in rows):
            raise ValueError("Upstream ignored requested date bounds")
        return rows

    def daily(self, metal, start, end):
        code = metal + ".SHF"
        mapping = {
            r["trade_date"]: r["mapping_ts_code"]
            for r in self.fetch("fut_mapping", start, end, 2000, ts_code=code)
        }
        raw = self.fetch("fut_daily", start, end, 2000, ts_code=code)
        rows = []
        for r in raw:
            row = {
                "source": "tushare.fut_daily",
                "trade_date": date.fromisoformat(r["trade_date"]),
                "ts_code": code,
                "contract_code": mapping.get(r["trade_date"]),
                "metal": metal,
                **{
                    k: r.get(k)
                    for k in ("open", "high", "low", "close", "settle", "vol", "oi")
                },
                "price_unit": {"AU": "CNY/g", "AG": "CNY/kg", "CU": "CNY/t"}[metal],
            }
            flags = ["continuous_main_unadjusted"]
            if row["contract_code"] is None:
                flags.append("missing_contract_mapping")
            rows.append(
                metadata(row, {"daily": r, "mapping": row["contract_code"]}, flags)
            )
        upsert("metal_futures_daily", rows)
        return len(rows)

    def members(self, metal, start, end):
        conn = connect()
        try:
            mapping = conn.execute(
                "SELECT trade_date,contract_code FROM metal_futures_daily WHERE metal=%s AND trade_date BETWEEN %s AND %s",
                (metal, start, end),
            ).fetchall()
        finally:
            conn.close()
        expected = {
            (str(r["trade_date"]), r["contract_code"])
            for r in mapping
            if r["contract_code"]
        }
        if not expected:
            raise ValueError("No daily mapping available")
        count = 0
        missing = []
        # Query main-contract membership only; product aggregates are labelled apart.
        for contract in sorted({r[1] for r in expected} | {metal + ".SHF"}):
            symbol = contract.split(".")[0]
            raw = self.fetch(
                "fut_holding", start, end, 2000, symbol=symbol, exchange="SHFE"
            )
            level = "product" if symbol == metal else "contract"
            raw = [
                r
                for r in raw
                if level == "product"
                or (str(date.fromisoformat(r["trade_date"])), contract) in expected
            ]
            rows = positions(raw, metal, symbol, level)
            upsert("metal_member_position", rows)
            count += len(rows)
            if level == "contract":
                found = {str(r["trade_date"]) for r in rows}
                missing.extend(
                    day
                    for day, code in expected
                    if code == contract and day not in found
                )
        if missing:
            unique = sorted(set(missing))
            LOG.warning("members metal=%s missing_dates=%s", metal, unique)
            if members_missing_is_end_lag(missing, getattr(self.args, "end", None)):
                LOG.warning(
                    "members metal=%s missing only collection --end=%s; "
                    "treating as expected fut_holding lag",
                    metal,
                    self.args.end,
                )
                raise MembersEndDateLag(
                    "Missing main-contract membership only on collection --end"
                )
            raise ValueError("Missing main-contract membership dates")
        return count

    def warehouse(self, metal, start, end):
        raw = self.fetch("fut_wsr", start, end, 1000, symbol=metal, exchange="SHFE")
        rows = build_warehouse_rows(raw, metal)
        upsert("metal_warehouse_daily", rows)
        return len(rows)

    def download(self, url, name):
        folder = self.args.state / "raw"
        folder.mkdir(exist_ok=True)
        with httpx.Client(
            timeout=45, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}
        ) as client:
            response = client.get(url)
            response.raise_for_status()
        (folder / name).write_bytes(response.content)
        (folder / (name + ".json")).write_text(
            json.dumps(
                {
                    "url": url,
                    "sha256": hashlib.sha256(response.content).hexdigest(),
                    "observed_at": datetime.now(timezone.utc).isoformat(),
                }
            )
        )
        return response.content

    def etf(self, ticker):
        product = ticker.lower()
        source = (
            "spdr.historical_archive"
            if ticker in ("GLD", "GLDM")
            else "ishares.fund_download"
        )
        snapshot = {}
        if ticker in ("GLD", "GLDM"):
            raw = spdr_history(
                self.download(
                    SPDR + f"?product={product}&exchange=NYSE&lang=en",
                    product + ".xlsx",
                ),
                product,
            )
        else:
            page = self.download(ISHARES[product], product + ".html")
            snapshot = ishares_snapshot(page)
            soup = BeautifulSoup(page, "html.parser")
            link = next(
                a["href"]
                for a in soup.select("a[href]")
                if "Data Download" in a.get_text()
            )
            link = urljoin(ISHARES[product], link)
            if urlparse(link).hostname not in ("www.blackrock.com", "www.ishares.com"):
                raise ValueError("Unexpected issuer download host")
            raw = ishares_history(self.download(link, product + "_history.dat"))
        if not raw:
            raise ValueError("Issuer archive returned no usable history")
        rows = []
        for r in raw:
            row = {
                "source": source,
                "instrument_id": INSTRUMENTS[ticker][0],
                "ticker": ticker,
                "metal": INSTRUMENTS[ticker][1],
                "as_of": r["date"],
                "frequency": "daily",
                "tons": r.get("tons"),
                "ounces": r.get("ounces"),
                "shares": r.get("shares_outstanding"),
                "nav_usd": r.get("nav_usd"),
                "nav_per_share": r.get("nav_per_share"),
                "metal_price_usd_oz": None,
            }
            for field in ("tons", "ounces", "nav_usd"):
                if snapshot.get(field + "_date") == r["date"]:
                    row[field] = snapshot.get(field)
            flags = ["fund_level_us_listing"]
            if ticker in ("IAU", "SLV"):
                flags.append("physical_snapshot_only")
            rows.append(metadata(row, flags=flags))
        changed = store_holdings(rows)
        LOG.info(
            "issuer=%s parsed=%s inserted_revisions=%s first=%s last=%s",
            ticker,
            len(rows),
            changed,
            raw[0]["date"],
            raw[-1]["date"],
        )
        return len(rows)

    def fx(self, metal, start, end):
        raw = self.fetch(
            "fx_daily",
            start,
            end,
            1000,
            ts_code={"AU": "XAUUSD.FXCM", "AG": "XAGUSD.FXCM"}[metal],
        )
        folder = self.args.state / "fx"
        folder.mkdir(exist_ok=True)
        (folder / f"{metal}_{start}_{end}.json").write_text(json.dumps(raw))
        return len(raw)

    def flows(self, ticker):
        metal = INSTRUMENTS[ticker][1]
        prices = {}
        for path in sorted((self.args.state / "fx").glob(metal + "_*.json")):
            for r in json.loads(path.read_text()):
                if r.get("bid_close") is not None:
                    prices[str(date.fromisoformat(r["trade_date"]))] = r["bid_close"]
        conn = connect()
        try:
            rows = conn.execute(
                "SELECT h.* FROM global_metal_etp_holdings h JOIN (SELECT source,instrument_id,as_of,MAX(revision) AS rev FROM global_metal_etp_holdings WHERE ticker=%s GROUP BY source,instrument_id,as_of) x ON h.source=x.source AND h.instrument_id=x.instrument_id AND h.as_of=x.as_of AND h.revision=x.rev ORDER BY h.as_of",
                (ticker,),
            ).fetchall()
        finally:
            conn.close()
        # Daily jobs only recalculate dates covered by their fresh FX window, with
        # one predecessor retained. Never erase older proxy prices on a daily run.
        lower = str(self.args.fx_start)
        first = next(
            (i for i, r in enumerate(rows) if str(r["as_of"]) >= lower), len(rows)
        )
        payload = flow_rows(rows[max(0, first - 1) :], prices)
        payload = [r for r in payload if r["as_of"] >= lower]
        upsert("global_metal_etp_flow", payload)
        return len(payload)

    def load_fx_quotes(self):
        quotes = {}
        folder = self.args.state / "fx"
        if not folder.exists():
            return quotes
        for metal in ("AU", "AG"):
            for path in sorted(folder.glob(metal + "_*.json")):
                for raw in json.loads(path.read_text()):
                    day = as_day(raw.get("trade_date"))
                    if day:
                        quotes[(day, metal)] = raw
        return quotes

    def load_cny(self, start, end):
        # Forward FX is Tencent USDCNY already ingested into cn_macro_monthly.
        # Missing dates stay absent → spread_rows writes NULL. Do not read
        # gold_factors USDCNH here; historical proxy is a one-off backfill.
        conn = connect()
        try:
            rows = conn.execute(
                "SELECT obs_date,value,source,collected_at FROM cn_macro_monthly "
                "WHERE indicator='usdcny' AND obs_date BETWEEN %s AND %s",
                (start, end),
            ).fetchall()
        finally:
            conn.close()
        return {as_day(r["obs_date"]): dict(r) for r in rows}

    def fx_files_exist(self, metal):
        folder = self.args.state / "fx"
        return folder.exists() and any(folder.glob(metal + "_*.json"))

    def spreads(self):
        conn = connect()
        try:
            domestics = conn.execute(
                "SELECT trade_date,metal,close,ts_code,contract_code FROM metal_futures_daily "
                "WHERE metal IN ('AU','AG') AND trade_date BETWEEN %s AND %s "
                "ORDER BY metal,trade_date",
                (self.args.start, self.args.end),
            ).fetchall()
        finally:
            conn.close()
        rows = spread_rows(
            [dict(r) for r in domestics],
            self.load_fx_quotes(),
            self.load_cny(self.args.start, self.args.end),
        )
        upsert("metal_import_spread", rows)
        return len(rows)

    def run(self):
        scopes = self.args.only.split(",")
        if "futures" in scopes:
            for start, end in windows(self.args.start, self.args.end):
                for metal in ("AU", "AG", "CU"):
                    self.job(
                        f"daily/{metal}/{start}/{end}",
                        lambda m=metal, s=start, e=end: self.daily(m, s, e),
                    )
            for start, end in windows(self.args.start, self.args.end, 14):
                for metal in ("AU", "AG", "CU"):
                    self.job(
                        f"members/{metal}/{start}/{end}",
                        lambda m=metal, s=start, e=end: self.members(m, s, e),
                    )
                for metal in ("AU", "AG"):
                    self.job(
                        f"warehouse/{metal}/{start}/{end}",
                        lambda m=metal, s=start, e=end: self.warehouse(m, s, e),
                    )
        if "etf" in scopes:
            for ticker in INSTRUMENTS:
                self.job(f"etf/{ticker}/{self.args.end}", lambda t=ticker: self.etf(t))
        need_fx = "flow" in scopes or "spread" in scopes
        if need_fx:
            fx_begin = self.args.fx_start if "flow" in scopes else self.args.start
            if "spread" in scopes and "flow" in scopes:
                fx_begin = min(self.args.fx_start, self.args.start)
            for start, end in windows(fx_begin, self.args.end, 180):
                for metal in ("AU", "AG"):
                    if (
                        "spread" in scopes
                        and "flow" not in scopes
                        and self.fx_files_exist(metal)
                    ):
                        continue
                    self.job(
                        f"fx/{metal}/{start}/{end}",
                        lambda m=metal, s=start, e=end: self.fx(m, s, e),
                    )
        if "flow" in scopes and not self.expired:
            for ticker in INSTRUMENTS:
                self.job(
                    f"flow/{ticker}/{self.args.fx_start}/{self.args.end}",
                    lambda t=ticker: self.flows(t),
                )
        if "spread" in scopes and not self.expired:
            self.job(
                f"spread/{self.args.start}/{self.args.end}",
                self.spreads,
            )
        LOG.info(
            "run complete failures=%s soft_failures=%s time_budget_exhausted=%s state=%s",
            self.failures,
            self.soft_failures,
            self.expired,
            self.state_file,
        )
        return 2 if self.failures else 3 if self.expired else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    today = datetime.now(timezone(timedelta(hours=8))).date()
    parser.add_argument(
        "--start", type=date.fromisoformat, default=today - timedelta(days=10)
    )
    parser.add_argument(
        "--end", type=date.fromisoformat, default=today - timedelta(days=1)
    )
    parser.add_argument(
        "--fx-start", type=date.fromisoformat, default=today - timedelta(days=35)
    )
    parser.add_argument("--only", default="futures,etf,flow,spread")
    parser.add_argument("--max-seconds", type=int, default=900)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--state", type=Path, default=ROOT / "data/metals" / str(today))
    args = parser.parse_args()
    if args.start > args.end or args.fx_start > args.end:
        parser.error("start dates must not exceed end")
    if set(args.only.split(",")) - {"futures", "etf", "flow", "spread"}:
        parser.error("--only accepts futures,etf,flow,spread")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # Shared across daily/backfill runs and all state paths; no overlapping writers.
    lock_path = ROOT / "data/metals.collect.lock"
    lock_path.parent.mkdir(exist_ok=True)
    with lock_path.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOG.warning("another metals collector is active")
            return 75
        return Collector(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
