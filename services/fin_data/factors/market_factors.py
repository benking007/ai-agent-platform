"""市场级聚合因子：全市场单一值，无个股横截面分位。

口径对齐 myfund ``market_agg_factors.py``：同名同义、同单位、同边界。
缺失输入保持缺失——只有观测到的计数可以为 0（例如交易日无涨停）。
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import Any, NoReturn

from core._timeutil import BJ_TZ
from factors.local_factors import _call_api

MARKET_TS_CODE = ""
BREADTH_LOOKBACK_DAYS = 10
INDEX_TS_CODE = "000001.SH"
DAILY_LIMIT = 6000
LIMIT_LIST_LIMIT = 5000
MONEYFLOW_LIMIT = 40
INDEX_DAILY_LIMIT = 20

MARKET_FACTOR_KEYS = frozenset(
    {
        "mkt_limit_up_cnt",
        "mkt_limit_down_cnt",
        "mkt_limit_height",
        "mkt_limit_board_cnt",
        "mkt_limit_break_rate",
        "mkt_limit_seal_rate",
        "mkt_adv_cnt",
        "mkt_dec_cnt",
        "mkt_flat_cnt",
        "mkt_adl",
        "mkt_mf_lg_net",
        "mkt_mf_md_net",
        "mkt_mf_sm_net",
    }
)
LIMIT_COUNT_KEYS = frozenset(
    {
        "mkt_limit_up_cnt",
        "mkt_limit_down_cnt",
        "mkt_limit_height",
        "mkt_limit_board_cnt",
        "mkt_limit_break_rate",
        "mkt_limit_seal_rate",
    }
)
BREADTH_KEYS = frozenset({"mkt_adv_cnt", "mkt_dec_cnt", "mkt_flat_cnt", "mkt_adl"})
MONEYFLOW_KEYS = frozenset({"mkt_mf_lg_net", "mkt_mf_md_net", "mkt_mf_sm_net"})

FACTOR_SPECS: tuple[tuple[str, str, str], ...] = (
    (
        "mkt_limit_up_cnt",
        "Market",
        (
            "全市场当日涨停家数。源 limit_list_d limit=U 计数；无涨停的交易日为 0（真值），"
            "非交易日或列表不可用返回缺失。单位：家。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "mkt_limit_down_cnt",
        "Market",
        (
            "全市场当日跌停家数。源 limit_list_d limit=D 计数；无跌停的交易日为 0（真值），"
            "非交易日或列表不可用返回缺失。单位：家。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "mkt_limit_height",
        "Market",
        (
            "当日涨停样本 limit_times 最大值（连板高度）。源 limit_list_d；"
            "U+Z=0 或天数缺失返回缺失，不用 0 冒充。单位：天。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "mkt_limit_board_cnt",
        "Market",
        (
            "当日涨停且 limit_times≥2 的连板家数。源 limit_list_d；无连板的交易日为 0。"
            "单位：家。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "mkt_limit_break_rate",
        "Market",
        (
            "炸板率=炸板家数/(涨停+炸板)，即 limit_list_d 的 Z/(U+Z)。"
            "U+Z=0 返回缺失，不用 0 冒充。单位：比率（0-1）。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "mkt_limit_seal_rate",
        "Market",
        (
            "封板率=涨停家数/(涨停+炸板)，即 limit_list_d 的 U/(U+Z)。"
            "U+Z=0 返回缺失，不用 0 冒充。单位：比率（0-1）。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "mkt_adv_cnt",
        "Market",
        (
            "全市场日线快照中 pct_chg>0 且 vol>0 的上涨家数。停牌（vol 缺失或≤0）不计入；"
            "快照不可用或无可分类行返回缺失。单位：家。源 daily。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "mkt_dec_cnt",
        "Market",
        (
            "全市场日线快照中 pct_chg<0 且 vol>0 的下跌家数。停牌不计入；"
            "快照不可用返回缺失。单位：家。源 daily。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "mkt_flat_cnt",
        "Market",
        (
            "全市场日线快照中 pct_chg=0 且 vol>0 的平盘家数。停牌不计入平盘；"
            "快照不可用返回缺失。单位：家。源 daily。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "mkt_adl",
        "Market",
        (
            "腾落线：近 10 个交易日窗口累计(上涨家数-下跌家数)。"
            "交易日取自指数日线 000001.SH；样本日不足或快照不可用返回缺失。"
            "单位：家数差（窗口累计）。源 index_daily + daily。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "mkt_mf_lg_net",
        "Market",
        (
            "东财大盘资金流超大单净额+大单净额。源 moneyflow_mkt_dc 的"
            " buy_elg_amount+buy_lg_amount（字段已是净额）；缺任一腿返回缺失，不用 0 冒充。"
            "单位：元。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "mkt_mf_md_net",
        "Market",
        (
            "东财大盘资金流中单净额。源 moneyflow_mkt_dc.buy_md_amount（字段已是净额）；"
            "缺字段返回缺失。单位：元。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "mkt_mf_sm_net",
        "Market",
        (
            "东财大盘资金流小单净额。源 moneyflow_mkt_dc.buy_sm_amount（字段已是净额）；"
            "缺字段返回缺失。单位：元。市场级单一值，无个股横截面分位。"
            "由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
)


def catalog_items() -> list[dict[str, Any]]:
    """生成与 market_factor_catalog.json 对齐的目录条目。"""
    return [
        {
            "factor_name": name,
            "factor_type": factor_type,
            "factor_desc": desc,
            "enabled": True,
            "serving": "fin-data",
        }
        for name, factor_type, desc in FACTOR_SPECS
    ]


def _factor_error(code: str, message: str, *, status_code: int = 400) -> NoReturn:
    from factors.service import FactorError

    raise FactorError(code, message, status_code=status_code)


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _compact_date(value: Any) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


def _payload_items(payload: Any) -> list[dict[str, Any]]:
    if payload is None:
        return []
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("items")
        if not isinstance(rows, list) and isinstance(payload.get("data"), dict):
            rows = payload["data"].get("items")
    elif hasattr(payload, "to_dict"):
        return [dict(row) for row in payload.to_dict(orient="records")]
    else:
        rows = None
    return [dict(row) for row in (rows or []) if isinstance(row, dict)]


def extract_trade_dates(payload: Any) -> list[str]:
    dates = {
        _compact_date(row.get("trade_date") or row.get("end_date") or row.get("date"))
        for row in _payload_items(payload)
    }
    return sorted(date for date in dates if date)


def extract_limit_rows(payload: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in _payload_items(payload):
        date_value = _compact_date(raw.get("trade_date"))
        if not date_value:
            continue
        limit_flag = (
            str(raw.get("limit") or raw.get("limit_type") or "").strip().upper()
        )
        if limit_flag in {"涨停", "涨停池"}:
            limit_flag = "U"
        elif limit_flag in {"跌停", "跌停池"}:
            limit_flag = "D"
        elif limit_flag in {"炸板", "炸板池"}:
            limit_flag = "Z"
        rows.append(
            {
                "trade_date": date_value,
                "limit": limit_flag,
                "limit_times": _finite(raw.get("limit_times")),
                "open_times": _finite(raw.get("open_times")),
                "ts_code": str(raw.get("ts_code") or "").strip(),
            }
        )
    return rows


def _group_limit_rows(
    rows: Iterable[Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        date_value = _compact_date(row.get("trade_date"))
        if date_value:
            grouped[date_value].append(dict(row))
    return dict(grouped)


def _limit_day_stats(rows: Iterable[Mapping[str, Any]]) -> dict[str, float | None]:
    up = 0
    down = 0
    broken = 0
    heights: list[float] = []
    boards = 0
    for row in rows:
        flag = str(row.get("limit") or "").strip().upper()
        times = _finite(row.get("limit_times"))
        if flag == "U":
            up += 1
            if times is not None:
                heights.append(times)
                if times >= 2:
                    boards += 1
        elif flag == "D":
            down += 1
        elif flag == "Z":
            broken += 1
    attempted = up + broken
    return {
        "up": float(up),
        "down": float(down),
        "broken": float(broken),
        "height": max(heights) if heights else None,
        "boards": float(boards),
        "break_rate": (broken / attempted) if attempted else None,
        "seal_rate": (up / attempted) if attempted else None,
    }


def compute_limit_series(
    factor_key: str,
    payload: Any,
    *,
    trading_dates: Iterable[str] | None = None,
) -> list[tuple[str, float]]:
    """One value per known trading date. Empty U/D/Z on a trading day is 0.

    Rates and board height stay missing when the denominator or height sample
    is empty — 0 would pretend a sealed/broken board existed.
    """

    grouped = _group_limit_rows(extract_limit_rows(payload))
    dates = sorted(set(trading_dates or []) | set(grouped))
    key = str(factor_key or "").strip()
    field = {
        "mkt_limit_up_cnt": "up",
        "mkt_limit_down_cnt": "down",
        "mkt_limit_height": "height",
        "mkt_limit_board_cnt": "boards",
        "mkt_limit_break_rate": "break_rate",
        "mkt_limit_seal_rate": "seal_rate",
    }.get(key)
    if field is None:
        return []
    out: list[tuple[str, float]] = []
    for date_value in dates:
        stats = _limit_day_stats(grouped.get(date_value, []))
        number = stats.get(field)
        if number is None:
            continue
        out.append((date_value, float(number)))
    return out


def classify_daily_breadth(payload: Any) -> tuple[str, int, int, int] | None:
    """Return (trade_date, up, down, flat). Halted names (vol<=0) are omitted.

    A day with no classifiable rows is missing, not (0,0,0).
    """

    dates: set[str] = set()
    up = down = flat = 0
    classified = 0
    for row in _payload_items(payload):
        date_value = _compact_date(row.get("trade_date"))
        if date_value:
            dates.add(date_value)
        volume = _finite(row.get("vol"))
        pct = _finite(row.get("pct_chg", row.get("pct_change")))
        if volume is None or volume <= 0 or pct is None:
            continue
        classified += 1
        if pct > 0:
            up += 1
        elif pct < 0:
            down += 1
        else:
            flat += 1
    if classified == 0 or len(dates) != 1:
        return None
    return next(iter(dates)), up, down, flat


def compute_breadth_series(
    factor_key: str, payloads: Iterable[Any]
) -> list[tuple[str, float]]:
    key = str(factor_key or "").strip()
    days: list[tuple[str, int, int, int]] = []
    for payload in payloads:
        classified = classify_daily_breadth(payload)
        if classified is not None:
            days.append(classified)
    days.sort(key=lambda item: item[0])
    if key == "mkt_adl":
        running = 0
        out: list[tuple[str, float]] = []
        for date_value, up, down, _flat in days:
            running += up - down
            out.append((date_value, float(running)))
        return out
    field_index = {"mkt_adv_cnt": 1, "mkt_dec_cnt": 2, "mkt_flat_cnt": 3}.get(key)
    if field_index is None:
        return []
    return [(day[0], float(day[field_index])) for day in days]


def extract_moneyflow_mkt_rows(payload: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in _payload_items(payload):
        date_value = _compact_date(raw.get("trade_date"))
        if not date_value:
            continue
        large = _finite(raw.get("buy_elg_amount"))
        large_core = _finite(raw.get("buy_lg_amount"))
        large_net = None if large is None or large_core is None else large + large_core
        rows.append(
            {
                "trade_date": date_value,
                "lg": large_net,
                "md": _finite(raw.get("buy_md_amount")),
                "sm": _finite(raw.get("buy_sm_amount")),
            }
        )
    rows.sort(key=lambda item: str(item["trade_date"]))
    return rows


def compute_moneyflow_series(factor_key: str, payload: Any) -> list[tuple[str, float]]:
    field = {
        "mkt_mf_lg_net": "lg",
        "mkt_mf_md_net": "md",
        "mkt_mf_sm_net": "sm",
    }.get(str(factor_key or "").strip())
    if field is None:
        return []
    out: list[tuple[str, float]] = []
    for row in extract_moneyflow_mkt_rows(payload):
        number = _finite(row.get(field))
        if number is None:
            continue
        out.append((str(row["trade_date"]), number))
    return out


def compute_market_agg_values(
    factor_key: str,
    *,
    limit_payload: Any = None,
    daily_payloads: Iterable[Any] | None = None,
    moneyflow_payload: Any = None,
    trading_dates: Iterable[str] | None = None,
) -> list[tuple[str, float]]:
    key = str(factor_key or "").strip()
    if key in LIMIT_COUNT_KEYS:
        return compute_limit_series(key, limit_payload, trading_dates=trading_dates)
    if key in BREADTH_KEYS:
        return compute_breadth_series(key, daily_payloads or [])
    if key in MONEYFLOW_KEYS:
        return compute_moneyflow_series(key, moneyflow_payload)
    return []


def _value_row(
    factor_name: str, trade_date: str, factor_value: float
) -> dict[str, Any]:
    return {
        "factor_name": factor_name,
        "ts_code": MARKET_TS_CODE,
        "trade_date": trade_date,
        "factor_value": factor_value,
    }


def _fetch_index_payload(call_fn: Callable[..., Any], as_of: str) -> Any:
    return _call_api(
        call_fn,
        "index_daily",
        ts_code=INDEX_TS_CODE,
        end_date=as_of,
        limit=INDEX_DAILY_LIMIT,
        fields="trade_date",
    )


def _trading_dates_on_or_before(payload: Any, as_of: str) -> list[str]:
    return [item for item in extract_trade_dates(payload) if item <= as_of]


def resolve_latest_market_date(
    call_fn: Callable[..., Any],
    as_of: str,
    *,
    index_payload: Any | None = None,
) -> tuple[str, Any]:
    """最近可用交易日：指数日线 000001.SH 在 as_of 及之前的最后一日。"""
    payload = (
        index_payload
        if index_payload is not None
        else _fetch_index_payload(call_fn, as_of)
    )
    dates = _trading_dates_on_or_before(payload, as_of)
    if not dates:
        _factor_error(
            "market_factor_unavailable",
            f"无法解析最近可用交易日（index_daily 000001.SH 在 {as_of} 及之前为空）",
            status_code=503,
        )
    return dates[-1], payload


def _fetch_limit_payload(call_fn: Callable[..., Any], session: str) -> Any:
    return _call_api(
        call_fn,
        "limit_list_d",
        start_date=session,
        end_date=session,
        limit=LIMIT_LIST_LIMIT,
        fields="ts_code,trade_date,limit,limit_type,limit_times,open_times",
    )


def _fetch_daily_payload(call_fn: Callable[..., Any], session: str) -> Any:
    return _call_api(
        call_fn,
        "daily",
        trade_date=session,
        limit=DAILY_LIMIT,
        fields="ts_code,trade_date,pct_chg,vol",
    )


def _fetch_moneyflow_payload(call_fn: Callable[..., Any], session: str) -> Any:
    return _call_api(
        call_fn,
        "moneyflow_mkt_dc",
        start_date=session,
        end_date=session,
        limit=MONEYFLOW_LIMIT,
        fields="trade_date,buy_elg_amount,buy_lg_amount,buy_md_amount,buy_sm_amount",
    )


def _compute_series_for_session(
    factor_name: str,
    call_fn: Callable[..., Any],
    session: str,
    *,
    index_payload: Any | None = None,
) -> list[tuple[str, float]]:
    if factor_name in LIMIT_COUNT_KEYS:
        payload = index_payload
        if payload is None:
            payload = _fetch_index_payload(call_fn, session)
        trading_dates = _trading_dates_on_or_before(payload, session)
        calendar = [session] if session in set(trading_dates) else []
        return compute_limit_series(
            factor_name,
            _fetch_limit_payload(call_fn, session),
            trading_dates=calendar,
        )
    if factor_name == "mkt_adl":
        payload = index_payload
        if payload is None:
            payload = _fetch_index_payload(call_fn, session)
        lookback = _trading_dates_on_or_before(payload, session)[
            -BREADTH_LOOKBACK_DAYS:
        ]
        daily_payloads = [_fetch_daily_payload(call_fn, day) for day in lookback]
        return compute_breadth_series(factor_name, daily_payloads)
    if factor_name in BREADTH_KEYS:
        return compute_breadth_series(
            factor_name, [_fetch_daily_payload(call_fn, session)]
        )
    if factor_name in MONEYFLOW_KEYS:
        return compute_moneyflow_series(
            factor_name, _fetch_moneyflow_payload(call_fn, session)
        )
    return []


def compute_market_values(
    factor_name: str,
    *,
    call_fn: Callable[..., Any],
    ts_codes: list[str] | None = None,
    trade_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """计算一个市场级因子，返回与 /factor/value items 对齐的单行。

    ts_code 固定为空字符串（全市场占位）；传入的个股代码忽略。
    """
    if factor_name not in MARKET_FACTOR_KEYS:
        _factor_error(
            "unknown_factor",
            f"不是可计算的市场级因子：{factor_name}",
            status_code=404,
        )
    if start_date or end_date:
        _factor_error(
            "invalid_parameters",
            "市场级因子仅支持 trade_date，不支持 start_date/end_date 区间",
        )
    del ts_codes
    clock = now or datetime.now(BJ_TZ)
    defaulting = not trade_date
    as_of = trade_date or clock.strftime("%Y%m%d")
    index_payload = None
    if defaulting or factor_name in LIMIT_COUNT_KEYS or factor_name == "mkt_adl":
        index_payload = _fetch_index_payload(call_fn, as_of)
    if defaulting:
        as_of, index_payload = resolve_latest_market_date(
            call_fn, as_of, index_payload=index_payload
        )
    series = _compute_series_for_session(
        factor_name, call_fn, as_of, index_payload=index_payload
    )
    on_target = [(day, value) for day, value in series if day == as_of]
    if not on_target:
        if defaulting:
            _factor_error(
                "market_factor_unavailable",
                f"{factor_name} 在最近可用交易日 {as_of} 无有效读数（上游空或字段缺失）",
                status_code=503,
            )
        return []
    return [_value_row(factor_name, as_of, on_target[-1][1])]


__all__ = [
    "BREADTH_KEYS",
    "BREADTH_LOOKBACK_DAYS",
    "FACTOR_SPECS",
    "LIMIT_COUNT_KEYS",
    "MARKET_FACTOR_KEYS",
    "MARKET_TS_CODE",
    "MONEYFLOW_KEYS",
    "catalog_items",
    "classify_daily_breadth",
    "compute_breadth_series",
    "compute_limit_series",
    "compute_market_agg_values",
    "compute_market_values",
    "compute_moneyflow_series",
    "extract_limit_rows",
    "extract_moneyflow_mkt_rows",
    "extract_trade_dates",
    "resolve_latest_market_date",
]
