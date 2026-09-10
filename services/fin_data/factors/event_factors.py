"""事件 / 股东行为 / 资金筹码 / 热度因子：复用已封装 Tushare 接口做本地计算。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any, NoReturn

from core._timeutil import BJ_TZ
from factors.local_factors import (
    _as_of_end,
    _call_api,
    _compact_date,
    _lookback_start,
    _parse_ymd,
    _records,
    _row_code,
    _series_from_rows,
    _shift_days,
    _sort_rows,
    _value,
    _value_row,
    is_a_share_ts_code,
)

# 预告类型 → 有方向的数值编码（无量纲），写入目录 desc。
FORECAST_TYPE_CODE: dict[str, float] = {
    "预增": 2.0,
    "略增": 1.0,
    "续盈": 0.5,
    "扭亏": 1.5,
    "减亏": 0.75,
    "略减": -1.0,
    "预减": -2.0,
    "增亏": -2.5,
    "首亏": -3.0,
    "续亏": -4.0,
}

# (factor_name, factor_type, factor_desc)
# factor_type 四类：Event / Holder / Flow / Heat
FACTOR_SPECS: tuple[tuple[str, str, str], ...] = (
    (
        "evt_forecast_type",
        "Event",
        (
            "最新业绩预告类型编码。源 forecast.type；窗口=截至查询日最新一条公告；编码：预增2/略增1/续盈0.5/扭亏1.5/减亏0.75/略减-1/预减-2/增亏-2.5/首亏-3/续亏-4；无量纲。全市场=该公告日当日预告。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "evt_forecast_np_chg",
        "Event",
        (
            "最新业绩预告净利润变动幅度中值。源 forecast (p_change_min+p_change_max)/2；窗口=截至查询日最新一条；单位%。全市场=该公告日当日预告。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "evt_express_np_yoy",
        "Event",
        (
            "最新业绩快报净利润同比。源 express n_income/yoy_net_profit-1；窗口=截至查询日最新一条；单位%。全市场不可用（express 要求 ts_code）。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "act_holder_net_ratio_90d",
        "Holder",
        (
            "近90日股东净增持占流通比例。源 stk_holdertrade；IN 计正、DE 计负，对 change_ratio 求和；窗口=公告日近90自然日；单位%。无事件记0。全市场=同窗口扫描。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "act_repurchase_amt_90d",
        "Holder",
        (
            "近90日回购金额合计。源 repurchase.amount；窗口=公告日近90自然日；单位元。无事件记0。接口无 ts_code，按窗口拉取后过滤。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "act_repurchase_ratio_90d",
        "Holder",
        (
            "近90日回购金额/最新流通市值。源 repurchase.amount 与 daily_basic.circ_mv（万元）；窗口=90自然日；单位%。circ_mv 缺失则空。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "act_float_ratio_90d",
        "Holder",
        (
            "未来90日限售解禁比例合计。源 share_float.float_ratio；窗口=查询日起未来90自然日；单位%。无解禁记0。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "act_div_cash",
        "Holder",
        (
            "最新已实施每股税前分红。源 dividend.cash_div_tax，优先 div_proc=实施；窗口=截至查询日最新一条；单位元。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "act_div_yield",
        "Holder",
        (
            "股息率 TTM。源 daily_basic.dv_ttm；按交易日；单位%。全市场按日快照。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "flow_hk_ratio",
        "Flow",
        (
            "北向持股比例。源 hk_hold.ratio（exchange=SH/SZ）；港交所现为季频（非日频）；窗口=截至查询日最近季末；单位%。全市场=最近季末 SH+SZ 截面。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "flow_hk_ratio_chg_q",
        "Flow",
        (
            "北向持股比例较上季变化。源 hk_hold.ratio 本季减上季；单位百分点。5日变化因北向持股日频停更已改为季变化。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "flow_chip_conc",
        "Flow",
        (
            "筹码集中度 HHI。源 cyq_chips.percent，HHI=sum(percent^2)/100；窗口=查询日（回退至有数据）；0-100，越大越集中。全市场不可用（cyq_chips 要求 ts_code）。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "flow_mf_dc_net",
        "Flow",
        (
            "主力净额（东财 DC）。源 moneyflow_dc.net_amount；按交易日；单位万元。全市场按日快照（上游单次约6000条上限）。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "flow_mf_dc_net_rate",
        "Flow",
        (
            "主力净额占比（东财 DC）。源 moneyflow_dc.net_amount_rate；按交易日；单位%。全市场按日快照（上游单次约6000条上限）。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "flow_mf_ths_net",
        "Flow",
        (
            "主力净额（同花顺）。源 moneyflow_ths.net_amount；按交易日；单位万元。全市场按日快照。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "flow_mf_ths_d5",
        "Flow",
        (
            "近5日主力净额（同花顺）。源 moneyflow_ths.net_d5_amount；按交易日；单位万元。全市场按日快照。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "flow_block_amt_20d",
        "Flow",
        (
            "近20日大宗成交额合计。源 block_trade.amount；窗口=近20自然日；单位元。无成交记0。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "flow_top_net",
        "Flow",
        (
            "当日龙虎榜净买入额。源 top_list.net_amount；未上榜记0；单位元。全市场=该日上榜股票。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "heat_surv_cnt_90d",
        "Heat",
        (
            "近90天机构调研次数。源 stk_surv，按 surv_date 去重计数；窗口=近90自然日。全市场不可用（单次约100-400条，90日全市场扫描覆盖不全）。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "heat_ths_rank",
        "Heat",
        (
            "同花顺热股排名。源 ths_hot.rank，market=热股；窗口=查询日（未更新则回退）；未上榜为空。全市场=当日热股榜（约100只）。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "heat_ths_hot",
        "Heat",
        (
            "同花顺热度值。源 ths_hot.hot，market=热股；窗口=查询日（未更新则回退）；未上榜为空。全市场=当日热股榜（约100只）。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "heat_limit_up_cnt_20d",
        "Heat",
        (
            "近20日涨停次数。源 limit_list_d，limit=U 计数；窗口=近20自然日。无涨停记0。全市场=同窗口。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "heat_auction_amt",
        "Heat",
        (
            "开盘集合竞价成交额。源 stk_auction.amount；按交易日；单位元。全市场按日快照。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
    (
        "heat_auction_prem",
        "Heat",
        (
            "开盘集合竞价溢价。源 stk_auction (price/pre_close-1)*100；按交易日；单位%。全市场按日快照。由 fin-data 直接计算提供（同 /factor/value）"
        ),
    ),
)

EVENT_TYPES = frozenset({"event", "holder", "flow", "heat"})
MARKET_UNSUPPORTED: dict[str, str] = {
    "evt_express_np_yoy": "express 要求 ts_code，无法做全市场查询",
    "flow_chip_conc": "cyq_chips 要求 ts_code，无法做全市场查询",
    "heat_surv_cnt_90d": "stk_surv 单次上限约100-400条，无法做90日全市场扫描",
}

EVENT_VALUE_NOTE = (
    "由 fin-data 直接计算提供（同 /factor/value）；"
    "事件/股东/资金/热度因子按各条目口径取值"
)


def catalog_items() -> list[dict[str, Any]]:
    """生成与 event_factor_catalog.json 对齐的目录条目。"""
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


def _shift_days_forward(compact: str, days: int) -> str:
    return (_parse_ymd(compact) + timedelta(days=days)).strftime("%Y%m%d")


def _quarter_ends_on_or_before(compact: str, count: int = 4) -> list[str]:
    end = _parse_ymd(compact)
    year, month = end.year, end.month
    q_month = ((month - 1) // 3) * 3 + 3
    q_day = 30 if q_month in {6, 9} else 31
    if q_month == 3:
        q_day = 31
    cursor = date(year, q_month, q_day)
    if cursor > end:
        month = q_month - 3
        year = year if month > 0 else year - 1
        month = month if month > 0 else 12
        q_day = 30 if month in {6, 9} else 31
        cursor = date(year, month, q_day)
    out: list[str] = []
    while len(out) < count:
        out.append(cursor.strftime("%Y%m%d"))
        month = cursor.month - 3
        year = cursor.year if month > 0 else cursor.year - 1
        month = month if month > 0 else 12
        q_day = 30 if month in {6, 9} else 31
        cursor = date(year, month, q_day)
    return out


def _latest_by_code(
    payload: Any,
    *,
    date_keys: tuple[str, ...],
    max_date: str,
    wanted: set[str] | None,
    min_date: str | None = None,
) -> dict[str, dict[str, Any]]:
    latest: dict[str, tuple[str, dict[str, Any]]] = {}
    for row in _records(payload):
        ts_code = _row_code(row)
        if not is_a_share_ts_code(ts_code):
            continue
        if wanted is not None and ts_code not in wanted:
            continue
        trade_dt = ""
        for key in date_keys:
            trade_dt = _compact_date(row.get(key))
            if trade_dt:
                break
        if not trade_dt or trade_dt > max_date:
            continue
        if min_date and trade_dt < min_date:
            continue
        prev = latest.get(ts_code)
        if prev is None or trade_dt >= prev[0]:
            latest[ts_code] = (trade_dt, row)
    return {code: item[1] | {"_as_of": item[0]} for code, item in latest.items()}


def _emit_map(
    factor_name: str, values: dict[str, tuple[str, float]]
) -> list[dict[str, Any]]:
    return _sort_rows(
        [
            _value_row(factor_name, code, trade_dt, number)
            for code, (trade_dt, number) in values.items()
        ]
    )


def _daily_series(
    call_fn: Callable[..., Any],
    api_name: str,
    *,
    factor_name: str,
    value_keys: tuple[str, ...],
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
    extra: dict[str, Any] | None = None,
    rollback_days: int = 10,
    transform: Callable[[float, dict[str, Any]], float | None] | None = None,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    snapshot = bool(trade_date)
    extra = extra or {}
    if not ts_codes:
        last_rows: list[dict[str, Any]] = []
        for offset in range(rollback_days):
            candidate = _shift_days(as_of, offset)
            payload = _call_api(call_fn, api_name, trade_date=candidate, **extra)
            rows = _series_from_rows(
                payload,
                factor_name=factor_name,
                value_keys=value_keys,
                date_keys=("trade_date",),
                wanted_codes=None,
                min_date=None,
                max_date=candidate,
                snapshot=True,
            )
            if transform:
                rows = _apply_transform(rows, payload, transform)
            if rows:
                return rows
            last_rows = rows
        return last_rows

    start = _lookback_start(as_of, 60, start_date)
    rows: list[dict[str, Any]] = []
    for ts_code in ts_codes:
        if not is_a_share_ts_code(ts_code):
            continue
        payload = _call_api(
            call_fn,
            api_name,
            ts_code=ts_code,
            start_date=start,
            end_date=as_of,
            **extra,
        )
        part = _series_from_rows(
            payload,
            factor_name=factor_name,
            value_keys=value_keys,
            date_keys=("trade_date",),
            wanted_codes={ts_code},
            min_date=start_date,
            max_date=as_of,
            snapshot=snapshot,
        )
        if transform:
            part = _apply_transform(part, payload, transform)
        rows.extend(part)
    return _sort_rows(rows)


def _apply_transform(
    rows: list[dict[str, Any]],
    payload: Any,
    transform: Callable[[float, dict[str, Any]], float | None],
) -> list[dict[str, Any]]:
    by_key = {
        (_row_code(raw), _compact_date(raw.get("trade_date"))): raw
        for raw in _records(payload)
    }
    out: list[dict[str, Any]] = []
    for row in rows:
        raw = by_key.get((row["ts_code"], row["trade_date"]), {})
        number = transform(float(row["factor_value"]), raw)
        if number is None:
            continue
        out.append({**row, "factor_value": number})
    return out


def _compute_forecast(
    call_fn: Callable[..., Any],
    *,
    factor_name: str,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    wanted = set(ts_codes) if ts_codes else None
    if ts_codes:
        payload: list[dict[str, Any]] = []
        for ts_code in ts_codes:
            if not is_a_share_ts_code(ts_code):
                continue
            payload.extend(_records(_call_api(call_fn, "forecast", ts_code=ts_code)))
    else:
        payload = _records(_call_api(call_fn, "forecast", ann_date=as_of))
    latest = _latest_by_code(
        payload, date_keys=("ann_date",), max_date=as_of, wanted=wanted
    )
    values: dict[str, tuple[str, float]] = {}
    for ts_code, row in latest.items():
        if factor_name == "evt_forecast_type":
            number = FORECAST_TYPE_CODE.get(str(row.get("type") or "").strip())
        else:
            low = _value(row, "p_change_min")
            high = _value(row, "p_change_max")
            if low is None and high is None:
                number = None
            elif low is None:
                number = high
            elif high is None:
                number = low
            else:
                number = (low + high) / 2.0
        if number is None:
            continue
        values[ts_code] = (str(row.get("_as_of") or as_of), float(number))
    return _emit_map(factor_name, values)


def _compute_express(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    if not ts_codes:
        _factor_error(
            "event_factor_market_unsupported",
            MARKET_UNSUPPORTED["evt_express_np_yoy"],
        )
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    values: dict[str, tuple[str, float]] = {}
    for ts_code in ts_codes:
        if not is_a_share_ts_code(ts_code):
            continue
        payload = _call_api(call_fn, "express", ts_code=ts_code)
        latest = _latest_by_code(
            payload, date_keys=("ann_date",), max_date=as_of, wanted={ts_code}
        )
        row = latest.get(ts_code)
        if row is None:
            continue
        income = _value(row, "n_income")
        prev = _value(row, "yoy_net_profit")
        if income is None or prev is None or prev == 0:
            continue
        values[ts_code] = (
            str(row.get("_as_of") or as_of),
            (income / prev - 1.0) * 100.0,
        )
    return _emit_map("evt_express_np_yoy", values)


def _signed_holder_ratio(row: dict[str, Any]) -> float | None:
    ratio = _value(row, "change_ratio")
    if ratio is None:
        return None
    flag = str(row.get("in_de") or "").strip().upper()
    if flag == "DE":
        return -abs(ratio)
    return abs(ratio)


def _compute_holder_net(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    window_start = _lookback_start(as_of, 90, None)
    wanted = set(ts_codes) if ts_codes else None
    payload = (
        [
            row
            for ts_code in ts_codes
            if is_a_share_ts_code(ts_code)
            for row in _records(
                _call_api(
                    call_fn,
                    "stk_holdertrade",
                    ts_code=ts_code,
                    start_date=window_start,
                    end_date=as_of,
                )
            )
        ]
        if ts_codes
        else _records(
            _call_api(
                call_fn, "stk_holdertrade", start_date=window_start, end_date=as_of
            )
        )
    )
    totals: dict[str, float] = defaultdict(float)
    for row in payload:
        ts_code = _row_code(row)
        if not is_a_share_ts_code(ts_code):
            continue
        if wanted is not None and ts_code not in wanted:
            continue
        ann = _compact_date(row.get("ann_date"))
        if not ann or ann < window_start or ann > as_of:
            continue
        number = _signed_holder_ratio(row)
        if number is not None:
            totals[ts_code] += number
    values = {code: (as_of, total) for code, total in totals.items()}
    if ts_codes:
        for ts_code in ts_codes:
            if is_a_share_ts_code(ts_code) and ts_code not in values:
                values[ts_code] = (as_of, 0.0)
    return _emit_map("act_holder_net_ratio_90d", values)


def _repurchase_totals(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    as_of: str,
) -> dict[str, float]:
    window_start = _shift_days(as_of, 90)
    payload = _records(
        _call_api(call_fn, "repurchase", start_date=window_start, end_date=as_of)
    )
    wanted = set(ts_codes) if ts_codes else None
    totals: dict[str, float] = defaultdict(float)
    for row in payload:
        ts_code = _row_code(row)
        if not is_a_share_ts_code(ts_code):
            continue
        if wanted is not None and ts_code not in wanted:
            continue
        ann = _compact_date(row.get("ann_date"))
        if not ann or ann < window_start or ann > as_of:
            continue
        amount = _value(row, "amount")
        if amount is not None:
            totals[ts_code] += amount
        else:
            totals.setdefault(ts_code, 0.0)
    if ts_codes:
        for ts_code in ts_codes:
            if is_a_share_ts_code(ts_code) and ts_code not in totals:
                totals[ts_code] = 0.0
    return {code: totals[code] for code in totals}


def _compute_repurchase_amt(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    totals = _repurchase_totals(call_fn, ts_codes=ts_codes, as_of=as_of)
    return _emit_map(
        "act_repurchase_amt_90d",
        {code: (as_of, amount) for code, amount in totals.items()},
    )


def _circ_mv_map(
    call_fn: Callable[..., Any], ts_codes: list[str], as_of: str
) -> dict[str, float]:
    out: dict[str, float] = {}
    if ts_codes:
        for ts_code in ts_codes:
            if not is_a_share_ts_code(ts_code):
                continue
            payload = _call_api(
                call_fn, "daily_basic", ts_code=ts_code, trade_date=as_of
            )
            for row in _records(payload):
                number = _value(row, "circ_mv")
                if number is not None:
                    out[_row_code(row)] = number
        return out
    for offset in range(10):
        candidate = _shift_days(as_of, offset)
        payload = _call_api(call_fn, "daily_basic", trade_date=candidate)
        rows = _records(payload)
        if not rows:
            continue
        for row in rows:
            ts_code = _row_code(row)
            number = _value(row, "circ_mv")
            if is_a_share_ts_code(ts_code) and number is not None:
                out[ts_code] = number
        if out:
            return out
    return out


def _compute_repurchase_ratio(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    totals = _repurchase_totals(call_fn, ts_codes=ts_codes, as_of=as_of)
    circ = _circ_mv_map(call_fn, ts_codes, as_of)
    values: dict[str, tuple[str, float]] = {}
    for ts_code, amount in totals.items():
        mv = circ.get(ts_code)
        if mv is None or mv == 0:
            continue
        values[ts_code] = (as_of, amount / mv / 100.0)
    return _emit_map("act_repurchase_ratio_90d", values)


def _compute_float_ratio(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    future_end = _shift_days_forward(as_of, 90)
    wanted = set(ts_codes) if ts_codes else None
    if ts_codes:
        payload = [
            row
            for ts_code in ts_codes
            if is_a_share_ts_code(ts_code)
            for row in _records(
                _call_api(
                    call_fn,
                    "share_float",
                    ts_code=ts_code,
                    start_date=as_of,
                    end_date=future_end,
                )
            )
        ]
    else:
        payload = _records(
            _call_api(call_fn, "share_float", start_date=as_of, end_date=future_end)
        )
    totals: dict[str, float] = defaultdict(float)
    for row in payload:
        ts_code = _row_code(row)
        if not is_a_share_ts_code(ts_code):
            continue
        if wanted is not None and ts_code not in wanted:
            continue
        float_dt = _compact_date(row.get("float_date"))
        if not float_dt or float_dt < as_of or float_dt > future_end:
            continue
        number = _value(row, "float_ratio")
        if number is not None:
            totals[ts_code] += number
    if ts_codes:
        for ts_code in ts_codes:
            if is_a_share_ts_code(ts_code) and ts_code not in totals:
                totals[ts_code] = 0.0
    return _emit_map(
        "act_float_ratio_90d", {code: (as_of, total) for code, total in totals.items()}
    )


def _compute_div_cash(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    if not ts_codes:
        payload = _records(_call_api(call_fn, "dividend", ann_date=as_of))
    else:
        payload = [
            row
            for ts_code in ts_codes
            if is_a_share_ts_code(ts_code)
            for row in _records(_call_api(call_fn, "dividend", ts_code=ts_code))
        ]
    implemented: dict[str, tuple[str, dict[str, Any]]] = {}
    fallback: dict[str, tuple[str, dict[str, Any]]] = {}
    wanted = set(ts_codes) if ts_codes else None
    for row in payload:
        ts_code = _row_code(row)
        if not is_a_share_ts_code(ts_code):
            continue
        if wanted is not None and ts_code not in wanted:
            continue
        ann = _compact_date(row.get("ann_date") or row.get("ex_date"))
        if not ann or ann > as_of:
            continue
        cash = _value(row, "cash_div_tax", "cash_div")
        if cash is None:
            continue
        proc = str(row.get("div_proc") or "")
        target = implemented if proc == "实施" else fallback
        prev = target.get(ts_code)
        if prev is None or ann >= prev[0]:
            target[ts_code] = (ann, row)
    values: dict[str, tuple[str, float]] = {}
    codes = wanted or set(implemented) | set(fallback)
    for ts_code in codes:
        row_pack = implemented.get(ts_code) or fallback.get(ts_code)
        if row_pack is None:
            continue
        ann, row = row_pack
        cash = _value(row, "cash_div_tax", "cash_div")
        if cash is not None:
            values[ts_code] = (ann, cash)
    return _emit_map("act_div_cash", values)


def _compute_div_yield(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    return _daily_series(
        call_fn,
        "daily_basic",
        factor_name="act_div_yield",
        value_keys=("dv_ttm",),
        ts_codes=ts_codes,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        now=now,
    )


def _hk_rows_for_code(
    call_fn: Callable[..., Any], ts_code: str
) -> list[dict[str, Any]]:
    return [
        row
        for row in _records(_call_api(call_fn, "hk_hold", ts_code=ts_code))
        if str(row.get("exchange") or "").upper() in {"SH", "SZ"}
        and is_a_share_ts_code(_row_code(row))
    ]


def _hk_market_rows(call_fn: Callable[..., Any], as_of: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for quarter in _quarter_ends_on_or_before(as_of, 4):
        chunk: list[dict[str, Any]] = []
        for exchange in ("SH", "SZ"):
            chunk.extend(
                _records(
                    _call_api(call_fn, "hk_hold", trade_date=quarter, exchange=exchange)
                )
            )
        rows = [
            row
            for row in chunk
            if is_a_share_ts_code(_row_code(row))
            and str(row.get("exchange") or "").upper() in {"SH", "SZ"}
        ]
        if rows:
            return rows
    return rows


def _compute_hk_ratio(
    call_fn: Callable[..., Any],
    *,
    factor_name: str,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    values: dict[str, tuple[str, float]] = {}
    if ts_codes:
        for ts_code in ts_codes:
            if not is_a_share_ts_code(ts_code):
                continue
            dated = [
                (_compact_date(row.get("trade_date")), row)
                for row in _hk_rows_for_code(call_fn, ts_code)
            ]
            dated = [(dt, row) for dt, row in dated if dt and dt <= as_of]
            dated.sort(key=lambda item: item[0])
            if not dated:
                continue
            latest_dt, latest = dated[-1]
            latest_ratio = _value(latest, "ratio")
            if latest_ratio is None:
                continue
            if factor_name == "flow_hk_ratio":
                values[ts_code] = (latest_dt, latest_ratio)
                continue
            prev_ratio = None
            for dt, row in reversed(dated[:-1]):
                if dt < latest_dt:
                    prev_ratio = _value(row, "ratio")
                    if prev_ratio is not None:
                        break
            if prev_ratio is None:
                continue
            values[ts_code] = (latest_dt, latest_ratio - prev_ratio)
        return _emit_map(factor_name, values)

    rows = _hk_market_rows(call_fn, as_of)
    by_code: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    # 全市场季末截面只有一期；chg_q 需要个股历史，市场快照仅给当期比例。
    for row in rows:
        dt = _compact_date(row.get("trade_date"))
        if dt:
            by_code[_row_code(row)].append((dt, row))
    for ts_code, dated in by_code.items():
        dated.sort(key=lambda item: item[0])
        latest_dt, latest = dated[-1]
        latest_ratio = _value(latest, "ratio")
        if latest_ratio is None:
            continue
        if factor_name == "flow_hk_ratio":
            values[ts_code] = (latest_dt, latest_ratio)
        # 全市场无上季对比，chg_q 市场快照省略
    if factor_name == "flow_hk_ratio_chg_q" and not ts_codes:
        return []
    return _emit_map(factor_name, values)


def _chip_hhi(rows: list[dict[str, Any]]) -> float | None:
    percents = [_value(row, "percent") for row in rows]
    numbers = [item for item in percents if item is not None]
    if not numbers:
        return None
    return sum(item * item for item in numbers) / 100.0


def _compute_chip_conc(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    if not ts_codes:
        _factor_error(
            "event_factor_market_unsupported",
            MARKET_UNSUPPORTED["flow_chip_conc"],
        )
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    start = _lookback_start(as_of, 20, start_date)
    values: dict[str, tuple[str, float]] = {}
    for ts_code in ts_codes:
        if not is_a_share_ts_code(ts_code):
            continue
        payload = _records(
            _call_api(
                call_fn,
                "cyq_chips",
                ts_code=ts_code,
                start_date=start,
                end_date=as_of,
            )
        )
        by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in payload:
            dt = _compact_date(row.get("trade_date"))
            if dt and dt <= as_of and (not start_date or dt >= start_date):
                by_date[dt].append(row)
        if not by_date:
            continue
        latest_dt = max(by_date)
        number = _chip_hhi(by_date[latest_dt])
        if number is not None:
            values[ts_code] = (latest_dt, number)
    return _emit_map("flow_chip_conc", values)


def _compute_block_amt(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    window_start = _lookback_start(as_of, 20, None)
    wanted = set(ts_codes) if ts_codes else None
    if ts_codes:
        payload = [
            row
            for ts_code in ts_codes
            if is_a_share_ts_code(ts_code)
            for row in _records(
                _call_api(
                    call_fn,
                    "block_trade",
                    ts_code=ts_code,
                    start_date=window_start,
                    end_date=as_of,
                )
            )
        ]
    else:
        payload = _records(
            _call_api(call_fn, "block_trade", start_date=window_start, end_date=as_of)
        )
    totals: dict[str, float] = defaultdict(float)
    for row in payload:
        ts_code = _row_code(row)
        if not is_a_share_ts_code(ts_code):
            continue
        if wanted is not None and ts_code not in wanted:
            continue
        dt = _compact_date(row.get("trade_date"))
        if not dt or dt < window_start or dt > as_of:
            continue
        amount = _value(row, "amount")
        if amount is not None:
            totals[ts_code] += amount
    if ts_codes:
        for ts_code in ts_codes:
            if is_a_share_ts_code(ts_code) and ts_code not in totals:
                totals[ts_code] = 0.0
    return _emit_map(
        "flow_block_amt_20d", {code: (as_of, total) for code, total in totals.items()}
    )


def _compute_top_net(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    payload: list[dict[str, Any]] = []
    used = as_of
    if ts_codes:
        payload = _records(_call_api(call_fn, "top_list", trade_date=as_of))
    else:
        for offset in range(10):
            candidate = _shift_days(as_of, offset)
            payload = _records(_call_api(call_fn, "top_list", trade_date=candidate))
            if payload:
                used = candidate
                break
    wanted = set(ts_codes) if ts_codes else None
    values: dict[str, tuple[str, float]] = {}
    for row in payload:
        ts_code = _row_code(row)
        if not is_a_share_ts_code(ts_code):
            continue
        if wanted is not None and ts_code not in wanted:
            continue
        number = _value(row, "net_amount")
        if number is not None:
            values[ts_code] = (used, number)
    if ts_codes:
        for ts_code in ts_codes:
            if is_a_share_ts_code(ts_code) and ts_code not in values:
                values[ts_code] = (as_of, 0.0)
    return _emit_map("flow_top_net", values)


def _compute_surv(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    if not ts_codes:
        _factor_error(
            "event_factor_market_unsupported",
            MARKET_UNSUPPORTED["heat_surv_cnt_90d"],
        )
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    window_start = _lookback_start(as_of, 90, None)
    values: dict[str, tuple[str, float]] = {}
    for ts_code in ts_codes:
        if not is_a_share_ts_code(ts_code):
            continue
        payload = _records(
            _call_api(
                call_fn,
                "stk_surv",
                ts_code=ts_code,
                start_date=window_start,
                end_date=as_of,
            )
        )
        dates = {
            _compact_date(row.get("surv_date") or row.get("trade_date"))
            for row in payload
            if _row_code(row) in {"", ts_code}
        }
        dates = {dt for dt in dates if dt and window_start <= dt <= as_of}
        values[ts_code] = (as_of, float(len(dates)))
    return _emit_map("heat_surv_cnt_90d", values)


def _compute_ths(
    call_fn: Callable[..., Any],
    *,
    factor_name: str,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    payload: list[dict[str, Any]] = []
    used = as_of
    for offset in range(10):
        candidate = _shift_days(as_of, offset)
        payload = [
            row
            for row in _records(
                _call_api(call_fn, "ths_hot", trade_date=candidate, market="热股")
            )
            if is_a_share_ts_code(_row_code(row))
        ]
        if payload:
            used = candidate
            break
    value_key = "rank" if factor_name == "heat_ths_rank" else "hot"
    wanted = set(ts_codes) if ts_codes else None
    values: dict[str, tuple[str, float]] = {}
    for row in payload:
        ts_code = _row_code(row)
        if wanted is not None and ts_code not in wanted:
            continue
        number = _value(row, value_key)
        if number is not None:
            values[ts_code] = (used, number)
    return _emit_map(factor_name, values)


def _compute_limit_up(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    window_start = _lookback_start(as_of, 20, None)
    wanted = set(ts_codes) if ts_codes else None
    if ts_codes:
        payload = [
            row
            for ts_code in ts_codes
            if is_a_share_ts_code(ts_code)
            for row in _records(
                _call_api(
                    call_fn,
                    "limit_list_d",
                    ts_code=ts_code,
                    start_date=window_start,
                    end_date=as_of,
                    limit_type="U",
                )
            )
        ]
    else:
        payload = _records(
            _call_api(
                call_fn,
                "limit_list_d",
                start_date=window_start,
                end_date=as_of,
                limit_type="U",
            )
        )
    counts: dict[str, set[str]] = defaultdict(set)
    for row in payload:
        ts_code = _row_code(row)
        if not is_a_share_ts_code(ts_code):
            continue
        if wanted is not None and ts_code not in wanted:
            continue
        flag = str(row.get("limit") or row.get("limit_type") or "U").upper()
        if flag not in {"U", ""}:
            continue
        dt = _compact_date(row.get("trade_date"))
        if dt and window_start <= dt <= as_of:
            counts[ts_code].add(dt)
    values = {code: (as_of, float(len(days))) for code, days in counts.items()}
    if ts_codes:
        for ts_code in ts_codes:
            if is_a_share_ts_code(ts_code) and ts_code not in values:
                values[ts_code] = (as_of, 0.0)
    return _emit_map("heat_limit_up_cnt_20d", values)


def _auction_prem(_value_unused: float, raw: dict[str, Any]) -> float | None:
    price = _value(raw, "price")
    pre_close = _value(raw, "pre_close")
    if price is None or pre_close is None or pre_close == 0:
        return None
    return (price / pre_close - 1.0) * 100.0


def _compute_auction(
    call_fn: Callable[..., Any],
    *,
    factor_name: str,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    if factor_name == "heat_auction_prem":
        return _daily_series(
            call_fn,
            "stk_auction",
            factor_name=factor_name,
            value_keys=("price",),
            ts_codes=ts_codes,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
            now=now,
            transform=_auction_prem,
        )
    return _daily_series(
        call_fn,
        "stk_auction",
        factor_name=factor_name,
        value_keys=("amount",),
        ts_codes=ts_codes,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        now=now,
    )


def _bind_forecast(name: str):
    def _computer(call_fn, **kwargs):
        return _compute_forecast(call_fn, factor_name=name, **kwargs)

    return _computer


def _bind_hk(name: str):
    def _computer(call_fn, **kwargs):
        return _compute_hk_ratio(call_fn, factor_name=name, **kwargs)

    return _computer


def _bind_ths(name: str):
    def _computer(call_fn, **kwargs):
        return _compute_ths(call_fn, factor_name=name, **kwargs)

    return _computer


def _bind_daily(api_name: str, factor_name: str, value_keys: tuple[str, ...]):
    def _computer(call_fn, **kwargs):
        return _daily_series(
            call_fn,
            api_name,
            factor_name=factor_name,
            value_keys=value_keys,
            **kwargs,
        )

    return _computer


def _bind_auction(name: str):
    def _computer(call_fn, **kwargs):
        return _compute_auction(call_fn, factor_name=name, **kwargs)

    return _computer


_COMPUTERS: dict[str, Callable[..., list[dict[str, Any]]]] = {
    "evt_forecast_type": _bind_forecast("evt_forecast_type"),
    "evt_forecast_np_chg": _bind_forecast("evt_forecast_np_chg"),
    "evt_express_np_yoy": _compute_express,
    "act_holder_net_ratio_90d": _compute_holder_net,
    "act_repurchase_amt_90d": _compute_repurchase_amt,
    "act_repurchase_ratio_90d": _compute_repurchase_ratio,
    "act_float_ratio_90d": _compute_float_ratio,
    "act_div_cash": _compute_div_cash,
    "act_div_yield": _compute_div_yield,
    "flow_hk_ratio": _bind_hk("flow_hk_ratio"),
    "flow_hk_ratio_chg_q": _bind_hk("flow_hk_ratio_chg_q"),
    "flow_chip_conc": _compute_chip_conc,
    "flow_mf_dc_net": _bind_daily("moneyflow_dc", "flow_mf_dc_net", ("net_amount",)),
    "flow_mf_dc_net_rate": _bind_daily(
        "moneyflow_dc", "flow_mf_dc_net_rate", ("net_amount_rate",)
    ),
    "flow_mf_ths_net": _bind_daily("moneyflow_ths", "flow_mf_ths_net", ("net_amount",)),
    "flow_mf_ths_d5": _bind_daily(
        "moneyflow_ths", "flow_mf_ths_d5", ("net_d5_amount",)
    ),
    "flow_block_amt_20d": _compute_block_amt,
    "flow_top_net": _compute_top_net,
    "heat_surv_cnt_90d": _compute_surv,
    "heat_ths_rank": _bind_ths("heat_ths_rank"),
    "heat_ths_hot": _bind_ths("heat_ths_hot"),
    "heat_limit_up_cnt_20d": _compute_limit_up,
    "heat_auction_amt": _bind_auction("heat_auction_amt"),
    "heat_auction_prem": _bind_auction("heat_auction_prem"),
}


def compute_event_values(
    factor_name: str,
    *,
    call_fn: Callable[..., Any],
    ts_codes: list[str] | None = None,
    trade_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """计算一个事件/股东/资金/热度因子，返回 /factor/value 长表行。"""
    computer = _COMPUTERS.get(factor_name)
    if computer is None:
        _factor_error(
            "unknown_factor", f"不是可计算的事件因子：{factor_name}", status_code=404
        )
    codes = [code.strip().upper() for code in (ts_codes or []) if code and code.strip()]
    if not codes and (start_date or end_date) and not trade_date:
        _factor_error(
            "invalid_parameters",
            "事件因子全市场查询仅支持 trade_date，不支持 start_date/end_date 区间",
        )
    if not codes and not trade_date and not start_date and not end_date:
        _factor_error(
            "invalid_parameters",
            "事件因子全市场查询必须提供 trade_date",
        )
    return computer(
        call_fn,
        ts_codes=codes,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        now=now or datetime.now(BJ_TZ),
    )
