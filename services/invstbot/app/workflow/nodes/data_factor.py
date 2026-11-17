"""因子节点（``data_factor``）：spec 装配、图内约束、全市场筛选与单标的因子洞察取数。

材料文本逐字沿用 ``workflow_runner`` 抽取前的实现（含全失败表头、筛选合并为一行、
截断长度），``tests/test_workflow_parse_golden.py`` 与 ``app/tests/test_workflow_runner.py``
钉住行为。
"""

from __future__ import annotations

import asyncio
import math
import re
import threading
import time
from collections.abc import Mapping
from typing import Any

import httpx

from ...factor_insight import build_factor_insight
from ...screen_spec import PREDICATE_FIELD_REGISTRY, compile_screen_spec
from .. import fin_client
from .base import (
    MaterialOutcome,
    NodeHandler,
    as_text,
    extract_ts_code,
    join_material_lines,
    raise_if_cancelled,
    run_coro,
    truncate_material,
)

MATERIAL_PREFIX = "以下是工作流因子节点先行执行的优先采纳材料（请优先基于这些材料成稿，可按提示词补充调研）："
SYSTEM_EXTRA = (
    "优先采纳用户消息中的因子材料，缺失处可补充调研，但不得忽略或虚构因子材料中的数值"
)
ALL_FAILED = "因子材料未能取得"
NO_TS_CODE = "未能确定标的代码"
MATERIAL_LIMIT = 2000
MUST_REACH_PROMPT = "因子节点必须连接到提示词节点"
SCREEN_EXECUTE_PATH = "/api/v1/screen/execute"
SCREEN_LIMIT = 100
SCREEN_UNIVERSE = {"mode": "screening", "asset_type": "stock"}
SCREEN_OPS = frozenset(
    {"gt", "gte", "lt", "lte", "eq", "ne", "between", "crosses_above", "crosses_below"}
)
SCREEN_OP_LABEL = {
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "eq": "=",
    "ne": "!=",
    "between": "区间",
    "crosses_above": "上穿",
    "crosses_below": "下穿",
}
SCREEN_WINDOW_ORDER = (
    "realtime",
    "1d",
    "5d",
    "10d",
    "14d",
    "20d",
    "21d",
    "30d",
    "60d",
    "120d",
    "250d",
    "latest_quarter",
    "ttm",
    "3y",
    "5y",
)
SCREEN_UNIT_ORDER = (
    "percent",
    "ratio",
    "score",
    "yuan",
    "wan_yuan",
    "count",
    "boolean",
    "percentile",
    "percentage_point",
)
# fin-data ScreenExecutor._static_unsupported：默认窗口不得落到这些组合。
SCREEN_UNSUPPORTED_WINDOWS: dict[str, frozenset[str]] = {
    "drawdown": frozenset({"3y", "5y"}),
    "free_cash_flow": frozenset({"ttm"}),
    "netprofit_growth_yoy": frozenset({"ttm"}),
    "revenue_growth_yoy": frozenset({"ttm"}),
    "roe": frozenset({"ttm"}),
}
MARKET_FACTOR_PREFIXES = ("mkt_",)
METAL_FACTOR_PREFIXES = ("gold_", "silver_")


# ---------------------------------------------------------------- spec 装配


def factor_target_kind(factor_key: str) -> str:
    """security | market | metal — market/metal 不要求 A 股代码。"""
    key = str(factor_key or "").strip().casefold()
    if key.startswith(MARKET_FACTOR_PREFIXES):
        return "market"
    if key.startswith(METAL_FACTOR_PREFIXES):
        return "metal"
    return "security"


def normalize_screen_scalar(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return None
        return int(value) if value.is_integer() else value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        lowered = text.lower()
        if lowered in {"true", "false"}:
            return lowered == "true"
        if text.endswith(("%", "％")):
            text = text[:-1].strip()
            if not text:
                return None
        try:
            number = float(text)
        except ValueError:
            return None
        if math.isnan(number):
            return None
        return int(number) if number.is_integer() else number
    return None


def normalize_between_bounds(value: Any) -> list[int | float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    bounds: list[int | float] = []
    for item in value:
        number = normalize_screen_scalar(item)
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            return None
        if not math.isfinite(float(number)):
            return None
        bounds.append(number)
    low, high = bounds
    if low > high:
        low, high = high, low
    return [low, high]


def normalize_screen_value(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return normalize_between_bounds(value)
    return normalize_screen_scalar(value)


def normalize_screen_condition(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    op = as_text(raw.get("op")).lower()
    if op not in SCREEN_OPS:
        return None
    value = normalize_screen_value(raw.get("value"))
    if value is None:
        return None
    if op == "between":
        if not isinstance(value, list):
            return None
    elif isinstance(value, list):
        return None
    condition: dict[str, Any] = {"op": op, "value": value}
    sort = as_text(raw.get("sort")).lower()
    if sort in {"asc", "desc"}:
        condition["sort"] = sort
    return condition


def factor_spec(node: Mapping[str, Any]) -> dict[str, Any]:
    data = node.get("data") or {}
    key = as_text(data.get("factorKey"))
    label = as_text(data.get("factorLabel")) or key or str(node.get("id") or "factor")
    spec: dict[str, Any] = {"factorKey": key, "label": label}
    window = data.get("window")
    if (isinstance(window, int) and not isinstance(window, bool) and window > 0) or (
        isinstance(window, str) and window.strip()
    ):
        spec["window"] = window
    symbol = as_text(data.get("symbol"))
    if symbol:
        spec["symbol"] = symbol
    condition = normalize_screen_condition(data.get("condition"))
    if condition:
        spec["condition"] = condition
    return spec


# ---------------------------------------------------------------- 全市场筛选


def is_screen_factor(spec: dict[str, Any] | None) -> bool:
    if not isinstance(spec, dict):
        return False
    field_id = as_text(spec.get("factorKey"))
    registration = PREDICATE_FIELD_REGISTRY.get(field_id)
    if registration is None:
        return False
    condition = spec.get("condition")
    if not isinstance(condition, dict):
        return False
    op = as_text(condition.get("op")).lower()
    if op not in registration.ops or op not in SCREEN_OPS:
        return False
    return condition.get("value") is not None


def explicit_screen_window(node_window: Any) -> str:
    """用户显式选择的单个窗口；斜杠目录列表不是选择。"""
    if isinstance(node_window, str):
        parts = [part.strip() for part in node_window.split("/") if part.strip()]
        if len(parts) == 1:
            return parts[0]
        return ""
    if (
        isinstance(node_window, int)
        and not isinstance(node_window, bool)
        and node_window > 0
    ):
        return f"{node_window}d"
    return ""


def screen_window_supported(field_id: str, window: str) -> bool:
    return window not in SCREEN_UNSUPPORTED_WINDOWS.get(field_id, frozenset())


def first_supported_screen_window(field_id: str, windows: frozenset[str]) -> str | None:
    for window in SCREEN_WINDOW_ORDER:
        if window in windows and screen_window_supported(field_id, window):
            return window
    return None


def resolve_screen_window(field_id: str, node_window: Any) -> str | None:
    windows = PREDICATE_FIELD_REGISTRY[field_id].windows
    selected = explicit_screen_window(node_window)
    if selected in windows and screen_window_supported(field_id, selected):
        return selected
    if (
        selected
        and selected in windows
        and not screen_window_supported(field_id, selected)
    ):
        # 显式不支持的窗口禁止静默改成另一档（例如 drawdown 3y → 20d）。
        return None
    return first_supported_screen_window(field_id, windows)


def unsupported_window_error(field_id: str, window: str) -> str:
    registration = PREDICATE_FIELD_REGISTRY.get(field_id)
    windows = registration.windows if registration is not None else frozenset()
    available = [
        item
        for item in SCREEN_WINDOW_ORDER
        if item in windows and screen_window_supported(field_id, item)
    ]
    suffix = f"（可用窗口：{'/'.join(available)}）" if available else ""
    return f"因子 {field_id} 不支持窗口 {window}{suffix}"


def unsupported_screen_field_note(field_id: str) -> str:
    registration = PREDICATE_FIELD_REGISTRY.get(field_id)
    windows = registration.windows if registration is not None else frozenset()
    available = "/".join(window for window in SCREEN_WINDOW_ORDER if window in windows)
    return f"字段 {field_id} 数据源不支持（可用窗口：{available or '无'}）"


def resolve_screen_unit(field_id: str) -> str:
    units = PREDICATE_FIELD_REGISTRY[field_id].units
    for unit in SCREEN_UNIT_ORDER:
        if unit in units:
            return unit
    return next(iter(units))


def normalize_percentile_input(value: Any) -> Any:
    """分位比较统一成 0–1：>1 视为 0–100 输入（30 → 0.3）。"""
    if isinstance(value, (list, tuple)):
        return [normalize_percentile_input(item) for item in value]
    if isinstance(value, str):
        value = normalize_screen_scalar(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    number = float(value)
    if abs(number) > 1:
        return number / 100.0
    return number


def screen_predicate_from_spec(spec: dict[str, Any]) -> dict[str, Any] | None:
    field_id = as_text(spec.get("factorKey"))
    condition = spec.get("condition") or {}
    window = resolve_screen_window(field_id, spec.get("window"))
    if window is None:
        return None
    unit = resolve_screen_unit(field_id)
    value = condition["value"]
    if unit == "percentile" or field_id == "pe_percentile":
        value = normalize_percentile_input(value)
    return {
        "field_id": field_id,
        "op": condition["op"],
        "window": window,
        "unit": unit,
        "value": value,
        "missing": "drop",
    }


def compact_number(value: Any) -> str:
    if isinstance(value, bool):
        return "是" if value else "否"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if math.isnan(number):
        return str(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.4f}".rstrip("0").rstrip(".")


def screen_condition_summary(predicates: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for item in predicates:
        op = str(item.get("op") or "")
        value = item.get("value")
        field_id = item.get("field_id")
        if op == "between" and isinstance(value, (list, tuple)) and len(value) == 2:
            low = compact_number(value[0])
            high = compact_number(value[1])
            parts.append(f"{field_id}区间 {low}–{high}")
            continue
        label = SCREEN_OP_LABEL.get(op, op)
        parts.append(f"{field_id}{label}{value}")
    return "，".join(parts)


def format_evidence_value(field_id: str, value: Any) -> str:
    text = compact_number(value)
    registration = PREDICATE_FIELD_REGISTRY.get(field_id)
    if registration is not None and registration.units == frozenset({"percent"}):
        return f"{text}%"
    return text


def format_screen_hit(index: int, row: dict[str, Any]) -> str:
    symbol = as_text(row.get("symbol")) or "—"
    name = as_text(row.get("name"))
    head = f"{index}. {symbol}" + (f" {name}" if name else "")
    evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
    parts = [
        f"{key} {format_evidence_value(str(key), value)}"
        for key, value in evidence.items()
    ]
    return head + ("｜" + "｜".join(parts) if parts else "")


def format_screen_material(
    predicates: list[dict[str, Any]],
    scanned: int,
    matched: int,
    results: list[dict[str, Any]],
) -> str:
    summary = screen_condition_summary(predicates)
    header = f"全市场筛选（{summary}）：扫描 {scanned} 只，匹配 {matched} 只。"
    if not results:
        return f"{header}无命中"
    lines = [header]
    shown = 0
    for index, row in enumerate(results, start=1):
        if not isinstance(row, dict):
            continue
        line = format_screen_hit(index, row)
        preview = "\n".join(lines + [line])
        note = f"共 {matched} 只，列前 {shown}"
        if len(preview) + len(note) + 1 > MATERIAL_LIMIT:
            if shown:
                lines.append(note)
            break
        lines.append(line)
        shown += 1
    else:
        if shown < matched:
            lines.append(f"共 {matched} 只，列前 {shown}")
    return truncate_material("\n".join(lines))


def fetch_fail_reason(exc: BaseException) -> str:
    """把 HTTP/超时异常压成不泄露内部细节的中文原因（数据接口节点也复用）。"""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)):
        return "超时"
    if isinstance(exc, httpx.HTTPStatusError):
        return "上游错误"
    if isinstance(exc, httpx.HTTPError):
        return "网络错误"
    text = str(exc) or type(exc).__name__
    text = re.sub(r"HTTP\s*\d{3}", "上游错误", text, flags=re.IGNORECASE)
    return text[:120]


def _with_screen_skip_notes(skip_notes: list[str], body: str) -> str:
    if not skip_notes:
        return body
    return "\n".join([*skip_notes, body])


def run_market_screen(
    specs: list[dict[str, Any]], *, tool_timeout_sec: float
) -> tuple[str, bool, Any]:
    """一次 ``/screen/execute`` 覆盖全部可筛选因子节点；返回 (材料行, 是否成功, 原始返回)。"""
    predicates: list[dict[str, Any]] = []
    skip_notes: list[str] = []
    first_kept: dict[str, Any] | None = None
    for spec in specs:
        predicate = screen_predicate_from_spec(spec)
        if predicate is None:
            skip_notes.append(
                unsupported_screen_field_note(as_text(spec.get("factorKey")))
            )
            continue
        if first_kept is None:
            first_kept = spec
        predicates.append(predicate)
    if not predicates:
        return "\n".join(skip_notes), True, None
    sort_direction = "desc"
    raw_condition = first_kept.get("condition") if first_kept else {}
    condition = raw_condition if isinstance(raw_condition, dict) else {}
    if as_text(condition.get("sort")).lower() in {"asc", "desc"}:
        sort_direction = as_text(condition.get("sort")).lower()
    try:
        spec = compile_screen_spec(
            SCREEN_UNIVERSE,
            predicates,
            sort={"field_id": predicates[0]["field_id"], "direction": sort_direction},
            limit=SCREEN_LIMIT,
        )
        body = spec.model_dump(mode="json")
        timeout = float(tool_timeout_sec or 0)
        coro: Any = fin_client.post_json(SCREEN_EXECUTE_PATH, body, timeout=timeout)
        if timeout > 0:
            coro = asyncio.wait_for(coro, timeout=timeout)
        payload = run_coro(coro)
    except Exception as exc:  # noqa: BLE001 - degrade, never block the writer
        return (
            _with_screen_skip_notes(
                skip_notes, f"全市场筛选失败：{fetch_fail_reason(exc)}"
            ),
            False,
            None,
        )
    if not isinstance(payload, dict):
        return (
            _with_screen_skip_notes(skip_notes, "全市场筛选失败：返回无效"),
            False,
            None,
        )
    raw_coverage = payload.get("coverage")
    coverage = raw_coverage if isinstance(raw_coverage, dict) else {}
    results_raw = payload.get("results")
    results = (
        [item for item in results_raw if isinstance(item, dict)]
        if isinstance(results_raw, list)
        else []
    )
    try:
        scanned = int(coverage.get("scanned") or 0)
    except (TypeError, ValueError):
        scanned = 0
    try:
        matched_raw = coverage.get("matched")
        matched = int(matched_raw if matched_raw is not None else len(results))
    except (TypeError, ValueError):
        matched = len(results)
    if not results:
        header = (
            f"全市场筛选（{screen_condition_summary(predicates)}）："
            f"扫描 {scanned} 只，匹配 {matched} 只。"
        )
        return _with_screen_skip_notes(skip_notes, header + "无命中"), True, payload
    return (
        _with_screen_skip_notes(
            skip_notes,
            format_screen_material(predicates, scanned, matched, results),
        ),
        True,
        payload,
    )


# ---------------------------------------------------------------- 单标的因子洞察


def insight_failure_reason(payload: Any) -> str:
    if not isinstance(payload, dict):
        return "返回无效"
    insights = payload.get("insights") or []
    usable = [
        item
        for item in insights
        if isinstance(item, dict) and str(item.get("source") or "") != "unavailable"
    ]
    if usable:
        return ""
    gaps = payload.get("gaps") or []
    if gaps and isinstance(gaps[0], dict):
        return str(gaps[0].get("reason") or "本地未接，需 Tushare")
    if insights and isinstance(insights[0], dict):
        item = insights[0]
        return str(item.get("local_error") or item.get("note") or "无读数")
    return "无读数"


def failure_line(spec: dict, reason: str) -> str:
    label = spec.get("label") or spec.get("factorKey") or "未知"
    return f"因子 {label} 取数失败：{reason}"


def format_success(spec: dict, payload: dict) -> str:
    text = truncate_material(str(payload.get("material_text") or ""))
    label = str(spec.get("label") or spec.get("factorKey") or "因子")
    window = spec.get("window")
    if window is not None:
        label = f"{label}（window={window}）"
    if not text:
        return f"{label}：无读数"
    return truncate_material(f"{label}：{text}")


def collect_outcomes(
    factor_nodes: list[dict[str, Any]],
    objective: str,
    *,
    cancel_event: threading.Event | None,
    deadline: float,
    tool_timeout_sec: float,
) -> list[MaterialOutcome]:
    """逐节点取数；可筛选因子合成一次全市场筛选，材料行挂在首个筛选节点上。"""
    if not factor_nodes:
        return []
    timeout = float(tool_timeout_sec or 0)
    screen_nodes = [spec for spec in factor_nodes if is_screen_factor(spec)]
    screen_line = ""
    screen_ok = False
    screen_payload: Any = None
    screen_ms = 0.0
    if screen_nodes:
        raise_if_cancelled(cancel_event)
        started = time.monotonic()
        if time.monotonic() >= deadline:
            screen_line = "全市场筛选失败：超出墙钟超时"
            screen_ok = False
        else:
            screen_line, screen_ok, screen_payload = run_market_screen(
                screen_nodes, tool_timeout_sec=timeout
            )
        screen_ms = round((time.monotonic() - started) * 1000, 3)
    extracted = extract_ts_code(objective)
    outcomes: list[MaterialOutcome] = []
    screen_index: int | None = None
    for spec in factor_nodes:
        raise_if_cancelled(cancel_event)
        if is_screen_factor(spec):
            if screen_index is not None:
                outcomes.append(
                    MaterialOutcome(
                        spec=spec,
                        line=None,
                        ok=screen_ok,
                        reason="并入同一次全市场筛选",
                        merged_into=screen_index,
                    )
                )
                continue
            screen_index = len(outcomes)
            outcomes.append(
                MaterialOutcome(
                    spec=spec,
                    line=screen_line or "全市场筛选失败：未知错误",
                    ok=screen_ok,
                    reason="" if screen_ok else "全市场筛选失败",
                    payload=screen_payload,
                    duration_ms=screen_ms,
                    path=SCREEN_EXECUTE_PATH,
                )
            )
            continue
        started = time.monotonic()
        if time.monotonic() >= deadline:
            outcomes.append(_failed(spec, "超出墙钟超时", started))
            continue
        factor_key = str(spec.get("factorKey") or "").strip()
        if not factor_key:
            outcomes.append(_failed(spec, "未指定因子", started))
            continue
        kind = factor_target_kind(factor_key)
        explicit_symbol = as_text(spec.get("symbol"))
        if kind == "security":
            ts_code = explicit_symbol or extracted
            if not ts_code:
                outcomes.append(_failed(spec, NO_TS_CODE, started))
                continue
        else:
            ts_code = explicit_symbol
        try:
            insight_kwargs: dict[str, Any] = {}
            if spec.get("window") is not None:
                insight_kwargs["window"] = spec.get("window")
            coro: Any = build_factor_insight(ts_code, [factor_key], **insight_kwargs)
            if timeout > 0:
                coro = asyncio.wait_for(coro, timeout=timeout)
            payload = run_coro(coro)
        except Exception as exc:  # noqa: BLE001 - degrade, never block the writer
            outcomes.append(_failed(spec, str(exc) or type(exc).__name__, started))
            continue
        fail_reason = insight_failure_reason(payload)
        if fail_reason:
            outcomes.append(_failed(spec, fail_reason, started, payload=payload))
            continue
        outcomes.append(
            MaterialOutcome(
                spec=spec,
                line=format_success(spec, payload),
                ok=True,
                payload=payload,
                duration_ms=round((time.monotonic() - started) * 1000, 3),
            )
        )
    return outcomes


def _failed(
    spec: dict, reason: str, started: float, *, payload: Any = None
) -> MaterialOutcome:
    return MaterialOutcome(
        spec=spec,
        line=failure_line(spec, reason),
        ok=False,
        reason=reason,
        payload=payload,
        duration_ms=round((time.monotonic() - started) * 1000, 3),
    )


def join_materials(outcomes: list[MaterialOutcome]) -> str | None:
    return join_material_lines(outcomes, ALL_FAILED)


def collect_materials(
    factor_nodes: list[dict[str, Any]],
    objective: str,
    *,
    cancel_event: threading.Event | None,
    deadline: float,
    tool_timeout_sec: float,
) -> str | None:
    """旧签名：直接返回注入提示词的材料文本。"""
    return join_materials(
        collect_outcomes(
            factor_nodes,
            objective,
            cancel_event=cancel_event,
            deadline=deadline,
            tool_timeout_sec=tool_timeout_sec,
        )
    )


class DataFactorHandler(NodeHandler):
    type = "data_factor"
    material_prefix = MATERIAL_PREFIX
    material_system_extra = SYSTEM_EXTRA
    material_order = 10

    def validate_node(self, node: Mapping[str, Any]) -> None:
        spec = factor_spec(node)
        field_id = as_text(spec.get("factorKey"))
        if field_id not in PREDICATE_FIELD_REGISTRY:
            return
        selected = explicit_screen_window(spec.get("window"))
        if not selected:
            return
        windows = PREDICATE_FIELD_REGISTRY[field_id].windows
        if selected not in windows:
            return
        if screen_window_supported(field_id, selected):
            return
        fallback = first_supported_screen_window(field_id, windows)
        if fallback and fallback != selected:
            raise ValueError(unsupported_window_error(field_id, selected))

    def validate_linked(self, node: Mapping[str, Any], graph: Any) -> None:
        if not graph.reaches(node["id"], graph.ids_of_type("prompt")):
            raise ValueError(MUST_REACH_PROMPT)

    def compile(self, node: Mapping[str, Any], graph: Any) -> dict[str, Any]:
        return factor_spec(node)

    def collect(self, specs, objective, *, cancel_event, deadline, tool_timeout_sec):
        return collect_outcomes(
            specs,
            objective,
            cancel_event=cancel_event,
            deadline=deadline,
            tool_timeout_sec=tool_timeout_sec,
        )

    def join(self, outcomes):
        return join_materials(outcomes)


HANDLER = DataFactorHandler()
