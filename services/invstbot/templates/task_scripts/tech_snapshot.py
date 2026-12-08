#!/usr/bin/env python3
"""技术指标快照。量化列读 equity_tech_indicator，不在脚本里重算。

现价读 rt_k / rt_etf_k / rt_hk_k 的 close、pre_close。stale 或出现在
missing_codes 时，退回对应日线最新一行。美股没有实时表，只读 us_daily。
盘中 price_vs_ma20、boll_pos、boll_break 用实时 close 对比表里的均线和布林。
当天除权时现价未复权，不覆盖这三列。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

_APP = Path(__file__).resolve().parents[2] / "app"
if str(_APP) not in sys.path:
    sys.path.insert(0, str(_APP))

from _common import (  # noqa: E402
    add_common_args,
    emit,
    is_listed_fund,
    load_params,
    normalize_security,
)
from open_financedb import OpenFinanceDbClient, OpenFinanceDbError  # noqa: E402

SHANGHAI = ZoneInfo("Asia/Shanghai")
FIELDS = [
    "last",
    "prev_close",
    "change_percent",
    "price_source",
    "ma5",
    "ma10",
    "ma20",
    "ma60",
    "ma_align",
    "price_vs_ma20",
    "ma5_cross_ma20",
    "vol",
    "vol_ma5",
    "vol_ratio_5d",
    "vol_state",
    "macd_dif",
    "macd_dea",
    "macd_hist",
    "macd_cross",
    "kdj_k",
    "kdj_d",
    "kdj_j",
    "kdj_cross",
    "rsi6",
    "rsi14",
    "boll_upper",
    "boll_mid",
    "boll_lower",
    "boll_pos",
    "boll_break",
    "turnover_rate",
    "volume_ratio",
    "pe_ttm",
    "pe",
    "pb",
    "total_mv",
    "name",
    "as_of",
    "adj",
]
TECH_FIELDS = [
    "vol",
    "vol_ma5",
    "vol_ratio_5d",
    "vol_state",
    "ma5",
    "ma10",
    "ma20",
    "ma60",
    "ma_align",
    "price_vs_ma20",
    "ma5_cross_ma20",
    "macd_dif",
    "macd_dea",
    "macd_hist",
    "macd_cross",
    "kdj_k",
    "kdj_d",
    "kdj_j",
    "kdj_cross",
    "rsi6",
    "rsi14",
    "boll_upper",
    "boll_mid",
    "boll_lower",
    "boll_pos",
    "boll_break",
]
BASIC_FIELDS = ["turnover_rate", "volume_ratio", "pe_ttm", "pe", "pb", "total_mv"]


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
            number = Decimal(value)
        elif isinstance(value, float):
            number = Decimal(str(value))
        elif isinstance(value, str):
            number = Decimal(value.strip())
        else:
            return None
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _plain(number):
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _change_text(close, prev):
    left, right = _decimal(close), _decimal(prev)
    if left is None or right is None or right == 0:
        return None
    return _plain((left / right - Decimal(1)) * Decimal(100))


def _shanghai_day(value):
    if not _given(value):
        return ""
    text = str(value).strip()
    if "T" in text or text.endswith("Z") or "+" in text[10:]:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            parsed = None
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=SHANGHAI)
            return parsed.astimezone(SHANGHAI).strftime("%Y%m%d")
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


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


def _realtime(client, dataset_id, code):
    try:
        body = client.get_realtime(dataset_id, [code])
    except OpenFinanceDbError as exc:
        if exc.status == 503 or exc.error_code == "realtime_unavailable":
            return None
        _fail(dataset_id, exc)
    if not isinstance(body, dict):
        return None
    missing = {str(item).strip().upper() for item in body.get("missing_codes") or []}
    if code.upper() in missing:
        return None
    row = next(
        (
            item
            for item in body.get("rows") or []
            if isinstance(item, dict)
            and str(item.get("ts_code") or "").upper() == code.upper()
        ),
        None,
    )
    if row is None or row.get("stale") is True:
        return None
    if not _given(row.get("close")) or not _given(row.get("pre_close")):
        return None
    return row


def _plan(market, listed_fund):
    if market == "US":
        return {
            "daily": "us_daily",
            "pct": "pct_change",
            "realtime": None,
            "adj": None,
            "adj_field": None,
            "name_dataset": "us_basic",
            "name_fields": ("name",),
            "basic": False,
        }
    if market == "HK":
        return {
            "daily": "hk_daily",
            "pct": "pct_chg",
            "realtime": "rt_hk_k",
            "adj": "hk_adjfactor",
            "adj_field": "cum_adjfactor",
            "name_dataset": "hk_basic",
            "name_fields": ("name",),
            "basic": False,
        }
    if listed_fund:
        return {
            "daily": "fund_daily",
            "pct": "pct_chg",
            "realtime": "rt_etf_k",
            "adj": "fund_adj",
            "adj_field": "adj_factor",
            "name_dataset": "etf_basic",
            "name_fields": ("csname", "cname"),
            "basic": False,
        }
    return {
        "daily": "daily",
        "pct": "pct_chg",
        "realtime": "rt_k",
        "adj": "adj_factor",
        "adj_field": "adj_factor",
        "name_dataset": "stock_basic",
        "name_fields": ("name",),
        "basic": True,
    }


def _ex_rights(client, dataset_id, field, code, quote_day):
    """当天复权因子变了，现价未复权，不能和前复权均线、布林直接比。

    没有现价时点，或最新因子日不是现价当天，不把这一行当成当天除权。
    """
    if not dataset_id or not quote_day:
        return False
    rows = _rows(
        client,
        dataset_id,
        code=code,
        fields=f"trade_date,{field}",
        limit=2,
    )
    if len(rows) < 2 or _shanghai_day(rows[0].get("trade_date")) != quote_day:
        return False
    newest, previous = _decimal(rows[0].get(field)), _decimal(rows[1].get(field))
    if newest is None or previous is None:
        return True
    return newest != previous


def _overlay(data, last):
    last_n = _decimal(last)
    if last_n is None:
        return
    ma20 = _decimal(data.get("ma20"))
    if ma20 is not None:
        data["price_vs_ma20"] = "above" if last_n > ma20 else "below"
    upper, mid, lower = (
        _decimal(data.get(key)) for key in ("boll_upper", "boll_mid", "boll_lower")
    )
    if None in (upper, mid, lower):
        return
    if last_n == mid:
        data["boll_pos"] = "mid"
    elif last_n >= upper:
        data["boll_pos"] = "upper"
    elif last_n <= lower:
        data["boll_pos"] = "lower"
    else:
        data["boll_pos"] = "inside"
    if last_n > upper:
        data["boll_break"] = "up"
    elif last_n < lower:
        data["boll_break"] = "down"
    else:
        data["boll_break"] = "none"


def _name(client, dataset_id, fields, code, fallback):
    rows = _rows(client, dataset_id, code=code, fields=",".join(fields), limit=1)
    row = rows[0] if rows else {}
    for key in fields:
        if _given(row.get(key)):
            return row.get(key)
    return fallback


def snapshot(symbol, market=None, days=120):
    """days 保留兼容。量化表固定 120 根，脚本不再按 days 重算。"""
    del days
    code, selected = normalize_security(symbol, market)
    listed = is_listed_fund(code, selected)
    plan = _plan(selected, listed)
    client = OpenFinanceDbClient()
    live = _realtime(client, plan["realtime"], code) if plan["realtime"] else None
    daily_rows = _rows(
        client,
        plan["daily"],
        code=code,
        fields=f"trade_date,close,pre_close,{plan['pct']}",
        limit=1,
    )
    daily = daily_rows[0] if daily_rows else {}
    if live is None and not daily:
        raise ValueError(f"{plan['daily']} 无记录")
    tech_rows = _rows(
        client,
        "equity_tech_indicator",
        code=code,
        fields="trade_date," + ",".join(TECH_FIELDS),
        limit=1,
    )
    if not tech_rows:
        raise ValueError("equity_tech_indicator 无记录")
    tech = tech_rows[0]
    data = dict.fromkeys(FIELDS)
    for key in TECH_FIELDS:
        if key in tech and _given(tech.get(key)):
            data[key] = tech.get(key)
    if live is not None:
        data["last"] = live.get("close")
        data["prev_close"] = live.get("pre_close")
        data["change_percent"] = _change_text(live.get("close"), live.get("pre_close"))
        data["price_source"] = "realtime"
        data["as_of"] = live.get("source_time") or live.get("collected_at")
        data["name"] = live.get("name") if _given(live.get("name")) else None
        quote_day = _shanghai_day(data["as_of"])
        try:
            blocked = _ex_rights(
                client, plan["adj"], plan["adj_field"], code, quote_day
            )
        except ValueError:
            blocked = True
        if not blocked:
            _overlay(data, data["last"])
    else:
        data["last"] = daily.get("close") if _given(daily.get("close")) else None
        data["prev_close"] = (
            daily.get("pre_close") if _given(daily.get("pre_close")) else None
        )
        pct = daily.get(plan["pct"])
        data["change_percent"] = pct if _given(pct) else None
        data["price_source"] = "daily"
        data["as_of"] = daily.get("trade_date")
    if not _given(data.get("name")):
        try:
            data["name"] = _name(
                client,
                plan["name_dataset"],
                plan["name_fields"],
                code,
                data.get("name"),
            )
        except ValueError:
            data["name"] = data.get("name")
    if plan["basic"]:
        basic_rows = _rows(
            client,
            "daily_basic",
            code=code,
            fields="trade_date," + ",".join(BASIC_FIELDS),
            limit=1,
        )
        basic = basic_rows[0] if basic_rows else {}
        for key in BASIC_FIELDS:
            if _given(basic.get(key)):
                data[key] = basic.get(key)
    data["adj"] = "qfq"
    print(
        f"tech_snapshot: {code} price_source={data['price_source']} "
        f"tech={tech.get('trade_date') or 'missing'}",
        file=sys.stderr,
    )
    return data


def main():
    parser = add_common_args(argparse.ArgumentParser(description=__doc__))
    args = parser.parse_args()
    params = load_params(args.param)
    try:
        data = snapshot(
            params.get("symbol"), params.get("market"), params.get("days", 120)
        )
        emit(True, data=data)
        return 0
    except (ValueError, TypeError) as exc:
        emit(False, error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
