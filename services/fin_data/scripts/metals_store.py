"""Storage and pure transforms for the five metals tables (no implicit DDL)."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal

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
}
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


def upsert(table, rows):
    keys = TABLE_KEYS[table]  # Reject writes outside the five-table allowlist.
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
