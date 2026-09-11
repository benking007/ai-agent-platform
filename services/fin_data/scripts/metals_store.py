"""Storage and pure transforms for the metals tables (no implicit DDL)."""

from __future__ import annotations

import csv
import hashlib
import json
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

TABLE_KEYS = {
    "metal_futures_daily": ("source", "ts_code", "trade_date"),
    "metal_member_position": (
        "source",
        "trade_date",
        "contract_code",
        "aggregation_level",
        "broker",
    ),
    "metal_warehouse_daily": (
        "source",
        "trade_date",
        "metal",
        "warehouse_id",
        "metric",
    ),
    "global_metal_etp_holdings": ("source", "instrument_id", "as_of", "revision"),
    "global_metal_etp_flow": ("source", "instrument_id", "as_of", "method"),
    "metal_import_spread": ("source", "valuation_date", "metal", "benchmark"),
}
OZ_GRAMS = 31.1034768
DO_NOT_SUM_FLAGS = (
    "aggregate_do_not_sum_with_details",
    "duplicate_alias_do_not_sum",
)
SPREAD_SOURCE = "derived.import_spread"
SPREAD_METHOD = "bid_close_tax_inclusive"
SPREAD_BENCHMARK = {"AU": "XAUUSD.FXCM", "AG": "XAGUSD.FXCM"}
SPREAD_FEE = {"AU": 2.0, "AG": 300.0}
SPREAD_VAT = {"AU": 0.0, "AG": 0.13}
INSTRUMENTS = {"GLD": (1, "AU"), "GLDM": (2, "AU"), "IAU": (3, "AU"), "SLV": (4, "AG")}


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def warehouse_flags(name, *, duplicate_alias=False):
    flags = ["registered_receipts_not_inventory"]
    if name.strip() in ("合计", "总计"):
        flags.append("aggregate_do_not_sum_with_details")
    if duplicate_alias:
        flags.append("duplicate_alias_do_not_sum")
    return flags


def build_warehouse_rows(raw, metal):
    """Map fut_wsr rows to metal_warehouse_daily. Missing vols stay NULL."""
    canonical = {
        (r["trade_date"], r.get("vol"))
        for r in raw
        if r.get("warehouse") == "上期所指定交割金库"
    }
    rows = []
    for r in raw:
        name = r.get("warehouse")
        if not name:
            raise ValueError("Warehouse identity missing")
        row = {
            "source": "tushare.fut_wsr",
            "trade_date": date.fromisoformat(as_day(r["trade_date"])),
            "metal": metal,
            "warehouse_id": digest(name),
            "warehouse_name": name,
            "metric": "warehouse_receipts",
            "quantity": r.get("vol"),
            "change_qty": r.get("vol_chg"),
            "unit": "kg" if r.get("unit") == "千克" else r.get("unit"),
        }
        alias = (
            metal == "AU"
            and name == "上期所交割库"
            and (r["trade_date"], r.get("vol")) in canonical
        )
        rows.append(metadata(row, r, warehouse_flags(name, duplicate_alias=alias)))
    return rows


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def metadata(row, raw=None, flags=()):
    return {
        **row,
        "observed_at": utcnow(),
        "quality_flags": json.dumps(list(flags)),
        "raw_hash": digest(raw if raw is not None else row),
    }


def connect():
    from core.db_config import require_mysql_production
    from core.db_connection import get_connection

    require_mysql_production("metals collector")
    return get_connection(adapt_sql=False, read_timeout=60, write_timeout=60)


def as_day(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if len(text) >= 10 and text[4:5] == "-":
        return text[:10]
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return text[:10]


def parse_flags(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError:
            return [text]
        if isinstance(loaded, list):
            return [str(item) for item in loaded]
    return [str(value)]


def should_exclude_from_sum(flags):
    return any(flag in DO_NOT_SUM_FLAGS for flag in parse_flags(flags))


CNH_PROXY_FLAG = "cnh_proxy_for_cny"
FX_PAIR_CNH = "USDCNH"
FX_PAIR_CNY = "USDCNY"


def import_cost(metal, usd_oz, usdcny):
    """Dashboard-scenario tax-inclusive cost. Same formula as phase-1 samples.

    The third argument is the FX level used in the cost formula. Forward
    collection passes Tencent USDCNY; the historical NULL-only backfill
    may pass USDCNH bid_close as a labelled proxy (see spread_cnh_patch).
    """
    if metal not in ("AU", "AG"):
        raise ValueError("metal must be AG or AU")
    if usd_oz is None or usdcny is None:
        return None
    usd_oz = float(usd_oz)
    usdcny = float(usdcny)
    if usd_oz <= 0 or usdcny <= 0:
        return None
    if metal == "AG":
        return usd_oz * usdcny * 1000 / OZ_GRAMS * 1.13 + 300
    return usd_oz * usdcny / OZ_GRAMS + 2


def load_usdcnh_map(path):
    """Same-calendar-day USDCNH.FXCM bid_close from the gold_factors raw CSV.

    Read-only. Does not write gold_factors. Dates without bid_close are omitted
    (FXCM Fridays are often absent); callers leave those spread rows NULL.
    """
    rates = {}
    with Path(path).open(encoding="utf-8") as handle:
        for raw in csv.DictReader(handle):
            day = as_day(raw.get("trade_date") or raw.get("date"))
            bid = raw.get("bid_close")
            if not day or bid in (None, ""):
                continue
            rates[day] = float(bid)
    return rates


def cnh_proxy_flags(existing_flags):
    """Swap missing_usdcny for the CNH-proxy note; keep other flags."""
    flags = [item for item in parse_flags(existing_flags) if item != "missing_usdcny"]
    if CNH_PROXY_FLAG not in flags:
        flags.append(CNH_PROXY_FLAG)
    return flags


def spread_cnh_patch(row, rate):
    """NULL-only FX/cost patch using offshore CNH. None = skip (do not write).

    Refuses rows that already have usdcny/cost/profit/profit_rate, or that
    lack domestic/foreign prices, or that have no same-day CNH.
    """
    if any(
        row.get(key) is not None for key in ("usdcny", "cost", "profit", "profit_rate")
    ):
        return None
    if row.get("foreign_usd_oz") is None or row.get("domestic_price") is None:
        return None
    if rate is None:
        return None
    cost = import_cost(row["metal"], row["foreign_usd_oz"], rate)
    if cost is None:
        return None
    domestic = float(row["domestic_price"])
    profit = domestic - cost
    profit_rate = profit / cost * 100 if cost else None
    return {
        "usdcny": float(rate),
        "cost": cost,
        "profit": profit,
        "profit_rate": profit_rate,
        "fx_pair": FX_PAIR_CNH,
        "quality_flags": json.dumps(cnh_proxy_flags(row.get("quality_flags"))),
    }


def spread_rows(domestics, foreigns, cny_rates):
    """One row per domestic AU/AG day. Missing FX/CNY stay NULL; never backfilled.

    Forward collector: Tencent USDCNY from cn_macro_monthly only. Do not
    substitute USDCNH here. Historical CNH proxy is the separate idempotent
    UPDATE in scripts/backfill_metal_import_spread_cnh.py.
    """
    output = []
    for raw in domestics:
        metal = raw["metal"]
        if metal not in SPREAD_BENCHMARK:
            continue
        day = as_day(raw.get("valuation_date") or raw.get("trade_date"))
        domestic = raw.get("domestic_price", raw.get("close"))
        foreign = foreigns.get((day, metal)) or foreigns.get(f"{day}:{metal}") or {}
        if not isinstance(foreign, dict):
            foreign = {"bid_close": foreign}
        cny = cny_rates.get(day) or {}
        if not isinstance(cny, dict):
            cny = {"value": cny}
        usd_oz = foreign.get("bid_close", foreign.get("foreign_usd_oz"))
        rate = cny.get("value", cny.get("usdcny"))
        cost = import_cost(metal, usd_oz, rate)
        profit = (
            float(domestic) - cost
            if domestic is not None and cost is not None
            else None
        )
        profit_rate = (
            profit / cost * 100
            if profit is not None and cost not in (None, 0)
            else None
        )
        flags = ["asynchronous_date_match"]
        if usd_oz is None:
            flags.append("missing_foreign_price")
        if rate is None:
            flags.append("missing_usdcny")
        if domestic is None:
            flags.append("missing_domestic_price")
        fx_at = cny.get("collected_at") or cny.get("fx_at")
        row = {
            "source": SPREAD_SOURCE,
            "valuation_date": date.fromisoformat(day),
            "metal": metal,
            "benchmark": SPREAD_BENCHMARK[metal],
            "domestic_price": domestic,
            "foreign_usd_oz": usd_oz,
            "usdcny": rate,
            "cost": cost,
            "profit": profit,
            "profit_rate": profit_rate,
            "vat_rate": SPREAD_VAT[metal],
            "fee": SPREAD_FEE[metal],
            "domestic_at": raw.get("domestic_at"),
            "foreign_at": foreign.get("foreign_at"),
            "fx_at": fx_at,
            "fx_pair": FX_PAIR_CNY,  # forward path: Tencent USDCNY; never silent CNH
            "method": SPREAD_METHOD,
        }
        output.append(
            metadata(
                row,
                {
                    "domestic": {
                        k: raw.get(k) for k in ("trade_date", "close", "ts_code")
                    },
                    "foreign": foreign,
                    "cny": {k: cny.get(k) for k in ("value", "source", "collected_at")},
                },
                flags,
            )
        )
    return output


def upsert(table, rows):
    keys = TABLE_KEYS[table]  # Reject writes outside the metals-table allowlist.
    if not rows:
        return 0
    cols = list(rows[0])
    assert all(set(r) == set(cols) for r in rows)
    # Replays of identical raw input leave the original observed_at intact.
    updates = [f"`{c}`=VALUES(`{c}`)" for c in cols if c not in (*keys, "observed_at")]
    updates.insert(
        0, "observed_at=IF(raw_hash=VALUES(raw_hash),observed_at,VALUES(observed_at))"
    )
    sql = f"INSERT INTO `{table}` ({','.join(f'`{c}`' for c in cols)}) VALUES ({','.join(['%s'] * len(cols))}) ON DUPLICATE KEY UPDATE {','.join(updates)}"
    conn = connect()
    try:
        changed = 0
        for start in range(0, len(rows), 400):
            changed += conn.executemany(
                sql, [tuple(r[c] for c in cols) for r in rows[start : start + 400]]
            ).rowcount
        conn.commit()
        return changed
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def insert_missing(table, rows):
    """INSERT only rows whose primary key is absent. Never UPDATE existing."""
    keys = TABLE_KEYS[table]
    if not rows:
        return 0
    cols = list(rows[0])
    assert all(set(r) == set(cols) for r in rows)
    conn = connect()
    try:
        metals = sorted({r["metal"] for r in rows})
        days = [r["trade_date"] for r in rows]
        placeholders = ",".join(["%s"] * len(metals))
        existing = conn.execute(
            f"SELECT {','.join(f'`{k}`' for k in keys)} FROM `{table}` "
            f"WHERE metal IN ({placeholders}) AND trade_date BETWEEN %s AND %s",
            (*metals, min(days), max(days)),
        ).fetchall()
        have = {tuple(r[k] for k in keys) for r in existing}
        fresh = [r for r in rows if tuple(r[k] for k in keys) not in have]
        if not fresh:
            return 0
        sql = (
            f"INSERT INTO `{table}` ({','.join(f'`{c}`' for c in cols)}) "
            f"VALUES ({','.join(['%s'] * len(cols))})"
        )
        changed = 0
        for start in range(0, len(fresh), 400):
            changed += conn.executemany(
                sql, [tuple(r[c] for c in cols) for r in fresh[start : start + 400]]
            ).rowcount
        conn.commit()
        return changed
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def store_holdings(rows):
    """Append revisions only when issuer values changed; keep missing older snapshots."""
    if not rows:
        return 0
    conn = connect()
    try:
        existing = conn.execute(
            "SELECT as_of,revision,raw_hash,tons,ounces,nav_usd FROM global_metal_etp_holdings "
            "WHERE source=%s AND instrument_id=%s ORDER BY as_of,revision",
            (rows[0]["source"], rows[0]["instrument_id"]),
        ).fetchall()
    finally:
        conn.close()
    latest = {str(r["as_of"]): r for r in existing}
    payload = []
    for row in rows:
        row = dict(row)
        old = latest.get(str(row["as_of"]))
        if old:
            # Issuer page only exposes the latest physical snapshot, so its absence
            # from tomorrow's history download must not erase yesterday's values.
            for field in ("tons", "ounces", "nav_usd"):
                if row.get(field) is None and old[field] is not None:
                    row[field] = float(old[field])
        raw = {
            k: v
            for k, v in row.items()
            if k not in ("revision", "observed_at", "raw_hash", "quality_flags")
        }
        row["raw_hash"] = digest(raw)
        if old and row["raw_hash"] == old["raw_hash"]:
            continue
        row["revision"] = old["revision"] + 1 if old else 1
        payload.append(row)
    return upsert("global_metal_etp_holdings", payload)


def positions(rows, metal, symbol, aggregation_level):
    groups = defaultdict(list)
    for raw in rows:
        groups[raw["trade_date"]].append(raw)
    output = []
    for day, entries in groups.items():
        ranks = {}
        for side in ("long", "short"):
            ranked = sorted(
                (r for r in entries if (r.get(side + "_hld") or 0) > 0),
                key=lambda r: (-r[side + "_hld"], r["broker"]),
            )
            ranks[side] = {r["broker"]: i + 1 for i, r in enumerate(ranked)}
        for raw in entries:
            row = {
                "source": "tushare.fut_holding",
                "trade_date": date.fromisoformat(day),
                "contract_code": symbol + ".SHF",
                "metal": metal,
                "broker": raw["broker"],
                "aggregation_level": aggregation_level,
            }
            flags = (
                ["product_summary_not_contract"]
                if aggregation_level == "product"
                else []
            )
            row["vol"] = raw.get("vol") or None
            for side in ("long", "short"):
                value = raw.get(side + "_hld")
                # Provider pads missing leaderboard sides with zero. Preserve the
                # raw hash, represent unknown exposure as NULL, never as zero.
                present = value is not None and value > 0
                row[side + "_hld"] = value if present else None
                row[side + "_chg"] = raw.get(side + "_chg") if present else None
                row[side + "_rank"] = (
                    ranks[side].get(raw["broker"])
                    if aggregation_level == "contract"
                    else None
                )
                if not present:
                    flags.append(side + "_not_on_leaderboard")
            output.append(metadata(row, raw, flags))
    return output


def flow_rows(holdings, prices):
    """Two explicitly labelled estimates; questionable split transitions stay NULL."""
    output = []
    previous = None
    dec = lambda v: Decimal(str(v)) if v is not None else None
    for current in holdings:
        day = str(current["as_of"])
        price = dec(prices.get(day))
        nav = dec(current.get("nav_per_share"))
        for method in ("tonnage_price_proxy", "shares_nav_proxy"):
            flags = ["estimate_not_official_cash_flow", "asynchronous_date_match"]
            dt = ds = amount = factor = None
            if previous is None:
                flags.append("missing_previous")
            elif method == "tonnage_price_proxy":
                if current.get("tons") is not None and previous.get("tons") is not None:
                    dt = dec(current["tons"]) - dec(previous["tons"])
                else:
                    flags.append("missing_tonnage")
                if price is None:
                    flags.append("missing_metal_price")
                elif dt is not None:
                    amount = dt * Decimal(1000000) / Decimal("31.1034768") * price
            else:
                shares, prev_shares = (
                    dec(current.get("shares")),
                    dec(previous.get("shares")),
                )
                prev_nav = dec(previous.get("nav_per_share"))
                if shares is None or prev_shares is None or nav is None:
                    flags.append("missing_shares_or_nav")
                elif prev_shares <= 0 or nav <= 0 or prev_nav is None or prev_nav <= 0:
                    flags.append("invalid_split_inputs")
                elif abs(shares / prev_shares - 1) > Decimal("0.35") and abs(
                    nav / prev_nav - 1
                ) > Decimal("0.25"):
                    # Do not infer a corporate action from price moves. Quarantine
                    # split-like dates until issuer factors have been verified.
                    flags.append("split_suspected_unverified")
                else:
                    factor = Decimal(1)
                    ds = shares - prev_shares
                    amount = ds * nav
                    flags.append("split_factor_assumed_1")
            row = {
                "source": current["source"],
                "instrument_id": current["instrument_id"],
                "ticker": current["ticker"],
                "as_of": day,
                "previous_as_of": str(previous["as_of"]) if previous else None,
                "method": method,
                "delta_tons": dt,
                "delta_shares": ds,
                "flow_usd": amount,
                "split_factor": factor,
                "metal_price_usd_oz": price
                if method == "tonnage_price_proxy"
                else None,
                "nav_per_share": nav if method == "shares_nav_proxy" else None,
                "holdings_revision": current["revision"],
                "previous_revision": previous["revision"] if previous else None,
                "is_estimate": True,
            }
            output.append(metadata(row, flags=flags))
        previous = current
    return output
