# -*- coding: utf-8 -*-
"""自动化稳定性政策：能力谱、工具白名单、失败语义、规划/执行门槛。

灵活性落在谱字段组合；运行时内核只认政策，不认「再跑一遍大工具面 agent」。
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping, Optional

from .factor_catalog import FACTOR_GROUP_REF_PREFIX, extract_factor_group_refs

FETCH_VALUES = frozenset({"quote", "kline", "news", "funds", "estimates", "none"})
COMPUTE_VALUES = frozenset(
    {"threshold", "event", "exposure", "overlap", "none", "custom"}
)
JUDGE_VALUES = frozenset({"none", "script", "llm"})
EMIT_VALUES = frozenset({"silent_if_miss", "always_report", "harness_rewrite"})

# 当前 run manifest 与旧快照读取；有无输入文件都保留，便于按路径取数。
AUTOMATION_SNAPSHOT_TOOLS = ("read_run_file", "read_snapshot_file")
# iFund exposes 12 tools.  Eleven are GET-only and inherit the existing
# funds_etf switch; ifund_ai_analyze writes fund_ai_analysis and is deliberately
# absent from every automation allowlist.
IFUND_READONLY_AUTOMATION_TOOLS = (
    "ifund_list",
    "ifund_search",
    "ifund_types",
    "ifund_detail",
    "ifund_nav",
    "ifund_holdings",
    "ifund_industry_map",
    "ifund_trade_calendar",
    "ifund_trade_dates_latest",
    "ifund_linkage",
    "ifund_health",
)
IFUND_MUTATING_TOOLS = frozenset({"ifund_ai_analyze"})
AUTOMATION_CHILD_DENIED_TOOLS = frozenset(
    {
        "ifund_ai_analyze",
        "memory_save",
        "ask_user",
        "propose_task",
        "create_bot_schedule",
        "create_bot_price_alert",
        "suggest_price_alert_migration",
        "migrate_prompt_price_watch",
        "dispatch_to_expert",
        "send_to_bot",
        # Specialist dispatch is a parent control-plane capability.  A child
        # must never recursively expand its own tool surface or budget.
        "dispatch_subagent",
    }
)
AUTOMATION_CHILD_INDEX_TOOLS = (
    "data_index_search",
    "fin_data_catalog",
    "fin_data_query",
)
# 自动化 executor/child 拥有已批准的全部只读数据访问权。具名工具只是
# 高频捷径；长尾能力由常驻的语义索引 + catalog + query 动态发现，不把
# 45-57 个 schema 全量挂进每个 child 上下文。分组仍用于管理员总开关，
# 写/交互工具则在 policy 与 runtime handler allowlist 两层硬隔离。
AUTOMATION_TOOL_GROUPS: dict[str, tuple[str, ...]] = {
    "run_workspace": (
        "read_run_file",
        "read_snapshot_file",
    ),
    "skills_guides": (
        "load_analysis_guide",
        "list_skills",
        "read_skill",
    ),
    "general_data_web": (
        *AUTOMATION_CHILD_INDEX_TOOLS,
        # Typed research gateways still enforce each underlying data-category
        # switch in their handlers; this group only exposes their schemas.
        "product_analysis",
        "product_analysis_section",
        "web_search",
        "web_fetch",
        "agim_now",
    ),
    "market_quotes": (
        "quote_a_realtime",
        "quote_hk_realtime",
        "quote_us_realtime",
        "quote_index_realtime",
        "kline_a_daily",
        "kline_hk_daily",
        "web_quote",
        "stock_daily_basic",
    ),
    "financials": (
        "fina_indicator",
        "fina_statement",
    ),
    "capital_flows": (
        "moneyflow",
        "flow_trade",
    ),
    "research_news": (
        "research",
        "announcements",
        "news",
        "corporate_events",
    ),
    "funds_etf": (
        "fund_nav",
        "fund_basic",
        "fund_portfolio",
        "etf_daily",
        *IFUND_READONLY_AUTOMATION_TOOLS,
    ),
    "catalog_watchlist": (
        "stock_search",
        "stock_dossier",
        "watchlist_funds",
        "watchlist_list",
        "watchlist_groups",
    ),
    "user_myfunds": (
        "myfunds_list",
        "myfunds_summary",
        "myfunds_quotes",
    ),
    "factor_reading": (
        "factor_insight",
        "factor_screen",
    ),
}

# 工作流引用因子分组：suggested_tools / dimensions 写 factor_group:tech。
# 前缀本身不是工具名，不得进入 AUTOMATION_CHILD_TOOLS。


def assignment_factor_group_keys(assignment: Mapping[str, Any] | None) -> list[str]:
    """Return factor_group:<key> refs from an assignment without expanding tools."""

    return extract_factor_group_refs(assignment or {})

_AUTOMATION_TOOL_GROUP_DESCRIPTIONS: dict[str, str] = {
    "run_workspace": "读取当前运行产物与快照文件（只读）。",
    "skills_guides": "读取分析指南与技能说明（只读）。",
    "general_data_web": (
        "通过结构化数据索引与公开 Web 双源取数（只读；不注入写入或交互工具）。"
    ),
    "market_quotes": "读取 A/H/美股及指数行情、K 线与每日指标（只读）。",
    "financials": "读取财务指标与三大财务报表（只读）。",
    "capital_flows": "读取资金流向与交易资金特征（只读）。",
    "research_news": (
        "读取研报、公告、内部新闻与公司事件；新闻结论需与公开 Web 双源核验（只读）。"
    ),
    "funds_etf": "读取基金与 ETF 基础、净值、持仓及联动数据（只读）。",
    "catalog_watchlist": "读取证券目录、综述与自选列表（只读）。",
    "user_myfunds": (
        "读取用户在持仓页录入的真实持仓、成本聚合与市值/收益（只读）。"
        "与策略组合快照、自选清单不是同一套数据。"
    ),
    "factor_reading": (
        "读取股票因子的当前值、市场分位与判读口径，并按单因子对全市场排序筛选"
        "（只读；仅覆盖 A 股，港美股无因子数据）。"
    ),
}


def automation_tool_group_metadata(
    enabled_groups: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Export ordered, read-only metadata for the child tool-group surface."""
    enabled = enabled_groups or {}
    return [
        {
            "name": name,
            "enabled": enabled.get(name, True) is not False,
            "members": list(members),
            "description": _AUTOMATION_TOOL_GROUP_DESCRIPTIONS.get(
                name, "子代理只读工具组；不注入写入或交互工具。"
            ),
        }
        for name, members in AUTOMATION_TOOL_GROUPS.items()
    ]


AUTOMATION_PROMPT_FETCH_TOOLS = tuple(
    tool for tools in AUTOMATION_TOOL_GROUPS.values() for tool in tools
)
# 兼容旧名。
AUTOMATION_EXECUTOR_TOOLS = AUTOMATION_PROMPT_FETCH_TOOLS
# 兼容旧调用：不再表示「空白润色名单」。
HARNESS_POLISH_TOOLS = AUTOMATION_PROMPT_FETCH_TOOLS

# Parent control calls never fetch data.  The final report writer is different:
# it runs as a read-only harness over the accepted child material and may fetch
# a missing presentation/decision datum without scheduling another child.
AUTOMATION_PARENT_PLAN_TOOLS: tuple[str, ...] = ()
AUTOMATION_PARENT_RESULT_TOOLS = ("read_child_result",)


def report_writer_tools_for(
    tool_groups: Mapping[str, Any] | None = None,
) -> list[str]:
    """Return the read-only tool surface mounted for final report writing.

    ``read_child_result`` exposes only schema/hash-validated terminal results;
    the remaining tools are the same DB-filtered read surface available to an
    automation child.  Mutation and interaction tools stay denied by both this
    policy and the runtime allowlist boundary.
    """
    return list(dict.fromkeys(("read_child_result", *child_tools_for(tool_groups))))


def automation_parent_tools_for(
    tool_groups: Mapping[str, Any] | None = None,
) -> list[str]:
    """Read-only report surface plus the parent-only specialist control plane."""

    return [*report_writer_tools_for(tool_groups), "dispatch_subagent"]


# Worker surface is deliberately smaller than the legacy executor surface.  It
# keeps run-local reads plus the high-signal structured sources, and excludes
# arbitrary child-result reads and task mutation tools by construction.
_CHILD_TOOL_GROUPS = (
    "run_workspace",
    "skills_guides",
    # Child assignments may explicitly require public web research (notably
    # foreign-listed issuers that the structured quote/catalogue tools do not
    # cover).  Keep the group DB-switchable, but do not silently remove it from
    # the worker surface while it is enabled in automation_config.
    "general_data_web",
    "market_quotes",
    "financials",
    "capital_flows",
    "research_news",
    "funds_etf",
    "catalog_watchlist",
    # Factor reads are A-share only and read-only; without this group the worker
    # surface cannot rank or percentile anything, which silently degrades every
    # factor-driven assignment to a "data gap" report.
    "factor_reading",
    # Portfolio-scoped assignments ("check my holdings") are the most common
    # automation shape.  Holding this group back from workers made them report
    # "no target to inspect" while the data was available to the parent.  It is
    # the user's own read-only data, so the worker surface keeps it.
    "user_myfunds",
)
AUTOMATION_CHILD_TOOLS = tuple(
    tool
    for group_name in _CHILD_TOOL_GROUPS
    for tool in AUTOMATION_TOOL_GROUPS[group_name]
    if tool not in {"read_child_result", "read_snapshot_file"}
)

RETRIEVAL_LEDGER_IGNORED_TOOLS = frozenset(
    {
        "read_run_file",
        "read_snapshot_file",
        "read_child_result",
        "load_analysis_guide",
        "list_skills",
        "read_skill",
        "data_index_search",
        "fin_data_catalog",
        "agim_now",
    }
)

# Calendar-aware policies can override these values from task/package data_plan.
# These are conservative fallbacks used by the orchestration gate.
AUTOMATION_FRESHNESS_DAYS = {
    "realtime": 15.0 / (24 * 60),
    "quote": 15.0 / (24 * 60),
    "daily": 3.0,
    "fund_nav": 3.0,
    "news": 30.0,
    "research": 30.0,
    "financial": 180.0,
}

_NEWS_DIMENSION_RE = re.compile(
    r"新闻|资讯|快讯|早报|晨报|公告|消息面|\bnews\b|\bmorning\s+(?:brief|report)\b",
    re.IGNORECASE,
)
_EMPTY_NEWS_CONCLUSION_RE = re.compile(
    r"(?:当日|当天|今日|本日)?(?:暂无|未有|没有|无)(?:[^。；;\n]{0,24})"
    r"(?:新闻|资讯|快讯|消息)|"
    r"(?:新闻|资讯|快讯|消息)(?:[^。；;\n]{0,24})"
    r"(?:暂无|未有|没有|为空|无匹配|无结果)",
    re.IGNORECASE,
)
_WEB_NEWS_EVIDENCE_RE = re.compile(
    r"web_search|web_fetch|\bweb\b|https?://|外部新闻|公开网页", re.IGNORECASE
)
_INTERNAL_NEWS_EVIDENCE_RE = re.compile(
    r"(?:^|[^A-Za-z])news(?:$|[^A-Za-z])|ths_flash|aspd|内部新闻|快讯源|内部源",
    re.IGNORECASE,
)


def is_news_dimension(value: Any) -> bool:
    """Return whether a required dimension asks for news-like evidence."""
    return bool(_NEWS_DIMENSION_RE.search(str(value or "")))


def news_empty_conclusion_lacks_web_evidence(
    required_dimensions: Any,
    conclusion: Any,
    evidence_sources: Any,
) -> bool:
    """Enforce F1: an empty-news conclusion needs explicit public-web evidence."""
    dimensions = (
        required_dimensions
        if isinstance(required_dimensions, (list, tuple, set, frozenset))
        else [required_dimensions]
    )
    if not any(is_news_dimension(item) for item in dimensions):
        return False
    if not _EMPTY_NEWS_CONCLUSION_RE.search(str(conclusion or "")):
        return False
    sources = (
        evidence_sources
        if isinstance(evidence_sources, (list, tuple, set, frozenset))
        else [evidence_sources]
    )
    return not any(_WEB_NEWS_EVIDENCE_RE.search(str(item or "")) for item in sources)


def _news_source_families(evidence_sources: Any) -> set[str]:
    sources = (
        evidence_sources
        if isinstance(evidence_sources, (list, tuple, set, frozenset))
        else [evidence_sources]
    )
    families: set[str] = set()
    for item in sources:
        text = str(item or "")
        is_web = bool(_WEB_NEWS_EVIDENCE_RE.search(text))
        if is_web:
            families.add("web")
        elif _INTERNAL_NEWS_EVIDENCE_RE.search(text):
            families.add("internal")
    return families


def news_lacks_dual_source_evidence(
    required_dimensions: Any,
    conclusion: Any,
    evidence_sources: Any,
    covered_dimensions: Any = None,
) -> bool:
    """News claims (non-empty, covered) need internal + public-web families."""
    dimensions = (
        required_dimensions
        if isinstance(required_dimensions, (list, tuple, set, frozenset))
        else [required_dimensions]
    )
    news_required = [item for item in dimensions if is_news_dimension(item)]
    if not news_required:
        return False
    if covered_dimensions is not None:
        covered = (
            covered_dimensions
            if isinstance(covered_dimensions, (list, tuple, set, frozenset))
            else [covered_dimensions]
        )
        if not any(is_news_dimension(item) for item in covered):
            return False
    if _EMPTY_NEWS_CONCLUSION_RE.search(str(conclusion or "")):
        return False
    return len(_news_source_families(evidence_sources)) < 2


def orchestration_contract_ready(
    task: Mapping[str, Any] | None = None,
    pkg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Empty-pipeline tasks may enter orchestration only with a measurable contract.

    Disk packages remain optional. A non-empty prompt is accepted as the
    equivalent gate for already-published prompt-track tasks.
    """
    sources: list[Mapping[str, Any]] = []
    prompt_parts: list[str] = []
    for raw in (pkg, task):
        if not isinstance(raw, Mapping):
            continue
        sources.append(raw)
        prompt_parts.append(str(raw.get("prompt") or ""))
        prompt_parts.append(str(raw.get("description") or ""))
        definition = raw.get("definition")
        if isinstance(definition, Mapping):
            sources.append(definition)
            prompt_parts.append(str(definition.get("prompt") or ""))
            prompt_parts.append(str(definition.get("description") or ""))
            analysis = definition.get("analysis")
            if isinstance(analysis, Mapping):
                sources.append(analysis)
        draft = raw.get("creator_task_draft")
        if isinstance(draft, Mapping):
            sources.append(draft)
        params = _as_mapping(raw.get("params"))
        if params:
            sources.append(params)

    has_dimensions = False
    has_output = False
    for src in sources:
        required = src.get("required_dimensions")
        if _contract_texts(required, question=True):
            has_dimensions = True
        dimensions = src.get("dimensions")
        if isinstance(dimensions, Mapping) and _contract_texts(
            dimensions.get("required"), question=True
        ):
            has_dimensions = True
        output = src.get("output_contract")
        if isinstance(output, Mapping) and output:
            has_output = True
        elif str(output or "").strip():
            has_output = True
    if has_dimensions or has_output:
        return {"ok": True, "reasons": []}
    if any(part.strip() for part in prompt_parts):
        return {"ok": True, "reasons": [], "prompt_only": True}
    return {
        "ok": False,
        "reasons": ["空 pipeline 缺少 required_dimensions/output_contract/prompt"],
    }


def child_tools_for(tool_groups: Mapping[str, Any] | None = None) -> list[str]:
    """Return the DB-filtered all-readonly, parent-tool-free worker allowlist."""
    return filter_executor_tools(AUTOMATION_CHILD_TOOLS, tool_groups)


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
    return [*filter_executor_tools(AUTOMATION_PROMPT_FETCH_TOOLS), "dispatch_subagent"]


def filter_executor_tools(
    tools: list[str] | tuple[str, ...],
    tool_groups: Mapping[str, Any] | None = None,
) -> list[str]:
    """Apply DB-backed group switches while preserving the caller's tool order."""
    if tool_groups is None:
        try:
            from .automation_config import get_automation_config

            tool_groups = get_automation_config().tool_groups
        except Exception:
            tool_groups = None
    enabled = {
        name: True if tool_groups is None else bool(tool_groups.get(name, True))
        for name in AUTOMATION_TOOL_GROUPS
    }
    disabled_tools = {
        tool
        for name, group_tools in AUTOMATION_TOOL_GROUPS.items()
        if not enabled[name]
        for tool in group_tools
    }
    return [
        str(tool)
        for tool in tools
        if str(tool) not in disabled_tools
        and str(tool) not in AUTOMATION_CHILD_DENIED_TOOLS
    ]


DATA_UNAVAILABLE = "数据源不可用"
FAILED_NOTIFY_PREFIX = "任务执行失败"
SCRIPT_FAIL_NO_AI = "脚本阶段失败，已按默认政策中止（未召回 AI）"

# task_type 仅是创建/API 层分类标签。执行时只读 task.json 明写的 pipeline、
# judge、needs_harness 与 params；不得从这里派生任何运行分支。
TYPE_SPECTRUM: dict[str, dict[str, str]] = {
    "W1_WATCH_TIME": {"display_name": "盯到某个时点"},
    "W2_WATCH_REASON": {"display_name": "按理由跟踪"},
    "W3_CONDITION": {"display_name": "条件触发"},
    "W4_PORTFOLIO_REVIEW": {"display_name": "组合体检"},
    "W5_INDUSTRY_CHAIN": {"display_name": "产业链跟踪"},
    "W6_SCHEDULED_REPORT": {"display_name": "定时研报"},
    "F1_EPS": {"display_name": "EPS 预期"},
    "F1_FUND_PREVIEW": {"display_name": "基金盘前解读"},
    "F2_EST_ALERT": {"display_name": "基金估算预警"},
    "F3_LOOKTHROUGH": {"display_name": "基金穿仓分析"},
}

LEGACY_FALLBACK_PARAM_KEYS = frozenset(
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
    """旧调用兼容：不再按 type 返回执行策略，只返回中性值。"""
    _ = task_type
    return {
        "fetch": "none",
        "compute": "none",
        "judge": "none",
        "emit": "harness_rewrite",
    }


def normalize_spectrum(raw: Any, task_type: str = "") -> dict[str, str]:
    # task_type 参数仅保留签名兼容，运行策略只能来自任务定义里的显式 spectrum。
    base = spectrum_for_type("")
    _ = task_type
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
    raw = pkg.get("spectrum")
    if not raw:
        raw = _as_mapping(task.get("params")).get("spectrum")
    return normalize_spectrum(raw)


def requires_task_package(task_type: str) -> bool:
    """兼容旧调用：统一管线允许无磁盘包任务使用内存任务定义。"""
    _ = task_type
    return False


def allows_llm_track(task_type: str) -> bool:
    """兼容旧调用：所有分类都进入同一管线并最终调用 Task Agent。"""
    _ = task_type
    return True


def plan_is_ready(result: Any, task_type: str) -> bool:
    """规划结果是否允许任务 active；类型不参与判断。"""
    _ = task_type
    return isinstance(result, dict) and bool(result.get("planned"))


_GENERIC_QUESTION_FRAGMENTS = (
    "关于",
    "当前证据",
    "支持的",
    "核心结论",
    "任务涉及的",
    "关键事实",
    "最新变化",
    "证据边界",
    "分别",
    "需要核验",
    "哪些证据",
    "是什么",
    "如何",
)
_VERIFICATION_SIGNAL_RE = re.compile(
    r"比较|计算|统计|列出|逐项|数值|阈值|条件|日期|时间窗|来源|口径|单位|"
    r"变动依据|差异|截至|发布|确认|识别|是否"
)
_SEMANTIC_TOKEN_RE = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]{2,}")


def _contract_value(raw: Any) -> Any:
    return raw.get("value") if isinstance(raw, Mapping) else raw


def _contract_texts(raw: Any, *, question: bool = False) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    values: list[str] = []
    for item in raw:
        value = item.get("question") if question and isinstance(item, Mapping) else None
        if value is None:
            value = _contract_value(item)
        if isinstance(value, (list, tuple)):
            candidates = value
        else:
            candidates = (value,)
        for candidate in candidates:
            text = " ".join(str(candidate or "").split())
            if text:
                values.append(text)
    return values


def _blocking_unresolved(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    fields: list[str] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        blocking = item.get("blocking")
        if blocking is not True and blocking != 1 and str(blocking).lower() != "true":
            continue
        field = str(item.get("field") or "unknown").strip() or "unknown"
        fields.append(field)
    return fields


def _semantic_core(text: str) -> str:
    core = " ".join(str(text or "").split())
    for fragment in _GENERIC_QUESTION_FRAGMENTS:
        core = core.replace(fragment, "")
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", core).lower()


def _semantic_units(text: str) -> set[str]:
    units: set[str] = set()
    for token in _SEMANTIC_TOKEN_RE.findall(_semantic_core(text)):
        lowered = token.lower()
        if re.fullmatch(r"[a-z0-9]+", lowered):
            units.add(lowered)
            continue
        units.update(
            lowered[index : index + 2]
            for index in range(max(1, len(lowered) - 1))
        )
    return units


def _dimension_assessment(
    objective: str,
    question: str,
    data_requirements: list[str],
    *,
    trusted_contract: bool = False,
) -> dict[str, bool]:
    """Assess structure rather than matching language-specific full sentences."""

    objective_compact = re.sub(r"\s+", "", objective)
    question_compact = re.sub(r"\s+", "", question)
    objective_embedded = bool(
        objective_compact and objective_compact in question_compact
    )
    residue = question_compact.replace(objective_compact, "", 1)
    generic_residue = not _semantic_core(residue)
    related = (
        objective_embedded
        or bool(_semantic_units(objective) & _semantic_units(question))
        or (trusted_contract and bool(_semantic_core(question)))
    )
    evidence_text = " ".join([question, *data_requirements])
    verifiable = bool(_VERIFICATION_SIGNAL_RE.search(evidence_text)) and related
    return {
        "objective_embedded": objective_embedded,
        "generic_residue": generic_residue,
        "related": related,
        "verifiable": verifiable,
    }


def plan_lint(task: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate the Creator contract before a built task may become active."""
    payload = task if isinstance(task, Mapping) else {}
    draft = payload.get("creator_task_draft")
    if not isinstance(draft, Mapping):
        definition = payload.get("definition")
        draft = (
            definition.get("creator_task_draft")
            if isinstance(definition, Mapping)
            else None
        )
    if not isinstance(draft, Mapping):
        return {"ok": True, "reasons": [], "skipped": True}

    reasons: list[str] = []
    objective = " ".join(str(_contract_value(draft.get("objective")) or "").split())
    dimensions = draft.get("dimensions")
    raw_required = (
        dimensions.get("required") if isinstance(dimensions, Mapping) else None
    )
    required = _contract_texts(raw_required, question=True)
    if not required:
        reasons.append("required_dimensions: 必答问题不能为空")

    data_requirements = _contract_texts(draft.get("data_requirements"))
    required_sources = [
        str(item.get("source") or "") if isinstance(item, Mapping) else ""
        for item in raw_required or []
    ]
    assessments = [
        _dimension_assessment(
            objective,
            item,
            data_requirements,
            trusted_contract=(
                index < len(required_sources)
                and required_sources[index] in {"template", "system_default"}
            ),
        )
        for index, item in enumerate(required)
    ]
    if assessments:
        if any(item["generic_residue"] for item in assessments):
            reasons.append("required_dimensions: 必答问题不能是万金油模板")
        if any(
            item["objective_embedded"] and item["generic_residue"]
            for item in assessments
        ):
            reasons.append(
                "required_dimensions: 必答问题不得抄写或内含 objective 全文"
            )
        if any(not item["related"] or not item["verifiable"] for item in assessments):
            reasons.append("required_dimensions: 必答问题须与目标相关且可验证")

    scope = draft.get("scope")
    scope_values: list[str] = []
    if isinstance(scope, Mapping):
        for key in ("included", "excluded"):
            value = _contract_value(scope.get(key))
            if isinstance(value, (list, tuple)):
                scope_values.extend(
                    str(item).strip() for item in value if str(item).strip()
                )
            elif str(value or "").strip():
                scope_values.append(str(value).strip())
    has_structured_boundary = bool(assessments) and all(
        item["related"] for item in assessments
    )
    if not objective or (not scope_values and not has_structured_boundary):
        reasons.append("scope: objective 必须有明确纳入或排除边界")

    has_embedded_evidence_contract = bool(assessments) and all(
        item["verifiable"] for item in assessments
    )
    if not data_requirements and not has_embedded_evidence_contract:
        reasons.append("data_requirements: 缺少可验证的数据或证据要求")

    blocking = _blocking_unresolved(draft.get("unresolved"))
    if blocking:
        reasons.append("unresolved: 存在 blocking 字段（" + "、".join(blocking) + "）")

    return {
        "ok": not reasons,
        "reasons": list(dict.fromkeys(reasons)),
        "skipped": False,
        "dimension_assessments": assessments,
    }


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


def judge_timeout_for_emit(emit: str) -> float | None:
    """仅保留 silent_if_miss 的 30s 判定预算；绝不用于 Agent。"""
    return 30.0 if str(emit or "").strip() == "silent_if_miss" else None


def budget_for_emit(emit: str) -> tuple[float | None, None]:
    """旧调用兼容；轮次语义已废止，第二项固定为 None。"""
    return judge_timeout_for_emit(emit), None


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


def declared_param_keys(*sources: Mapping[str, Any] | None) -> frozenset[str]:
    """Resolve the first explicit task/package parameter declaration."""

    for source in sources:
        if not isinstance(source, Mapping):
            continue
        candidates = [source]
        definition = source.get("definition")
        if isinstance(definition, Mapping):
            candidates.append(definition)
        for candidate in candidates:
            raw = candidate.get("allowed_params")
            schema = candidate.get("parameter_schema")
            if raw is None and isinstance(schema, Mapping):
                raw = schema.get("allowed_params")
                if raw is None and isinstance(schema.get("properties"), Mapping):
                    raw = list(schema["properties"])
            if isinstance(raw, (list, tuple, set)):
                declared = frozenset(
                    str(item).strip() for item in raw if str(item).strip()
                )
                return declared
    return LEGACY_FALLBACK_PARAM_KEYS


def sanitize_fix_params(
    raw: Any,
    current: Optional[Mapping[str, Any]] = None,
    *,
    package: Optional[Mapping[str, Any]] = None,
    task: Optional[Mapping[str, Any]] = None,
    allowed_params: Any = None,
) -> dict:
    """Only retain parameters declared by the task package or definition schema."""

    incoming = _as_mapping(raw)
    base = dict(current or {})
    explicit = (
        {"allowed_params": allowed_params} if allowed_params is not None else None
    )
    allowed = declared_param_keys(explicit, package, task)
    for key, val in incoming.items():
        if key in allowed:
            base[key] = val
    return base
