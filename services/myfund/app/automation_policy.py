# -*- coding: utf-8 -*-
"""自动化稳定性政策：能力谱、工具白名单、失败语义、规划/执行门槛。

灵活性落在谱字段组合；运行时内核只认政策，不认「再跑一遍大工具面 agent」。
"""
from __future__ import annotations

import json
from typing import Any, Mapping, Optional

FETCH_VALUES = frozenset({"quote", "kline", "news", "funds", "estimates", "none"})
COMPUTE_VALUES = frozenset(
    {"threshold", "event", "exposure", "overlap", "none", "custom"}
)
JUDGE_VALUES = frozenset({"none", "script", "llm"})
EMIT_VALUES = frozenset({"silent_if_miss", "always_report", "harness_rewrite"})

# 无人值守 executor：快照已在 prompt / 磁盘上，默认只开只读快照。
AUTOMATION_EXECUTOR_TOOLS = ("read_snapshot_file",)
# needs_harness 润色：禁止再探索取数。
HARNESS_POLISH_TOOLS: tuple[str, ...] = ()

DATA_UNAVAILABLE = "数据源不可用"
FAILED_NOTIFY_PREFIX = "任务执行失败"
SCRIPT_FAIL_NO_AI = "脚本阶段失败，已按默认政策中止（未召回 AI）"

# W1–F3 预置谱；task_type 只是别名。
TYPE_SPECTRUM: dict[str, dict[str, str]] = {
    "W3_CONDITION": {
        "fetch": "quote",
        "compute": "threshold",
        "judge": "none",
        "emit": "silent_if_miss",
    },
    "W1_WATCH_TIME": {
        "fetch": "quote",
        "compute": "event",
        "judge": "llm",
        "emit": "harness_rewrite",
    },
    "W2_WATCH_REASON": {
        "fetch": "none",
        "compute": "none",
        "judge": "none",
        "emit": "harness_rewrite",
    },
    "W4_PORTFOLIO_REVIEW": {
        "fetch": "none",
        "compute": "none",
        "judge": "none",
        "emit": "harness_rewrite",
    },
    "W5_INDUSTRY_CHAIN": {
        "fetch": "quote",
        "compute": "threshold",
        "judge": "none",
        "emit": "silent_if_miss",
    },
    "W6_SCHEDULED_REPORT": {
        "fetch": "quote",
        "compute": "none",
        "judge": "none",
        "emit": "harness_rewrite",
    },
    "F1_FUND_PREVIEW": {
        "fetch": "funds",
        "compute": "exposure",
        "judge": "none",
        "emit": "harness_rewrite",
    },
    "F1_EPS": {
        "fetch": "funds",
        "compute": "exposure",
        "judge": "none",
        "emit": "harness_rewrite",
    },
    "F2_EST_ALERT": {
        "fetch": "estimates",
        "compute": "threshold",
        "judge": "none",
        "emit": "harness_rewrite",
    },
    "F3_LOOKTHROUGH": {
        "fetch": "funds",
        "compute": "overlap",
        "judge": "none",
        "emit": "harness_rewrite",
    },
}

PARAM_KEYS = frozenset(
    {
        "symbol",
        "market",
        "field",
        "operator",
        "threshold",
        "interval",
        "symbols",
        "user_id",
        "port_threshold",
        "fund_threshold",
        "cooldown_minutes",
        "full_holdings",
        "weight_mode",
        "weights",
        "skip_session_check",
        "ai_explain_on_fail",
    }
)

_UPSTREAM_MARKERS = (
    DATA_UNAVAILABLE,
    "超时",
    "timeout",
    "ECONNREFUSED",
    "Connection refused",
    "连接拒绝",
    "upstream",
    "行情接口",
)


def _as_mapping(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def spectrum_for_type(task_type: str) -> dict[str, str]:
    spec = TYPE_SPECTRUM.get(str(task_type or "").strip())
    if spec:
        return dict(spec)
    return {
        "fetch": "none",
        "compute": "none",
        "judge": "none",
        "emit": "harness_rewrite",
    }


def normalize_spectrum(raw: Any, task_type: str = "") -> dict[str, str]:
    base = spectrum_for_type(task_type)
    extra = _as_mapping(raw)
    out = dict(base)
    for key, allowed in (
        ("fetch", FETCH_VALUES),
        ("compute", COMPUTE_VALUES),
        ("judge", JUDGE_VALUES),
        ("emit", EMIT_VALUES),
    ):
        val = str(extra.get(key) or "").strip()
        if val in allowed:
            out[key] = val
    return out


def resolve_spectrum(
    pkg: Optional[Mapping[str, Any]] = None,
    task: Optional[Mapping[str, Any]] = None,
) -> dict[str, str]:
    task = task or {}
    pkg = pkg or {}
    task_type = str(task.get("task_type") or pkg.get("task_type") or "")
    raw = pkg.get("spectrum")
    if not raw:
        raw = _as_mapping(task.get("params")).get("spectrum")
    return normalize_spectrum(raw, task_type)


def requires_task_package(task_type: str) -> bool:
    """有 TYPE_SPECS 模板的类型必须带着 task.json 跑，禁止无包 LLM 轨。"""
    from .build_planner import TYPE_SPECS

    return str(task_type or "").strip() in TYPE_SPECS


def allows_llm_track(task_type: str) -> bool:
    from .build_planner import HARNESS_ONLY_TYPES

    return str(task_type or "").strip() in HARNESS_ONLY_TYPES


def plan_is_ready(result: Any, task_type: str) -> bool:
    """规划结果是否允许任务 active。"""
    if not isinstance(result, dict):
        return False
    if result.get("planned"):
        return True
    reason = str(result.get("reason") or "")
    if reason == "exists":
        return True
    if reason == "harness" and allows_llm_track(task_type):
        return True
    return False


def ai_explain_on_fail(
    task: Optional[Mapping[str, Any]] = None,
    pkg: Optional[Mapping[str, Any]] = None,
) -> bool:
    """脚本/判定失败时是否召回 executor。默认关。"""
    sources = []
    if isinstance(pkg, Mapping):
        sources.append(pkg)
        sources.append(_as_mapping(pkg.get("params")))
    if isinstance(task, Mapping):
        sources.append(task)
        sources.append(_as_mapping(task.get("params")))
    for src in sources:
        if src.get("ai_explain_on_fail") in (True, 1, "1", "true", "True"):
            return True
    return False


def budget_for_emit(emit: str) -> tuple[float, int]:
    """(timeout_sec, max_iter)。判定类短墙钟；报告类沿用 180/12。"""
    kind = str(emit or "").strip()
    if kind == "silent_if_miss":
        return 30.0, 4
    if kind == "always_report":
        return 180.0, 12
    return 180.0, 12


def format_script_fail_error(
    stage: str,
    error: str,
    *,
    fallback_tried: bool = False,
) -> str:
    detail = (error or "脚本失败").strip().replace("\n", " ")[:200]
    extra = "；备用源降级也失败" if fallback_tried else ""
    stage_name = (stage or "script").strip() or "script"
    return f"{DATA_UNAVAILABLE}（{stage_name}）{extra}：{detail}"


def format_failed_notify(error: Optional[str]) -> str:
    detail = (error or "未知错误").strip()[:240]
    if detail.startswith(DATA_UNAVAILABLE) or detail.startswith(FAILED_NOTIFY_PREFIX):
        return detail
    return f"{FAILED_NOTIFY_PREFIX}：{detail}"


def is_upstream_error(error: Optional[str]) -> bool:
    text = error or ""
    return any(marker.lower() in text.lower() for marker in _UPSTREAM_MARKERS)


def sanitize_fix_params(raw: Any, current: Optional[Mapping[str, Any]] = None) -> dict:
    """只保留已知参数键；禁止把任意字段写进任务包。"""
    incoming = _as_mapping(raw)
    base = dict(current or {})
    for key, val in incoming.items():
        if key in PARAM_KEYS:
            base[key] = val
    return base
