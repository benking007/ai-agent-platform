"""本地计算因子：独立于 Tushare 因子目录，直接调原始表产出 /factor/value 行。"""

from __future__ import annotations

import math
import re
import statistics
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from typing import Any, NoReturn

from core._timeutil import BJ_TZ

SERIES_LIMIT = 10
# 北交所 2025-10 代码切换后，在册证券统一为 92xxxx.BJ（a_stock_basic 全是这一段）。
# 83/87/43.BJ 是切换前代码，不是另一批在市证券。这里直接剔除、不做旧→新映射：
# 因子链路没有权威对照表，同一窗口里新旧码并存会把一只股票算成两行；
# 切换日前后的 bar 也不能按代码拼接。pro / 衍生 / 窗口 / 事件共用本校验。
A_SHARE_TS_RE = re.compile(
    r"^(?:(?:60|68)\d{4}\.SH|(?:00|30)\d{4}\.SZ|92\d{4}\.BJ)$",
    re.IGNORECASE,
)
LOCAL_VALUE_NOTE = (
    "由 fin-data 直接计算提供（同 /factor/value）；本地计算因子无横截面分位，仅原始值"
)

# 全市场：仅上游支持按日横截面的接口。其余 API 要求 ts_code，如实拒绝。
MARKET_UNSUPPORTED: dict[str, str] = {
    "chip_winner_rate": "cyq_perf 要求 ts_code，无法做全市场查询",
    "holder_number": "stk_holdernumber 要求 ts_code，无法做全市场查询",
    "analyst_consensus": "report_rc 需按个股计算当年 Q4 预测中位数，无法做全市场查询",
}


def _factor_error(code: str, message: str, *, status_code: int = 400) -> NoReturn:
    from factors.service import FactorError

    raise FactorError(code, message, status_code=status_code)


def _records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        return [dict(row) for row in value if isinstance(row, dict)]
    if isinstance(value, dict):
        items = value.get("items")
        if isinstance(items, list):
            return [dict(row) for row in items if isinstance(row, dict)]
    if hasattr(value, "to_dict"):
        return [dict(row) for row in value.to_dict(orient="records")]
    return [dict(row) for row in value]


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _value(row: Mapping[str, Any], *keys: str) -> float | None:
    for key in keys:
        number = _finite(row.get(key))
        if number is not None:
            return number
    return None


def _compact_date(value: Any) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


def _parse_ymd(compact: str) -> date:
    return date.fromisoformat(f"{compact[:4]}-{compact[4:6]}-{compact[6:]}")


def _shift_days(compact: str, days: int) -> str:
    return (_parse_ymd(compact) - timedelta(days=days)).strftime("%Y%m%d")


def is_a_share_ts_code(value: Any) -> bool:
    return bool(A_SHARE_TS_RE.fullmatch(str(value or "").strip().upper()))


def _row_code(row: Mapping[str, Any]) -> str:
    return str(row.get("ts_code") or "").strip().upper()


def _row_date(row: Mapping[str, Any], date_keys: tuple[str, ...]) -> str:
    for key in date_keys:
        compact = _compact_date(row.get(key))
        if compact:
            return compact
    return ""


def _value_row(
    factor_name: str, ts_code: str, trade_date: str, factor_value: float
) -> dict[str, Any]:
    return {
        "factor_name": factor_name,
        "ts_code": ts_code,
        "trade_date": trade_date,
        "factor_value": factor_value,
    }


def _sort_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        rows, key=lambda row: (row["trade_date"], row["factor_name"], row["ts_code"])
    )


def _as_of_end(
    *,
    trade_date: str | None,
    end_date: str | None,
    now: datetime,
) -> str:
    return trade_date or end_date or now.strftime("%Y%m%d")


def _lookback_start(end: str, days: int, start_date: str | None) -> str:
    computed = _shift_days(end, days)
    if start_date and start_date < computed:
        return start_date
    return start_date or computed


def _candidate_as_of_dates(
    trade_date: str,
    *,
    rollback_days: int | None = None,
    rollback_fridays: int | None = None,
) -> list[str]:
    end = _parse_ymd(trade_date)
    if rollback_fridays:
        dates = [end.strftime("%Y%m%d")]
        days_since_friday = (end.weekday() - 4) % 7
        friday = end - timedelta(days=days_since_friday)
        if friday.strftime("%Y%m%d") != dates[0]:
            dates.append(friday.strftime("%Y%m%d"))
        for week in range(1, rollback_fridays):
            dates.append((friday - timedelta(days=7 * week)).strftime("%Y%m%d"))
        return dates
    rollback = max(1, rollback_days or 1)
    return [
        (end - timedelta(days=offset)).strftime("%Y%m%d") for offset in range(rollback)
    ]


def _series_from_rows(
    payload: Any,
    *,
    factor_name: str,
    value_keys: tuple[str, ...],
    date_keys: tuple[str, ...],
    wanted_codes: set[str] | None,
    min_date: str | None,
    max_date: str,
    snapshot: bool,
) -> list[dict[str, Any]]:
    by_code: dict[str, dict[str, float]] = {}
    for row in _records(payload):
        ts_code = _row_code(row)
        if not is_a_share_ts_code(ts_code):
            continue
        if wanted_codes is not None and ts_code not in wanted_codes:
            continue
        trade_dt = _row_date(row, date_keys)
        number = _value(row, *value_keys)
        if not trade_dt or number is None:
            continue
        if trade_dt > max_date:
            continue
        if min_date and trade_dt < min_date:
            continue
        by_code.setdefault(ts_code, {})[trade_dt] = number

    rows: list[dict[str, Any]] = []
    for ts_code, by_date in by_code.items():
        dated = sorted(by_date.items())
        if snapshot:
            dated = dated[-1:]
        else:
            dated = dated[-SERIES_LIMIT:]
        rows.extend(
            _value_row(factor_name, ts_code, trade_dt, value)
            for trade_dt, value in dated
        )
    return _sort_rows(rows)


def _consensus_series(
    payload: Any,
    *,
    ts_code: str,
    target_year: str,
    min_date: str | None,
    max_date: str,
    snapshot: bool,
) -> list[dict[str, Any]]:
    target_quarter = f"{target_year}Q4"
    rows_by_date: dict[str, list[dict[str, Any]]] = {}
    for row in _records(payload):
        if _row_code(row) and _row_code(row) != ts_code:
            continue
        report_date = _compact_date(row.get("report_date"))
        if (
            report_date
            and report_date <= max_date
            and (not min_date or report_date >= min_date)
            and str(row.get("quarter") or "").upper() == target_quarter
            and _value(row, "np", "net_profit") is not None
        ):
            rows_by_date.setdefault(report_date, []).append(row)

    latest_by_org: dict[str, float] = {}
    values: list[tuple[str, float]] = []
    for report_date in sorted(rows_by_date):
        for index, row in enumerate(rows_by_date[report_date]):
            org = str(
                row.get("org_name")
                or row.get("author_name")
                or f"{report_date}:{index}"
            )
            number = _value(row, "np", "net_profit")
            if number is not None:
                latest_by_org[org] = number
        if latest_by_org:
            values.append((report_date, statistics.median(latest_by_org.values())))
    if snapshot:
        values = values[-1:]
    else:
        values = values[-SERIES_LIMIT:]
    return _sort_rows(
        [
            _value_row("analyst_consensus", ts_code, trade_dt, value)
            for trade_dt, value in values
        ]
    )


def _call_api(call_fn: Callable[..., Any], api_name: str, **kwargs: Any) -> Any:
    params = {key: value for key, value in kwargs.items() if value not in (None, "")}
    return call_fn(api_name, **params)


def _fetch_single_window(
    call_fn: Callable[..., Any],
    api_name: str,
    *,
    ts_code: str,
    start_date: str | None,
    end_date: str,
    extra: dict[str, Any] | None = None,
) -> Any:
    params: dict[str, Any] = {"ts_code": ts_code, "end_date": end_date}
    if start_date:
        params["start_date"] = start_date
    if extra:
        params.update(extra)
    return _call_api(call_fn, api_name, **params)


def _compute_moneyflow(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    snapshot = bool(trade_date)
    if not ts_codes:
        return _market_by_date(
            call_fn,
            "moneyflow",
            factor_name="moneyflow_net",
            value_keys=("net_mf_amount", "net_amount"),
            date_keys=("trade_date",),
            date_param="trade_date",
            requested=as_of,
            rollback_days=10,
        )
    start = _lookback_start(as_of, 60, start_date)
    rows: list[dict[str, Any]] = []
    for ts_code in ts_codes:
        if not is_a_share_ts_code(ts_code):
            continue
        payload = _fetch_single_window(
            call_fn, "moneyflow", ts_code=ts_code, start_date=start, end_date=as_of
        )
        rows.extend(
            _series_from_rows(
                payload,
                factor_name="moneyflow_net",
                value_keys=("net_mf_amount", "net_amount"),
                date_keys=("trade_date",),
                wanted_codes={ts_code},
                min_date=start_date,
                max_date=as_of,
                snapshot=snapshot,
            )
        )
    return _sort_rows(rows)


def _compute_margin(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    snapshot = bool(trade_date)
    if not ts_codes:
        return _market_by_date(
            call_fn,
            "margin_detail",
            factor_name="margin_balance",
            value_keys=("rzye",),
            date_keys=("trade_date",),
            date_param="trade_date",
            requested=as_of,
            rollback_days=10,
        )
    start = _lookback_start(as_of, 60, start_date)
    rows: list[dict[str, Any]] = []
    for ts_code in ts_codes:
        if not is_a_share_ts_code(ts_code):
            continue
        payload = _fetch_single_window(
            call_fn, "margin_detail", ts_code=ts_code, start_date=start, end_date=as_of
        )
        rows.extend(
            _series_from_rows(
                payload,
                factor_name="margin_balance",
                value_keys=("rzye",),
                date_keys=("trade_date",),
                wanted_codes={ts_code},
                min_date=start_date,
                max_date=as_of,
                snapshot=snapshot,
            )
        )
    return _sort_rows(rows)


def _compute_chip(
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
            "local_factor_market_unsupported",
            MARKET_UNSUPPORTED["chip_winner_rate"],
        )
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    snapshot = bool(trade_date)
    start = _lookback_start(as_of, 60, start_date)
    rows: list[dict[str, Any]] = []
    for ts_code in ts_codes:
        if not is_a_share_ts_code(ts_code):
            continue
        payload = _fetch_single_window(
            call_fn, "cyq_perf", ts_code=ts_code, start_date=start, end_date=as_of
        )
        rows.extend(
            _series_from_rows(
                payload,
                factor_name="chip_winner_rate",
                value_keys=("winner_rate",),
                date_keys=("trade_date",),
                wanted_codes={ts_code},
                min_date=start_date,
                max_date=as_of,
                snapshot=snapshot,
            )
        )
    return _sort_rows(rows)


def _compute_holder(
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
            "local_factor_market_unsupported",
            MARKET_UNSUPPORTED["holder_number"],
        )
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    snapshot = bool(trade_date)
    start = _lookback_start(as_of, 1500, start_date)
    rows: list[dict[str, Any]] = []
    for ts_code in ts_codes:
        if not is_a_share_ts_code(ts_code):
            continue
        payload = _fetch_single_window(
            call_fn,
            "stk_holdernumber",
            ts_code=ts_code,
            start_date=start,
            end_date=as_of,
        )
        rows.extend(
            _series_from_rows(
                payload,
                factor_name="holder_number",
                value_keys=("holder_num",),
                date_keys=("ann_date", "end_date"),
                wanted_codes={ts_code},
                min_date=start_date,
                max_date=as_of,
                snapshot=snapshot,
            )
        )
    return _sort_rows(rows)


def _compute_consensus(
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
            "local_factor_market_unsupported",
            MARKET_UNSUPPORTED["analyst_consensus"],
        )
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    snapshot = bool(trade_date)
    year_start = f"{as_of[:4]}0101"
    start = start_date if start_date and start_date < year_start else year_start
    rows: list[dict[str, Any]] = []
    for ts_code in ts_codes:
        if not is_a_share_ts_code(ts_code):
            continue
        payload = _fetch_single_window(
            call_fn, "report_rc", ts_code=ts_code, start_date=start, end_date=as_of
        )
        rows.extend(
            _consensus_series(
                payload,
                ts_code=ts_code,
                target_year=as_of[:4],
                min_date=start_date,
                max_date=as_of,
                snapshot=snapshot,
            )
        )
    return _sort_rows(rows)


def _compute_pledge(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    as_of = _as_of_end(trade_date=trade_date, end_date=end_date, now=now)
    snapshot = bool(trade_date)
    if not ts_codes:
        return _market_by_date(
            call_fn,
            "pledge_stat",
            factor_name="pledge_ratio",
            value_keys=("pledge_ratio",),
            date_keys=("end_date",),
            date_param="end_date",
            requested=as_of,
            rollback_fridays=3,
        )
    rows: list[dict[str, Any]] = []
    for ts_code in ts_codes:
        if not is_a_share_ts_code(ts_code):
            continue
        payload = _call_api(call_fn, "pledge_stat", ts_code=ts_code)
        rows.extend(
            _series_from_rows(
                payload,
                factor_name="pledge_ratio",
                value_keys=("pledge_ratio",),
                date_keys=("end_date",),
                wanted_codes={ts_code},
                min_date=start_date,
                max_date=as_of,
                snapshot=snapshot,
            )
        )
    return _sort_rows(rows)


class LocalFactorResult(list):
    """全市场快照。``degraded`` 为真时调用方不得写入缓存。"""

    def __init__(
        self,
        rows: list[dict[str, Any]],
        *,
        degraded: bool = False,
        coverage: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(rows)
        self.degraded = degraded
        self.coverage = dict(coverage or {})


# 下限来自 2026-09 生产截面，大约留出 15% 余量。
# margin_detail 完整日是上交所约 1677、深交所约 1852，北交所不在这份截面里。
# moneyflow / pledge 同样按交易所设下限，避免「只有一个交易所」被当成完整快照。
MARKET_COVERAGE_FLOORS: dict[str, dict[str, int]] = {
    "margin_balance": {"SH": 1400, "SZ": 1400},
    "moneyflow_net": {"SH": 1500, "SZ": 1800},
    "pledge_ratio": {"SH": 50, "SZ": 50},
}


def _exchange_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"SH": 0, "SZ": 0, "BJ": 0}
    for row in rows:
        code = str(row.get("ts_code") or "")
        suffix = code.rsplit(".", 1)[-1] if "." in code else ""
        if suffix in counts:
            counts[suffix] += 1
    return counts


def _coverage_met(counts: Mapping[str, int], floors: Mapping[str, int]) -> bool:
    return all(int(counts.get(exchange, 0)) >= int(need) for exchange, need in floors.items())


def _market_by_date(
    call_fn: Callable[..., Any],
    api_name: str,
    *,
    factor_name: str,
    value_keys: tuple[str, ...],
    date_keys: tuple[str, ...],
    date_param: str,
    requested: str,
    rollback_days: int | None = None,
    rollback_fridays: int | None = None,
) -> LocalFactorResult:
    """按日回退，直到某一天达到交易所覆盖率下限。

    窗口里没有任何一天达标时，返回覆盖最好的那一天，并标 ``degraded``。
    残缺结果由调用方拒绝写入缓存。
    """

    floors = MARKET_COVERAGE_FLOORS.get(factor_name, {})
    best_rows: list[dict[str, Any]] = []
    best_coverage: dict[str, Any] = {}
    best_score = -1
    for as_of in _candidate_as_of_dates(
        requested, rollback_days=rollback_days, rollback_fridays=rollback_fridays
    ):
        payload = _call_api(call_fn, api_name, **{date_param: as_of})
        rows = _series_from_rows(
            payload,
            factor_name=factor_name,
            value_keys=value_keys,
            date_keys=date_keys,
            wanted_codes=None,
            min_date=None,
            max_date=as_of,
            snapshot=True,
        )
        counts = _exchange_counts(rows)
        coverage = {"as_of": as_of, "counts": counts, "floors": dict(floors)}
        if not floors:
            if rows:
                return LocalFactorResult(rows, degraded=False, coverage=coverage)
            continue
        if rows and _coverage_met(counts, floors):
            return LocalFactorResult(rows, degraded=False, coverage=coverage)
        score = sum(int(counts.get(exchange, 0)) for exchange in floors)
        if score > best_score:
            best_rows = rows
            best_coverage = coverage
            best_score = score
    return LocalFactorResult(best_rows, degraded=True, coverage=best_coverage)


_COMPUTERS: dict[str, Callable[..., list[dict[str, Any]]]] = {
    "moneyflow_net": _compute_moneyflow,
    "margin_balance": _compute_margin,
    "chip_winner_rate": _compute_chip,
    "holder_number": _compute_holder,
    "analyst_consensus": _compute_consensus,
    "pledge_ratio": _compute_pledge,
}


def compute_local_values(
    factor_name: str,
    *,
    call_fn: Callable[..., Any],
    ts_codes: list[str] | None = None,
    trade_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """计算一个本地因子，返回与 /factor/value items 对齐的行。"""
    from factors.derived_factors import DERIVED_FACTOR_KEYS, compute_derived_values
    from factors.window_factors import WINDOW_FACTOR_KEYS
    from factors.window_pipeline import compute_window_values

    if factor_name in DERIVED_FACTOR_KEYS:
        return compute_derived_values(
            factor_name,
            call_fn=call_fn,
            ts_codes=ts_codes,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
            now=now,
        )
    if factor_name in WINDOW_FACTOR_KEYS:
        return compute_window_values(
            factor_name,
            call_fn=call_fn,
            ts_codes=ts_codes,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
            now=now,
        )
    computer = _COMPUTERS.get(factor_name)
    if computer is None:
        _factor_error(
            "unknown_factor", f"不是可计算的本地因子：{factor_name}", status_code=404
        )
    codes = [code.strip().upper() for code in (ts_codes or []) if code and code.strip()]
    if not codes and (start_date or end_date) and not trade_date:
        _factor_error(
            "invalid_parameters",
            "本地因子全市场查询仅支持 trade_date，不支持 start_date/end_date 区间",
        )
    if not codes and not trade_date and not start_date and not end_date:
        _factor_error(
            "invalid_parameters",
            "本地因子全市场查询必须提供 trade_date",
        )
    return computer(
        call_fn,
        ts_codes=codes,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        now=now or datetime.now(BJ_TZ),
    )
