"""窗口因子预热计算与查询接线（读落盘，不回退空数组）。"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

import numpy as np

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
from factors.window_factors import WINDOW_FACTOR_KEYS, algo_version
from factors.window_factors_vector import (
    compute_window_factors_from_arrays,
    extract_bar_fields,
    matrix_to_items,
)

DEFAULT_LOOKBACK = 320
# a_stock_basic 在册 A 股大约 5000+。低于这个数视为清单残缺，不用它当过滤白名单，
# 退回「目标日有 bar + 现行代码」的在册口径，避免半张清单把全市场滤空。
MIN_LISTED_UNIVERSE = 4000
# 全市场 stk_factor_pro 一个开市日大约 5000 行。低于这个数视为上游空/残缺，
# 不落盘，留给下一次预热重拉。可用 FIN_DATA_WINDOW_MIN_BAR_ROWS 覆盖。
DEFAULT_MIN_BAR_ROWS = 4000
MIN_BAR_ROWS_ENV = "FIN_DATA_WINDOW_MIN_BAR_ROWS"
_PANEL_GROW = 4096
_PANEL_FIELDS = (
    "close",
    "high",
    "low",
    "vol",
    "rsi",
    "macd",
    "dif",
    "dea",
    "obv",
    "vr",
)


@dataclass
class WindowBarPanel:
    """全市场瘦 bar 矩阵：行=股票，列=session（升序）。"""

    codes: list[str]
    sessions: list[str]
    present: np.ndarray
    fields: dict[str, np.ndarray]
    price_bases: list[str] | None = None

    @property
    def n_stocks(self) -> int:
        return len(self.codes)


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


def list_open_sessions(call_fn: Callable[..., Any], start: str, end: str) -> list[str]:
    """闭区间 [start, end] 内的开市日（升序）。"""

    payload = call_fn(
        "trade_cal",
        exchange="SSE",
        start_date=start,
        end_date=end,
        is_open=1,
        fields="cal_date,is_open",
    )
    dates = {
        _compact_date(row.get("cal_date"))
        for row in _records(payload)
        if str(row.get("is_open", "1")) in {"1", "True", "true"}
    }
    return sorted(item for item in dates if item and start <= item <= end)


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
    ordered = list_open_sessions(call_fn, start, target)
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


def load_listed_a_share_codes(
    *,
    db_path: str | None = None,
    min_count: int = MIN_LISTED_UNIVERSE,
) -> set[str] | None:
    """读 a_stock_basic 里 list_status=L 的现行 A 股代码。

    读不到、表空、或行数低于 ``min_count`` 时返回 None：调用方退回
    「目标日当天有 bar + ``is_a_share_ts_code``」的等价在册口径。
    """

    try:
        from core.db_connection import get_connection
    except Exception:
        return None
    conn = None
    try:
        conn = get_connection(db_path)
        cur = conn.cursor()
        cur.execute(
            "SELECT ts_code FROM a_stock_basic "
            "WHERE list_status = %s OR list_status IS NULL",
            ("L",),
        )
        codes: set[str] = set()
        for row in cur.fetchall():
            raw = row["ts_code"] if isinstance(row, dict) else row[0]
            code = str(raw or "").strip().upper()
            if is_a_share_ts_code(code):
                codes.add(code)
    except Exception:
        return None
    finally:
        if conn is not None:
            conn.close()
    if len(codes) < min_count:
        return None
    return codes


def configured_min_bar_rows() -> int:
    raw = (os.environ.get(MIN_BAR_ROWS_ENV) or "").strip()
    if not raw:
        return DEFAULT_MIN_BAR_ROWS
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_MIN_BAR_ROWS


def _positive(value: Any) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if number <= 0 or number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _stored_bar_count(payload: dict[str, Any] | None) -> int:
    if not payload:
        return 0
    raw = payload.get("row_count")
    if raw is not None:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    items = payload.get("items") or {}
    return len(items) if isinstance(items, dict) else 0


def _bar_self_adjusted(bar: dict[str, Any]) -> bool:
    return (
        _positive(bar.get("adj_factor")) is not None
        and _positive(bar.get("close")) is not None
        and bar.get("high") is not None
        and bar.get("low") is not None
    )


def _bars_usable(
    payload: dict[str, Any] | None,
    floor: int,
    *,
    refresh_basis: bool,
) -> bool:
    if payload is None or _stored_bar_count(payload) < floor:
        return False
    if refresh_basis and payload.get("price_basis") != "raw_x_adj":
        return False
    return True


def _session_basis(payload: dict[str, Any]) -> str:
    basis = str(payload.get("price_basis") or "")
    if basis in {"raw_x_adj", "qfq_legacy", "mixed"}:
        return basis
    return "qfq_legacy"


def _fetch_adj_factors(
    call_fn: Callable[..., Any], session: str
) -> dict[str, float]:
    payload = call_fn(
        "adj_factor",
        trade_date=session,
        fields="ts_code,trade_date,adj_factor",
    )
    factors: dict[str, float] = {}
    for row in _records(payload):
        code = str(row.get("ts_code") or "").strip().upper()
        if not is_a_share_ts_code(code):
            continue
        compact = _compact_date(row.get("trade_date"))
        if compact and compact != session:
            continue
        number = _positive(row.get("adj_factor"))
        if number is not None:
            factors[code] = number
    return factors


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
    min_bar_rows: int | None = None,
    refresh_basis: bool = False,
) -> tuple[dict[str, Any], bool]:
    """确保某日瘦 bar 达到行数阈值，并且带上不复权价与复权因子。

    文件已经存在但行数不够时重拉。低于阈值不写文件（已有残缺文件保持原样），
    抛 ``bars_incomplete`` 留给下一次预热重试。``refresh_basis`` 时，还没标成
    ``raw_x_adj`` 的旧 qfq 文件也重拉。返回 (payload, fetched)。
    """

    floor = (
        configured_min_bar_rows()
        if min_bar_rows is None
        else max(0, int(min_bar_rows))
    )
    existing = read_bars(session, root) if bars_exist(session, root) else None
    if _bars_usable(existing, floor, refresh_basis=refresh_basis):
        return {}, False
    rows = fetch_pro_dataset(
        call_fn,
        ts_codes=[],
        trade_date=session,
        start_date=None,
        end_date=None,
        fields=WINDOW_BAR_FETCH_FIELDS,
    )
    items = _extract_day_bars(rows, session)
    adj_map = _fetch_adj_factors(call_fn, session)
    adjustable = 0
    for code, bar in items.items():
        factor = adj_map.get(code)
        if factor is not None:
            bar["adj_factor"] = factor
        if _bar_self_adjusted(bar):
            adjustable += 1
    if floor > 0 and (len(items) < floor or adjustable < floor):
        raise WarmWindowError(
            "bars_incomplete",
            (
                f"{session} 瘦 bar 不完整（股票 {len(items)}，"
                f"可自行复权 {adjustable}，阈值 {floor}），拒绝写入并待重试"
            ),
            {
                "date": session,
                "row_count": len(items),
                "adj_count": adjustable,
                "min_bar_rows": floor,
                "retry": True,
            },
        )
    payload = write_bars(session, items, root=root, price_basis="raw_x_adj")
    return payload, True


def _missing_bar_sessions(sessions: list[str], root: str | Path | None) -> list[str]:
    return [session for session in sessions if not bars_exist(session, root)]


def _raise_if_bootstrap_required(
    missing_bars: list[str],
    *,
    bootstrap: bool,
    lookback: int,
    extra: dict[str, Any],
) -> None:
    if not bootstrap and lookback > 1 and len(missing_bars) >= lookback:
        raise WarmWindowError(
            "bootstrap_required",
            (
                f"回看窗口 {lookback} 日瘦 bar 全部缺失，拒绝自动全量拉取；"
                "首次或缺口填补请加 --bootstrap"
            ),
            {**extra, "lookback": lookback, "missing_bar_days": len(missing_bars)},
        )


def fill_session_bars(
    call_fn: Callable[..., Any],
    sessions: list[str],
    *,
    root: str | Path | None,
    bootstrap: bool,
    lookback: int,
    extra: dict[str, Any],
    min_bar_rows: int | None = None,
    refresh_basis: bool = False,
) -> tuple[int, int]:
    """按实际存在性补齐瘦 bar；``force`` 不参与判定。

    行数不够的已有文件会重拉，但不算进「整窗缺失」——那条只拦第一次全量拉取。
    """

    _raise_if_bootstrap_required(
        _missing_bar_sessions(sessions, root),
        bootstrap=bootstrap,
        lookback=lookback,
        extra=extra,
    )
    fetched = 0
    skipped = 0
    for session in sessions:
        _payload, was_fetched = ensure_session_bars(
            call_fn,
            session,
            root=root,
            min_bar_rows=min_bar_rows,
            refresh_basis=refresh_basis,
        )
        if was_fetched:
            fetched += 1
        else:
            skipped += 1
    return fetched, skipped


def _empty_panel_arrays(n_stocks: int, n_sessions: int) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    present = np.zeros((n_stocks, n_sessions), dtype=bool)
    fields = {
        name: np.full((n_stocks, n_sessions), np.nan, dtype=np.float64)
        for name in _PANEL_FIELDS
    }
    return present, fields


def _grow_panel(
    present: np.ndarray,
    fields: dict[str, np.ndarray],
    new_rows: int,
) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    extra = new_rows - present.shape[0]
    if extra <= 0:
        return present, fields
    present = np.concatenate(
        [present, np.zeros((extra, present.shape[1]), dtype=bool)], axis=0
    )
    grown: dict[str, np.ndarray] = {}
    for name, arr in fields.items():
        grown[name] = np.concatenate(
            [arr, np.full((extra, arr.shape[1]), np.nan, dtype=np.float64)],
            axis=0,
        )
    return present, grown


def load_bars_matrix(
    sessions: list[str],
    *,
    root: str | Path | None,
) -> WindowBarPanel:
    """一次性把窗口瘦 bar 载入 numpy 矩阵；每个 session 文件只读一次。"""

    n_sessions = len(sessions)
    codes: list[str] = []
    code_index: dict[str, int] = {}
    capacity = _PANEL_GROW
    present, fields = _empty_panel_arrays(capacity, n_sessions)
    price_bases: list[str] = []

    for pos, session in enumerate(sessions):
        payload = read_bars(session, root)
        if payload is None:
            raise WarmWindowError(
                "bars_missing",
                f"瘦 bar 缺失：{session}",
                {"date": session},
            )
        price_bases.append(_session_basis(payload))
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
            code = str(ts_code).upper()
            row = code_index.get(code)
            if row is None:
                row = len(codes)
                if row >= capacity:
                    capacity = max(capacity + _PANEL_GROW, row + 1)
                    present, fields = _grow_panel(present, fields, capacity)
                code_index[code] = row
                codes.append(code)
            present[row, pos] = True
            (
                fields["close"][row, pos],
                fields["high"][row, pos],
                fields["low"][row, pos],
                fields["vol"][row, pos],
                fields["rsi"][row, pos],
                fields["macd"][row, pos],
                fields["dif"][row, pos],
                fields["dea"][row, pos],
                fields["obv"][row, pos],
                fields["vr"][row, pos],
            ) = extract_bar_fields(bar)
        del payload

    n_stocks = len(codes)
    present = present[:n_stocks]
    trimmed = {name: arr[:n_stocks] for name, arr in fields.items()}
    return WindowBarPanel(
        codes=codes,
        sessions=list(sessions),
        present=present,
        fields=trimmed,
        price_bases=price_bases,
    )


def _eligible_on_target(
    codes: list[str],
    target_present: np.ndarray,
    listed_codes: set[str] | None,
) -> np.ndarray:
    """目标日当天有 bar，且是现行 A 股；给了在册清单时再与清单求交。

    回看窗里只在更早日期出现过的代码（停牌、退市、已换代码）不输出。
    北交所旧码 83/87/43 即使当天还有残留 bar，也不再视为在册。
    """

    eligible = np.asarray(target_present, dtype=bool).copy()
    for index, code in enumerate(codes):
        if not bool(eligible[index]):
            continue
        if not is_a_share_ts_code(code):
            eligible[index] = False
            continue
        if listed_codes is not None and code not in listed_codes:
            eligible[index] = False
    return eligible


def write_values_from_panel(
    target: str,
    window_lo: int,
    window_hi: int,
    panel: WindowBarPanel,
    *,
    root: str | Path | None,
    listed_codes: set[str] | None = None,
) -> dict[str, Any]:
    """按 session 下标切片，向量化算一日因子并落盘；调用方应丢弃返回的 items。

    只写出目标日（切片最后一列）当天有 bar 的在册代码。窗口内更早的 bar
    只参与计算，不再单独构成一行。
    """

    lo = max(int(window_lo), 0)
    hi = min(int(window_hi), panel.present.shape[1] - 1) if panel.present.size else -1
    if hi < lo or panel.n_stocks == 0 or panel.present.shape[1] == 0:
        payload = write_values(target, {}, root=root, missing_count=0)
        return payload

    present = panel.present[:, lo : hi + 1]
    arrays = {name: arr[:, lo : hi + 1] for name, arr in panel.fields.items()}
    matrix = compute_window_factors_from_arrays(present=present, **arrays)
    eligible = _eligible_on_target(panel.codes, present[:, -1], listed_codes)
    items, missing = matrix_to_items(panel.codes, eligible, matrix)
    target_bar_count = int(
        sum(
            1
            for index, code in enumerate(panel.codes)
            if bool(present[index, -1]) and is_a_share_ts_code(code)
        )
    )
    bases = list(panel.price_bases or [])
    window_bases = bases[lo : hi + 1] if bases else []
    if window_bases and set(window_bases) == {"raw_x_adj"}:
        price_basis = "raw_x_adj"
    elif window_bases and set(window_bases) <= {"qfq_legacy"}:
        price_basis = "qfq_legacy"
    elif window_bases:
        price_basis = "mixed"
    else:
        price_basis = None
    coverage = (len(items) / target_bar_count) if target_bar_count else None
    payload = write_values(
        target,
        items,
        root=root,
        missing_count=missing,
        extra={
            "target_bar_count": target_bar_count,
            "coverage": coverage,
            "price_basis": price_basis,
        },
    )
    items.clear()
    return payload


def compute_values_for_date(
    sessions: list[str],
    target: str,
    *,
    root: str | Path | None,
    listed_codes: set[str] | None = None,
) -> dict[str, Any]:
    panel = load_bars_matrix(sessions, root=root)
    return write_values_from_panel(
        target,
        0,
        len(sessions) - 1,
        panel,
        root=root,
        listed_codes=listed_codes,
    )


def _default_call_fn() -> Callable[..., Any]:
    import clients.tushare_client_pool as _pool

    return _pool.call


def _calendar_span_start(start: str, end: str, lookback: int) -> str:
    span_days = max((_parse_ymd(end) - _parse_ymd(start)).days, 0)
    calendar_days = max(lookback * 2 + 40, 16) + span_days
    return _shift_days(start, calendar_days)


def warm_window_factors(
    *,
    trade_date: str,
    lookback: int = DEFAULT_LOOKBACK,
    bootstrap: bool = False,
    force: bool = False,
    root: str | Path | None = None,
    call_fn: Callable[..., Any] | None = None,
    now_fn: Callable[[], datetime] | None = None,
    listed_codes: set[str] | None = None,
    min_bar_rows: int | None = None,
    refresh_basis: bool = False,
) -> dict[str, Any]:
    """预热目标日：补齐回看窗口瘦 bar，再算全市场 6 因子并落盘。

    ``--date`` 决定目标日，不写死今天。``lookback`` 个开市日含目标日。
    缺 bar 且缺口达到整个 lookback、又未 ``--bootstrap`` 时拒绝，避免误跑 320 日全量。
    ``--force`` 只重算 values，不把已有 bar 当成缺失、不重拉已有 bar。
    已有 values 且未 ``--force`` 时跳过，保证幂等。
    ``listed_codes`` 为 a_stock_basic 在册代码；None 时只用目标日 bar + 现行代码。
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
    counted_fn = call_fn or _default_call_fn()
    counter: dict[str, int] = {"upstream_calls": 0}
    counted = _counting_call(counted_fn, counter)

    t_cal = time.monotonic()
    sessions = lookback_sessions(counted, target, lookback)
    calendar_ms = int((time.monotonic() - t_cal) * 1000)

    t_bars = time.monotonic()
    bars_fetched, bars_skipped = fill_session_bars(
        counted,
        sessions,
        root=root,
        bootstrap=bootstrap,
        lookback=lookback,
        extra={"date": target},
        min_bar_rows=min_bar_rows,
        refresh_basis=refresh_basis,
    )
    bars_ms = int((time.monotonic() - t_bars) * 1000)

    t_compute = time.monotonic()
    values_written = False
    if force or not values_exist(target, root):
        value_payload = compute_values_for_date(
            sessions, target, root=root, listed_codes=listed_codes
        )
        values_written = True
    else:
        existing = read_values(target, root)
        value_payload = existing or {}
    compute_ms = int((time.monotonic() - t_compute) * 1000)

    elapsed_ms = int((time.monotonic() - started) * 1000)
    return {
        "ok": True,
        "mode": "single",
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
        "listed_universe": None if listed_codes is None else len(listed_codes),
        "coverage": value_payload.get("coverage"),
        "price_basis": value_payload.get("price_basis"),
        "target_bar_count": value_payload.get("target_bar_count"),
        "upstream_calls": counter["upstream_calls"],
        "elapsed_ms": elapsed_ms,
        "idempotent": not values_written and bars_fetched == 0,
        "generated_at": value_payload.get("generated_at"),
        "timings": {
            "calendar_ms": calendar_ms,
            "bars_ms": bars_ms,
            "compute_ms": compute_ms,
        },
    }


def backfill_window_factors(
    *,
    start_date: str,
    end_date: str,
    lookback: int = DEFAULT_LOOKBACK,
    bootstrap: bool = False,
    force: bool = False,
    root: str | Path | None = None,
    call_fn: Callable[..., Any] | None = None,
    now_fn: Callable[[], datetime] | None = None,
    progress_fn: Callable[[dict[str, Any]], None] | None = None,
    listed_codes: set[str] | None = None,
    min_bar_rows: int | None = None,
    refresh_basis: bool = False,
) -> dict[str, Any]:
    """区间回填：一次加载所需瘦 bar，按日滚动窗口算因子并逐日落盘。

    所需 bar = 区间首个开市日往前 ``lookback-1`` 日，一直覆盖到区间末日。
    ``--force`` 只重算已有 values；bar 按实际存在性补齐。
    已有 values 且未 ``--force`` 则跳过该日。因子结果当日写入后丢弃，不在内存堆积。
    """

    started = time.monotonic()
    clock = now_fn or (lambda: datetime.now(BJ_TZ))
    _ = clock()
    start = _compact_date(start_date)
    end = _compact_date(end_date)
    if len(start) != 8 or len(end) != 8:
        raise WarmWindowError(
            "invalid_date",
            "backfill-from / backfill-to 必须为 YYYYMMDD",
            {"from": start_date, "to": end_date},
        )
    if start > end:
        raise WarmWindowError(
            "invalid_parameters",
            "backfill-from 不能晚于 backfill-to",
            {"from": start, "to": end},
        )
    if lookback <= 0:
        raise WarmWindowError(
            "invalid_parameters",
            "lookback 必须为正整数",
            {"lookback": lookback},
        )

    counted_fn = call_fn or _default_call_fn()
    counter: dict[str, int] = {"upstream_calls": 0}
    counted = _counting_call(counted_fn, counter)

    t_cal = time.monotonic()
    ordered = list_open_sessions(
        counted, _calendar_span_start(start, end, lookback), end
    )
    targets = [day for day in ordered if start <= day <= end]
    if not targets:
        raise WarmWindowError(
            "no_trading_days",
            f"{start}–{end} 没有开市日，无法区间回填",
            {"from": start, "to": end},
        )
    first_idx = ordered.index(targets[0])
    if first_idx + 1 < lookback:
        raise WarmWindowError(
            "lookback_short",
            (
                f"交易日历在 {targets[0]} 及之前不足 {lookback} 个开市日"
                f"（实际 {first_idx + 1}）"
            ),
            {
                "date": targets[0],
                "lookback": lookback,
                "available": first_idx + 1,
            },
        )
    last_idx = ordered.index(targets[-1])
    bar_sessions = ordered[first_idx + 1 - lookback : last_idx + 1]
    calendar_ms = int((time.monotonic() - t_cal) * 1000)

    t_bars = time.monotonic()
    bars_fetched, bars_skipped = fill_session_bars(
        counted,
        bar_sessions,
        root=root,
        bootstrap=bootstrap,
        lookback=lookback,
        extra={"date": f"{start}-{end}", "from": start, "to": end},
        min_bar_rows=min_bar_rows,
        refresh_basis=refresh_basis,
    )
    panel = load_bars_matrix(bar_sessions, root=root)
    bars_ms = int((time.monotonic() - t_bars) * 1000)

    if progress_fn is not None:
        progress_fn(
            {
                "event": "backfill_start",
                "from": start,
                "to": end,
                "lookback": lookback,
                "target_days": len(targets),
                "bar_days": len(bar_sessions),
                "bars_fetched": bars_fetched,
                "bars_skipped": bars_skipped,
            }
        )

    session_pos = {session: index for index, session in enumerate(bar_sessions)}
    days_written = 0
    days_skipped = 0
    compute_ms = 0
    day_rows: list[dict[str, Any]] = []
    last_row_count = 0
    last_missing = 0

    for index, target in enumerate(targets, start=1):
        day_started = time.monotonic()
        if not force and values_exist(target, root):
            days_skipped += 1
            status = "skipped"
            row_count = 0
            missing_count = 0
        else:
            hi = session_pos[target]
            lo = hi - lookback + 1
            value_payload = write_values_from_panel(
                target, lo, hi, panel, root=root, listed_codes=listed_codes
            )
            days_written += 1
            status = "written"
            row_count = int(value_payload.get("row_count") or 0)
            missing_count = int(value_payload.get("missing_count") or 0)
            last_row_count = row_count
            last_missing = missing_count
            del value_payload
        day_elapsed = int((time.monotonic() - day_started) * 1000)
        if status == "written":
            compute_ms += day_elapsed
        day_info = {
            "date": target,
            "status": status,
            "index": index,
            "total": len(targets),
            "row_count": row_count,
            "missing_count": missing_count,
            "elapsed_ms": day_elapsed,
        }
        day_rows.append(day_info)
        if progress_fn is not None:
            progress_fn({"event": "backfill_progress", **day_info})

    elapsed_ms = int((time.monotonic() - started) * 1000)
    panel.codes.clear()
    panel.fields.clear()
    return {
        "ok": True,
        "mode": "backfill",
        "from": start,
        "to": end,
        "algo_version": algo_version,
        "lookback": lookback,
        "target_days": len(targets),
        "targets": targets,
        "row_count": last_row_count,
        "missing_count": last_missing,
        "bar_days": len(bar_sessions),
        "bars_fetched": bars_fetched,
        "bars_skipped": bars_skipped,
        "bars_loaded": len(bar_sessions),
        "days_written": days_written,
        "days_skipped": days_skipped,
        "values_written": days_written > 0,
        "upstream_calls": counter["upstream_calls"],
        "elapsed_ms": elapsed_ms,
        "idempotent": days_written == 0 and bars_fetched == 0,
        "timings": {
            "calendar_ms": calendar_ms,
            "bars_ms": bars_ms,
            "compute_ms": compute_ms,
        },
        "days": day_rows,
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


class WindowFactorResult(list):
    """gzip values 读出的长表行。版本字段只来自结果文件，不来自进程内常量。"""

    def __init__(
        self,
        rows: list[dict[str, Any]],
        *,
        algo_version: str | None,
        price_basis: str | None,
        generated_at: str | None,
    ) -> None:
        super().__init__(rows)
        self.algo_version = algo_version
        self.price_basis = price_basis
        self.generated_at = generated_at


def _file_version(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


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
) -> WindowFactorResult:
    """从预热 gzip 读一个窗口因子，返回 /factor/value 长表行。

    结果文件缺失时抛 window_factor_unavailable，不回退空数组，也不读 factor_cache。
    """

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
    return WindowFactorResult(
        rows,
        algo_version=_file_version(payload.get("algo_version")),
        price_basis=_file_version(payload.get("price_basis")),
        generated_at=_file_version(payload.get("generated_at")),
    )


__all__ = [
    "DEFAULT_LOOKBACK",
    "WarmWindowError",
    "WindowFactorResult",
    "backfill_window_factors",
    "compute_window_values",
    "list_open_sessions",
    "lookback_sessions",
    "resolve_preheated_date",
    "warm_window_factors",
]
