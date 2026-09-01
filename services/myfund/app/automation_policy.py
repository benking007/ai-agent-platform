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

# 磁盘快照读取；有无快照都保留，便于优先读文件再补数。
AUTOMATION_SNAPSHOT_TOOLS = ("read_snapshot_file",)
# 自动化 executor 取数面：具名行情/基本面 + skill / fin_data_query / 联网。
# 仍排除 ask_user / propose_task（无人值守不创建或改任务）。
# 有快照时作补数面，无快照时作主取数面。有无快照不锁工具。
AUTOMATION_PROMPT_FETCH_TOOLS = (
    "read_snapshot_file",
    "load_analysis_guide",
    "list_skills",
    "read_skill",
    "fin_data_query",
    "web_search",
    "web_fetch",
    "agim_now",
    "quote_a_realtime",
    "quote_hk_realtime",
    "quote_us_realtime",
    "quote_index_realtime",
    "kline_a_daily",
    "kline_hk_daily",
    "web_quote",
    "stock_daily_basic",
    "fina_indicator",
    "fina_statement",
    "moneyflow",
    "research",
    "announcements",
    "news",
    "flow_trade",
    "corporate_events",
    "fund_nav",
    "fund_basic",
    "fund_portfolio",
    "etf_daily",
    "stock_search",
    "stock_dossier",
    "watchlist_funds",
    "watchlist_list",
    "watchlist_groups",
)
# 兼容旧名。
AUTOMATION_EXECUTOR_TOOLS = AUTOMATION_PROMPT_FETCH_TOOLS
# 兼容旧调用：不再表示「空白润色名单」。
HARNESS_POLISH_TOOLS = AUTOMATION_PROMPT_FETCH_TOOLS


def executor_data_hint(*, has_snapshot: bool, fetch: str = "") -> str:
    """写入 executor 提示词的取数策略。有无快照只改这段话，不改工具面。"""
    fetch_s = str(fetch or "").strip()
    if fetch_s and fetch_s != "none":
        need = f"策略 fetch={fetch_s} 仍需要的字段"
    else:
        need = "任务说明仍需要的字段"
    banned = "不要创建或修改任务。"
    if has_snapshot:
        return (
            "【取数策略】已有快照，以快照为主；"
            f"快照缺少或{need}，再用只读行情/基本面工具补取，便于分析。取够即停。"
            + banned
        )
    return (
        "【取数策略】无预取快照。"
        f"直接按策略取数（{need}），用只读行情/基本面工具取完后立即分析。取够即停。"
        + banned
    )


def executor_tools_for(
    *,
    fetch: str = "",
    has_snapshot: bool = False,
    polish: bool = False,
    prompt_track: bool = False,
) -> list[str]:
    """Executor 只读取数面。

    有快照：快照为主，工具按策略补数。
    无快照：直接按策略用工具取数再分析。
    ``has_snapshot`` / ``polish`` / ``prompt_track`` 只保留调用兼容，不再锁死工具。
    ``fetch`` 写入提示词策略，不在这里再切一份更窄的白名单。
    """
    _ = (fetch, has_snapshot, polish, prompt_track)
    return list(AUTOMATION_PROMPT_FETCH_TOOLS)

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
        "fetch": "quote",
        "compute": "none",
        "judge": "none",
        "emit": "harness_rewrite",
    },
    "W4_PORTFOLIO_REVIEW": {
        "fetch": "funds",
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
