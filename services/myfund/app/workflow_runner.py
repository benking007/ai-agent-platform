"""Prompt/output graphs execute directly, independently of automation planning."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime
from html import unescape
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from . import config
from .agent_runtime import run_agent_sync
from .artifact_charts import CHART_OUTPUT_INSTRUCTIONS
from .artifacts import write_artifact
from .asset_identity import resolve_asset_identity
from .automation_config import get_automation_config, get_workflow_config
from .automation_policy import AUTOMATION_CHILD_TOOLS, filter_executor_tools
from .automation_trace import AutomationRunTraceWriter
from .factor_insight import (
    build_factor_insight,
    is_precious_dated_request_miss,
    precious_metal_factors_path,
    precious_payload_as_of,
)
from .html_report import prepare_persisted_report
from .run_workspace import (
    _update_manifest,
    create_run_workspace,
    write_run_report,
)
from .screen_spec import PREDICATE_FIELD_REGISTRY, compile_screen_spec
from .validation_contracts import report_artifact_relpath
from .workflow import contract as _contract
from .workflow import fin_policy as _fin_policy
from .workflow.registry import edge_allowed

logger = logging.getLogger(__name__)
SERVICE_DIR = Path(__file__).resolve().parent.parent
UNSUPPORTED_NODES = "工作流包含不支持的节点类型；支持 prompt/output/data_factor/data_api/notify/data_script/gate/watch"
# 节点类型、连线规则、输出格式、通知渠道均来自 contracts/workflow-node-contract.json。
_ALLOWED_WORKFLOW_TYPES = _contract.ALLOWED_NODE_TYPES
_WORKFLOW_EDGE_ERROR = "工作流连线无效：仅支持 数据接口/因子 → 提示词 → 输出 → 通知，以及 提示词 → 通知，不能有环或悬空引用"
# 数据接口节点只能触达 fin-data 的数据面；策略参数与判定见 app/workflow/fin_policy.py
# （契约 data_api 节派生，前端同构）。这里保留旧名供既有调用方/测试引用。
_FIN_DATA_PREFIX = _fin_policy.PATH_PREFIX
_FIN_PATH_SEGMENT_RE = _fin_policy.SEGMENT_RE
_FIN_DENY_SEGMENTS = _fin_policy.DENY_SEGMENTS
_FIN_POST_ALLOW_EXACT = _fin_policy.POST_ALLOW_EXACT
_FIN_POST_ALLOW_PREFIXES = _fin_policy.POST_ALLOW_PREFIXES
fin_path_has_traversal = _fin_policy.fin_path_has_traversal
fin_request_policy_error = _fin_policy.fin_request_policy_error
_FIN_PATH_TRAVERSAL_ERROR = (
    "数据接口 endpoint 含路径穿越或非法字符（..、//、空白、?、#）"
)
_NOTIFY_CHANNELS = _contract.NOTIFY_CHANNELS
_A_SHARE_CODE_RE = re.compile(r"(?<!\d)(\d{6})(?:\.(SH|SZ))?(?!\d)", re.IGNORECASE)
_FACTOR_MATERIAL_PREFIX = "以下是工作流因子节点先行执行的优先采纳材料（请优先基于这些材料成稿，可按提示词补充调研）："
_FACTOR_SYSTEM_EXTRA = (
    "优先采纳用户消息中的因子材料，缺失处可补充调研，但不得忽略或虚构因子材料中的数值"
)
_FACTOR_ALL_FAILED = "因子材料未能取得"
_FACTOR_NO_TS_CODE = "未能确定标的代码"
_FACTOR_MATERIAL_LIMIT = 2000
_DATA_API_MATERIAL_PREFIX = "以下是工作流数据接口节点先行执行的优先采纳材料（请优先基于这些材料成稿，可按提示词补充调研）："
_DATA_API_SYSTEM_EXTRA = "优先采纳用户消息中的数据接口材料，缺失处可补充调研，但不得忽略或虚构数据接口材料中的数值"
_DATA_API_ALL_FAILED = "数据接口材料未能取得"
_DATA_API_MATERIAL_LIMIT = 2000
_DEFAULT_TOOL_TIMEOUT_SEC = 120.0
_SCREEN_EXECUTE_PATH = "/api/v1/screen/execute"
_SCREEN_LIMIT = 100
_SCREEN_UNIVERSE = {"mode": "screening", "asset_type": "stock"}
_SCREEN_OPS = frozenset(
    {
        "gt",
        "gte",
        "lt",
        "lte",
        "eq",
        "ne",
        "between",
        "crosses_above",
        "crosses_below",
    }
)
_SCREEN_OP_LABEL = {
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
_SCREEN_WINDOW_ORDER = (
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
_SCREEN_UNIT_ORDER = (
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
_SCREEN_UNSUPPORTED_WINDOWS: dict[str, frozenset[str]] = {
    "drawdown": frozenset({"3y", "5y"}),
    "free_cash_flow": frozenset({"ttm"}),
    "netprofit_growth_yoy": frozenset({"ttm"}),
    "revenue_growth_yoy": frozenset({"ttm"}),
    "roe": frozenset({"ttm"}),
}
_MARKET_FACTOR_PREFIXES = ("mkt_",)
_METAL_FACTOR_PREFIXES = ("gold_", "silver_")

# 新轨道的内部细节泄露检查：只禁强审计特征（子代理/轮次/harness/审计文件名等），
# 不禁「预算」「工具」「脚本」等正常业务词
# （旧轨 INTERNAL_MECHANISM_RE 过宽，误伤自由写作）。
WORKFLOW_INTERNAL_LEAK_RE = re.compile(
    r"主代理|子代理|[主子]\s*agent|编排|第\s*\d+\s*轮|证据核验|上下文压缩|"
    r"受信磁盘|确定性校验|最终化原因|维度代号|维度\s*[A-Z]\d?\b|"
    r"\b(?:token|checkpoint|blocking|harness|traceback|"
    r"child_\w+|read_run_file|automation_parent)\w*\b|"
    r"\bHTTP\s*\d{3}\b|\bERR[-_ ]?\d+\b|错误码|"
    r"\b[A-Z][A-Z0-9]*_\d+\b|\b[\w.-]+\.(?:json|jsonl)\b|"
    r"\bdata_plan\b|\b(?:data|kline|quotes|symbols|financials|research|news|"
    r"moneyflow|markets|plan)\.[a-z_][a-z0-9_]*\b|/api\b[\w{}/.\-]*"
)


def _as_optional_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _extract_ts_code_from_prompt(text: str) -> str:
    """Pull the first A-share code from workflow prompt text (new track only)."""
    match = _A_SHARE_CODE_RE.search(text or "")
    if not match:
        return ""
    digits, exchange = match.groups()
    if exchange:
        return f"{digits}.{exchange.upper()}"
    return digits


def _factor_target_kind(factor_key: str) -> str:
    """security | market | metal — market/metal must not require an A-share code."""
    key = str(factor_key or "").strip().casefold()
    if key.startswith(_MARKET_FACTOR_PREFIXES):
        return "market"
    if key.startswith(_METAL_FACTOR_PREFIXES):
        return "metal"
    return "security"


def _normalize_screen_scalar(value: Any) -> Any:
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
        try:
            number = float(text)
        except ValueError:
            return None
        if math.isnan(number):
            return None
        return int(number) if number.is_integer() else number
    return None


def _normalize_between_bounds(value: Any) -> list[int | float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    bounds: list[int | float] = []
    for item in value:
        number = _normalize_screen_scalar(item)
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            return None
        if not math.isfinite(float(number)):
            return None
        bounds.append(number)
    low, high = bounds
    if low > high:
        low, high = high, low
    return [low, high]


def _normalize_screen_value(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return _normalize_between_bounds(value)
    return _normalize_screen_scalar(value)


def _normalize_screen_condition(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    op = _as_optional_text(raw.get("op")).lower()
    if op not in _SCREEN_OPS:
        return None
    value = _normalize_screen_value(raw.get("value"))
    if value is None:
        return None
    if op == "between":
        if not isinstance(value, list):
            return None
    elif isinstance(value, list):
        return None
    condition: dict[str, Any] = {"op": op, "value": value}
    sort = _as_optional_text(raw.get("sort")).lower()
    if sort in {"asc", "desc"}:
        condition["sort"] = sort
    return condition


def _factor_spec(node: dict) -> dict[str, Any]:
    data = node.get("data") or {}
    key = _as_optional_text(data.get("factorKey"))
    label = (
        _as_optional_text(data.get("factorLabel"))
        or key
        or str(node.get("id") or "factor")
    )
    spec: dict[str, Any] = {"factorKey": key, "label": label}
    window = data.get("window")
    if (isinstance(window, int) and not isinstance(window, bool) and window > 0) or (
        isinstance(window, str) and window.strip()
    ):
        spec["window"] = window
    symbol = _as_optional_text(data.get("symbol"))
    if symbol:
        spec["symbol"] = symbol
    condition = _normalize_screen_condition(data.get("condition"))
    if condition:
        spec["condition"] = condition
    return spec


def _data_api_spec(node: dict) -> dict[str, Any]:
    data = node.get("data") or {}
    key = _as_optional_text(data.get("apiKey"))
    label = (
        _as_optional_text(data.get("apiLabel"))
        or key
        or str(node.get("id") or "data_api")
    )
    endpoint = _as_optional_text(data.get("endpoint"))
    legacy = _as_optional_text(data.get("legacyEndpoint"))
    raw_params = data.get("params")
    params = dict(raw_params) if isinstance(raw_params, dict) else {}
    method = _as_optional_text(data.get("method")).upper() or "GET"
    if method not in {"GET", "POST"}:
        method = "GET"
    spec: dict[str, Any] = {
        "apiKey": key,
        "label": label,
        "endpoint": endpoint,
        "params": params,
        "method": method,
    }
    if legacy:
        spec["legacyEndpoint"] = legacy
    return spec


def _notify_spec(node: dict) -> dict[str, Any]:
    data = node.get("data") or {}
    channel = _as_optional_text(data.get("channel")).lower()
    if channel not in _NOTIFY_CHANNELS:
        channel = ""
    return {"id": str(node.get("id") or ""), "channel": channel}


def _is_screen_factor(spec: dict[str, Any] | None) -> bool:
    if not isinstance(spec, dict):
        return False
    field_id = _as_optional_text(spec.get("factorKey"))
    registration = PREDICATE_FIELD_REGISTRY.get(field_id)
    if registration is None:
        return False
    condition = spec.get("condition")
    if not isinstance(condition, dict):
        return False
    op = _as_optional_text(condition.get("op")).lower()
    if op not in registration.ops or op not in _SCREEN_OPS:
        return False
    return condition.get("value") is not None


def _screen_window_supported(field_id: str, window: str) -> bool:
    return window not in _SCREEN_UNSUPPORTED_WINDOWS.get(field_id, frozenset())


def _first_supported_screen_window(
    field_id: str, windows: frozenset[str]
) -> str | None:
    for window in _SCREEN_WINDOW_ORDER:
        if window in windows and _screen_window_supported(field_id, window):
            return window
    return None


def _resolve_screen_window(field_id: str, node_window: Any) -> str | None:
    windows = PREDICATE_FIELD_REGISTRY[field_id].windows
    selected = ""
    if isinstance(node_window, str):
        parts = [part.strip() for part in node_window.split("/") if part.strip()]
        if len(parts) == 1:
            selected = parts[0]
        # Slash-separated catalog lists are not a user choice; fall through.
    elif isinstance(node_window, int) and not isinstance(node_window, bool):
        selected = f"{node_window}d"
    if selected in windows and _screen_window_supported(field_id, selected):
        return selected
    return _first_supported_screen_window(field_id, windows)


def _unsupported_screen_field_note(field_id: str) -> str:
    registration = PREDICATE_FIELD_REGISTRY.get(field_id)
    windows = registration.windows if registration is not None else frozenset()
    available = "/".join(window for window in _SCREEN_WINDOW_ORDER if window in windows)
    return f"字段 {field_id} 数据源不支持（可用窗口：{available or '无'}）"


def _resolve_screen_unit(field_id: str) -> str:
    units = PREDICATE_FIELD_REGISTRY[field_id].units
    for unit in _SCREEN_UNIT_ORDER:
        if unit in units:
            return unit
    return next(iter(units))


def _screen_predicate_from_spec(spec: dict[str, Any]) -> dict[str, Any] | None:
    field_id = _as_optional_text(spec.get("factorKey"))
    condition = spec.get("condition") or {}
    window = _resolve_screen_window(field_id, spec.get("window"))
    if window is None:
        return None
    return {
        "field_id": field_id,
        "op": condition["op"],
        "window": window,
        "unit": _resolve_screen_unit(field_id),
        "value": condition["value"],
        "missing": "drop",
    }


def _screen_condition_summary(predicates: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for item in predicates:
        op = str(item.get("op") or "")
        value = item.get("value")
        field_id = item.get("field_id")
        if op == "between" and isinstance(value, (list, tuple)) and len(value) == 2:
            low = _compact_number(value[0])
            high = _compact_number(value[1])
            parts.append(f"{field_id}区间 {low}–{high}")
            continue
        label = _SCREEN_OP_LABEL.get(op, op)
        parts.append(f"{field_id}{label}{value}")
    return "，".join(parts)


def _compact_number(value: Any) -> str:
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


def _format_evidence_value(field_id: str, value: Any) -> str:
    text = _compact_number(value)
    registration = PREDICATE_FIELD_REGISTRY.get(field_id)
    if registration is not None and registration.units == frozenset({"percent"}):
        return f"{text}%"
    return text


def _format_screen_hit(index: int, row: dict[str, Any]) -> str:
    symbol = _as_optional_text(row.get("symbol")) or "—"
    name = _as_optional_text(row.get("name"))
    head = f"{index}. {symbol}" + (f" {name}" if name else "")
    evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
    parts = [
        f"{key} {_format_evidence_value(str(key), value)}"
        for key, value in evidence.items()
    ]
    return head + ("｜" + "｜".join(parts) if parts else "")


def _format_screen_material(
    predicates: list[dict[str, Any]],
    scanned: int,
    matched: int,
    results: list[dict[str, Any]],
) -> str:
    summary = _screen_condition_summary(predicates)
    header = f"全市场筛选（{summary}）：扫描 {scanned} 只，匹配 {matched} 只。"
    if not results:
        return f"{header}无命中"
    lines = [header]
    shown = 0
    for index, row in enumerate(results, start=1):
        if not isinstance(row, dict):
            continue
        line = _format_screen_hit(index, row)
        preview = "\n".join(lines + [line])
        note = f"共 {matched} 只，列前 {shown}"
        if len(preview) + len(note) + 1 > _FACTOR_MATERIAL_LIMIT:
            if shown:
                lines.append(note)
            break
        lines.append(line)
        shown += 1
    else:
        if shown < matched:
            lines.append(f"共 {matched} 只，列前 {shown}")
    return _truncate_factor_text("\n".join(lines))


def _screen_fail_reason(exc: BaseException) -> str:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)):
        return "超时"
    if isinstance(exc, httpx.HTTPStatusError):
        return "上游错误"
    if isinstance(exc, httpx.HTTPError):
        return "网络错误"
    text = str(exc) or type(exc).__name__
    text = re.sub(r"HTTP\s*\d{3}", "上游错误", text, flags=re.IGNORECASE)
    return text[:120]


async def _fin_post_json(
    path: str,
    body: dict[str, Any],
    *,
    timeout: float = _DEFAULT_TOOL_TIMEOUT_SEC,
    query: dict[str, Any] | None = None,
) -> Any:
    url = f"{config.FIN_DATA_BASE_URL}{path}"
    async with httpx.AsyncClient(timeout=timeout or None) as client:
        kwargs = {"params": query} if query else {}
        response = await client.post(url, json=body, **kwargs)
        response.raise_for_status()
        return response.json()


async def _fin_get_json(
    path: str,
    params: dict[str, Any] | None = None,
    *,
    timeout: float = _DEFAULT_TOOL_TIMEOUT_SEC,
) -> Any:
    url = f"{config.FIN_DATA_BASE_URL}{path}"
    async with httpx.AsyncClient(timeout=timeout or None) as client:
        response = await client.get(url, params=params or None)
        response.raise_for_status()
        return response.json()


def _with_screen_skip_notes(skip_notes: list[str], body: str) -> str:
    if not skip_notes:
        return body
    return "\n".join([*skip_notes, body])


def _run_market_screen(
    specs: list[dict[str, Any]], *, tool_timeout_sec: float
) -> tuple[str, bool]:
    predicates: list[dict[str, Any]] = []
    skip_notes: list[str] = []
    first_kept: dict[str, Any] | None = None
    for spec in specs:
        predicate = _screen_predicate_from_spec(spec)
        if predicate is None:
            skip_notes.append(
                _unsupported_screen_field_note(_as_optional_text(spec.get("factorKey")))
            )
            continue
        if first_kept is None:
            first_kept = spec
        predicates.append(predicate)
    if not predicates:
        return "\n".join(skip_notes), True
    sort_direction = "desc"
    raw_condition = first_kept.get("condition") if first_kept else {}
    condition = raw_condition if isinstance(raw_condition, dict) else {}
    if _as_optional_text(condition.get("sort")).lower() in {"asc", "desc"}:
        sort_direction = _as_optional_text(condition.get("sort")).lower()
    try:
        spec = compile_screen_spec(
            _SCREEN_UNIVERSE,
            predicates,
            sort={"field_id": predicates[0]["field_id"], "direction": sort_direction},
            limit=_SCREEN_LIMIT,
        )
        body = spec.model_dump(mode="json")
        timeout = float(tool_timeout_sec or 0)
        coro: Any = _fin_post_json(_SCREEN_EXECUTE_PATH, body, timeout=timeout)
        if timeout > 0:
            coro = asyncio.wait_for(coro, timeout=timeout)
        payload = _run_coro(coro)
    except Exception as exc:  # noqa: BLE001 - degrade, never block the writer
        return (
            _with_screen_skip_notes(
                skip_notes, f"全市场筛选失败：{_screen_fail_reason(exc)}"
            ),
            False,
        )
    if not isinstance(payload, dict):
        return _with_screen_skip_notes(skip_notes, "全市场筛选失败：返回无效"), False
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
            f"全市场筛选（{_screen_condition_summary(predicates)}）："
            f"扫描 {scanned} 只，匹配 {matched} 只。"
        )
        return _with_screen_skip_notes(skip_notes, header + "无命中"), True
    return (
        _with_screen_skip_notes(
            skip_notes,
            _format_screen_material(predicates, scanned, matched, results),
        ),
        True,
    )


def _reaches(adj: dict[str, list[str]], start: str, accept: set[str]) -> bool:
    seen = {start}
    stack = [start]
    while stack:
        current = stack.pop()
        if current in accept:
            return True
        for nxt in adj.get(current) or []:
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return False


def _typed_specs_in_topo_order(
    nodes: list[dict],
    adj: dict[str, list[str]],
    node_type: str,
    spec_fn,
) -> list[dict[str, Any]]:
    by_id = {node["id"]: node for node in nodes}
    indeg = {node["id"]: 0 for node in nodes}
    for dests in adj.values():
        for dest in dests:
            if dest in indeg:
                indeg[dest] += 1
    queue = [node["id"] for node in nodes if indeg[node["id"]] == 0]
    order: list[str] = []
    cursor = 0
    while cursor < len(queue):
        node_id = queue[cursor]
        cursor += 1
        order.append(node_id)
        for dest in adj.get(node_id) or []:
            if dest not in indeg:
                continue
            indeg[dest] -= 1
            if indeg[dest] == 0:
                queue.append(dest)
    if len(order) != len(by_id):
        raise ValueError(_WORKFLOW_EDGE_ERROR)
    return [
        spec_fn(by_id[node_id])
        for node_id in order
        if by_id[node_id]["type"] == node_type
    ]


def _factor_specs_in_topo_order(
    nodes: list[dict], adj: dict[str, list[str]]
) -> list[dict[str, Any]]:
    return _typed_specs_in_topo_order(nodes, adj, "data_factor", _factor_spec)


def parse_workflow(
    definition: dict,
) -> tuple[str, dict, list[dict], list[dict], list[dict]]:
    """Validate the v1 graph; return prompt, contract, factor / data_api / notify specs.

    图语义：
    - data_api / data_factor 是材料源，必须进入 prompt，执行阶段先行取数后注入 writer。
    - notify 是终端节点：允许 output / prompt → notify，成稿后统一发送。
    """
    from .workflow_sentinels import (
        SENTINEL_TYPES,
        nearest_script,
        ordered_nodes,
        validate_node,
    )

    params = definition.get("params") or {}
    graph = params.get("workflow") if isinstance(params, dict) else None
    if not isinstance(graph, dict) or graph.get("version") != _contract.GRAPH_VERSION:
        raise ValueError("工作流图缺失或版本无效")
    if graph.get("mode") != _contract.GRAPH_MODE:
        raise ValueError("工作流 mode 必须为 workflow")
    nodes, edges = graph.get("nodes"), graph.get("edges")
    if not isinstance(nodes, list) or not nodes or not isinstance(edges, list):
        raise ValueError("工作流 nodes/edges 无效")
    by_id: dict[str, dict] = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise TypeError("工作流节点无效")
        if node.get("type") not in _ALLOWED_WORKFLOW_TYPES:
            raise ValueError(UNSUPPORTED_NODES)
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id.strip() or node_id in by_id:
            raise ValueError("工作流节点 id 缺失或重复")
        if not isinstance(node.get("data"), dict):
            raise TypeError("工作流节点 data 必须是对象")
        validate_node(node)
        by_id[node_id] = node
    prompts = [node for node in nodes if node["type"] == "prompt"]
    outputs = [node for node in nodes if node["type"] == "output"]
    factors = [node for node in nodes if node["type"] == "data_factor"]
    data_apis = [node for node in nodes if node["type"] == "data_api"]
    notifies = [node for node in nodes if node["type"] == "notify"]
    if not prompts or len(outputs) != 1:
        raise ValueError("工作流需要提示词节点和且仅有一个输出节点")
    for node in data_apis:
        for key in ("endpoint", "legacyEndpoint"):
            if fin_path_has_traversal(_as_optional_text(node["data"].get(key))):
                raise ValueError(_FIN_PATH_TRAVERSAL_ERROR)
    outgoing_used: set[tuple[str, str]] = set()
    edge_signatures: set[tuple[str, str | None, str, str | None]] = set()
    edge_ids: set[str] = set()
    adj: dict[str, list[str]] = {node_id: [] for node_id in by_id}
    output_id = outputs[0]["id"]
    for edge in edges:
        if not isinstance(edge, dict):
            raise TypeError("工作流连线无效")
        source, target, edge_id = edge.get("source"), edge.get("target"), edge.get("id")
        if not all(isinstance(v, str) and v for v in (source, target, edge_id)):
            raise ValueError("工作流连线 id/source/target 缺失")
        source_handle, target_handle = (
            edge.get("sourceHandle"),
            edge.get("targetHandle"),
        )
        if any(
            h is not None and not isinstance(h, str)
            for h in (source_handle, target_handle)
        ):
            raise ValueError("工作流连线端口无效")
        signature = (source, source_handle, target, target_handle)
        if edge_id in edge_ids or signature in edge_signatures:
            raise ValueError("工作流连线重复")
        if source not in by_id or target not in by_id:
            raise ValueError(_WORKFLOW_EDGE_ERROR)
        src_type = by_id[source]["type"]
        dst_type = by_id[target]["type"]
        # 输出节点唯一（上文已校验），故 dst_type == "output" 等价于 target == output_id。
        if not edge_allowed(src_type, dst_type):
            raise ValueError(_WORKFLOW_EDGE_ERROR)
        # One destination per type; prompt may branch to output and notify.
        outgoing_key = (source, dst_type)
        if outgoing_key in outgoing_used:
            raise ValueError("工作流同一节点到同类型节点只能有一条出边")
        outgoing_used.add(outgoing_key)
        edge_signatures.add(signature)
        edge_ids.add(edge_id)
        adj[source].append(target)
    ordered_nodes(graph)
    for node in nodes:
        if node["type"] == "gate" and nearest_script(graph, node["id"]) is None:
            raise ValueError("工作流连线无效：gate 需要上游 data_script")
        if node["type"] in SENTINEL_TYPES and not adj[node["id"]]:
            raise ValueError("工作流连线无效：哨兵节点必须连接下游")
    prompt_ids = {node["id"] for node in prompts}
    prompts_to_output = {
        node_id for node_id in prompt_ids if output_id in adj.get(node_id, [])
    }
    if prompts_to_output != prompt_ids:
        raise ValueError("所有提示词节点必须连接到输出节点")
    for node in factors:
        if not _reaches(adj, node["id"], prompt_ids):
            raise ValueError("因子节点必须连接到提示词节点")
    for node in data_apis:
        if not _reaches(adj, node["id"], prompt_ids):
            raise ValueError("数据接口节点必须连接到提示词节点")
    notify_ids = {node["id"] for node in notifies}
    if adj.get(output_id) and set(adj[output_id]) - notify_ids:
        raise ValueError(_WORKFLOW_EDGE_ERROR)
    for node in notifies:
        if adj.get(node["id"]):
            raise ValueError("通知节点必须是终端节点")
        if not any(
            node["id"] in adj[src]
            for src in prompt_ids
            | {output_id}
            | {n["id"] for n in nodes if n["type"] in {"watch", "gate"}}
        ):
            raise ValueError("通知节点必须连接在输出节点或提示词节点之后")
    if _reaches(adj, output_id, prompt_ids):
        raise ValueError("输出节点必须在提示词节点之后")
    texts = [node["data"].get("text") for node in prompts]
    if any(not isinstance(text, str) or not text.strip() for text in texts):
        raise ValueError("提示词节点正文不能为空")
    output = outputs[0]["data"]
    historical = definition.get("output_contract") or {}
    if not isinstance(historical, dict):
        historical = {}
    fmt = output.get("format", historical.get("format", "markdown"))
    if fmt not in _contract.OUTPUT_FORMATS:
        raise ValueError("工作流输出 format 仅支持 markdown/html")
    instructions = output.get("supplement", historical.get("instructions", ""))
    if not isinstance(instructions, str):
        raise TypeError("工作流输出补充要求必须是文本")
    return (
        "\n\n".join(text.strip() for text in texts),
        {
            "artifact_type": "report",
            "format": fmt,
            "instructions": instructions,
        },
        _factor_specs_in_topo_order(nodes, adj),
        _typed_specs_in_topo_order(nodes, adj, "data_api", _data_api_spec),
        _typed_specs_in_topo_order(
            nodes,
            adj,
            "notify",
            lambda node: {
                **_notify_spec(node),
                "input_types": sorted(
                    {by_id[src]["type"] for src in adj if node["id"] in adj[src]}
                ),
            },
        ),
    )


def validate_workflow_report(content: str, contract: dict) -> str:
    """Validate reader prose including HTML, without changing the legacy gate."""
    text = str(content or "").strip()
    fenced = re.fullmatch(r"```(?:markdown|md|html)?\s*\n(.*?)\n```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    if not text:
        raise ValueError("工作流未产出结论文档")
    try:
        json.loads(text)
    except ValueError:
        pass
    else:
        raise ValueError("工作流产物不能是纯 JSON")
    visible = re.sub(
        r"<(script|style)\b[^>]*>.*?</\1\s*>", "", text, flags=re.IGNORECASE | re.DOTALL
    )
    visible = re.sub(r"<!--.*?-->", "", visible, flags=re.DOTALL)
    visible = unescape(re.sub(r"<[^>]*>", "", visible))
    if not re.search(r"[\u4e00-\u9fff]", visible):
        raise ValueError("工作流产物缺少中文正文")
    try:
        json.loads(visible)
    except ValueError:
        pass
    else:
        raise ValueError("工作流产物不能是 HTML 包装的纯 JSON")
    if contract["format"] == "html" and not re.search(
        r"<(?:html|body|article|section|div|p|h[1-6])\b", text, re.IGNORECASE
    ):
        raise ValueError("工作流产物不是 HTML 文档")
    if WORKFLOW_INTERNAL_LEAK_RE.search(visible):
        raise ValueError("工作流产物包含内部执行细节")
    if contract["format"] == "markdown" and re.match(
        r"(?:<!doctype\s+html|<html\b|<article\b|<body\b)", text, re.IGNORECASE
    ):
        raise ValueError("工作流产物应为 Markdown")
    return text


def _run_coro(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: list[Any] = []

    def worker() -> None:
        try:
            box.append(asyncio.run(coro))
        except BaseException as exc:  # noqa: BLE001 - surface worker failure
            box.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    if box and isinstance(box[0], BaseException):
        raise box[0]
    return box[0]


def _truncate_factor_text(text: str, limit: int = _FACTOR_MATERIAL_LIMIT) -> str:
    compact = str(text or "").strip()
    return compact if len(compact) <= limit else compact[:limit]


def _insight_failure_reason(payload: Any) -> str:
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


def _factor_failure_line(spec: dict, reason: str) -> str:
    label = spec.get("label") or spec.get("factorKey") or "未知"
    return f"因子 {label} 取数失败：{reason}"


def _format_factor_success(spec: dict, payload: dict) -> str:
    text = _truncate_factor_text(str(payload.get("material_text") or ""))
    label = str(spec.get("label") or spec.get("factorKey") or "因子")
    window = spec.get("window")
    if window is not None:
        label = f"{label}（window={window}）"
    if not text:
        return f"{label}：无读数"
    return _truncate_factor_text(f"{label}：{text}")


def _collect_factor_materials(
    factor_nodes: list[dict],
    objective: str,
    *,
    cancel_event: threading.Event | None,
    deadline: float,
    tool_timeout_sec: float,
) -> str | None:
    if not factor_nodes:
        return None
    timeout = float(tool_timeout_sec or 0)
    screen_nodes = [spec for spec in factor_nodes if _is_screen_factor(spec)]
    screen_line = ""
    screen_ok = False
    if screen_nodes:
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("工作流执行已取消")
        if time.monotonic() >= deadline:
            screen_line = "全市场筛选失败：超出墙钟超时"
            screen_ok = False
        else:
            screen_line, screen_ok = _run_market_screen(
                screen_nodes, tool_timeout_sec=timeout
            )
    extracted = _extract_ts_code_from_prompt(objective)
    lines: list[str] = []
    failures = 0
    screen_emitted = False
    for spec in factor_nodes:
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("工作流执行已取消")
        if _is_screen_factor(spec):
            if screen_emitted:
                continue
            screen_emitted = True
            lines.append(screen_line or "全市场筛选失败：未知错误")
            if not screen_ok:
                failures += 1
            continue
        if time.monotonic() >= deadline:
            lines.append(_factor_failure_line(spec, "超出墙钟超时"))
            failures += 1
            continue
        factor_key = str(spec.get("factorKey") or "").strip()
        if not factor_key:
            lines.append(_factor_failure_line(spec, "未指定因子"))
            failures += 1
            continue
        kind = _factor_target_kind(factor_key)
        explicit_symbol = _as_optional_text(spec.get("symbol"))
        if kind == "security":
            ts_code = explicit_symbol or extracted
            if not ts_code:
                lines.append(_factor_failure_line(spec, _FACTOR_NO_TS_CODE))
                failures += 1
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
            payload = _run_coro(coro)
        except Exception as exc:  # noqa: BLE001 - degrade, never block the writer
            lines.append(_factor_failure_line(spec, str(exc) or type(exc).__name__))
            failures += 1
            continue
        fail_reason = _insight_failure_reason(payload)
        if fail_reason:
            lines.append(_factor_failure_line(spec, fail_reason))
            failures += 1
            continue
        lines.append(_format_factor_success(spec, payload))
    if not lines:
        return None
    if failures == len(lines):
        return _FACTOR_ALL_FAILED + "\n" + "\n".join(lines)
    return "\n".join(lines)


def _resolve_fin_path(
    spec: dict[str, Any], params: dict[str, Any] | None = None
) -> _fin_policy.BoundPath | None:
    """按 endpoint → legacyEndpoint 顺序找第一条能过策略的路径；模板段先用 params 绑定。

    返回 ``BoundPath``：``ok`` 为真表示可请求；``missing``/``invalid`` 非空表示模板段
    缺实参或实参非法（调用方决定推断或降级）；返回 None 表示没有任何候选路径可用。
    """
    method = str(spec.get("method") or "GET").upper()
    source = params if isinstance(params, dict) else spec.get("params")
    unbound: _fin_policy.BoundPath | None = None
    for candidate in (spec.get("endpoint"), spec.get("legacyEndpoint")):
        text = _as_optional_text(candidate)
        if not text:
            continue
        bound = _fin_policy.bind_fin_path_template(text, source)
        if not bound.ok:
            # 模板形状可绑定、只是缺实参：记住第一条，交给调用方推断。
            if (
                unbound is None
                and _fin_policy.fin_request_runnable_violation(text, method) is None
            ):
                unbound = bound
            continue
        if _fin_policy.fin_request_policy_violation(bound.path, method) is None:
            return bound
    return unbound


def _safe_fin_path(spec: dict[str, Any]) -> str:
    bound = _resolve_fin_path(spec)
    return bound.path if bound is not None and bound.ok else ""


def _query_params(params: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in params.items():
        if value is None:
            continue
        name = str(key)
        if isinstance(value, (dict, list)):
            out[name] = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        else:
            out[name] = value
    return out


def _compact_api_payload(payload: Any, limit: int = _DATA_API_MATERIAL_LIMIT) -> str:
    try:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        text = str(payload)
    return _truncate_factor_text(text, limit)


def _data_api_failure_line(spec: dict, reason: str) -> str:
    label = spec.get("label") or spec.get("apiKey") or "未知"
    return f"数据接口 {label} 取数失败：{reason}"


def _format_data_api_success(
    spec: dict,
    payload: Any,
    *,
    as_of_note: str = "",
    inferred: dict | None = None,
    path: str | None = None,
) -> str:
    label = str(spec.get("label") or spec.get("apiKey") or "数据接口")
    if path is None:
        path = _safe_fin_path(spec) or spec.get("endpoint") or ""
    prefix = f"数据接口 {label}"
    if path:
        prefix = f"{prefix}（{path}）"
    if inferred:
        note = "、".join(f"{key}={value}" for key, value in sorted(inferred.items()))
        prefix = f"{prefix}；参数由运行时推断：{note}"
    text = f"{prefix}：{_compact_api_payload(payload)}"
    if as_of_note:
        text = f"{text}；数据截至 {as_of_note}"
    return _truncate_factor_text(text, _DATA_API_MATERIAL_LIMIT)


def _params_without_date(params: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value for key, value in params.items() if str(key).casefold() != "date"
    }


def _data_api_missing_params(exc: BaseException | None) -> dict[str, str]:
    """Recognize only explicit missing query/path validation errors (v1/v2)."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return {}
    if exc.response.status_code not in {400, 422}:
        return {}
    try:
        payload = exc.response.json()
    except ValueError:
        return {}
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if not isinstance(detail, list):
        return {}
    missing = {}
    for item in detail:
        if not isinstance(item, dict):
            continue
        loc = item.get("loc")
        if (
            isinstance(loc, (list, tuple))
            and len(loc) == 2
            and loc[0] in ("query", "path")
            and isinstance(loc[1], str)
            and loc[1]
            and (
                item.get("type") in ("missing", "value_error.missing")
                or (
                    not item.get("type")
                    and str(item.get("msg", "")).casefold() == "field required"
                )
            )
        ):
            missing[loc[1]] = loc[0]
    return missing


def _infer_data_api_params(
    missing: dict[str, str],
    params: dict[str, Any],
    objective: str,
    *,
    allow_path: bool = False,
) -> dict[str, str]:
    """按契约 ``data_api.path_param_inference`` 的名字表推断缺失参数。

    ``allow_path`` 仅在本地绑定模板段时为真：fin-data 对具体路径报的 loc=path 缺失
    没有可替换的槽位，仍旧交给分析阶段处理。
    """
    inferred = {}
    for name, location in sorted(missing.items()):
        value = params.get(name)
        if value is not None and not (isinstance(value, str) and not value.strip()):
            continue
        if location != "query" and not (allow_path and location == "path"):
            continue
        if name in _fin_policy.SECURITY_PARAM_NAMES:
            target = _extract_ts_code_from_prompt(objective)
            if target and name == "ts_code":
                # Only ts_code requires an exchange suffix; preserve other aliases.
                target = resolve_asset_identity(
                    target, asset_kind="equity", market="CN"
                ).output("ts_code")
            if target:
                inferred[name] = target
        elif name in _fin_policy.DATE_PARAM_NAMES:
            inferred[name] = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
    return inferred


def _data_api_missing_line(
    spec: dict, missing: dict[str, str], *, path: str | None = None
) -> str:
    label = spec.get("label") or spec.get("apiKey") or "未知"
    method = str(spec.get("method") or "GET").upper()
    names = "、".join(sorted(missing))
    shown = _safe_fin_path(spec) if path is None else path
    return (
        f"接口 {label}（{method} {shown}）缺少必填参数：{names}；"
        "本次未注入材料。若该数据对结论必要，请在分析阶段自行调用 "
        "fin_data_query 获取（参数按任务上下文决定）"
    )


def _bind_data_api_path(
    spec: dict, raw_params: dict[str, Any], objective: str
) -> tuple[_fin_policy.BoundPath | None, dict[str, str], str | None]:
    """把节点 endpoint 解析为可请求路径：模板段先用 params 绑定，缺失则推断。

    返回 ``(bound, inferred, failure_line)``：``failure_line`` 非空即降级为一行材料说明。
    """
    bound = _resolve_fin_path(spec, raw_params)
    if bound is None:
        return None, {}, _data_api_failure_line(spec, "未指定或非法接口路径")
    if bound.ok:
        return bound, {}, None
    if bound.invalid:
        names = "、".join(bound.invalid)
        return None, {}, _data_api_failure_line(spec, f"路径参数值非法：{names}")
    inferred = _infer_data_api_params(
        dict.fromkeys(bound.missing, "path"), raw_params, objective, allow_path=True
    )
    still_missing = [name for name in bound.missing if name not in inferred]
    if still_missing:
        return (
            None,
            {},
            _data_api_missing_line(
                spec, dict.fromkeys(still_missing, "path"), path=bound.template
            ),
        )
    rebound = _resolve_fin_path(spec, {**raw_params, **inferred})
    if rebound is None or not rebound.ok:
        return None, {}, _data_api_failure_line(spec, "未指定或非法接口路径")
    return rebound, inferred, None


def _collect_data_api_materials(
    api_nodes: list[dict],
    objective: str = "",
    *,
    cancel_event: threading.Event | None,
    deadline: float,
    tool_timeout_sec: float,
) -> str | None:
    if not api_nodes:
        return None
    timeout = float(tool_timeout_sec or 0)
    lines: list[str] = []
    failures = 0
    for spec in api_nodes:
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("工作流执行已取消")
        if time.monotonic() >= deadline:
            lines.append(_data_api_failure_line(spec, "超出墙钟超时"))
            failures += 1
            continue
        node_params = spec.get("params") if isinstance(spec.get("params"), dict) else {}
        bound, path_inferred, bind_failure = _bind_data_api_path(
            spec, node_params, objective
        )
        if bind_failure is not None or bound is None:
            lines.append(
                bind_failure or _data_api_failure_line(spec, "未指定或非法接口路径")
            )
            failures += 1
            continue
        path = bound.path
        # 绑定进路径的参数不再进查询串/请求体；推断出的路径实参一并记入材料说明。
        raw_params = _fin_policy.query_params_without_bound(
            {**node_params, **path_inferred}, bound.bound
        )
        method = str(spec.get("method") or "GET").upper()
        query = _query_params(raw_params)
        payload = None
        fetch_error: BaseException | None = None
        try:
            if method == "POST":
                coro: Any = _fin_post_json(path, raw_params, timeout=timeout)
            else:
                coro = _fin_get_json(path, query, timeout=timeout)
            if timeout > 0:
                coro = asyncio.wait_for(coro, timeout=timeout)
            payload = _run_coro(coro)
        except Exception as exc:  # noqa: BLE001 - degrade, never block the writer
            fetch_error = exc
        missing = _data_api_missing_params(fetch_error)
        if missing:
            inferred = _infer_data_api_params(missing, raw_params, objective)
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError("工作流执行已取消")
            if inferred and time.monotonic() < deadline:
                merged = {**raw_params, **inferred}
                try:
                    if method == "POST":
                        # Validation loc=query must stay in the URL, not the JSON body.
                        retry = _fin_post_json(
                            path,
                            raw_params,
                            query=_query_params(merged),
                            timeout=timeout,
                        )
                    else:
                        retry = _fin_get_json(
                            path, _query_params(merged), timeout=timeout
                        )
                    if timeout > 0:
                        retry = asyncio.wait_for(retry, timeout=timeout)
                    payload = _run_coro(retry)
                except Exception as exc:  # noqa: BLE001 - hand unresolved data to analysis
                    missing.update(_data_api_missing_params(exc))
                    payload = None
                if payload is not None:
                    lines.append(
                        _format_data_api_success(
                            spec,
                            payload,
                            inferred={**path_inferred, **inferred},
                            path=path,
                        )
                    )
                    continue
            lines.append(_data_api_missing_line(spec, missing, path=path))
            failures += 1
            # Never cascade into the separate precious-metal latest-date retry.
            continue
        dated_metal = (
            method != "POST" and precious_metal_factors_path(path) and query.get("date")
        )
        first_error = (
            ""
            if fetch_error is None
            else (str(fetch_error) or type(fetch_error).__name__)
        )
        if dated_metal and is_precious_dated_request_miss(
            error=first_error,
            payload=payload,
            factor_key=str(query.get("factor") or ""),
            exc=fetch_error,
        ):
            try:
                retry = _fin_get_json(
                    path, _params_without_date(query), timeout=timeout
                )
                if timeout > 0:
                    retry = asyncio.wait_for(retry, timeout=timeout)
                payload = _run_coro(retry)
                fetch_error = None
            except Exception as exc:  # noqa: BLE001 - still degrade, never block
                fetch_error = exc
                payload = None
            else:
                if is_precious_dated_request_miss(
                    payload=payload,
                    factor_key=str(query.get("factor") or ""),
                ):
                    fetch_error = fetch_error or RuntimeError("无该日因子数据")
                else:
                    as_of = precious_payload_as_of(payload)
                    lines.append(
                        _format_data_api_success(
                            spec,
                            payload,
                            as_of_note=as_of or "最新可用日",
                            inferred=path_inferred,
                            path=path,
                        )
                    )
                    continue
        if fetch_error is not None:
            lines.append(_data_api_failure_line(spec, _screen_fail_reason(fetch_error)))
            failures += 1
            continue
        if payload is None:
            lines.append(_data_api_failure_line(spec, "返回无效"))
            failures += 1
            continue
        lines.append(
            _format_data_api_success(spec, payload, inferred=path_inferred, path=path)
        )
    if not lines:
        return None
    if failures == len(lines):
        return _DATA_API_ALL_FAILED + "\n" + "\n".join(lines)
    return "\n".join(lines)


def _join_warning(*parts: str | None) -> str | None:
    texts = [str(part).strip() for part in parts if part and str(part).strip()]
    return "\n".join(texts) if texts else None


def _send_workflow_node_notifications(
    notify_nodes: list[dict],
    *,
    user_id: int,
    task: dict[str, Any],
    content: str,
    run_id: int | None,
    analysis_content: str | None = None,
    output_path: str | None = None,
) -> str | None:
    """Send via notify nodes after a publishable draft. Failures become warnings."""
    from .notify import send_notification
    from .share_routes import ensure_artifact_share
    from .workflow_notifications import summarize_notification

    if not notify_nodes:
        return None
    notes: list[str] = []
    summaries: dict[str, str] = {}
    title = str(task.get("name") or "").strip() or "工作流通知"
    for spec in notify_nodes:
        channel = _as_optional_text(spec.get("channel"))
        if not channel:
            notes.append("通知节点未配置渠道，已跳过")
            continue
        try:
            input_types = set(spec.get("input_types") or ["output"])
            use_output = "output" in input_types
            if use_output and "prompt" in input_types:
                logger.warning(
                    "workflow notify dual inputs: output takes priority run_id=%s node_id=%s",
                    run_id,
                    spec.get("id"),
                )
            source_content = content if use_output else (analysis_content or content)
            if source_content not in summaries:
                summaries[source_content] = summarize_notification(source_content)
            summary = summaries[source_content]
            body = summary
            if use_output:
                try:
                    if not output_path or run_id is None:
                        raise ValueError("产物路径或运行编号缺失")
                    url = ensure_artifact_share(
                        user_id, int(task["id"]), run_id, output_path
                    )
                    body += f"\n\n完整产物：{url}"
                except Exception as exc:  # noqa: BLE001 - sharing must not block delivery
                    logger.warning(
                        "workflow artifact share failed run_id=%s: %s", run_id, exc
                    )
                    notes.append(f"产物分享链接生成失败：{exc}")
            result = send_notification(
                int(user_id),
                "workflow_notify",
                {
                    "title": title,
                    "body": body,
                    "task_name": title,
                    "summary": body,
                },
                task_notify_channel=channel,
                idempotency_key=f"workflow-notify-{run_id}-{spec.get('id') or channel}",
            )
        except Exception as exc:  # noqa: BLE001 - never block a finished draft
            notes.append(f"通知发送失败：{exc}")
            continue
        if not isinstance(result, dict) or not result.get("ok"):
            reason = ""
            if isinstance(result, dict):
                reason = str(result.get("error") or result.get("reason") or "").strip()
            notes.append(f"通知发送失败：{reason or '未知原因'}")
    return "\n".join(notes) if notes else None


def _output_instructions(contract: dict) -> str:
    format_instructions = (
        "必须输出完整 HTML 文档："
        "使用 <html><body> 包裹（或 <article>/<section> 结构），"
        "标题用 <h1>/<h2>/<h3>，段落用 <p>，列表用 <ul>/<ol>/<li>，表格用 <table>；"
        "除下述 chart 图表块外，禁止输出 Markdown 语法（# 标题、**加粗**、- 列表）；"
        "系统会用程序校验标签，非 HTML 将被判失败并要求重写。"
        if contract["format"] == "html"
        else "必须输出完整 Markdown 文档：使用 # 标题、**加粗**、- 列表；"
        "禁止输出 HTML 标签包裹；系统会用程序校验格式，"
        "非 Markdown 将被判失败并要求重写。"
    )
    return (
        f"输出格式：{contract['format']}。直接输出完整结论文档，"
        f"不用代码围栏包裹整篇文档、不加 JSON 包装或过程说明。{format_instructions}\n"
        f"补充要求：{contract['instructions']}\n\n{CHART_OUTPUT_INSTRUCTIONS}"
    )


def render_workflow_report(
    objective,
    contract,
    *,
    context,
    backend,
    settings,
    trace,
    factor_material=None,
    api_material=None,
):
    """One direct writer followed by a tool-free humanizer, sharing one allowance."""
    from .agent_tool_registry import TOOL_REGISTRY

    tools = filter_executor_tools(
        AUTOMATION_CHILD_TOOLS, get_automation_config().tool_groups
    )
    tools = [
        name
        for name in tools
        if name in TOOL_REGISTRY and TOOL_REGISTRY[name].access == "read"
    ]
    usage = {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0}
    tool_names, llm_round_ms = [], []
    warning = None
    draft = None
    humanizer = (SERVICE_DIR / "skills/humanizer-zh/SKILL.md").read_text(
        encoding="utf-8"
    )
    writer_objective = objective
    writer_system = _output_instructions(contract)
    chunks: list[str] = []
    extras: list[str] = []
    if factor_material:
        chunks.append(_FACTOR_MATERIAL_PREFIX + "\n" + factor_material)
        extras.append(_FACTOR_SYSTEM_EXTRA)
    if api_material:
        chunks.append(_DATA_API_MATERIAL_PREFIX + "\n" + api_material)
        extras.append(_DATA_API_SYSTEM_EXTRA)
    if chunks:
        writer_objective = "\n\n".join(chunks) + "\n\n" + objective
        writer_system = writer_system + "\n" + "\n".join(extras)
    for stage in ("writer", "humanizer"):
        if context["_cancel_event"].is_set():
            raise asyncio.CancelledError("工作流执行已取消")
        remaining = {
            "input_tokens": settings.workflow_input_tokens - usage["input_tokens"],
            "output_tokens": settings.workflow_output_tokens - usage["output_tokens"],
        }
        trace.record_event({"kind": "workflow_stage", "stage": stage})
        try:
            if stage == "writer" and min(remaining.values()) <= 0:
                raise ValueError("工作流独立预算已耗尽")
            if stage == "humanizer" and remaining["input_tokens"] <= 0:
                raise ValueError("工作流独立预算已耗尽")
            result = run_agent_sync(
                backend,
                writer_objective
                if stage == "writer"
                else (
                    "按去 AI 味规则编辑以下成稿，保留格式、事实、来源和风险。"
                    f"\n\n{draft}"
                ),
                role="executor",
                mode="workflow",
                max_iter=settings.workflow_max_rounds if stage == "writer" else 1,
                max_tokens=(
                    8_192
                    if stage == "humanizer"
                    else min(remaining["output_tokens"], 12_000)
                ),
                tools_allowlist=tools if stage == "writer" else [],
                context=context,
                system_extra=writer_system
                if stage == "writer"
                else _output_instructions(contract) + "\n\n" + humanizer,
                on_event=trace.record_event,
            )
            for key in usage:
                usage[key] += int(result.usage.get(key) or 0)
            tool_names.extend(result.tool_calls)
            llm_round_ms.extend(result.llm_round_ms)
            if context["_cancel_event"].is_set():
                raise asyncio.CancelledError("工作流执行已取消")
            if stage == "writer":
                draft = str(result.answer or "").strip()
                repair_hint = ""
                if result.error:
                    raise ValueError(result.error)
                if not draft:
                    repair_hint = f"上一轮未产出有效文档（{result.finish_reason}）。"
                elif result.finish_reason not in {"stop", "completed"}:
                    repair_hint = f"上一轮未正常结束（{result.finish_reason}）。"
                if draft:
                    try:
                        draft = validate_workflow_report(draft, contract)
                    except ValueError as exc:
                        repair_hint = f"上一稿未通过程序校验：{exc}。"
                if repair_hint:
                    # 修复轮是独立上下文（input 仅 system+objective），
                    # 不占用 writer 剩余预算，给固定保底额度，保证救援路径不被饿死。
                    result = run_agent_sync(
                        backend,
                        repair_hint
                        + "必须按输出格式要求重新输出完整结论文档。\n\n"
                        + writer_objective,
                        role="executor",
                        mode="workflow",
                        max_iter=1,
                        max_tokens=12_000,
                        tools_allowlist=[],
                        context=context,
                        system_extra=writer_system,
                        on_event=trace.record_event,
                    )
                    for key in usage:
                        usage[key] += int(result.usage.get(key) or 0)
                    tool_names.extend(result.tool_calls)
                    llm_round_ms.extend(result.llm_round_ms)
                    if context["_cancel_event"].is_set():
                        raise asyncio.CancelledError("工作流执行已取消")
                    if result.error:
                        raise ValueError(result.error)
                    repaired = str(result.answer or "").strip()
                    if not repaired:
                        raise ValueError(
                            f"修复轮未产出有效文档（{result.finish_reason}）"
                        )
                    draft = validate_workflow_report(repaired, contract)
                context["_workflow_analysis_content"] = draft
            else:
                if result.error or (
                    result.finish_reason not in {"stop", "completed"}
                    and not str(result.answer or "").strip()
                ):
                    raise ValueError(
                        result.error or f"成稿未正常结束：{result.finish_reason}"
                    )
                draft = validate_workflow_report(result.answer, contract)
        except Exception as exc:
            if stage != "humanizer" or draft is None:
                raise
            # A publishable draft can be partial, never completed without humanization.
            draft = validate_workflow_report(draft, contract)
            warning = f"成稿编辑未完成：{exc}"
    return draft, warning, usage, tool_names, llm_round_ms


def has_data_branch(graph: dict) -> bool:
    """Detect data sources or a root-to-prompt/output path avoiding watches."""
    nodes = {node["id"]: node for node in graph["nodes"]}
    if any(
        node["type"] in {"data_script", "data_api", "data_factor"}
        for node in nodes.values()
    ):
        return True
    children = {key: [] for key in nodes}
    targets = set()
    for edge in graph["edges"]:
        children[edge["source"]].append(edge["target"])
        targets.add(edge["target"])
    pending = list(nodes.keys() - targets)
    seen = set()
    while pending:
        key = pending.pop()
        if key in seen or nodes[key]["type"] == "watch":
            continue
        seen.add(key)
        if nodes[key]["type"] in {"prompt", "output"}:
            return True
        pending.extend(children[key])
    return False


def workflow_activation(
    definition: dict, trigger: str, watch_node_id: str | None = None
) -> tuple[set[str] | None, dict]:
    from .workflow_sentinels import SENTINEL_TYPES, workflow_graph

    graph = workflow_graph(definition)
    sentinels = [n for n in graph["nodes"] if n["type"] in SENTINEL_TYPES]
    materials = [
        n["id"] for n in graph["nodes"] if n["type"] in {"data_api", "data_factor"}
    ]
    eligible = None
    if trigger == "watch":
        if not any(
            n["id"] == watch_node_id and n["type"] == "watch" for n in sentinels
        ):
            raise ValueError("watch 触发必须指定有效的 watch_node_id")
        eligible = {watch_node_id}
    elif trigger in {"schedule", "manual"} and has_data_branch(graph):
        eligible = {n["id"] for n in sentinels if n["type"] != "watch"}
    return eligible, {
        "trigger": trigger,
        "watchNodeId": watch_node_id,
        "eligible": [
            n["id"] for n in sentinels if eligible is None or n["id"] in eligible
        ],
        "materialEligible": [] if trigger == "watch" else materials,
        "skipped": [
            n["id"]
            for n in sentinels
            if eligible is not None and n["id"] not in eligible
        ]
        + (materials if trigger == "watch" else []),
    }


def run_workflow_task(
    task_id: int,
    trigger: str,
    extra_prompt: str | None = None,
    user_id: int | None = None,
    run_id: int | None = None,
    started: datetime | None = None,
    cancel_event: threading.Event | None = None,
    watch_node_id: str | None = None,
) -> dict[str, Any]:
    """Load the latest definition, render, persist, notify and finalize the run."""
    from .automation_runner import (
        _finalize_run_safely,
        _insert_run,
        _load_task,
        _notify_run_result,
        _now_local,
        _now_text,
        _run_sync_with_timeout,
        _user_cancel_requested,
        automation_artifact_stem,
        charge_automation_run,
        resolve_automation_backend,
    )
    from .scripts_runner import notify_enabled
    from .workflow_sentinels import NoHit, evaluate_sentinels

    started = started or _now_local()
    uid = int(user_id or 0)
    task = None
    root = trace = None
    output_path = output_name = error = warning = None
    content = None
    notify_nodes: list[dict] = []
    usage, tool_names, llm_round_ms = {}, [], []
    sentinel = {"results": [], "materials": None}
    activation = None
    status, stage = "failed", "load"
    try:
        task = _load_task(task_id)
        if task is None:
            raise ValueError("任务不存在")
        uid = int(task["user_id"])
        if run_id is None:
            run_id = _insert_run(
                task_id=task_id,
                user_id=uid,
                status="running",
                trigger=trigger,
                started_at=_now_text(started),
                finished_at=None,
                output_path=None,
                output_name=None,
                error=None,
                task_name=task.get("name"),
            )
        definition = task.get("definition") or {}
        if isinstance(definition, str):
            definition = json.loads(definition)
        stage = "graph"
        settings = get_workflow_config()
        # Create an audit directory even when graph validation fails.
        root = create_run_workspace(
            uid,
            task_id,
            run_id,
            task_definition=definition,
            config_snapshot=asdict(settings),
        )
        trace = AutomationRunTraceWriter(
            run_root=root,
            user_id=uid,
            task_id=task_id,
            run_id=run_id,
            trace_id=f"workflow-{run_id}",
        )
        trace.record_start({"track": "workflow"})
        objective, contract, factor_nodes, data_api_nodes, notify_nodes = (
            parse_workflow(definition)
        )
        eligible, activation = workflow_activation(definition, trigger, watch_node_id)
        trace.record_event({"kind": "workflow_activation", **activation})
        if trigger == "watch":
            factor_nodes, data_api_nodes = [], []
        root = create_run_workspace(
            uid,
            task_id,
            run_id,
            output_contract=contract,
        )
        if extra_prompt:
            objective += f"\n\n补充要求：{extra_prompt}"
        cancel = cancel_event or threading.Event()
        deadline = time.monotonic() + settings.workflow_wall_timeout_sec
        stage = "sentinel"
        sentinel = evaluate_sentinels(
            definition,
            task_id,
            cancel_event=cancel,
            deadline=deadline,
            user_id=uid,
            eligible=eligible,
            task_name=task.get("name") or "",
        )
        for result in sentinel["results"]:
            trace.record_event({"kind": "workflow_sentinel", **result})
        if not sentinel["hit"]:
            raise NoHit()
        if trigger == "watch":
            event = next(r for r in sentinel["results"] if r["nodeId"] == watch_node_id)
            sentinel["materials"] = "\n".join(
                filter(
                    None,
                    [
                        sentinel["materials"],
                        json.dumps(event.get("detail"), ensure_ascii=False),
                        event.get("notificationText"),
                    ],
                )
            )
        backend = resolve_automation_backend()
        stage = "factor"
        factor_material = _run_sync_with_timeout(
            lambda: _collect_factor_materials(
                factor_nodes,
                objective,
                cancel_event=cancel,
                deadline=deadline,
                tool_timeout_sec=_DEFAULT_TOOL_TIMEOUT_SEC,
            ),
            context={"_cancel_event": cancel},
            timeout_sec=max(0.001, deadline - time.monotonic()),
            role_key="workflow-factor",
        )
        stage = "data_api"
        api_material = _run_sync_with_timeout(
            lambda: _collect_data_api_materials(
                data_api_nodes,
                objective,
                cancel_event=cancel,
                deadline=deadline,
                tool_timeout_sec=_DEFAULT_TOOL_TIMEOUT_SEC,
            ),
            context={"_cancel_event": cancel},
            timeout_sec=max(0.001, deadline - time.monotonic()),
            role_key="workflow-data-api",
        )
        if sentinel["materials"]:
            api_material = "\n".join(
                filter(
                    None, [api_material, "脚本优先采纳材料：\n" + sentinel["materials"]]
                )
            )
        context = {
            "user_id": uid,
            "task_id": task_id,
            "run_id": run_id,
            "run_workspace": str(root),
            "_run_workspace": str(root),
            "_trace_tool_call": trace.record_tool_call,
            "_cancel_event": cancel,
            "_hard_deadline_monotonic": deadline,
            "_tool_timeout_sec": _DEFAULT_TOOL_TIMEOUT_SEC,
            "_workflow_runtime": True,
            "_workflow_wrapup_window_sec": settings.workflow_wrapup_window_sec,
            "_workflow_final_instruction": (
                _output_instructions(contract)
                + "。立即停止一切工具调用，直接输出完整结论文档；"
                "不得写计划、不得描述过程或下一步动作。"
            ),
            "_automation_config": {
                "compress_threshold_chars": 30_000,
                "context_hard_limit_chars": 400_000,
                "context_output_reserve_chars": 64_000,
                "context_input_budget_chars": 336_000,
            },
        }
        tool_groups = getattr(get_automation_config(), "tool_groups", None)
        if isinstance(tool_groups, Mapping):
            # Registry binding requires a dict from trusted runtime configuration.
            context["_automation_config"]["tool_groups"] = dict(tool_groups)
        stage = "render"
        content, warning, usage, tool_names, llm_round_ms = _run_sync_with_timeout(
            lambda: render_workflow_report(
                objective,
                contract,
                context=context,
                backend=backend,
                settings=settings,
                trace=trace,
                factor_material=factor_material,
                api_material=api_material,
            ),
            context=context,
            timeout_sec=max(0.001, deadline - time.monotonic()),
            role_key="workflow",
        )
        if context["_cancel_event"].is_set():
            raise asyncio.CancelledError("工作流执行已取消")
        stage = "persist"
        content = validate_workflow_report(content, contract)
        persisted = prepare_persisted_report(
            content, contract, title=task.get("name") or "分析报告"
        )
        write_run_report(root, persisted)
        artifact = write_artifact(
            uid,
            automation_artifact_stem(task.get("name") or "任务"),
            persisted,
            Path(report_artifact_relpath(contract)).suffix.lstrip("."),
            task_id=task_id,
            run_id=run_id,
        )
        output_path, output_name = str(artifact["path"]), str(artifact["name"])
        _update_manifest(root, lambda manifest: manifest.update(artifact_copy=artifact))
        status = "partial" if warning else "completed"
        try:
            charge_automation_run(
                user_id=uid,
                run_id=run_id,
                model_key=backend,
                usage=usage,
                prompt=objective,
                answer=content,
            )
        except Exception:
            logger.exception("workflow billing failed run_id=%s", run_id)
        if notify_nodes and content:
            stage = "notify"
            notify_warning = _send_workflow_node_notifications(
                notify_nodes,
                user_id=uid,
                task=task,
                content=content,
                run_id=run_id,
                analysis_content=context.get("_workflow_analysis_content"),
                output_path=output_path,
            )
            if notify_warning:
                warning = _join_warning(warning, notify_warning)
                status = "partial"
    except NoHit:
        status = "no_hit"
    except (Exception, asyncio.CancelledError) as exc:
        status = "failed"
        error = str(exc) or "工作流执行已取消"
        logger.warning(
            "workflow failed run_id=%s stage=%s: %s",
            run_id,
            stage,
            error,
            exc_info=True,
        )
    finally:
        # Existing DB CHECK / scheduler / notification contracts use success.
        storage_status = "success" if status == "completed" else status
        run_id = _finalize_run_safely(
            run_id,
            task_id=task_id,
            user_id=uid,
            status=storage_status,
            trigger=trigger,
            started_at=_now_text(started),
            finished_at=_now_text(),
            output_path=output_path,
            output_name=output_name,
            error=error,
            task_name=(task or {}).get("name"),
            warning=warning,
            track="workflow",
            stage_failed=stage if error else None,
            tool_names=tool_names,
            llm_round_ms=llm_round_ms,
            usage_breakdown={"workflow": usage},
            final_action=status,
            outcome_status=storage_status
            if status in {"completed", "partial"}
            else None,
        )
        if sentinel["results"] or activation is not None:
            from .db import get_conn

            # Keep the public list of node results; add the run summary once.
            stored_results = [dict(result) for result in sentinel["results"]]
            if activation is not None:
                if not stored_results:
                    stored_results.append({"kind": "workflow_activation"})
                stored_results[0]["activation"] = activation
            with get_conn() as conn:
                conn.execute(
                    "UPDATE automation_run SET sentinel_results = ? WHERE id = ?",
                    (json.dumps(stored_results, ensure_ascii=False), run_id),
                )
        if _user_cancel_requested(task_id):
            status = storage_status = "failed"
            error = "用户终止"
            output_path = output_name = None
        if root:
            try:
                _update_manifest(
                    root,
                    lambda manifest: manifest.update(
                        status=status,
                        error=error,
                        usage=usage,
                        sentinel_results=sentinel["results"],
                    ),
                )
            except Exception:
                logger.exception(
                    "workflow manifest finalization failed run_id=%s", run_id
                )
        if trace:
            trace.record_event(
                {"kind": "workflow_finished", "status": status, "error": error}
            )
        if (
            status != "no_hit"
            and task
            and notify_enabled(task, None)
            and not notify_nodes
        ):
            try:
                _notify_run_result(
                    task,
                    storage_status,
                    run_id,
                    output_path,
                    output_name,
                    error,
                    warning=warning,
                    outcome_status=storage_status
                    if status in {"completed", "partial"}
                    else None,
                )
            except Exception:
                logger.exception("workflow notification failed run_id=%s", run_id)
    return {
        "skipped": False,
        "run_id": run_id,
        "status": status,
        "storage_status": storage_status,
        "sentinel_results": sentinel["results"],
        "output_path": output_path,
        "output_name": output_name,
        "error": error,
        "warning": warning,
        "manifest_path": str(root / "manifest.json") if root else None,
    }
