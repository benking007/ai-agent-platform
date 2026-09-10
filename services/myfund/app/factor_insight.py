"""Programmatic L2 factor interpretation for the invest agent.

The fin-data market snapshot can contain thousands of rows.  This module owns
that payload, selects one security in-process, and returns only compact evidence
and at most ten observations per requested factor.
"""

from __future__ import annotations

import asyncio
import math
import re
import statistics
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from .factor_catalog import MAX_FACTORS_PER_INSIGHT, resolve_factor_requests

FactorFetcher = Callable[[str, dict[str, Any]], Awaitable[Any]]
_TZ_SH = timezone(timedelta(hours=8))
_FACTOR_VALUE_PATH = "/api/v1/tushare/factor/value"
_SERIES_LIMIT = 10
_SUMMARY_GROUP = {"动量": "趋势"}
_LOCAL_UNAVAILABLE_PREFIX = "该因子本地计算暂不可用："
_A_SHARE_TS_RE = re.compile(
    r"^(?:(?:60|68)\d{4}\.SH|(?:00|30)\d{4}\.SZ|[48]\d{5}\.BJ)$",
    re.IGNORECASE,
)
_LOCAL_MARKET_SPECS: dict[str, dict[str, Any]] = {
    "moneyflow_net": {
        "path": "/api/v1/tushare/raw/moneyflow",
        "value_keys": ("net_mf_amount", "net_amount"),
        "date_keys": ("trade_date",),
        "date_param": "trade_date",
        "limit": None,
        "rollback_days": 10,
    },
    "margin_balance": {
        "path": "/api/v1/tushare/flow/margin-detail",
        "value_keys": ("rzye",),
        "date_keys": ("trade_date",),
        "date_param": "trade_date",
        "limit": 5000,
        "rollback_days": 10,
    },
    "pledge_ratio": {
        "path": "/api/v1/tushare/fina/pledge-stat",
        "value_keys": ("pledge_ratio",),
        "date_keys": ("end_date",),
        "date_param": "end_date",
        "limit": 5000,
        "rollback_fridays": 3,
    },
    "chip_winner_rate": {
        "unavailable": "cyq_perf 要求 ts_code，无法做全市场横截面排序",
    },
    "holder_number": {
        "unavailable": "stk_holdernumber 要求 ts_code，无法做全市场横截面排序",
    },
    "analyst_consensus": {
        "unavailable": "report_rc 需按个股计算当年Q4预测中位数，无法做全市场横截面排序",
    },
}

DEFAULT_THRESHOLDS: dict[str, dict[str, float]] = {
    "percentile": {"low": 0.20, "high": 0.80},
    "peg": {"good": 1.0, "expensive": 2.0},
    "pegh5": {"good": 1.0, "expensive": 1.20},
    "growth": {"strong": 0.20, "weak": 0.0},
    "rsrs": {"weak": -0.70, "strong": 0.70},
    "rsi": {"oversold": 30.0, "overbought": 70.0},
    "volatility": {"low": 0.015, "high": 0.03},
    "beta": {"low": 0.80, "high": 1.20},
    "sharpe": {"weak": 0.0, "strong": 0.10},
}


async def _fetch_fin_data(path: str, params: dict[str, Any]) -> Any:
    from .proxy import _proxy_get

    return await _proxy_get(path, params, timeout=None)


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _round(value: Any) -> float | None:
    number = _finite(value)
    return round(number, 6) if number is not None else None


def _compact_date(value: Any) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


def _iso_date(value: Any) -> str | None:
    compact = _compact_date(value)
    if not compact:
        return None
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"


def _normalise_ts_code(value: Any) -> str:
    raw = str(value or "").strip().upper()
    match = re.search(r"(?<!\d)(\d{6})(?:\.(SH|SZ|BJ))?(?!\d)", raw)
    if not match:
        raise ValueError("ts_code 必须是 A 股代码，如 600519.SH")
    digits, exchange = match.groups()
    if exchange is None:
        if digits.startswith(("4", "8")):
            exchange = "BJ"
        elif digits.startswith(("5", "6", "9")):
            exchange = "SH"
        else:
            exchange = "SZ"
    return f"{digits}.{exchange}"


def _payload_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("items")
        if not isinstance(rows, list) and isinstance(payload.get("data"), dict):
            rows = payload["data"].get("items")
    else:
        rows = None
    return [dict(row) for row in (rows or []) if isinstance(row, dict)]


def _payload_error(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error") or payload.get("code")
    if not error:
        return ""
    return f"{error}: {payload.get('message') or payload.get('detail') or ''}".strip()


def local_unavailable_message(reason: str) -> str:
    text = " ".join(str(reason or "").split()) or "未取到有效样本"
    if text.startswith(_LOCAL_UNAVAILABLE_PREFIX):
        return text
    return f"{_LOCAL_UNAVAILABLE_PREFIX}{text}"


class LocalFactorUnavailable(RuntimeError):
    """A local factor cannot be computed from the available fin-data tables."""

    def __init__(self, reason: str) -> None:
        message = local_unavailable_message(reason)
        super().__init__(message)
        self.reason = message


def _is_a_share_ts_code(value: Any) -> bool:
    return bool(_A_SHARE_TS_RE.fullmatch(str(value or "").strip().upper()))


def _local_unavailable_result(
    note: str, reason: str, *, flags: list[str] | None = None
) -> dict[str, Any]:
    return {
        "current": None,
        "series": [],
        "as_of": None,
        "note": note,
        "flags": list(flags or ["LOCAL_SOURCE_FAILED"]),
        "local_error": local_unavailable_message(reason),
    }


def _row_date(row: Mapping[str, Any]) -> str:
    for key in ("trade_date", "end_date", "report_date", "ann_date", "date"):
        compact = _compact_date(row.get(key))
        if compact:
            return compact
    return ""


def _sorted_rows(payload: Any) -> list[dict[str, Any]]:
    return sorted(_payload_items(payload), key=_row_date)


def _value(row: Mapping[str, Any], *keys: str) -> float | None:
    for key in keys:
        number = _finite(row.get(key))
        if number is not None:
            return number
    return None


def _series_tail(
    rows: list[dict[str, Any]], value_key: str = "factor_value"
) -> list[dict[str, Any]]:
    by_date: dict[str, float] = {}
    for row in rows:
        compact = _row_date(row)
        value = _finite(row.get(value_key))
        if compact and value is not None:
            by_date[compact] = value
    return [
        {"trade_date": _iso_date(date_value), "value": _round(value)}
        for date_value, value in sorted(by_date.items())[-_SERIES_LIMIT:]
    ]


def _trend(series: list[dict[str, Any]]) -> str:
    values = [
        number for item in series if (number := _finite(item.get("value"))) is not None
    ]
    if len(values) < 2:
        return "样本不足"
    scale = max(max(abs(number) for number in values), 1e-9)
    tolerance = scale * 0.02
    delta = values[-1] - values[0]
    if delta > tolerance:
        return "上行"
    if delta < -tolerance:
        return "下行"
    return "平稳"


def _thresholds(
    overrides: Mapping[str, Mapping[str, float]] | None,
) -> dict[str, dict[str, float]]:
    merged = {name: dict(values) for name, values in DEFAULT_THRESHOLDS.items()}
    for name, values in (overrides or {}).items():
        if name in merged:
            merged[name].update(
                {
                    str(key): float(value)
                    for key, value in values.items()
                    if _finite(value) is not None
                }
            )
    return merged


def _percentile_band(
    percentile: float | None, thresholds: Mapping[str, Mapping[str, float]]
) -> str:
    if percentile is None:
        return "分位缺失"
    if percentile >= thresholds["percentile"]["high"]:
        return "偏高"
    if percentile <= thresholds["percentile"]["low"]:
        return "偏低"
    return "中位"


def interpret_signal(
    factor_key: str,
    current: float | None,
    pct_rank_market: float | None,
    *,
    source: str,
    threshold_overrides: Mapping[str, Mapping[str, float]] | None = None,
) -> tuple[str, str]:
    """Return a deterministic signal label and one-sentence conclusion."""

    if current is None:
        return "数据缺口", "当前值缺失，不能形成该因子的方向性结论。"
    rules = _thresholds(threshold_overrides)
    low_pct = rules["percentile"]["low"]
    high_pct = rules["percentile"]["high"]
    if factor_key == "earnings_to_price":
        if pct_rank_market is not None and pct_rank_market >= high_pct:
            return (
                "估值便宜(市场前20%)",
                "盈利收益率处于市场高分位，估值安全边际相对较好。",
            )
        if pct_rank_market is not None and pct_rank_market <= low_pct:
            return "估值偏贵", "盈利收益率处于市场低分位，估值安全边际相对偏弱。"
        return "估值中性", "盈利收益率未进入市场两端分位，估值信号中性。"
    if factor_key in {"pegh5", "peg_252d"}:
        peg_rules = rules["pegh5"] if factor_key == "pegh5" else rules["peg"]
        if current <= 0:
            return (
                "成长口径需核验",
                "PEG非正值常受负增长或亏损影响，不宜直接解释为便宜。",
            )
        if current <= peg_rules["good"]:
            return "成长性价比高", "PEG处于低位，估值与成长的匹配度相对较好。"
        if current >= peg_rules["expensive"]:
            return "成长性价比偏低", "PEG处于高位，当前估值对增长的要求偏高。"
        return "成长估值尚可", "PEG位于常用中间区间，成长与估值大致匹配。"
    if factor_key == "yoy_net_profit":
        comparable = current / 100 if source == "local" else current
        if comparable >= rules["growth"]["strong"]:
            return "盈利高增长", "净利润同比增速较强，但仍需核验基数与一次性损益。"
        if comparable < rules["growth"]["weak"]:
            return "盈利收缩", "净利润同比为负，基本面增长动能偏弱。"
        return "盈利温和增长", "净利润同比为正但未进入高增长区间。"
    if factor_key in {"return_21d", "return_63d", "return_252d"}:
        if current > 0:
            return "趋势偏强", "区间累计收益为正，价格动量偏强。"
        if current < 0:
            return "趋势偏弱", "区间累计收益为负，价格动量偏弱。"
        return "趋势中性", "区间累计收益接近零，未形成明确方向。"
    if factor_key == "book_to_market":
        if pct_rank_market is not None and pct_rank_market >= high_pct:
            return "价值偏低估", "账面市值比处于市场高分位，价值属性相对突出。"
        if pct_rank_market is not None and pct_rank_market <= low_pct:
            return "价值偏高估", "账面市值比处于市场低分位，账面价值支撑相对偏弱。"
        return "价值中性", "账面市值比未进入市场两端分位。"
    if factor_key == "dividend_yield_3y_avg":
        if pct_rank_market is not None and pct_rank_market >= high_pct:
            return "股息吸引力较高", "近3年平均股息率处于市场高分位。"
        if pct_rank_market is not None and pct_rank_market <= low_pct:
            return "股息吸引力偏低", "近3年平均股息率处于市场低分位。"
        return "股息吸引力中性", "近3年平均股息率未进入市场两端分位。"
    if factor_key in {"roe_ttm", "gpm_ttm", "npm_ttm"}:
        if pct_rank_market is not None and pct_rank_market >= high_pct:
            return "盈利质量偏强", "盈利质量指标处于市场高分位。"
        if pct_rank_market is not None and pct_rank_market <= low_pct:
            return "盈利质量偏弱", "盈利质量指标处于市场低分位。"
        return "盈利质量中性", "盈利质量指标未进入市场两端分位。"
    if factor_key == "delta_roe":
        if current > 0:
            return "ROE改善", "ROE变化为正，盈利效率边际改善。"
        if current < 0:
            return "ROE走弱", "ROE变化为负，盈利效率边际承压。"
        return "ROE平稳", "ROE变化接近零，盈利效率未见明显拐点。"
    if factor_key == "yoy_revenue":
        if current >= rules["growth"]["strong"]:
            return "营收高增长", "营收同比增速较强，但仍需核验基数与持续性。"
        if current < rules["growth"]["weak"]:
            return "营收收缩", "营收同比为负，业务扩张动能偏弱。"
        return "营收温和增长", "营收同比为正但未进入高增长区间。"
    if factor_key == "rsrs":
        if current >= rules["rsrs"]["strong"]:
            return "趋势结构偏强", "RSRS处于强势区间，阻力支撑结构偏多。"
        if current <= rules["rsrs"]["weak"]:
            return "趋势结构偏弱", "RSRS处于弱势区间，阻力支撑结构偏空。"
        return "趋势结构中性", "RSRS位于中性区间，趋势结构不突出。"
    if factor_key == "rsi":
        if current > rules["rsi"]["overbought"]:
            return "超买", "RSI高于70，短线过热与回撤风险上升。"
        if current < rules["rsi"]["oversold"]:
            return "超卖", "RSI低于30，短线偏弱但存在技术修复可能。"
        return "强弱中性", "RSI处于30至70区间，未触发超买或超卖。"
    if factor_key == "return_std_21d":
        if pct_rank_market is not None:
            if pct_rank_market >= high_pct:
                return "高波动风险", "波动率位于市场高分位，短期价格风险偏高。"
            if pct_rank_market <= low_pct:
                return "低波动", "波动率位于市场低分位，短期价格相对稳定。"
        if current >= rules["volatility"]["high"]:
            return "高波动风险", "21日收益标准差较高，短期价格风险偏高。"
        if current <= rules["volatility"]["low"]:
            return "低波动", "21日收益标准差较低，短期价格相对稳定。"
        return "中等波动", "21日收益标准差处于中间风险档。"
    if factor_key == "high_low_21d":
        if pct_rank_market is not None and pct_rank_market >= high_pct:
            return "振幅风险偏高", "21日高低比处于市场高分位，近期价格区间较宽。"
        if pct_rank_market is not None and pct_rank_market <= low_pct:
            return "振幅较低", "21日高低比处于市场低分位，近期价格区间较窄。"
        return "振幅中性", "21日高低比未进入市场两端分位。"
    if factor_key == "beta_250d_000300":
        if current >= rules["beta"]["high"]:
            return "高Beta", "对沪深300的系统性风险敏感度较高。"
        if current <= rules["beta"]["low"]:
            return "低Beta", "对沪深300的系统性风险敏感度较低。"
        return "中Beta", "对沪深300的系统性风险敏感度接近市场。"
    if factor_key == "sharpe_60d":
        if current >= rules["sharpe"]["strong"]:
            return "风险调整收益较好", "60日单位波动对应的平均收益为正且较强。"
        if current <= rules["sharpe"]["weak"]:
            return "风险调整收益偏弱", "60日风险调整收益非正，收益未补偿波动。"
        return "风险调整收益一般", "60日风险调整收益为正但优势不突出。"
    if factor_key == "avg_turnover_21d":
        if pct_rank_market is not None and pct_rank_market >= high_pct:
            return "交易活跃", "平均换手率位于市场高分位，交易活跃度较高。"
        if pct_rank_market is not None and pct_rank_market <= low_pct:
            return "交易清淡", "平均换手率位于市场低分位，流动性相对偏弱。"
        return "流动性中性", "平均换手率未进入市场两端分位。"
    if factor_key == "moneyflow_net":
        if current > 0:
            return "主力净流入", "当日主力资金净流入，需结合连续多日方向判断持续性。"
        if current < 0:
            return "主力净流出", "当日主力资金净流出，需结合连续多日方向判断持续性。"
        return "主力资金持平", "当日主力资金净额接近零。"
    if factor_key == "margin_balance":
        return "融资余额可用", "融资余额需结合近几期趋势判断杠杆资金升降温。"
    if factor_key == "chip_winner_rate":
        if current >= 70:
            return "获利盘偏高", "获利筹码占比较高，需关注兑现压力。"
        if current <= 30:
            return "套牢盘偏多", "获利筹码占比较低，价格上方解套压力可能较大。"
        return "筹码盈亏中性", "获利筹码占比处于常用中间区间。"
    if factor_key == "holder_number":
        return "股东户数可用", "股东户数需结合近几期趋势判断筹码集中或分散。"
    if factor_key == "analyst_consensus":
        return "一致预期可用", "预测净利润中位数需结合近几期趋势及覆盖机构变化判断。"
    if factor_key == "pledge_ratio":
        if current >= 50:
            return "高质押风险", "质押比例较高，需关注平仓与控制权风险。"
        if current >= 30:
            return "质押风险偏高", "质押比例进入偏高区间，需跟踪变化。"
        return "质押风险较低", "质押比例未进入常用高风险区间。"
    return "中性", "当前值未触发该因子的极端阈值。"


class _RequestCache:
    """Deduplicate local fallback GETs when several factors are requested."""

    def __init__(self, fetcher: FactorFetcher) -> None:
        self.fetcher = fetcher
        self.tasks: dict[
            tuple[str, tuple[tuple[str, str], ...]], asyncio.Task[Any]
        ] = {}

    async def get(self, path: str, params: dict[str, Any]) -> Any:
        key = (
            path,
            tuple(sorted((name, str(value)) for name, value in params.items())),
        )
        task = self.tasks.get(key)
        if task is None:
            task = asyncio.create_task(self.fetcher(path, params))
            self.tasks[key] = task
        return await task


async def _cached_local_payload(
    cache: _RequestCache, path: str, params: dict[str, Any]
) -> tuple[Any, str]:
    try:
        payload = await cache.get(path, params)
    except Exception as exc:  # noqa: BLE001 - local path must stay explicit
        return None, str(exc) or type(exc).__name__
    error = _payload_error(payload)
    return (None, error) if error else (payload, "")


def _computed_series(values: list[tuple[str, float]]) -> list[dict[str, Any]]:
    return [
        {"trade_date": _iso_date(date_value), "value": _round(value)}
        for date_value, value in values[-_SERIES_LIMIT:]
    ]


def _close_points(payload: Any) -> list[tuple[str, float]]:
    points: dict[str, float] = {}
    for row in _payload_items(payload):
        date_value = _row_date(row)
        close = _value(row, "close_qfq")
        if date_value and close is not None and close > 0:
            points[date_value] = close
    return sorted(points.items())


def _rolling_return(
    points: list[tuple[str, float]], window: int
) -> list[tuple[str, float]]:
    return [
        (points[index][0], points[index][1] / points[index - window][1] - 1)
        for index in range(window, len(points))
    ]


def _daily_returns(points: list[tuple[str, float]]) -> list[tuple[str, float]]:
    return [
        (points[index][0], points[index][1] / points[index - 1][1] - 1)
        for index in range(1, len(points))
    ]


def _rolling_stat(
    returns: list[tuple[str, float]], window: int, kind: str
) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    for end in range(window, len(returns) + 1):
        sample = [value for _date, value in returns[end - window : end]]
        deviation = statistics.stdev(sample) if len(sample) >= 2 else 0.0
        if kind == "std":
            result = deviation
        elif deviation > 0:
            result = statistics.fmean(sample) / deviation
        else:
            continue
        out.append((returns[end - 1][0], result))
    return out


def _rolling_beta(
    stock: list[tuple[str, float]], benchmark: list[tuple[str, float]], window: int
) -> list[tuple[str, float]]:
    stock_by_date = dict(_daily_returns(stock))
    benchmark_by_date = dict(_daily_returns(benchmark))
    aligned = [
        (date_value, stock_by_date[date_value], benchmark_by_date[date_value])
        for date_value in sorted(stock_by_date.keys() & benchmark_by_date.keys())
    ]
    out: list[tuple[str, float]] = []
    for end in range(window, len(aligned) + 1):
        sample = aligned[end - window : end]
        stocks = [item[1] for item in sample]
        indices = [item[2] for item in sample]
        variance = statistics.variance(indices)
        if variance <= 0:
            continue
        out.append((sample[-1][0], statistics.covariance(stocks, indices) / variance))
    return out


def _local_result(
    values: list[tuple[str, float]], note: str, *, flags: list[str] | None = None
) -> dict[str, Any]:
    series = _computed_series(values)
    return {
        "current": series[-1]["value"] if series else None,
        "series": series,
        "as_of": series[-1]["trade_date"] if series else None,
        "note": note,
        "flags": list(flags or []),
    }


def _local_values(
    payload: Any,
    ts_code: str,
    value_keys: tuple[str, ...],
    *,
    date_keys: tuple[str, ...] = ("trade_date", "end_date", "report_date", "ann_date"),
    max_date: str,
) -> list[tuple[str, float]]:
    by_date: dict[str, float] = {}
    for row in _payload_items(payload):
        row_code = str(row.get("ts_code") or "").upper()
        if row_code and row_code != ts_code:
            continue
        date_value = ""
        for key in date_keys:
            date_value = _compact_date(row.get(key))
            if date_value:
                break
        number = _value(row, *value_keys)
        if date_value and date_value <= max_date and number is not None:
            by_date[date_value] = number
    return sorted(by_date.items())


def _consensus_net_profit_values(
    payload: Any, ts_code: str, trade_date: str
) -> list[tuple[str, float]]:
    target_quarter = f"{trade_date[:4]}Q4"
    rows_by_date: dict[str, list[dict[str, Any]]] = {}
    for row in _payload_items(payload):
        row_code = str(row.get("ts_code") or "").upper()
        report_date = _compact_date(row.get("report_date"))
        if (
            row_code == ts_code
            and report_date
            and report_date <= trade_date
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
    return values


async def _local_fallback(
    item: dict[str, Any], ts_code: str, trade_date: str, cache: _RequestCache
) -> dict[str, Any]:
    factor_key = str(item["factor_key"])
    fallback = dict(item.get("local_fallback") or {})
    note = str(fallback.get("note") or "本地兜底口径未声明")
    end = datetime.strptime(trade_date, "%Y%m%d").replace(tzinfo=_TZ_SH).date()
    recent_start = (end - timedelta(days=60)).strftime("%Y%m%d")
    if factor_key in {"moneyflow_net", "margin_balance", "chip_winner_rate"}:
        endpoint, value_keys = {
            "moneyflow_net": (
                "/api/v1/tushare/raw/moneyflow",
                ("net_mf_amount", "net_amount"),
            ),
            "margin_balance": (
                "/api/v1/tushare/flow/margin-detail",
                ("rzye",),
            ),
            "chip_winner_rate": (
                "/api/v1/tushare/stock/cyq/perf",
                ("winner_rate",),
            ),
        }[factor_key]
        params: dict[str, Any] = {
            "ts_code": ts_code,
            "start_date": recent_start,
            "end_date": trade_date,
        }
        if factor_key != "moneyflow_net":
            params["limit"] = _SERIES_LIMIT
        payload, error = await _cached_local_payload(cache, endpoint, params)
        if error:
            return _local_unavailable_result(note, error)
        values = _local_values(
            payload,
            ts_code,
            value_keys,
            date_keys=("trade_date",),
            max_date=trade_date,
        )
        if not values:
            return _local_unavailable_result(note, "未取到有效样本", flags=["DATA_GAP"])
        return _local_result(values, note)
    if factor_key == "holder_number":
        payload, error = await _cached_local_payload(
            cache,
            "/api/v1/tushare/fina/holdernumber",
            {
                "ts_code": ts_code,
                "start_date": (end - timedelta(days=1500)).strftime("%Y%m%d"),
                "end_date": trade_date,
                "limit": _SERIES_LIMIT,
            },
        )
        if error:
            return _local_unavailable_result(note, error)
        values = _local_values(
            payload,
            ts_code,
            ("holder_num",),
            date_keys=("ann_date", "end_date"),
            max_date=trade_date,
        )
        if not values:
            return _local_unavailable_result(note, "未取到有效样本", flags=["DATA_GAP"])
        return _local_result(values, note)
    if factor_key == "analyst_consensus":
        payload, error = await _cached_local_payload(
            cache,
            "/api/v1/tushare/raw/report_rc",
            {
                "ts_code": ts_code,
                "start_date": f"{trade_date[:4]}0101",
                "end_date": trade_date,
            },
        )
        if error:
            return _local_unavailable_result(note, error)
        values = _consensus_net_profit_values(payload, ts_code, trade_date)
        if not values:
            return _local_unavailable_result(note, "未取到有效样本", flags=["DATA_GAP"])
        return _local_result(values, note)
    if factor_key == "pledge_ratio":
        payload, error = await _cached_local_payload(
            cache,
            "/api/v1/tushare/fina/pledge-stat",
            {"ts_code": ts_code, "limit": _SERIES_LIMIT},
        )
        if error:
            return _local_unavailable_result(note, error)
        values = _local_values(
            payload,
            ts_code,
            ("pledge_ratio",),
            date_keys=("end_date",),
            max_date=trade_date,
        )
        if not values:
            return _local_unavailable_result(note, "未取到有效样本", flags=["DATA_GAP"])
        return _local_result(values, note)
    if factor_key in {"earnings_to_price", "avg_turnover_21d"}:
        limit = 40 if factor_key == "avg_turnover_21d" else 12
        payload = await cache.get(
            "/api/v1/tushare/stock/daily-basic",
            {"ts_code": ts_code, "limit": limit},
        )
        rows = _sorted_rows(payload)
        if factor_key == "earnings_to_price":
            values = []
            for row in rows:
                pe = _value(row, "pe", "pe_ttm")
                if pe is not None and pe > 0 and _row_date(row):
                    values.append((_row_date(row), 1 / pe))
            return _local_result(values, note)
        turnover = [
            (_row_date(row), number)
            for row in rows
            if _row_date(row) and (number := _value(row, "turnover_rate")) is not None
        ]
        values = [
            (
                turnover[end - 1][0],
                statistics.fmean(value for _date, value in turnover[end - 21 : end]),
            )
            for end in range(21, len(turnover) + 1)
        ]
        return _local_result(values, note, flags=[] if values else ["DATA_GAP"])
    if factor_key in {"peg_252d", "yoy_net_profit"}:
        indicator = await cache.get(
            "/api/v1/tushare/fina/indicator", {"ts_code": ts_code, "limit": 10}
        )
        indicator_rows = _sorted_rows(indicator)
        growth_values = []
        for row in indicator_rows:
            growth = _value(
                row,
                "netprofit_yoy",
                "yoynetprofit",
                "yoy_net_profit",
                "q_netprofit_yoy",
                "profit_yoy",
            )
            if growth is not None and _row_date(row):
                growth_values.append((_row_date(row), growth))
        if factor_key == "yoy_net_profit":
            return _local_result(growth_values, note)
        daily = await cache.get(
            "/api/v1/tushare/stock/daily-basic",
            {"ts_code": ts_code, "limit": 1},
        )
        daily_rows = _sorted_rows(daily)
        pe = _value(daily_rows[-1], "pe", "pe_ttm") if daily_rows else None
        growth = growth_values[-1][1] if growth_values else None
        if pe is None or growth is None or growth == 0:
            return _local_result([], note, flags=["DATA_GAP"])
        # The report is the limiting input; a new PE must not make old growth
        # look as though it were published on the daily valuation date.
        date_value = growth_values[-1][0]
        return _local_result([(date_value, pe / growth)], note)
    if factor_key in {
        "return_63d",
        "return_252d",
        "return_std_21d",
        "sharpe_60d",
        "beta_250d_000300",
    }:
        stock_payload = await cache.get(
            "/api/v1/tushare/stock/quote/factor-pro",
            {"ts_code": ts_code, "limit": 320},
        )
        stock = _close_points(stock_payload)
        if factor_key == "return_63d":
            values = _rolling_return(stock, 63)
        elif factor_key == "return_252d":
            values = _rolling_return(stock, 252)
        elif factor_key == "return_std_21d":
            values = _rolling_stat(_daily_returns(stock), 21, "std")
        elif factor_key == "sharpe_60d":
            values = _rolling_stat(_daily_returns(stock), 60, "sharpe")
        else:
            index_payload = await cache.get(
                "/api/v1/tushare/index/quote/daily",
                {"ts_code": "000300.SH", "limit": 320},
            )
            benchmark = []
            for row in _payload_items(index_payload):
                date_value = _row_date(row)
                close = _value(row, "close")
                if date_value and close is not None and close > 0:
                    benchmark.append((date_value, close))
            values = _rolling_beta(stock, sorted(dict(benchmark).items()), 250)
        return _local_result(values, note, flags=[] if values else ["DATA_GAP"])
    if factor_key in {"rsi", "rsrs"}:
        payload = await cache.get(
            "/api/v1/tushare/stock/quote/factor",
            {"ts_code": ts_code, "limit": 12},
        )
        rows = _sorted_rows(payload)
        exact_keys = ("rsi_14", "rsi") if factor_key == "rsi" else ("rsrs",)
        values = []
        for row in rows:
            number = _value(row, *exact_keys)
            if number is not None and _row_date(row):
                values.append((_row_date(row), number))
        if not values:
            return _local_result(
                [],
                f"本地未接，需 Tushare；{note}",
                flags=["LOCAL_NOT_CONNECTED"],
            )
        return _local_result(values, note)
    return _local_result(
        [], f"本地未接，需 Tushare；{note}", flags=["LOCAL_NOT_CONNECTED"]
    )


def _candidate_as_of_dates(trade_date: str, spec: Mapping[str, Any]) -> list[str]:
    end = datetime.strptime(trade_date, "%Y%m%d").replace(tzinfo=_TZ_SH).date()
    if spec.get("rollback_fridays"):
        dates = [end.strftime("%Y%m%d")]
        days_since_friday = (end.weekday() - 4) % 7
        friday = end - timedelta(days=days_since_friday)
        if friday.strftime("%Y%m%d") != dates[0]:
            dates.append(friday.strftime("%Y%m%d"))
        for week in range(1, int(spec["rollback_fridays"])):
            dates.append((friday - timedelta(days=7 * week)).strftime("%Y%m%d"))
        return dates
    rollback = max(1, int(spec.get("rollback_days") or 1))
    return [
        (end - timedelta(days=offset)).strftime("%Y%m%d") for offset in range(rollback)
    ]


def _market_rows_from_payload(
    payload: Any,
    factor_key: str,
    spec: Mapping[str, Any],
    as_of: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in _payload_items(payload):
        ts_code = str(row.get("ts_code") or "").strip().upper()
        if not _is_a_share_ts_code(ts_code):
            continue
        number = _value(row, *tuple(spec["value_keys"]))
        date_value = ""
        for key in spec.get("date_keys") or ("trade_date",):
            date_value = _compact_date(row.get(key))
            if date_value:
                break
        if number is None or not date_value:
            continue
        rows.append(
            {
                "factor_name": factor_key,
                "ts_code": ts_code,
                "name": row.get("name") or row.get("stock_name") or "",
                "trade_date": date_value,
                "factor_value": number,
                "as_of": as_of,
            }
        )
    return rows


async def fetch_local_factor_market(
    factor_key: str,
    trade_date: str,
    fetcher: FactorFetcher,
) -> dict[str, Any]:
    """Build a market-wide local factor snapshot; never calls factor/value."""

    spec = _LOCAL_MARKET_SPECS.get(factor_key)
    if spec is None:
        raise LocalFactorUnavailable(f"未配置本地计算路径（{factor_key}）")
    if spec.get("unavailable"):
        raise LocalFactorUnavailable(str(spec["unavailable"]))

    last_error = ""
    for as_of in _candidate_as_of_dates(trade_date, spec):
        params: dict[str, Any] = {str(spec["date_param"]): as_of}
        if spec.get("limit"):
            params["limit"] = spec["limit"]
        try:
            payload = await fetcher(str(spec["path"]), params)
        except Exception as exc:  # noqa: BLE001 - surface the upstream reason
            last_error = str(exc) or type(exc).__name__
            continue
        error = _payload_error(payload)
        if error:
            last_error = error
            continue
        rows = _market_rows_from_payload(payload, factor_key, spec, as_of)
        if rows:
            return {
                "items": rows,
                "count": len(rows),
                "as_of": as_of,
                "note": f"本地计算自 {spec['path']}；无横截面分位",
            }
        last_error = f"{as_of} 无有效样本"
    raise LocalFactorUnavailable(last_error or "未取到有效样本")


async def _safe_fetch(
    fetcher: FactorFetcher, path: str, params: dict[str, Any]
) -> tuple[Any, str]:
    try:
        payload = await fetcher(path, params)
    except Exception as exc:  # noqa: BLE001 - fallback needs stable failure semantics
        return None, str(exc) or type(exc).__name__
    error = _payload_error(payload)
    return (None, error) if error else (payload, "")


def _target_factor_rows(
    payload: Any, factor_key: str, ts_code: str
) -> list[dict[str, Any]]:
    return [
        row
        for row in _payload_items(payload)
        if str(row.get("factor_name") or "").casefold() == factor_key.casefold()
        and str(row.get("ts_code") or "").upper() == ts_code
    ]


async def _primary_factor(
    item: dict[str, Any], ts_code: str, trade_date: str, fetcher: FactorFetcher
) -> tuple[dict[str, Any] | None, str]:
    factor_key = str(item["factor_key"])
    end = datetime.strptime(trade_date, "%Y%m%d").replace(tzinfo=_TZ_SH).date()
    start = (end - timedelta(days=80)).strftime("%Y%m%d")
    snapshot_call = _safe_fetch(
        fetcher,
        _FACTOR_VALUE_PATH,
        {"factor_name": factor_key, "trade_date": trade_date, "with_pct": True},
    )
    history_call = _safe_fetch(
        fetcher,
        _FACTOR_VALUE_PATH,
        {
            "ts_code": ts_code,
            "factor_name": factor_key,
            "start_date": start,
            "end_date": trade_date,
        },
    )
    (snapshot, snapshot_error), (history, history_error) = await asyncio.gather(
        snapshot_call, history_call
    )
    history_rows = _target_factor_rows(history, factor_key, ts_code) if history else []
    history_rows.sort(key=_row_date)
    target_rows = _target_factor_rows(snapshot, factor_key, ts_code) if snapshot else []
    if not target_rows and history_rows:
        latest_date = _row_date(history_rows[-1])
        if latest_date and latest_date != trade_date:
            snapshot, retry_error = await _safe_fetch(
                fetcher,
                _FACTOR_VALUE_PATH,
                {
                    "factor_name": factor_key,
                    "trade_date": latest_date,
                    "with_pct": True,
                },
            )
            target_rows = (
                _target_factor_rows(snapshot, factor_key, ts_code) if snapshot else []
            )
            snapshot_error = retry_error or snapshot_error
    row = max(target_rows, key=_row_date) if target_rows else None
    current = _value(row or {}, "factor_value")
    if row is None or current is None:
        reason = snapshot_error or "全市场快照中目标股票缺值"
        return None, reason
    series = _series_tail(history_rows)
    if not series:
        series = _series_tail([row])
    pct = _value(row, "pct_rank_market", "pct_rank")
    sample_size = (
        int(snapshot.get("count") or len(_payload_items(snapshot)))
        if isinstance(snapshot, dict)
        else len(_payload_items(snapshot))
    )
    as_of = _iso_date(
        (snapshot.get("as_of") if isinstance(snapshot, dict) else None)
        or _row_date(row)
    )
    return (
        {
            "current": _round(current),
            "pct_rank_market": _round(pct),
            "pct_rank_industry": None,
            "pct_rank_industry_note": "fin-data L1 当前仅返回市场分位",
            "series": series[-_SERIES_LIMIT:],
            "as_of": as_of,
            "market_sample_size": sample_size,
            "note": str(item.get("description") or ""),
            "flags": ["HISTORY_UNAVAILABLE"]
            if history_error and len(series) <= 1
            else [],
        },
        "",
    )


def _format_number(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{value:.6g}"


def _material_line(insight: Mapping[str, Any]) -> str:
    percentile = _finite(insight.get("pct_rank_market"))
    pct_text = (
        f"{percentile * 100:.0f}%({_percentile_band(percentile, _thresholds(None))})"
        if percentile is not None
        else "缺失"
    )
    note = str(insight.get("note") or "").replace("\n", " ")[:140]
    return (
        f"{insight['display_name']} {insight['ts_code']} "
        f"{_format_number(_finite(insight.get('current')))} | 市场分位 {pct_text} | "
        f"近{len(insight.get('series') or [])}期{insight.get('trend')} | "
        f"信号: {insight.get('signal')} | 结论: {insight.get('conclusion')} | "
        f"口径: {note} | source={insight.get('source')} as_of={insight.get('as_of') or 'N/A'}"
    )


async def _build_one(
    item: dict[str, Any],
    ts_code: str,
    trade_date: str,
    fetcher: FactorFetcher,
    local_cache: _RequestCache,
    threshold_overrides: Mapping[str, Mapping[str, float]] | None,
) -> dict[str, Any]:
    declared_source = str(item.get("source") or "").casefold()
    primary_error = ""
    degraded = False
    if declared_source == "local":
        try:
            evidence = await _local_fallback(item, ts_code, trade_date, local_cache)
        except Exception as exc:  # noqa: BLE001 - one failed factor must not hide peers
            evidence = {
                "current": None,
                "series": [],
                "as_of": None,
                "note": str((item.get("local_fallback") or {}).get("note") or ""),
                "flags": ["LOCAL_SOURCE_FAILED"],
                "local_error": local_unavailable_message(
                    str(exc) or type(exc).__name__
                ),
            }
        source = "local" if evidence.get("current") is not None else "unavailable"
        source_status = "primary" if source == "local" else "gap"
        evidence.update(
            {
                "pct_rank_market": None,
                "pct_rank_market_note": "fin-data 本地端点未返回横截面分位；仅展示原始值",
                "pct_rank_industry": None,
                "pct_rank_industry_note": "fin-data 本地端点未返回行业分位；仅展示原始值",
            }
        )
    else:
        primary, primary_error = await _primary_factor(
            item, ts_code, trade_date, fetcher
        )
        degraded = primary is None
        if primary is not None:
            evidence = primary
            source = "tushare"
            source_status = "primary"
        else:
            try:
                evidence = await _local_fallback(item, ts_code, trade_date, local_cache)
            except Exception as exc:  # noqa: BLE001 - stable per-factor failure
                evidence = {
                    "current": None,
                    "series": [],
                    "as_of": None,
                    "note": str((item.get("local_fallback") or {}).get("note") or ""),
                    "flags": ["LOCAL_FALLBACK_FAILED"],
                    "local_error": str(exc) or type(exc).__name__,
                }
            source = "local" if evidence.get("current") is not None else "unavailable"
            source_status = "fallback" if source == "local" else "gap"
            evidence.update(
                {
                    "pct_rank_market": None,
                    "pct_rank_market_note": "本地兜底未计算横截面分位；仅展示原始值",
                    "pct_rank_industry": None,
                    "pct_rank_industry_note": "本地兜底未计算行业分位；仅展示原始值",
                    "primary_error": primary_error,
                }
            )
    current = _finite(evidence.get("current"))
    percentile = _finite(evidence.get("pct_rank_market"))
    signal, conclusion = interpret_signal(
        str(item["factor_key"]),
        current,
        percentile,
        source=source,
        threshold_overrides=threshold_overrides,
    )
    basis = f"值={_format_number(current)}；市场分位="
    basis += f"{percentile * 100:.0f}%" if percentile is not None else "缺失"
    result = {
        "factor_key": str(item["factor_key"]),
        "display_name": str(item["display_name"]),
        "category": str(item["category"]),
        "factor_type": str(item["factor_type"]),
        "ts_code": ts_code,
        "current": _round(current),
        "pct_rank_market": _round(percentile),
        "pct_rank_market_note": evidence.get("pct_rank_market_note"),
        "pct_rank_industry": _round(evidence.get("pct_rank_industry")),
        "pct_rank_industry_note": evidence.get("pct_rank_industry_note"),
        "series": list(evidence.get("series") or [])[-_SERIES_LIMIT:],
        "trend": _trend(list(evidence.get("series") or [])),
        "signal": signal,
        "conclusion": conclusion,
        "basis": basis,
        "source": source,
        "source_status": source_status,
        "degraded": degraded,
        "as_of": evidence.get("as_of"),
        "note": evidence.get("note"),
        "flags": list(evidence.get("flags") or []),
    }
    if evidence.get("market_sample_size") is not None:
        result["market_sample_size"] = evidence["market_sample_size"]
    if evidence.get("local_error"):
        result["local_error"] = evidence["local_error"]
    if degraded:
        result["fallback"] = {
            "from": "tushare",
            "reason": primary_error,
            "local_error": evidence.get("local_error"),
            "same_metric_not_same_method": True,
        }
    return result


async def build_factor_insight(
    ts_code: str,
    factors: list[Any],
    *,
    fetcher: FactorFetcher | None = None,
    trade_date: str | None = None,
    threshold_overrides: Mapping[str, Mapping[str, float]] | None = None,
) -> dict[str, Any]:
    """Build bounded factor evidence; raw upstream tables never cross this API."""

    canonical_code = _normalise_ts_code(ts_code)
    resolved = resolve_factor_requests(factors)
    requested_date = _compact_date(trade_date) if trade_date else ""
    if trade_date and len(requested_date) != 8:
        raise ValueError("trade_date 必须是 YYYYMMDD")
    requested_date = requested_date or datetime.now(_TZ_SH).strftime("%Y%m%d")
    active_fetcher = fetcher or _fetch_fin_data
    local_cache = _RequestCache(active_fetcher)
    results = await asyncio.gather(
        *(
            _build_one(
                item,
                canonical_code,
                requested_date,
                active_fetcher,
                local_cache,
                threshold_overrides,
            )
            for item in resolved
        )
    )
    grouped: dict[str, list[str]] = {}
    gaps: list[dict[str, str]] = []
    for insight in results:
        group_name = _SUMMARY_GROUP.get(insight["category"], insight["category"])
        grouped.setdefault(group_name, []).append(
            f"{insight['display_name']}：{insight['signal']}"
        )
        if insight["source"] == "unavailable":
            gaps.append(
                {
                    "factor_key": insight["factor_key"],
                    "display_name": insight["display_name"],
                    "reason": str(
                        insight.get("local_error")
                        or insight.get("note")
                        or "本地未接，需 Tushare"
                    ),
                }
            )
    return {
        "schema": "factor_insight/v1",
        "ts_code": canonical_code,
        "requested_trade_date": _iso_date(requested_date),
        "factor_count": len(results),
        "max_factors": MAX_FACTORS_PER_INSIGHT,
        "data_policy": "全市场响应仅在程序内选取目标股票；未向 Agent 返回原始长表；序列最多10期。",
        "group_summary": grouped,
        "material_text": "\n".join(_material_line(insight) for insight in results),
        "insights": results,
        "gaps": gaps,
    }


__all__ = [
    "DEFAULT_THRESHOLDS",
    "LocalFactorUnavailable",
    "build_factor_insight",
    "fetch_local_factor_market",
    "interpret_signal",
    "local_unavailable_message",
]
