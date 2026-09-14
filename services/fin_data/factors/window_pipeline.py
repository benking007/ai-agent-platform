"""窗口因子预热计算与查询接线（读落盘，不回退空数组）。"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

from core._timeutil import BJ_TZ
from factors.derived_factors import MAX_PREV_SESSIONS, recent_open_trade_dates
from factors.local_factors import is_a_share_ts_code
from factors.pro_tech_factors import fetch_pro_dataset
from factors.window_factor_store import (
    WINDOW_BAR_FETCH_FIELDS,
    bars_exist,
    lean_bar_from_pro_row,
    read_bars,
    read_values,
    values_exist,
    write_bars,
    write_values,
)
from factors.window_factors import (
    WINDOW_FACTOR_KEYS,
    algo_version,
    compute_all_window_factors,
)

DEFAULT_LOOKBACK = 320


class WarmWindowError(RuntimeError):
    """预热失败；带结构化 payload，供 CLI 非零退出。"""

    def __init__(self, code: str, message: str, payload: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.payload = dict(payload or {})


def _factor_error(code: str, message: str, *, status_code: int = 503) -> NoReturn:
    from factors.service import FactorError

    raise FactorError(code, message, status_code=status_code)


def _compact_date(value: Any) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


def _parse_ymd(compact: str) -> date:
    return date.fromisoformat(f"{compact[:4]}-{compact[4:6]}-{compact[6:]}")


def _shift_days(compact: str, days: int) -> str:
    return (_parse_ymd(compact) - timedelta(days=days)).strftime("%Y%m%d")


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


def _counting_call(
    call_fn: Callable[..., Any], counter: dict[str, int]
) -> Callable[..., Any]:
    def wrapped(api_name: str, **kwargs: Any) -> Any:
        counter["upstream_calls"] = counter.get("upstream_calls", 0) + 1
        return call_fn(api_name, **kwargs)

    return wrapped


def lookback_sessions(
    call_fn: Callable[..., Any], target: str, lookback: int
) -> list[str]:
    """目标日及之前共 lookback 个开市日（升序，含目标日）。"""

    if lookback <= 0:
        raise WarmWindowError(
            "invalid_parameters",
            "lookback 必须为正整数",
            {"lookback": lookback},
        )
    calendar_days = max(lookback * 2 + 40, 16)
    start = _shift_days(target, calendar_days)
    payload = call_fn(
        "trade_cal",
        exchange="SSE",
        start_date=start,
        end_date=target,
        is_open=1,
        fields="cal_date,is_open",
    )
    dates = {
        _compact_date(row.get("cal_date"))
        for row in _records(payload)
        if str(row.get("is_open", "1")) in {"1", "True", "true"}
    }
    ordered = sorted(item for item in dates if item and item <= target)
    if target not in ordered:
        raise WarmWindowError(
            "not_a_trading_day",
            f"{target} 不是开市日，无法预热窗口因子",
            {"date": target},
        )
    if len(ordered) < lookback:
        raise WarmWindowError(
            "lookback_short",
            f"交易日历在 {target} 及之前不足 {lookback} 个开市日（实际 {len(ordered)}）",
            {"date": target, "lookback": lookback, "available": len(ordered)},
        )
    return ordered[-lookback:]


def _extract_day_bars(
    rows: list[dict[str, Any]], session: str
) -> dict[str, dict[str, Any]]:
    items: dict[str, dict[str, Any]] = {}
    for row in rows:
        ts_code = str(row.get("ts_code") or "").strip().upper()
        if not is_a_share_ts_code(ts_code):
            continue
        compact = _compact_date(row.get("trade_date"))
        if compact != session:
            continue
        items[ts_code] = lean_bar_from_pro_row(row, session)
    return items


def ensure_session_bars(
    call_fn: Callable[..., Any],
    session: str,
    *,
    root: str | Path | None,
    force: bool,
) -> tuple[dict[str, Any], bool]:
    """确保某日瘦 bar 存在。返回 (payload, fetched)。"""

    if bars_exist(session, root) and not force:
        payload = read_bars(session, root)
        assert payload is not None
        return payload, False
    rows = fetch_pro_dataset(
        call_fn,
        ts_codes=[],
        trade_date=session,
        start_date=None,
        end_date=None,
        fields=WINDOW_BAR_FETCH_FIELDS,
    )
    items = _extract_day_bars(rows, session)
    payload = write_bars(session, items, root=root)
    return payload, True


def compute_values_for_date(
    sessions: list[str],
    target: str,
    *,
    root: str | Path | None,
) -> dict[str, Any]:
    by_code: dict[str, list[dict[str, Any]]] = {}
    for session in sessions:
        payload = read_bars(session, root)
        if payload is None:
            raise WarmWindowError(
                "bars_missing",
                f"瘦 bar 缺失：{session}",
                {"date": session},
            )
        raw_items = payload.get("items") or {}
        if not isinstance(raw_items, dict):
            raise WarmWindowError(
                "bars_invalid",
                f"瘦 bar 文件 items 必须是对象：{session}",
                {"date": session},
            )
        for ts_code, bar in raw_items.items():
            if not isinstance(bar, dict):
                continue
            by_code.setdefault(str(ts_code).upper(), []).append(bar)

    items: dict[str, dict[str, Any]] = {}
    missing = 0
    for ts_code, bars in by_code.items():
        bars.sort(key=lambda row: str(row.get("trade_date") or ""))
        computed = compute_all_window_factors(bars)
        items[ts_code] = computed
        missing += sum(1 for value in computed.values() if value is None)
    return write_values(target, items, root=root, missing_count=missing)


def warm_window_factors(
    *,
    trade_date: str,
    lookback: int = DEFAULT_LOOKBACK,
    bootstrap: bool = False,
    force: bool = False,
    root: str | Path | None = None,
    call_fn: Callable[..., Any] | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """预热目标日：补齐回看窗口瘦 bar，再算全市场 6 因子并落盘。

    ``--date`` 决定目标日，不写死今天。``lookback`` 个开市日含目标日。
    缺 bar 且缺口达到整个 lookback、又未 ``--bootstrap`` 时拒绝，避免误跑 320 日全量。
    已有文件且未 ``--force`` 时跳过，保证幂等。
    """

    started = time.monotonic()
    clock = now_fn or (lambda: datetime.now(BJ_TZ))
    _ = clock()
    target = _compact_date(trade_date)
    if len(target) != 8:
        raise WarmWindowError(
            "invalid_date",
            "date 必须为 YYYYMMDD",
            {"date": trade_date},
        )
    if call_fn is None:
        import clients.tushare_client_pool as _pool

        call_fn = _pool.call

    counter: dict[str, int] = {"upstream_calls": 0}
    counted = _counting_call(call_fn, counter)
    sessions = lookback_sessions(counted, target, lookback)
    missing_bars = [
        session for session in sessions if force or not bars_exist(session, root)
    ]
    if not bootstrap and lookback > 1 and len(missing_bars) >= lookback:
        raise WarmWindowError(
            "bootstrap_required",
            (
                f"回看窗口 {lookback} 日瘦 bar 全部缺失，拒绝自动全量拉取；"
                "首次或缺口填补请加 --bootstrap"
            ),
            {
                "date": target,
                "lookback": lookback,
                "missing_bar_days": len(missing_bars),
            },
        )

    bars_fetched = 0
    bars_skipped = 0
    for session in sessions:
        _payload, fetched = ensure_session_bars(
            counted, session, root=root, force=force
        )
        if fetched:
            bars_fetched += 1
        else:
            bars_skipped += 1

    values_written = False
    if force or not values_exist(target, root):
        value_payload = compute_values_for_date(sessions, target, root=root)
        values_written = True
    else:
        existing = read_values(target, root)
        value_payload = existing or {}

    elapsed_ms = int((time.monotonic() - started) * 1000)
    return {
        "ok": True,
        "date": target,
        "algo_version": algo_version,
        "lookback": lookback,
        "sessions": sessions,
        "row_count": int(value_payload.get("row_count") or 0),
        "missing_count": int(value_payload.get("missing_count") or 0),
        "bar_days": len(sessions),
        "bars_fetched": bars_fetched,
        "bars_skipped": bars_skipped,
        "values_written": values_written,
        "upstream_calls": counter["upstream_calls"],
        "elapsed_ms": elapsed_ms,
        "idempotent": not values_written and bars_fetched == 0,
        "generated_at": value_payload.get("generated_at"),
    }


def resolve_preheated_date(
    call_fn: Callable[..., Any],
    as_of: str,
    *,
    root: str | Path | None = None,
) -> str:
    """最近已预热日；回探最多 2 个交易日（含 as_of 当天共 3 个候选）。"""

    candidates = recent_open_trade_dates(call_fn, as_of, 1 + MAX_PREV_SESSIONS)
    if not candidates:
        _factor_error(
            "window_factor_unavailable",
            f"无法解析最近交易日（trade_cal 在 {as_of} 及之前为空）",
        )
    probed: list[str] = []
    for session in candidates:
        probed.append(session)
        if values_exist(session, root):
            return session
    _factor_error(
        "window_factor_unavailable",
        f"最近交易日无窗口因子预热结果（已探测: {', '.join(probed)}）",
    )


def _value_rows(
    factor_name: str,
    payload: dict[str, Any],
    *,
    wanted: set[str] | None,
) -> list[dict[str, Any]]:
    trade_date = str(payload.get("date") or "")
    raw_items = payload.get("items") or {}
    if not isinstance(raw_items, dict):
        _factor_error("window_factor_unavailable", "窗口因子结果文件格式无效")
    rows: list[dict[str, Any]] = []
    for ts_code, values in raw_items.items():
        code = str(ts_code).strip().upper()
        if wanted is not None and code not in wanted:
            continue
        if not isinstance(values, dict):
            continue
        rows.append(
            {
                "factor_name": factor_name,
                "ts_code": code,
                "trade_date": trade_date,
                "factor_value": values.get(factor_name),
            }
        )
    rows.sort(key=lambda row: (row["trade_date"], row["ts_code"]))
    return rows


def compute_window_values(
    factor_name: str,
    *,
    call_fn: Callable[..., Any],
    ts_codes: list[str] | None = None,
    trade_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    now: datetime | None = None,
    root: str | Path | None = None,
) -> list[dict[str, Any]]:
    """从预热结果文件读一个窗口因子，返回 /factor/value 长表行。"""

    if factor_name not in WINDOW_FACTOR_KEYS:
        _factor_error(
            "unknown_factor",
            f"不是可查询的窗口因子：{factor_name}",
            status_code=404,
        )
    codes = [code.strip().upper() for code in (ts_codes or []) if code and code.strip()]
    if not codes and (start_date or end_date) and not trade_date:
        _factor_error(
            "invalid_parameters",
            "窗口因子全市场查询仅支持 trade_date，不支持 start_date/end_date 区间",
            status_code=400,
        )
    if not codes and not trade_date and not start_date and not end_date:
        _factor_error(
            "invalid_parameters",
            "窗口因子全市场查询必须提供 trade_date",
            status_code=400,
        )
    clock = now or datetime.now(BJ_TZ)
    defaulting = bool(codes) and not trade_date and not start_date and not end_date
    if trade_date:
        session = trade_date
    elif defaulting:
        session = resolve_preheated_date(call_fn, clock.strftime("%Y%m%d"), root=root)
    else:
        session = end_date or start_date or clock.strftime("%Y%m%d")

    payload = read_values(session, root)
    if payload is None:
        _factor_error(
            "window_factor_unavailable",
            f"窗口因子 {session} 尚未预热（结果文件缺失）",
        )
    wanted = set(codes) if codes else None
    rows = _value_rows(factor_name, payload, wanted=wanted)
    if defaulting and not rows:
        _factor_error(
            "window_factor_unavailable",
            f"{factor_name} 在最近已预热日 {session} 无该股读数",
        )
    return rows


__all__ = [
    "DEFAULT_LOOKBACK",
    "WarmWindowError",
    "compute_window_values",
    "lookback_sessions",
    "resolve_preheated_date",
    "warm_window_factors",
]
