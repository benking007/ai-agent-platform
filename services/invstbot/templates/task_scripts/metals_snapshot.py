#!/usr/bin/env python3
"""贵金属快照。价格、分位、价差、持仓和六因子都读金融库，不在脚本里重算分位。"""

from __future__ import annotations

import argparse
import json
import math
import operator
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_APP = _ROOT / "app"
for _path in (_ROOT, _APP):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from _common import add_common_args, emit, load_params  # noqa: E402
from app.market_time import BEIJING_TZ, normalize_quote_as_of  # noqa: E402
from open_financedb import OpenFinanceDbClient, OpenFinanceDbError  # noqa: E402

METALS = {"XAUUSD": ("伦敦金", "London Gold"), "XAGUSD": ("伦敦银", "London Silver")}
FACTOR_KEYS = (
    "gold_etf_entry",
    "gold_smart_money",
    "gold_crowding",
    "gold_anchoring",
    "gold_sge_premium",
    "gold_gsr",
)
ISSUERS = {"gld": "GLD", "slv": "SLV"}


def number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _given(value):
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, str) and not value.strip():
        return False
    return True


def _decimal(value):
    if not _given(value):
        return None
    try:
        if isinstance(value, int):
            number_value = Decimal(value)
        elif isinstance(value, float):
            number_value = Decimal(str(value))
        elif isinstance(value, str):
            number_value = Decimal(value.strip())
        else:
            return None
    except (InvalidOperation, ValueError):
        return None
    return number_value if number_value.is_finite() else None


def _plain(value):
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _fail(dataset_id, exc):
    if exc.error_code == "missing_api_key":
        raise ValueError("缺少 FINANCEDB_API_KEY") from None
    status = exc.status if exc.status is not None else ""
    code = exc.error_code or ""
    raise ValueError(f"{dataset_id} 读取失败（HTTP {status} {code}）".strip()) from None


def _rows(client, dataset_id, **kwargs):
    try:
        page = client.get_rows(dataset_id, **kwargs)
    except OpenFinanceDbError as exc:
        _fail(dataset_id, exc)
    return [row for row in page.rows if isinstance(row, dict)]


def _realtime(client, dataset_id, codes):
    try:
        body = client.get_realtime(dataset_id, codes)
    except OpenFinanceDbError as exc:
        if exc.status == 503 or exc.error_code == "realtime_unavailable":
            return None
        _fail(dataset_id, exc)
    return body if isinstance(body, dict) else None


def _positive(value):
    number_value = _decimal(value)
    return number_value is not None and number_value > 0


def snapshot(symbol):
    symbol = str(symbol or "").strip().upper()
    if symbol not in METALS:
        raise ValueError("symbol must be XAUUSD or XAGUSD")
    client = OpenFinanceDbClient()
    data = {"symbol": symbol, "name": METALS[symbol][0]}
    notes = ["日频分位读 metal_indicator_daily，盘中不重算。"]

    def put(key, value):
        if _given(value):
            data[key] = value
        else:
            notes.append(f"{key} 缺失，已省略")

    quotes = _realtime(client, "rt_precious", ["XAUUSD", "XAGUSD"]) or {}
    missing = {str(item).strip().upper() for item in quotes.get("missing_codes") or []}
    by_code = {
        str(row.get("ts_code") or "").upper(): row
        for row in quotes.get("rows") or []
        if isinstance(row, dict)
    }
    prices = {}
    for metal, code in (("xau", "XAUUSD"), ("xag", "XAGUSD")):
        row = {} if code in missing else by_code.get(code, {})
        price = row.get("current_price")
        if _positive(price):
            data[metal + "_usd"] = price
            prices[metal] = price
        else:
            notes.append(f"{metal}_usd 缺失，已省略")
        change = row.get("change_percent")
        if _given(change):
            data[metal + "_change_percent"] = change
        else:
            notes.append(f"{metal}_change_percent 缺失，已省略")
        raw_utc = row.get("source_time") or row.get("collected_at")
        if _given(raw_utc):
            normalized_stamp = normalize_quote_as_of(raw_utc)
        elif _given(row.get("update_time")):
            normalized_stamp = normalize_quote_as_of(
                row.get("update_time"),
                naive_tz=BEIJING_TZ,
                date_hint=row.get("date"),
            )
        else:
            normalized_stamp = normalize_quote_as_of(row.get("date"))
        if normalized_stamp:
            data[metal + "_as_of"] = normalized_stamp
            if metal == ("xau" if symbol == "XAUUSD" else "xag"):
                data["as_of"] = normalized_stamp
    if "xau" in prices and "xag" in prices:
        data["gsr"] = _plain(_decimal(prices["xau"]) / _decimal(prices["xag"]))
    else:
        notes.append("实时金银报价不完整，金银比改读日频")

    indicator_rows = _rows(
        client,
        "metal_indicator_daily",
        fields="trade_date,gsr,xau_percentile_250d,gsr_percentile_250d",
        limit=1,
    )
    indicator = indicator_rows[0] if indicator_rows else {}
    if "gsr" not in data:
        put("gsr", indicator.get("gsr"))
    for key in ("xau_percentile_250d", "gsr_percentile_250d"):
        put(key, indicator.get(key))

    factor_dates = []
    for key in FACTOR_KEYS:
        rows = _rows(
            client,
            "gold_factor_daily",
            code=key,
            fields="date,value,state",
            limit=1,
        )
        row = rows[0] if rows else {}
        put(key + "_value", row.get("value"))
        if _given(row.get("state")):
            data[key + "_state"] = row.get("state")
        else:
            notes.append(f"{key}_state 缺失，已省略")
        if _given(row.get("date")):
            factor_dates.append(str(row.get("date")))
    if factor_dates:
        data["factors_as_of"] = max(factor_dates)

    spread_body = _realtime(client, "gold_cross_spread", ["AU9999-XAU"]) or {}
    spread_rows = [
        row for row in spread_body.get("rows") or [] if isinstance(row, dict)
    ]
    spread = spread_rows[0] if spread_rows else {}
    if spread.get("available") is True:
        put("sge_premium_pct", spread.get("spread_pct"))
        if spread.get("fut_available") is False:
            notes.append("au_comex_spread 缺失，已省略")
        else:
            put("au_comex_spread", spread.get("fut_spread_usd_per_oz"))
    else:
        notes.append("sge_premium_pct 缺失：available 不为 true，未用旧值")
        notes.append("au_comex_spread 缺失：available 不为 true，未用旧值")
    if _given(spread.get("as_of")):
        data["spread_as_of"] = spread.get("as_of")

    for key, code in ISSUERS.items():
        holding_rows = _rows(
            client,
            "issuer_bullion_holding",
            code=code,
            fields="as_of,tons",
            limit=1,
        )
        holding = holding_rows[0] if holding_rows else {}
        put(key + "_tons", holding.get("tons"))
        if _given(holding.get("as_of")):
            data[key + "_as_of"] = holding.get("as_of")
        change_rows = _rows(
            client,
            "bullion_holding_change",
            code=code,
            fields="as_of,change_tons",
            limit=1,
        )
        change = change_rows[0] if change_rows else {}
        put(key + "_change_tons", change.get("change_tons"))
        if key == "slv" and not holding_rows:
            notes.append("slv_tons 尚无发行商持仓，不视为整表失败")
        if key == "slv" and not change_rows:
            notes.append("slv_change_tons 在第二个发行商日期之前可以为空")
    data["note"] = "；".join(notes)
    required = "xau_usd" if symbol == "XAUUSD" else "xag_usd"
    if data.get(required) is None:
        raise ValueError(f"{METALS[symbol][0]}实时报价不可用")
    return {key: value for key, value in data.items() if value is not None}


def _hit(current, op, expected, value2):
    numeric = _decimal(current) if isinstance(current, str) else None
    if isinstance(current, str) and op not in {"eq", "ne"}:
        left = numeric if numeric is not None else Decimal(current.strip())
        right = Decimal(str(expected))
        if op in {"between", "not_between"}:
            hi = Decimal(str(value2))
            hit = right <= left <= hi
            return (not hit) if op == "not_between" else hit
        return {
            "gt": operator.gt,
            "gte": operator.ge,
            "lt": operator.lt,
            "lte": operator.le,
            "eq": operator.eq,
            "ne": operator.ne,
        }[op](left, right)
    if isinstance(current, str) and numeric is not None and _decimal(expected) is not None:
        return {
            "eq": operator.eq,
            "ne": operator.ne,
        }[op](numeric, _decimal(expected))
    if op in {"between", "not_between"}:
        hit = expected <= current <= value2
        return (not hit) if op == "not_between" else hit
    return {
        "gt": operator.gt,
        "gte": operator.ge,
        "lt": operator.lt,
        "lte": operator.le,
        "eq": operator.eq,
        "ne": operator.ne,
    }[op](current, expected)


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
    hit = _hit(data[field], op, expected, params.get("value2"))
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
