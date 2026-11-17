#!/usr/bin/env python3
"""Precious metal snapshot and optional threshold/watch condition, stdlib only."""

from __future__ import annotations

import argparse
import json
import math
import operator
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from _common import add_common_args, emit, load_params

METALS = {"XAUUSD": ("伦敦金", "London Gold"), "XAGUSD": ("伦敦银", "London Silver")}
FACTOR_KEYS = (
    "gold_etf_entry",
    "gold_smart_money",
    "gold_crowding",
    "gold_anchoring",
    "gold_sge_premium",
    "gold_gsr",
)
ENDPOINTS = {
    "quotes": "/api/v1/realtime/precious-metals",
    "factors": "/api/v1/composite/gold-factors",
    "spread": "/api/v1/composite/gold-spread",
    "extra": "/api/v1/composite/gold-market-extra",
    "history": "/api/v1/composite/gold-snapshot",
}


def number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


def fetch_json(path):
    base = (
        os.getenv("MYFUND_FIN_DATA_BASE")
        or os.getenv("FIN_DATA_BASE_URL")
        or "http://127.0.0.1:8000"
    )
    if path.endswith("/gold-snapshot"):
        path += f"?start_date={datetime.now(ZoneInfo('Asia/Shanghai')).date() - timedelta(days=800)}&limit=500"
    try:
        with urlopen(base.rstrip("/") + path, timeout=12) as response:
            payload = json.load(response)
        return (
            payload
            if isinstance(payload, dict) and payload.get("success") is True
            else {}
        )
    except (OSError, ValueError) as exc:
        print(
            f"metals_snapshot: {path} unavailable ({type(exc).__name__})",
            file=sys.stderr,
        )
        return {}


def snapshot(symbol):
    symbol = str(symbol or "").strip().upper()
    if symbol not in METALS:
        raise ValueError("symbol must be XAUUSD or XAGUSD")
    with ThreadPoolExecutor(max_workers=5) as pool:
        payloads = dict(zip(ENDPOINTS, pool.map(fetch_json, ENDPOINTS.values())))
    data = {"symbol": symbol, "name": METALS[symbol][0]}
    notes = ["日频分位与六因子使用各自日期，不是实时分位。"]

    def put(key, value):
        value = number(value)
        if value is not None:
            data[key] = value
        else:
            notes.append(f"{key} 缺失，已省略")

    quotes = payloads["quotes"]
    data["as_of"] = quotes.get("timestamp")
    rows = {
        r.get("product_key"): r for r in quotes.get("items", []) if isinstance(r, dict)
    }
    for metal in ("xau", "xag"):
        quote = rows.get("hf_" + metal.upper(), {})
        trusted = (
            quote.get("field_flags", {}).get("current_price", {}).get("trusted")
            is not False
        )
        price = number(quote.get("current_price")) if trusted else None
        put(metal + "_usd", price if price and price > 0 else None)
        put(metal + "_change_percent", quote.get("change_percent") if trusted else None)
        if quote.get("date"):
            data[metal + "_as_of"] = (
                quote["date"] + " " + str(quote.get("update_time") or "")
            ).strip()
    if data.get("xau_usd") and data.get("xag_usd"):
        data["gsr"] = data["xau_usd"] / data["xag_usd"]
    else:
        notes.append("gsr 缺失：实时金银报价不完整，未用日频读数替代")
    history = {}
    for row in payloads["history"].get("items", []):
        try:
            day = date.fromisoformat(row.get("trade_date", ""))
        except (TypeError, ValueError):
            continue
        price = number(row.get("xau_usd"))
        if (
            price
            and price > 0
            and day <= datetime.now(ZoneInfo("Asia/Shanghai")).date()
        ):
            history[day] = price
    window = [history[day] for day in sorted(history)][-250:]
    if len(window) == 250 and data.get("xau_usd"):
        data["xau_percentile_250d"] = (
            100 * sum(price <= data["xau_usd"] for price in window) / 250
        )
        notes.append(
            "金价250日分位：实时金价相对最近250个有有效金价的不同快照日期（含上游周末报价）；≤现价样本数/250×100，非股票交易日历。"
        )
    else:
        notes.append(
            f"xau_percentile_250d 缺失：有效历史{len(window)}/250或实时金价缺失，已省略"
        )
    factors = payloads["factors"]
    data["factors_as_of"] = factors.get("as_of")
    rows = {r.get("key"): r for r in factors.get("items", []) if isinstance(r, dict)}
    for key in FACTOR_KEYS:
        factor = rows.get(key, {})
        put(key + "_value", factor.get("value"))
        if factor.get("state"):
            data[key + "_state"] = factor["state"]
        if factor.get("note"):
            notes.append(f"{key}: {factor['note']}")
    put("gsr_percentile_250d", rows.get("gold_gsr", {}).get("percentile"))
    if data.get("gsr_percentile_250d") is not None:
        notes.append(
            "金银比250日分位：日频序列滚动250、当前值不入窗、严格<占比；"
            "与金价快照分位（含现价、≤比较）不可互换。"
        )
    spreads = payloads["spread"]
    data["spread_as_of"] = spreads.get("as_of")
    for key, part, source in (
        ("sge_premium_pct", "spread", "spread_pct"),
        ("au_comex_spread", "fut_spread_ref", "fut_spread_usd_per_oz"),
    ):
        item = spreads.get(part, {})
        put(
            key,
            item.get(source)
            if item.get("available") and not item.get("degraded")
            else None,
        )
        if item.get("basis"):
            notes.append(f"{key}: {item['basis']}")
    for key in ("gld", "slv"):
        item = payloads["extra"].get("etf", {}).get(key, {})
        for suffix, source in (("tons", "tons"), ("change_tons", "change_tons")):
            put(key + "_" + suffix, item.get(source) if item.get("available") else None)
        data[key + "_as_of"] = item.get("date") or item.get("as_of")
    for key, payload in payloads.items():
        if not payload:
            notes.append(f"{key} 接口不可用")
    data["note"] = "；".join(notes)
    required = "xau_usd" if symbol == "XAUUSD" else "xag_usd"
    if data.get(required) is None:
        raise ValueError(f"{METALS[symbol][0]}实时报价不可用")
    return {key: value for key, value in data.items() if value is not None}


def condition(data, params):
    metadata = json.loads(Path(__file__).with_suffix(".json").read_text())
    fields = {f["path"]: f for f in metadata["outputs"] if f["role"] != "meta"}
    field, op = params.get("field"), params.get("op")
    if (
        field not in fields
        or op not in {"gt", "gte", "lt", "lte", "eq", "ne", "between", "not_between"}
        or "value" not in params
    ):
        raise ValueError("condition requires valid field/op/value")
    expected = params["value"]
    numeric = fields[field]["type"] == "number"
    if numeric:
        if (
            isinstance(expected, bool)
            or not isinstance(expected, (float, int))
            or number(expected) is None
        ):
            raise ValueError("condition value must be a finite number")
        if op in {"between", "not_between"} and (
            type(params.get("value2")) not in (int, float)
            or number(params.get("value2")) is None
            or expected > params["value2"]
        ):
            raise ValueError("condition requires ordered finite bounds")
    elif (
        op not in {"eq", "ne"} or not isinstance(expected, str) or not expected.strip()
    ):
        raise ValueError("state requires eq/ne and a nonempty string")
    if field not in data:
        return {"valid": False, "hit": False, "reason": f"{field} 缺失，无法判定"}
    if op in {"between", "not_between"}:
        hit = expected <= data[field] <= params["value2"]
        if op == "not_between":
            hit = not hit
    else:
        hit = {
            "gt": operator.gt,
            "gte": operator.ge,
            "lt": operator.lt,
            "lte": operator.le,
            "eq": operator.eq,
            "ne": operator.ne,
        }[op](data[field], expected)
    return {
        "valid": True,
        "hit": hit,
        "field": field,
        "op": op,
        "value": expected,
        "current": data[field],
    }


def main():
    args = add_common_args(argparse.ArgumentParser(description=__doc__)).parse_args()
    params = load_params(args.param)
    try:
        data = snapshot(params.get("symbol"))
        if any(key in params for key in ("field", "op", "value", "value2")):
            watch = condition(data, params)
            data["watch"] = watch
            if not watch.get("valid"):
                emit(
                    False,
                    data=data,
                    error=str(watch.get("reason") or "字段缺失，无法判定"),
                )
                return 1
        emit(True, data=data)
        return 0
    except (ValueError, TypeError) as exc:
        emit(False, error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
