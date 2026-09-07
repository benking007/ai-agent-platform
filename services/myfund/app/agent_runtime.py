# -*- coding: utf-8 -*-
"""自建 function-calling agent 循环。事件字段与 chat.py 解析对齐。"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import mimetypes
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config
from .agent_prompts import (
    NO_TOOLS_ROLES,
    AgentsConstraintsError,
    UnknownAgentRoleError,
    canonicalize_role,
    clean_answer,
    gate_for_role,
    resolve_system_prompt,
)
from .agent_prompts import (
    load_agents_constraints as _load_agents_constraints,
)
from .agent_tools import (
    TOOL_REGISTRY,
    bind_tool_context_args,
    openai_tools,
    register_ifund_mcp,
    register_user_data_mcp,
)
from .automation_policy import (
    AUTOMATION_CHILD_DENIED_TOOLS,
    automation_parent_tools_for,
)
from .llm import LLMError, chat_completion
from .model_routing import resolve_model_route
from .orchestration_core import billable_input_tokens, strip_unparsed_tool_call_xml
from .validation_contracts import (
    validate_validation_contract,
    validation_contract_defaults,
)

logger = logging.getLogger(__name__)

CONTEXT_CHAR_LIMIT = max(
    1, int(getattr(config, "AGENT_CONTEXT_CHAR_LIMIT", 1_000_000) or 1_000_000)
)
INPUT_CHAR_BUDGET = max(
    1, int(getattr(config, "AGENT_INPUT_BUDGET_CHARS", 300_000) or 300_000)
)
OUTPUT_CHAR_RESERVE = max(
    0, int(getattr(config, "AGENT_OUTPUT_RESERVE_CHARS", 64_000) or 64_000)
)
CONTEXT_INPUT_LIMIT = max(
    1,
    min(
        INPUT_CHAR_BUDGET,
        max(1, CONTEXT_CHAR_LIMIT - OUTPUT_CHAR_RESERVE),
    ),
)
COMPRESS_CHAR_LIMIT = min(80_000, CONTEXT_INPUT_LIMIT)
HISTORY_CHAR_LIMIT = 24_000
HISTORY_ITEM_CHAR_LIMIT = 6_000
SYSTEM_CHAR_BUDGET = 40_000
HISTORY_CHAR_BUDGET = 100_000
_HISTORY_TRUNCATE_NOTE = "\n…[已截断]"
TOOL_PREVIEW_CHARS = 400
_NUM_LINE_RE = re.compile(r"[\d.%％]+")
TOOL_ARGS_CHAR_LIMIT = 80
TOOL_RESULT_FILE_THRESHOLD_CHARS = 2_000
TOOL_RESULT_FILE_PREVIEW_CHARS = 300
COMPRESS_SUMMARY_PREFIX = "[上下文压缩]"
COMPRESS_SUMMARY_NOTE = "[上下文压缩] 已压缩 {n} 轮工具调用（{m} 次）："
RESTORED_ASSISTANT_PREFIX = "[历史助手回复（非 thinking 协议轮）]"
IMAGE_MAX_BYTES = 8 * 1024 * 1024

# 确定性快照/参考数据：同一 run_agent 内同参结果不变，重复注入只会挤掉上下文。
# 实时行情 / 搜索 / 新闻 / 研报 / 健康检查等易变工具绝不入此集合。
DEDUP_TOOLS = frozenset(
    {
        "watchlist_funds",
        "watchlist_list",
        "watchlist_groups",
        "load_analysis_guide",
        "ifund_detail",
        "ifund_holdings",
        "ifund_list",
        "fund_basic",
        "fund_portfolio",
    }
)
LIVE_TOOL_PREFIXES = ("quote_", "news", "web_search", "web_fetch", "web_quote")
LIVE_TOOLS = frozenset(
    {
        "agim_now",
        "news",
        "moneyflow",
        "research",
        "announcements",
        "kline_a_daily",
        "kline_hk_daily",
        "fund_nav",
        "ifund_nav",
    }
)
DEDUP_PLACEHOLDER = (
    "[该工具同一参数已调用过，结果相同，勿重复调用；需要新数据请换参数]"
)
LOOP_GUARD_STREAK = 3
LOOP_GUARD_ANSWER = (
    "数据获取持续失败/重复，分析已提前结束。可能原因：行情数据源（fin-data）"
    "暂时不可用或网络异常。建议稍后重试；已获取的部分数据见上方记录。"
)
LOOP_GUARD_FINISH_REASON = "loop_guard"
# 软收尾指令：loop_guard/上游不可达首次触发时注入，引导 agent 基于已有数据收尾，
# 而不是直接一句兜底文案终止。agent 若仍不听话（继续取数），第二轮再硬停。
WRAPUP_INSTRUCTION = (
    "数据获取已连续失败或重复（可能是行情数据源暂时不可用）。"
    "请立即停止调用任何工具，基于当前已获取的信息撰写分析结论。要求："
    "1) 有多少数据就分析多少，禁止编造缺失数据；"
    "2) 在结论开头说明本次分析受限的原因（如行情数据源暂时不可用）；"
    "3) 给出明确的后续建议（何时重试、可替代查看方式）。"
)
LLM_TIMEOUT_INSTRUCTION = (
    "上一轮模型调用超时。请立即停止继续长思考/取数，基于已有信息输出结论。"
)
TRUNCATED_OUTPUT_INSTRUCTION = (
    "上一条输出因长度限制被截断。请基于已获取的数据直接输出完整报告正文，"
    "不要再调用任何工具，也不要描述计划或过程。"
)
CANCELLED_NOTICE = "[已取消] 墙钟超时，本轮剩余工具未执行。"
GRACEFUL_STOP_NOTICE = "[停止派发] 已收到收尾信号，本轮不再执行新工具。"
TOOL_TIMEOUT_NOTICE = (
    "[工具超时] {name} 未在 {timeout:g} 秒内返回；"
    "请跳过该数据源，基于已有信息作答并明确说明数据缺口。"
)
TOOL_FAILURE_STREAK_LIMIT = 5
TOOL_SKIPPED_NOTICE = (
    "[工具跳过] {name} 已连续失败/超时/返回空结果 {limit} 次，"
    "本轮剩余任务不再使用该工具；请改用其它工具或基于已有材料收尾。"
)
FINALIZE_WITH_AVAILABLE_MATERIAL_INSTRUCTION = (
    "主执行预算或轮次已结束，现已禁用工具。请立即基于已有结果输出最终答案；"
    "明确标注超时或缺失的数据，禁止编造，不要再描述计划或请求工具。"
)
CHILD_GRACEFUL_FINALIZE_INSTRUCTION = (
    "这是最终一次模型调用，工具已经禁用。只输出一个合法 JSON 对象，不要解释、不要 "
    "markdown 围栏、不要继续计划或请求工具；回复的第一个字符必须是 {，最后一个字符必须是 }。"
    "顶层只允许 schema_version、status、coverage、facts、calculations、gaps、errors、summary、runtime。"
    "schema_version 必须为 1；status 只能是 success 或 partial。coverage 必须复用 assignment 的完整 "
    "required_dimensions，并准确拆分 covered_dimensions 与 missing_dimensions。把已有工具证据中的可验证"
    "结论写入 facts；evidence_path 必须引用已取得的 inputs/ 或 derived/tool_outputs/ 文件。"
    "保留已完成事实，未完成项写入 gaps/errors；即使证据不完整也必须返回当前最佳 result.json，禁止编造。"
)
CHILD_SOFT_TIMEOUT_SEC = 150.0
CHILD_HARD_TIMEOUT_SEC = 180.0
# fin-data / 外部数据源连接级故障标记（用于上游不可达独立计数，不依赖结果签名）
UPSTREAM_DOWN_MARKERS = (
    "fin-data 上游不可达",
    "上游不可达",
    "All connection attempts failed",
    "Connection refused",
    "ConnectionError",
)
# 正常业务空结果标记：查无命中/无数据是合理探索结果，不命中签名护栏；
# 连续 EMPTY_RESULT_STREAK 轮全空才走软收尾（引导换思路，而非硬拦）。
EMPTY_RESULT_MARKERS = (
    "未找到搜索结果",
    "查询结果为空",
    "无数据",
)
EMPTY_RESULT_STREAK = 8
_TOOL_FAILURE_MARKERS = (
    "工具执行失败",
    "工具执行超时",
    "工具超时",
    "查询失败",
    "搜索失败",
    "抓取失败",
    "上游不可达",
    "暂不可用",
)
_MARKDOWN_HEADING_RE = re.compile(r"(?m)^\s*#")
_PLAN_TEXT_RE = re.compile(
    r"\b(?:Let me|I (?:will|need|should))\b|"
    r"接下来|我将|我要|首先|现在我需要|让我(?:获取|继续)|接下来补充|"
    r"我先查询|还需要(?:确认|获取)|待补充",
    re.IGNORECASE,
)
_CHINESE_REPORT_FEATURE_RE = re.compile(
    r"报告|分析|结论|建议|风险|行情|数据|价格|涨跌|趋势|观点|估值|持仓|财报|"
    r"机会|市场|摘要|表现|策略|原因|影响|支撑|压力"
)

# run_agent 的轻量终态分类。字符串常量方便日志/测试消费，也避免引入完整状态机。
FINAL = "FINAL"
TOOL_REQUEST = "TOOL_REQUEST"
TRUNCATED = "TRUNCATED"
CONTENT_FILTERED = "CONTENT_FILTERED"
PROTOCOL_ERROR = "PROTOCOL_ERROR"
MAX_ITER_INCOMPLETE = "MAX_ITER_INCOMPLETE"


def _normalize_finish_reason(finish_reason: Any) -> str:
    """归一化 OpenAI 兼容接口的 finish_reason，未知值原样保留为小写。"""
    return str(finish_reason or "").strip().lower()


def _classify_termination(
    finish_reason: Any,
    calls: list[dict[str, Any]],
    content: str,
) -> str:
    """按 finish_reason / 工具调用 / 内容分类单轮响应。

    ``content`` 保留在签名中是为了让分类的输入契约显式覆盖三元组；
    空内容仍交给 FINAL 分支的过程文本检查处理。
    """
    del content
    if calls:
        return TOOL_REQUEST
    reason = _normalize_finish_reason(finish_reason)
    if reason == "stop":
        return FINAL
    if reason in {"length", "max_tokens"}:
        return TRUNCATED
    if reason == "content_filter":
        return CONTENT_FILTERED
    if reason == "max_iter":
        return MAX_ITER_INCOMPLETE
    # tool_calls/function_call、end_turn、空值及未知值都不能在无 calls 时
    # 被误判为完成：前两类更接近协议错误，end_turn 在 OpenAI 兼容层中
    # 也要求再次确认最终正文。
    return PROTOCOL_ERROR


def _is_plan_like_content(content: str) -> bool:
    """识别没有标题的计划/过程文本，避免把它当作最终报告。"""
    text = str(content or "").strip()
    if not text or _MARKDOWN_HEADING_RE.search(text):
        return False
    return bool(_PLAN_TEXT_RE.search(text)) or (
        len(text) < 80 and not _CHINESE_REPORT_FEATURE_RE.search(text)
    )


def _result_matches_any(text: str, markers: tuple[str, ...]) -> bool:
    return any(m in (text or "") for m in markers)


def _is_document_tool_result(value: str) -> bool:
    return len(value) > 400 or bool(_MARKDOWN_HEADING_RE.search(value))


def _has_explicit_tool_failure_prefix(value: str) -> bool:
    prefixes = (*_TOOL_FAILURE_MARKERS, "fin-data 上游不可达")
    for prefix in prefixes:
        if not value.startswith(prefix):
            continue
        suffix = value[len(prefix) : len(prefix) + 1]
        if not suffix or suffix.isspace() or suffix in ":：（(":
            return True
    return value.startswith("[工具超时]")


def _tool_result_empty(text: str) -> bool:
    """识别短文本业务空结果；长正文中的同名词不算空载荷。"""
    value = str(text or "").strip()
    if not value or _is_document_tool_result(value):
        return False
    try:
        payload = json.loads(value)
    except (TypeError, ValueError):
        return _result_matches_any(value, EMPTY_RESULT_MARKERS)
    if not isinstance(payload, dict):
        return False
    if (
        payload.get("error")
        or payload.get("ok") is False
        or payload.get("success") is False
    ):
        return False
    if payload.get("ok") is not True and payload.get("success") is not True:
        return False
    data_keys = ("data", "items", "rows", "results")
    present = [key for key in data_keys if key in payload]
    return bool(present) and all(payload.get(key) in (None, [], {}) for key in present)


def _tool_result_failed(text: str) -> bool:
    """识别硬失败；业务空结果与正文回显不计入连续失败。"""
    value = str(text or "").strip()
    if not value:
        return True
    try:
        payload = json.loads(value)
    except (TypeError, ValueError):
        if _is_document_tool_result(value):
            return _has_explicit_tool_failure_prefix(value)
        return _result_matches_any(value, _TOOL_FAILURE_MARKERS)
    if _result_matches_any(value, _TOOL_FAILURE_MARKERS):
        return True
    if payload in (None, [], {}):
        return True
    if isinstance(payload, dict):
        if payload.get("error"):
            return True
        if payload.get("ok") is False or payload.get("success") is False:
            return True
        if payload.get("ok") is True or payload.get("success") is True:
            return False
        data_keys = ("data", "items", "rows", "results")
        present = [key for key in data_keys if key in payload]
        if present and all(payload.get(key) in (None, [], {}) for key in present):
            return True
    return False


def build_deterministic_chat_summary(
    user_prompt: str,
    *,
    events: Iterable[Any] | None = None,
    tool_calls: Iterable[str] | None = None,
    reason: str = "",
    elapsed_sec: float | None = None,
    attempt_count: int | None = None,
) -> str:
    """Build the non-LLM, evidence-only terminal summary for ordinary chat.

    This is the last-resort invariant: provider failures, empty tool payloads and
    exhausted budgets must still leave a truthful, non-empty answer.  It never
    infers an investment conclusion from a failed or empty tool response.
    """

    def _field(item: Any, name: str) -> Any:
        if isinstance(item, dict):
            return item.get(name)
        return getattr(item, name, None)

    event_items = list(events or [])
    tool_events: list[tuple[str, str]] = []
    for event in event_items:
        if str(_field(event, "kind") or "") != "tool":
            continue
        text = re.sub(r"\s+", " ", str(_field(event, "text") or "")).strip()
        label = str(_field(event, "label") or "工具").strip() or "工具"
        tool_events.append((label, text))

    specialist_materials: list[str] = []
    specialist_calls: list[str] = []
    for event in event_items:
        if str(_field(event, "kind") or "") != "subagent_terminal":
            continue
        if str(_field(event, "status") or "").lower() not in {"success", "partial"}:
            continue
        summary = re.sub(r"\s+", " ", str(_field(event, "summary") or "")).strip()
        raw_claims = _field(event, "claims")
        claims = raw_claims if isinstance(raw_claims, list) else []
        statements = [
            re.sub(r"\s+", " ", str(item.get("statement") or "")).strip()
            for item in claims
            if isinstance(item, dict) and str(item.get("statement") or "").strip()
        ]
        if not summary and not statements:
            continue
        label = str(
            _field(event, "display_name") or _field(event, "subagent") or "专职子代理"
        ).strip()
        material = "；".join([summary, *statements[:3]])
        specialist_materials.append(f"{label}：{material[:500]}")
        raw_calls = _field(event, "tool_calls")
        if isinstance(raw_calls, list):
            specialist_calls.extend(str(name) for name in raw_calls if str(name))

    failed_events = [
        (label, text)
        for label, text in tool_events
        if text and not text.startswith("[工具跳过]") and _tool_result_failed(text)
    ]
    empty_events = [
        (label, text)
        for label, text in tool_events
        if text
        and not text.startswith("[工具跳过]")
        and not _tool_result_failed(text)
        and _tool_result_empty(text)
    ]
    tool_materials = [
        f"{label}：{text[:220]}"
        for label, text in tool_events
        if text
        and not _tool_result_failed(text)
        and not _tool_result_empty(text)
        and text != DEDUP_PLACEHOLDER
        and not text.startswith("[工具跳过]")
    ][-3:]
    materials = [*tool_materials, *specialist_materials][-6:]
    call_names = [str(name) for name in tool_calls or [] if str(name)]
    if not call_names:
        call_names.extend(specialist_calls)
    call_count = max(len(tool_events), len(call_names))
    unique_names = list(
        dict.fromkeys(call_names or [label for label, _ in tool_events])
    )
    unavailable_count = len(failed_events) + len(empty_events)
    if specialist_materials:
        data_line = f"- 数据获取：已取得 {len(materials)} 条可核验材料。"
    elif tool_materials:
        data_line = f"- 数据获取：已取得 {len(materials)} 条可用工具材料。"
    else:
        data_line = "- 数据获取：未取得数据；没有可核验的工具材料可用于回答。"

    target = re.sub(r"\s+", " ", str(user_prompt or "")).strip()
    target = re.sub(r"\[图片附件[:：]\s*[^\]\n]+\]", "[图片附件]", target)
    target = target[:300] or "完成本次投资问询"
    detail = re.sub(r"\s+", " ", str(reason or "未产出可用最终正文")).strip()[:300]
    diagnostic = " ".join([detail, *(text for _, text in failed_events)])
    diagnostic_lower = diagnostic.lower()

    has_timeout = bool(re.search(r"超时|timeout|timed out|deadline", diagnostic_lower))
    has_config_gap = bool(
        re.search(
            r"未配置|配置(?:缺失|缺口)|缺少配置|api[_ -]?key|模型(?:未找到|已禁用)|"
            r"权限不足|点数不足",
            diagnostic_lower,
        )
    )
    has_upstream_failure = bool(
        re.search(
            r"llmerror|上游|provider|connection|网络|请求失败|工具执行失败|"
            r"查询失败|搜索失败|抓取失败|http\s*[45]\d\d|invalid protocol",
            diagnostic_lower,
        )
    )

    elapsed_text = (
        f"{max(0.0, float(elapsed_sec)):.1f} 秒"
        if elapsed_sec is not None
        else "未记录"
    )
    attempts_text = max(1, int(attempt_count)) if attempt_count is not None else 1
    lines = [
        "## 本次请求目标",
        f"- {target}",
        "",
        "## 执行情况",
        f"- 总耗时：{elapsed_text}；Agent 尝试：{attempts_text} 次。",
        f"- 工具调用：{call_count} 次；失败或空结果：{unavailable_count} 次。",
        *(
            [f"- 专职子代理：已取得 {len(specialist_materials)} 项可用材料并予以保留。"]
            if specialist_materials
            else []
        ),
        (
            f"- 涉及工具：{', '.join(unique_names)[:300]}。"
            if unique_names
            else "- 涉及工具：未成功发起工具调用。"
        ),
        data_line,
        "",
        "## 未能回答的原因",
    ]
    if has_timeout:
        lines.append("- 工具或上游调用超时，执行窗口内未返回可核验结果。")
    if has_upstream_failure:
        lines.append("- 数据源或模型上游调用失败，未获得稳定响应。")
    if has_config_gap:
        lines.append("- 运行所需的模型、数据源、权限或账户条件存在配置缺口。")
    if not materials:
        lines.append("- 查询无数据：本次未取得数据，无法据此形成事实性结论。")
    if not any((has_timeout, has_upstream_failure, has_config_gap)):
        lines.append(f"- 执行未完整完成：{detail}。")

    lines.extend(["", "## 已确认的有限结论"])
    if materials:
        lines.append("- 仅确认以下已返回材料；未对缺失部分作推断：")
        lines.extend(f"  - {item}" for item in materials)
    else:
        lines.append("- 无法确认请求中的事实、数值或投资结论；本总结未编造缺失数据。")

    suggestions: list[str] = []
    if has_config_gap:
        suggestions.append("补齐模型/数据源配置、权限或账户条件后重试")
    if has_timeout or has_upstream_failure:
        suggestions.append("待上游恢复后重试失败的数据源")
    if not materials:
        suggestions.append("核对标的代码、市场和日期范围，或缩小查询范围")
    if not suggestions:
        suggestions.append("补充更明确的标的和时间范围后重新核验")
    lines.extend(["", "## 建议下一步", f"- {'；'.join(dict.fromkeys(suggestions))}。"])
    return "\n".join(lines).strip()


_IMAGE_PATH_RE = re.compile(r"\[图片附件[:：]\s*([^\]\n]+)\]")
_IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

# AgentEvent.kind 全集。与 chat.py `_is_reason_event` 的兼容关系：
#   tool      → 显式非 reason（工具活动）
#   thinking  → 显式 reason（实质文本保留；「分析中」3 字被 ≥6 过滤）
#   answer    → 显式非 reason（终答走 payload.answer）
#   error     → 显式非 reason（门禁/运行失败）
#   todo      → 显式非 reason（循环前计划快照）
#   todo_step → 显式非 reason（仅本轮执行过工具且存在对应计划项时发送）
#   todo_clear → 显式非 reason（清除已有计划；供编排器/前端协议使用）
#   answer_delta / answer_reset → 轮询通道中的临时正文，不进入终态 events
#   answer_stream_fallback → 上游不支持完整 SSE 时的非阻塞降级提示
EVENT_KINDS = (
    "thinking",
    "tool",
    "answer",
    "error",
    "todo",
    "todo_step",
    "todo_clear",
    "answer_delta",
    "answer_reset",
    "answer_stream_fallback",
)
EventCallback = Callable[["AgentEvent"], Any]
TODO_PLAN_SYSTEM = (
    "你是执行计划助手。根据用户请求产出 3-6 步简短执行计划。"
    "只输出一个 JSON 数组，例如 [\"确认标的\",\"核对阈值\",\"给出结论\"]，"
    "不要 markdown，不要解释。"
)
_TODO_ARRAY_RE = re.compile(r"\[[\s\S]*\]")

# DeepSeek v4 系列最大上下文 384K = 393216 tokens。所有兜底默认一律用此值，
# 不允许硬编码更小的能力上限（曾因 4096/8192 兜底导致长报告截断误判失败）。
_DEFAULT_MAX_TOKENS = 393216

_MAX_TOKENS_BY_KEY = {
    "pro": _DEFAULT_MAX_TOKENS,
    "flash": _DEFAULT_MAX_TOKENS,
    "vision": _DEFAULT_MAX_TOKENS,
}


class AgentError(Exception):
    """角色约束文件缺失或不可读。调用方应视为配置错误，不要当普通回答。"""

    def __init__(self, message: str) -> None:
        self.message = (message or "agent error").strip()[:400]
        super().__init__(self.message)


@dataclass
class AgentEvent:
    kind: str
    text: str
    icon: str | None = None
    label: str | None = None
    items: list | None = None
    index: int | None = None
    total: int | None = None
    seq: int | None = None
    ts: int = field(default_factory=lambda: int(time.time() * 1000))
    duration_ms: int | None = None
    metadata: dict[str, Any] | None = None
    status: str | None = None

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "kind": self.kind,
            "text": self.text,
            "icon": self.icon,
            "label": self.label,
        }
        if self.items is not None:
            payload["items"] = self.items
        if self.index is not None:
            payload["index"] = self.index
        if self.total is not None:
            payload["total"] = self.total
        if self.seq is not None:
            payload["seq"] = self.seq
        payload["ts"] = self.ts
        if self.duration_ms is not None:
            payload["durationMs"] = self.duration_ms
        if self.kind == "tool":
            payload["status"] = self.status or "completed"
        elif self.status is not None:
            payload["status"] = self.status
        if self.metadata:
            payload.update(
                {
                    key: value
                    for key, value in self.metadata.items()
                    if key not in payload
                }
            )
        return payload


def _empty_usage() -> dict[str, int]:
    return {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cached_tokens": 0,
        "cached_input_tokens": 0,
        "prompt_cache_hit_tokens": 0,
        "prompt_cache_miss_tokens": 0,
        "input_tokens": 0,
        "output_tokens": 0,
    }


@dataclass
class AgentResult:
    answer: str
    events: list[AgentEvent] = field(default_factory=list)
    usage: dict = field(default_factory=_empty_usage)
    tool_calls: list[str] = field(default_factory=list)
    finish_reason: str = ""
    error: str | None = None
    # 兼容 automation_runner 的运行观测；运行时不再统计取数次数，始终使用默认值 0。
    fetch_calls: int = 0
    llm_round_ms: list[float] = field(default_factory=list)
    trace_id: str | None = None


class ChildExecutionRegistry:
    """Thread-safe registry for every child-owned task/thread.

    Threads are cooperatively stopped through their registered event; asyncio
    tasks are cancelled on their owning loop.  The parent orchestrator can keep
    one registry per run and call :meth:`cancel_all` during hard shutdown.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tasks: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Task]] = {}
        self._threads: dict[int, tuple[threading.Thread, Any]] = {}

    def register_task(self, task: asyncio.Task) -> asyncio.Task:
        with self._lock:
            self._tasks[id(task)] = (task.get_loop(), task)
        return task

    def unregister_task(self, task: asyncio.Task | None) -> None:
        if task is None:
            return
        with self._lock:
            self._tasks.pop(id(task), None)

    def register_thread(
        self,
        thread: threading.Thread,
        stop_event: Any = None,
    ) -> threading.Thread:
        with self._lock:
            self._threads[id(thread)] = (thread, stop_event)
        return thread

    def unregister_thread(self, thread: threading.Thread | None) -> None:
        if thread is None:
            return
        with self._lock:
            self._threads.pop(id(thread), None)

    def cancel_all(self, *, join_timeout: float = 0.0) -> dict[str, int]:
        with self._lock:
            tasks = list(self._tasks.values())
            threads = list(self._threads.values())
        for _thread, stop_event in threads:
            setter = getattr(stop_event, "set", None)
            if callable(setter):
                setter()
        for loop, task in tasks:
            if task.done():
                continue
            try:
                if loop.is_running():
                    loop.call_soon_threadsafe(task.cancel)
                else:
                    task.cancel()
            except Exception:
                logger.debug("cancel registered child task failed", exc_info=True)
        if join_timeout > 0:
            deadline = time.monotonic() + float(join_timeout)
            current = threading.current_thread()
            for thread, _stop_event in threads:
                if thread is current or not thread.is_alive():
                    continue
                thread.join(max(0.0, deadline - time.monotonic()))
        return self.snapshot()

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            tasks = [task for _loop, task in self._tasks.values() if not task.done()]
            threads = [thread for thread, _event in self._threads.values() if thread.is_alive()]
        return {"active_tasks": len(tasks), "active_threads": len(threads)}


def ensure_child_execution_registry(context: dict | None) -> ChildExecutionRegistry:
    if not isinstance(context, dict):
        return ChildExecutionRegistry()
    current = context.get("_child_execution_registry")
    if isinstance(current, ChildExecutionRegistry):
        return current
    registry = ChildExecutionRegistry()
    context["_child_execution_registry"] = registry
    return registry


def register_child_thread(
    context: dict,
    thread: threading.Thread,
    stop_event: Any = None,
) -> threading.Thread:
    """Register a child worker thread so parent hard-cancel can stop/join it."""
    return ensure_child_execution_registry(context).register_thread(thread, stop_event)


def cancel_registered_child_executions(
    context_or_registry: dict | ChildExecutionRegistry,
    *,
    join_timeout: float = 0.0,
) -> dict[str, int]:
    registry = (
        context_or_registry
        if isinstance(context_or_registry, ChildExecutionRegistry)
        else ensure_child_execution_registry(context_or_registry)
    )
    return registry.cancel_all(join_timeout=join_timeout)


def load_agents_constraints(role: str) -> str:
    """读取 AGENTS.{role}.md 全文；文件缺失必须失败（对齐 agent_prompts）。"""
    try:
        return _load_agents_constraints(role)
    except AgentsConstraintsError as exc:
        raise AgentError(exc.message) from exc


def _output_cap(backend_key: str) -> int:
    key = (backend_key or "").strip().lower()
    if key in _MAX_TOKENS_BY_KEY:
        return _MAX_TOKENS_BY_KEY[key]
    return _DEFAULT_MAX_TOKENS


def _resolve_max_tokens(backend_key: str) -> int:
    """max_tokens 解析：显式传参 > model 表字段（admin 可配）> 代码默认 _output_cap。

    绝不向 API 透传 None（否则 DeepSeek 服务端静默用默认 4096，pro 会被降档）。
    """
    try:
        from .llm import _load_model

        row = _load_model(backend_key)
        value = row.get("max_tokens") if isinstance(row, dict) else None
        if value and int(value) > 0:
            return int(value)
    except Exception:  # noqa: BLE001 - 表缺失/读取失败时回落默认值
        logger.debug("resolve max_tokens from model table failed", exc_info=True)
    return _output_cap(backend_key)


def _resolve_llm_timeout(backend_key: str, fallback: float = 60.0) -> float:
    """单轮 LLM 超时解析：model 表字段（admin 可配）> 默认值。"""
    try:
        from .llm import resolve_model_timeout_sec

        return resolve_model_timeout_sec(backend_key, fallback=fallback)
    except Exception:  # noqa: BLE001 - 表缺失/读取失败时回落默认值
        logger.debug("resolve llm timeout from model table failed", exc_info=True)
    return max(1.0, float(fallback))


def _automation_context_limits(context: dict | None) -> tuple[int, int]:
    """Resolve per-run compression/input limits from the immutable run snapshot."""
    raw = (context or {}).get("_automation_config")
    if not isinstance(raw, dict):
        return COMPRESS_CHAR_LIMIT, CONTEXT_INPUT_LIMIT
    try:
        hard = max(1, int(raw.get("context_hard_limit_chars", CONTEXT_CHAR_LIMIT)))
        reserve = max(0, int(raw.get("context_output_reserve_chars", OUTPUT_CHAR_RESERVE)))
        budget = max(1, int(raw.get("context_input_budget_chars", INPUT_CHAR_BUDGET)))
        compress = max(
            1,
            int(raw.get("compress_threshold_chars", COMPRESS_CHAR_LIMIT)),
        )
    except (TypeError, ValueError, OverflowError):
        return COMPRESS_CHAR_LIMIT, CONTEXT_INPUT_LIMIT
    input_limit = max(1, min(budget, max(1, hard - reserve)))
    return min(compress, input_limit), input_limit


def _automation_child_result_limits(context: dict | None) -> dict[str, int]:
    """Resolve ChildResult limits from the immutable automation run snapshot."""

    raw_config = (context or {}).get("_automation_config")
    raw_contract = (
        raw_config.get("validation_contract")
        if isinstance(raw_config, dict)
        else None
    )
    try:
        contract = validate_validation_contract(raw_contract)
    except ValueError:
        logger.warning(
            "automation child validation contract invalid; using safe defaults",
            exc_info=True,
        )
        contract = validation_contract_defaults()
    return {
        key: int(value)
        for key, value in contract["child_result_limits"].items()
    }


def _child_token_budget_state(
    context: dict | None, usage: dict[str, int]
) -> dict[str, int] | None:
    """Resolve one child's hard allowance and current billable consumption."""
    raw = (context or {}).get("_child_token_budget")
    if not isinstance(raw, dict):
        return None
    try:
        input_limit = max(0, int(raw.get("input_tokens") or 0))
        output_limit = max(0, int(raw.get("output_tokens") or 0))
        final_input = min(
            input_limit, max(0, int(raw.get("final_input_reserve") or 0))
        )
        final_output = min(
            output_limit, max(0, int(raw.get("final_output_reserve") or 0))
        )
        discount = max(
            0, min(100, int(raw.get("cache_discount_percent", 50)))
        )
    except (TypeError, ValueError, OverflowError):
        return None
    used_input = math.ceil(
        billable_input_tokens(
            int(usage.get("input_tokens") or 0),
            int(usage.get("cached_input_tokens") or 0),
            discount,
        )
    )
    used_output = max(0, int(usage.get("output_tokens") or 0))
    return {
        "input_limit": input_limit,
        "output_limit": output_limit,
        "final_input_reserve": final_input,
        "final_output_reserve": final_output,
        "used_input": used_input,
        "used_output": used_output,
        "evidence_input_remaining": max(
            0, input_limit - final_input - used_input
        ),
        "evidence_output_remaining": max(
            0, output_limit - final_output - used_output
        ),
        "final_output_remaining": max(0, output_limit - used_output),
    }


def _child_token_budget_exhausted(
    context: dict | None, usage: dict[str, int]
) -> bool:
    state = _child_token_budget_state(context, usage)
    if state is None:
        return False
    return (
        state["evidence_input_remaining"] <= 0
        or state["evidence_output_remaining"] <= 0
    )


def _tool_result_file_threshold(context: dict | None) -> int:
    raw = (context or {}).get("_automation_config")
    if not isinstance(raw, dict):
        return TOOL_RESULT_FILE_THRESHOLD_CHARS
    try:
        return max(
            1,
            int(
                raw.get(
                    "tool_result_file_threshold_chars",
                    TOOL_RESULT_FILE_THRESHOLD_CHARS,
                )
            ),
        )
    except (TypeError, ValueError, OverflowError):
        return TOOL_RESULT_FILE_THRESHOLD_CHARS


def _offload_tool_result(
    result_text: str,
    *,
    name: str,
    sequence: int,
    context: dict | None,
) -> str:
    """Replace a large executor result with a run-local file reference."""
    run_root = (context or {}).get("_run_workspace")
    if not run_root:
        return result_text
    try:
        from .run_workspace import record_tool_output

        entry = record_tool_output(
            run_root,
            sequence=sequence,
            tool_name=name,
            content=result_text,
        )
    except Exception:  # noqa: BLE001 - persistence failure must not hide tool data
        logger.warning("persist tool result failed tool=%s", name, exc_info=True)
        return result_text
    preview = result_text[:TOOL_RESULT_FILE_PREVIEW_CHARS]
    return (
        f"[结果已落盘] path={entry['path']} size={entry['size']} "
        f"预览: {preview}"
    )


def _record_tool_result(
    result_text: str,
    *,
    name: str,
    sequence: int,
    context: dict | None,
) -> dict[str, Any] | None:
    run_root = (context or {}).get("_run_workspace")
    if not run_root:
        return None
    try:
        from .run_workspace import record_tool_output

        return record_tool_output(
            run_root,
            sequence=sequence,
            tool_name=name,
            content=result_text,
        )
    except Exception:  # noqa: BLE001 - persistence failure must not hide tool data
        logger.warning("persist child tool result failed tool=%s", name, exc_info=True)
        return None


def _record_child_checkpoint(
    context: dict | None,
    *,
    tool_round: int,
    evidence: list[dict[str, Any]],
) -> str:
    run_root = (context or {}).get("_run_workspace")
    if not run_root:
        return ""
    try:
        from .run_workspace import record_child_checkpoint

        entry = record_child_checkpoint(
            run_root,
            tool_round=tool_round,
            evidence=evidence,
        )
        return str(entry.get("path") or "")
    except Exception:  # noqa: BLE001 - checkpoint is a resilience aid
        logger.warning("persist child checkpoint failed", exc_info=True)
        return ""


def _build_system_prompt(
    role: str,
    persona: str | None,
    symbols: Iterable[str] | None,
    mode: str | None = None,
) -> str:
    try:
        text = resolve_system_prompt(role, persona, mode=mode)
    except AgentsConstraintsError as exc:
        raise AgentError(exc.message) from exc
    extras: list[str] = []
    if symbols:
        cleaned = [str(s).strip() for s in symbols if str(s).strip()]
        if cleaned:
            extras.append("关联标的: " + ", ".join(cleaned))
    if extras:
        text = text + "\n\n" + "\n\n".join(extras)
    return text


_DEFAULT_ROLE_TOOL_ACCESS = {
    "invest": frozenset({"read", "interaction"}),
    "executor": frozenset({"read"}),
    "automation_child": frozenset({"read"}),
    "automation_parent": frozenset({"read"}),
    "creator": frozenset(),
    "distill": frozenset(),
    "summarize": frozenset(),
    "judge": frozenset(),
}


def default_tool_allowlist(role: str) -> list[str]:
    """Resolve a concrete least-privilege allowlist from tool metadata."""
    allowed_access = _DEFAULT_ROLE_TOOL_ACCESS.get(role, frozenset())
    return [
        name
        for name, spec in TOOL_REGISTRY.items()
        if spec.access in allowed_access
        and (
            name != "dispatch_subagent"
            or role in {"invest", "executor", "automation_parent"}
        )
    ]


def _tools_payload(
    allowlist: list[str] | None,
    *,
    role: str = "invest",
) -> list[dict[str, Any]]:
    if allowlist is not None and not allowlist:
        return []
    payload = openai_tools()
    if allowlist is None:
        allowlist = default_tool_allowlist(role)
    allowed = set(allowlist)
    return [item for item in payload if item.get("function", {}).get("name") in allowed]


def _append_structured_emits(answer: str, context: dict | None) -> str:
    """ask_user / propose_task 工具结果并入正文，供状态机解析。"""
    blobs = (context or {}).get("_structured_emits") if isinstance(context, dict) else None
    if not blobs:
        return answer
    text = answer or ""
    for blob in blobs:
        chunk = str(blob or "").strip()
        if chunk and chunk not in text:
            text = f"{text.rstrip()}\n{chunk}" if text.strip() else chunk
    return text


def _compact_series_json(raw: str) -> str | None:
    """行情/K线类 JSON（含 items 列表）压缩为紧凑行：每项一行，保留日期与关键数值。

    保留**全部条数**，避免 LLM 因长 JSON 被预览截断而误判「数据不全」，
    从而反复分片重拉同一区间（曾致自动化任务 executor 180s 超时）。
    非行情 JSON 返回 None。
    """
    s = (raw or "").strip()
    if not s.startswith("{"):
        return None
    try:
        obj = json.loads(s)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    items = obj.get("items")
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return None
    first = items[0]
    if not any(k in first for k in ("trade_date", "date", "ts_code", "symbol")):
        return None
    lines: list[str] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        key = (
            it.get("trade_date")
            or it.get("date")
            or it.get("ts_code")
            or it.get("symbol")
            or ""
        )
        parts = [str(key)]
        for k in ("open", "high", "low", "close", "vol", "amount", "pct_chg"):
            v = it.get(k)
            if v is not None and v != "":
                parts.append(f"{k}={v}")
        lines.append(" ".join(parts))
    if not lines:
        return None
    meta = {k: v for k, v in obj.items() if k != "items"}
    head = json.dumps(meta, ensure_ascii=False)
    body = "[" + " | ".join(lines) + "]"
    return f'{head[:-1]}, "items_compact": {body}}}'


def _preview(text: str, limit: int = TOOL_PREVIEW_CHARS) -> str:
    raw = text or ""
    # 行情/K线序列：返回全量紧凑版，关键数据不被预览截断
    compact = _compact_series_json(raw)
    if compact is not None:
        return compact
    if len(raw) <= limit:
        return raw
    head = raw[:limit]
    extra: list[str] = []
    used = 0
    for ln in raw.splitlines():
        if not _NUM_LINE_RE.search(ln):
            continue
        if ln in head:
            continue
        clip = ln[:220]
        extra.append(clip)
        used += len(clip) + 1
        if used >= 400:
            break
    if extra:
        return head.rstrip() + "\n" + "\n".join(extra) + "…"
    return raw[: limit - 1] + "…"


def _message_chars(message: dict[str, Any]) -> int:
    total = 0
    content = message.get("content")
    if isinstance(content, str):
        total += len(content)
    elif content is not None:
        try:
            total += len(json.dumps(content, ensure_ascii=False))
        except (TypeError, ValueError):
            total += len(str(content))
    tool_calls = message.get("tool_calls")
    if tool_calls:
        try:
            total += len(json.dumps(tool_calls, ensure_ascii=False))
        except (TypeError, ValueError):
            total += len(str(tool_calls))
    reasoning_content = message.get("reasoning_content")
    if isinstance(reasoning_content, str):
        total += len(reasoning_content)
    elif reasoning_content is not None:
        try:
            total += len(json.dumps(reasoning_content, ensure_ascii=False))
        except (TypeError, ValueError):
            total += len(str(reasoning_content))
    return total


def _messages_chars(messages: list[dict[str, Any]]) -> int:
    return sum(_message_chars(m) for m in messages)


def _clip_history_content(content: str) -> str:
    """单条历史超 HISTORY_ITEM_CHAR_LIMIT 时保留头部并注明截断。"""
    raw = content or ""
    if len(raw) <= HISTORY_ITEM_CHAR_LIMIT:
        return raw
    return raw[:HISTORY_ITEM_CHAR_LIMIT] + _HISTORY_TRUNCATE_NOTE


def _prepare_history(
    history: list[dict] | None,
    *,
    thinking_with_tools: bool = False,
) -> list[dict[str, Any]]:
    """清洗恢复历史，并完整保留可续传的 thinking 工具协议轮。

    普通会话持久层通常只有 user/assistant 正文；在 DeepSeek thinking + tools
    请求中，这类缺少 ``reasoning_content`` 的 assistant 不能伪装成模型协议轮，
    否则上游会报 400，因此降级为非 assistant 历史说明。checkpoint 若保存了完整的
    assistant/tool 组，则原样保留 reasoning_content 与调用关系。
    """
    if not history:
        return []
    units: list[list[dict[str, Any]]] = []
    i = 0
    while i < len(history):
        item = history[i]
        if not isinstance(item, dict):
            i += 1
            continue
        role = item.get("role")
        if role == "tool":
            # 仅作为完整 assistant.tool_calls checkpoint 组的一部分恢复；
            # 单独出现的 tool 消息会形成非法协议序列。
            i += 1
            continue
        if role not in ("user", "assistant"):
            i += 1
            continue

        tool_calls = item.get("tool_calls") if role == "assistant" else None
        if isinstance(tool_calls, list) and tool_calls:
            end = i + 1
            tool_messages: list[dict[str, Any]] = []
            expected_ids = {
                str(call.get("id"))
                for call in tool_calls
                if isinstance(call, dict) and call.get("id")
            }
            returned_ids: set[str] = set()
            while end < len(history):
                candidate = history[end]
                if not isinstance(candidate, dict) or candidate.get("role") != "tool":
                    break
                call_id = str(candidate.get("tool_call_id") or "")
                if call_id in expected_ids:
                    restored_tool = {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": _clip_history_content(
                            ""
                            if candidate.get("content") is None
                            else str(candidate.get("content"))
                        ),
                    }
                    if candidate.get("name") is not None:
                        restored_tool["name"] = candidate["name"]
                    tool_messages.append(restored_tool)
                    returned_ids.add(call_id)
                end += 1

            if (
                "reasoning_content" in item
                and expected_ids
                and expected_ids == returned_ids
            ):
                restored_assistant: dict[str, Any] = {
                    "role": "assistant",
                    "content": (
                        None
                        if item.get("content") is None
                        else _clip_history_content(str(item.get("content")))
                    ),
                    "tool_calls": tool_calls,
                    "reasoning_content": item["reasoning_content"],
                }
                units.append([restored_assistant, *tool_messages])
            else:
                content = item.get("content")
                if isinstance(content, str) and content.strip():
                    units.append(
                        [
                            {
                                "role": "user" if thinking_with_tools else "assistant",
                                "content": (
                                    f"{RESTORED_ASSISTANT_PREFIX}\n"
                                    if thinking_with_tools
                                    else ""
                                )
                                + _clip_history_content(content),
                            }
                        ]
                    )
            i = end
            continue

        content = item.get("content")
        if content is None:
            i += 1
            continue
        if not isinstance(content, str):
            content = str(content)
        if not content.strip():
            i += 1
            continue
        restored: dict[str, Any] = {
            "role": role,
            "content": _clip_history_content(content),
        }
        if role == "assistant" and "reasoning_content" in item:
            restored["reasoning_content"] = item["reasoning_content"]
        elif role == "assistant" and thinking_with_tools:
            restored = {
                "role": "user",
                "content": f"{RESTORED_ASSISTANT_PREFIX}\n{restored['content']}",
            }
        units.append([restored])
        i += 1

    selected: list[list[dict[str, Any]]] = []
    total = 0
    for unit in reversed(units):
        n = _messages_chars(unit)
        if selected and total + n > HISTORY_CHAR_LIMIT:
            break
        selected.append(unit)
        total += n
    selected.reverse()
    return [message for unit in selected for message in unit]


def _is_tool_call_assistant(message: dict[str, Any]) -> bool:
    return message.get("role") == "assistant" and bool(message.get("tool_calls"))


def _child_json_object(text: Any) -> dict | None:
    """子 Agent 契约 JSON 解析：容忍代码围栏/前后缀，失败返回 None。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    candidates = [raw]
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            body = "\n".join(lines[1:])
            if body.rstrip().endswith("```"):
                body = body.rstrip()[:-3]
            candidates.insert(0, body)
    first = raw.find("{")
    if first > 0:
        candidates.append(raw[first:])
    import json as _json
    for candidate in candidates:
        try:
            parsed = _json.loads(candidate.lstrip())
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            continue
    return None


def _is_compress_summary(message: dict[str, Any]) -> bool:
    if message.get("role") not in ("assistant", "system", "user") or message.get(
        "tool_calls"
    ):
        return False
    content = message.get("content")
    return isinstance(content, str) and content.startswith(COMPRESS_SUMMARY_PREFIX)


def _iter_tool_pairs(messages: list[dict[str, Any]]) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    i = 0
    n = len(messages)
    while i < n:
        if _is_tool_call_assistant(messages[i]):
            end = i + 1
            while end < n and messages[end].get("role") == "tool":
                end += 1
            pairs.append((i, end))
            i = end
            continue
        i += 1
    return pairs


def _oldest_tool_pair(
    messages: list[dict[str, Any]], *, protect_latest: bool = True
) -> tuple[int, int] | None:
    pairs = _iter_tool_pairs(messages)
    if not pairs:
        return None
    if protect_latest and len(pairs) >= 2:
        return pairs[0]
    if protect_latest:
        return None
    return pairs[0]


def _shrink_pair_tool_content(
    messages: list[dict[str, Any]], start: int, end: int
) -> bool:
    """保留 assistant.tool_calls 元数据，只压缩 tool content。"""
    changed = False
    for i in range(start + 1, end):
        msg = messages[i]
        if msg.get("role") != "tool":
            continue
        content = "" if msg.get("content") is None else str(msg.get("content"))
        preview = _preview(content)
        if preview != content:
            messages[i] = {**msg, "content": preview}
            changed = True
    return changed


def _apply_budget_caps(messages: list[dict[str, Any]]) -> None:
    """system / history 单独预算，避免固定开销先占满 1M。"""
    if not messages:
        return
    if messages[0].get("role") == "system":
        sys_c = "" if messages[0].get("content") is None else str(messages[0]["content"])
        if len(sys_c) > SYSTEM_CHAR_BUDGET:
            logger.warning(
                "system prompt over budget %s > %s, trimming",
                len(sys_c),
                SYSTEM_CHAR_BUDGET,
            )
            note = "\n…[system 已精简]"
            messages[0]["content"] = sys_c[: SYSTEM_CHAR_BUDGET - len(note)] + note

    hist_idxs = [
        i
        for i, msg in enumerate(messages)
        if i > 0
        and msg.get("role") in ("user", "assistant")
        and not msg.get("tool_calls")
        and not _is_compress_summary(msg)
    ]
    if len(hist_idxs) <= 1:
        return
    last_user = hist_idxs[-1]
    older = hist_idxs[:-1]
    total = 0
    for i in older:
        total += _message_chars(messages[i])
    if total <= HISTORY_CHAR_BUDGET:
        return
    drop: list[int] = []
    for i in older:
        if total <= HISTORY_CHAR_BUDGET:
            break
        total -= _message_chars(messages[i])
        drop.append(i)
    for i in reversed(drop):
        if i != last_user:
            del messages[i]


def _format_tool_args_short(args: Any) -> str:
    raw = _normalize_tool_params(args)
    if len(raw) <= TOOL_ARGS_CHAR_LIMIT:
        return raw
    return raw[: TOOL_ARGS_CHAR_LIMIT - 1] + "…"


def _summarize_tool_line(name: str, args: Any, result: str) -> str:
    preview = _preview(result or "", TOOL_PREVIEW_CHARS)
    return f"- {name}({_format_tool_args_short(args)}) → {preview}"


def _build_compress_summary(n_rounds: int, lines: list[str]) -> str:
    header = COMPRESS_SUMMARY_NOTE.format(n=n_rounds, m=len(lines))
    if not lines:
        return header
    return header + "\n" + "\n".join(lines)


_COMPRESS_HEADER_RE = re.compile(
    r"^\[上下文压缩\] 已压缩 (\d+) 轮工具调用（(\d+) 次）：\n?"
)


def _parse_compress_summary(content: str) -> tuple[int, list[str]]:
    text = content or ""
    match = _COMPRESS_HEADER_RE.match(text)
    if not match:
        return 1, []
    n_rounds = int(match.group(1))
    rest = text[match.end() :]
    lines = [ln for ln in rest.splitlines() if ln.startswith("- ")]
    return n_rounds, lines


def _pair_summary_lines(pair_msgs: list[dict[str, Any]]) -> list[str]:
    assistant = pair_msgs[0]
    result_by_id: dict[str, str] = {}
    leftovers: list[str] = []
    call_ids: set[str] = set()
    for tc in assistant.get("tool_calls") or []:
        if isinstance(tc, dict) and tc.get("id"):
            call_ids.add(str(tc.get("id")))
    for item in pair_msgs[1:]:
        cid = str(item.get("tool_call_id") or "")
        body = "" if item.get("content") is None else str(item.get("content"))
        if cid and cid in call_ids:
            result_by_id[cid] = body
        else:
            leftovers.append(body)
    lines: list[str] = []
    leftover_i = 0
    for tc in assistant.get("tool_calls") or []:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        name = str((fn or {}).get("name") or "unknown")
        args = _parse_arguments((fn or {}).get("arguments"))
        cid = str(tc.get("id") or "")
        result = result_by_id.get(cid, "")
        if not result and leftover_i < len(leftovers):
            result = leftovers[leftover_i]
            leftover_i += 1
        lines.append(_summarize_tool_line(name, args, result))
    while leftover_i < len(leftovers):
        lines.append(_summarize_tool_line("tool", {}, leftovers[leftover_i]))
        leftover_i += 1
    return lines


def _compress_pair_at(messages: list[dict[str, Any]], start: int, end: int) -> None:
    lines = _pair_summary_lines(messages[start:end])
    if start > 0 and _is_compress_summary(messages[start - 1]):
        n_old, old_lines = _parse_compress_summary(
            str(messages[start - 1].get("content") or "")
        )
        messages[start - 1]["content"] = _build_compress_summary(
            n_old + 1, old_lines + lines
        )
        del messages[start:end]
        return
    # DeepSeek thinking + tools requires reasoning_content on every historical
    # assistant message.  This text is synthesized locally, so it must not be
    # represented as an assistant protocol turn with fabricated/missing CoT.  Keep
    # it at user priority so summarized tool output cannot gain system authority.
    messages[start:end] = [
        {"role": "user", "content": _build_compress_summary(1, lines)}
    ]


def _oldest_compress_summary_index(messages: list[dict[str, Any]]) -> int | None:
    for i, msg in enumerate(messages):
        if _is_compress_summary(msg):
            return i
    return None


def _drop_first_orphan_tool(messages: list[dict[str, Any]]) -> bool:
    expecting = False
    for i, msg in enumerate(messages):
        if _is_tool_call_assistant(msg):
            expecting = True
            continue
        if msg.get("role") == "tool":
            if not expecting:
                del messages[i]
                return True
            continue
        expecting = False
    return False


def _drop_orphan_tools(messages: list[dict[str, Any]]) -> None:
    while _drop_first_orphan_tool(messages):
        pass


def _manage_context(
    messages: list[dict[str, Any]],
    compress_limit: int = COMPRESS_CHAR_LIMIT,
    hard_limit: int = CONTEXT_INPUT_LIMIT,
) -> None:
    """两级上下文：输入预算已扣除 output 预留，超限时先压缩再硬删。

    唯一一轮也可压缩 tool content（保留 tool_calls）。摘要保留工具名 + 参数 + 结果预览。
    """
    _apply_budget_caps(messages)
    while _messages_chars(messages) > compress_limit:
        prev = _messages_chars(messages)
        pair = _oldest_tool_pair(messages, protect_latest=True)
        if pair is not None:
            _compress_pair_at(messages, pair[0], pair[1])
        else:
            pairs = _iter_tool_pairs(messages)
            if not pairs or not _shrink_pair_tool_content(
                messages, pairs[0][0], pairs[0][1]
            ):
                break
        if _messages_chars(messages) >= prev:
            break

    while _messages_chars(messages) > hard_limit:
        prev = _messages_chars(messages)
        pair = _oldest_tool_pair(messages, protect_latest=True)
        if pair is not None:
            del messages[pair[0] : pair[1]]
        else:
            pairs = _iter_tool_pairs(messages)
            if pairs and _shrink_pair_tool_content(messages, pairs[0][0], pairs[0][1]):
                pass
            else:
                idx = _oldest_compress_summary_index(messages)
                if idx is not None:
                    del messages[idx]
                elif not _drop_first_orphan_tool(messages):
                    break
        if _messages_chars(messages) >= prev:
            break

    _drop_orphan_tools(messages)


def _trim_old_tool_pairs(
    messages: list[dict[str, Any]], limit: int = CONTEXT_INPUT_LIMIT
) -> None:
    """兼容旧名：走两级上下文管理（压缩优先，limit 仅作硬上限）。"""
    _manage_context(messages, hard_limit=limit)


def _add_usage(acc: dict[str, int], piece: Any) -> None:
    if not isinstance(piece, dict):
        return

    def _tok(*keys: str) -> int:
        for key in keys:
            if key not in piece or isinstance(piece[key], bool):
                continue
            try:
                value = int(piece[key])
            except (TypeError, ValueError, OverflowError):
                continue
            if value >= 0:
                return value
        return 0

    prompt = _tok("prompt_tokens", "input_tokens", "promptTokens", "input")
    completion = _tok("completion_tokens", "output_tokens", "completionTokens", "output")
    cached = _tok(
        "cached_input_tokens",
        "cached_tokens",
        "prompt_cache_hit_tokens",
    )
    if cached <= 0 and isinstance(piece.get("prompt_tokens_details"), dict):
        details = piece["prompt_tokens_details"]
        try:
            value = details.get("cached_tokens")
            if not isinstance(value, bool):
                cached = max(0, int(value or 0))
        except (TypeError, ValueError, OverflowError):
            cached = 0
    cache_miss = _tok("prompt_cache_miss_tokens")
    total = _tok("total_tokens", "totalTokens")
    if total <= 0:
        total = prompt + completion
    acc["prompt_tokens"] += prompt
    acc["completion_tokens"] += completion
    acc["total_tokens"] += total
    acc["cached_tokens"] += cached
    acc["cached_input_tokens"] += cached
    acc["prompt_cache_hit_tokens"] += cached
    acc["prompt_cache_miss_tokens"] += cache_miss
    acc["input_tokens"] += prompt
    acc["output_tokens"] += completion


def _normalize_tool_params(args: Any) -> str:
    """归一化工具参数，供去重键与循环签名使用。不可 JSON 序列化时降级为 str。"""
    try:
        return json.dumps(args, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(args)


def _tool_call_sig(name: str, args: Any) -> tuple[str, str]:
    return (name, _normalize_tool_params(args))


def _round_tool_signature(calls: list[dict[str, Any]]) -> tuple[tuple[str, str], ...]:
    """一轮内全部工具调用的有序签名（按 name+归一化参数排序，与调用顺序无关）。"""
    return tuple(
        sorted(_tool_call_sig(c["function"]["name"], c.get("_args") or {}) for c in calls)
    )


def _is_live_tool(name: str) -> bool:
    raw = str(name or "")
    if raw in LIVE_TOOLS or raw in DEDUP_TOOLS:
        return raw in LIVE_TOOLS
    return raw.startswith(LIVE_TOOL_PREFIXES) or raw.startswith("quote_")


def _round_is_live(calls: list[dict[str, Any]]) -> bool:
    names = [c["function"]["name"] for c in calls if isinstance(c.get("function"), dict)]
    if not names:
        return False
    return all(_is_live_tool(n) for n in names)


def _maybe_dedup_tool_result(
    name: str,
    args: Any,
    result_text: str,
    seen: dict[tuple[str, str], str],
) -> str:
    """DEDUP_TOOLS 同参第二次起只保留占位，避免大文本再次注入。"""
    if name not in DEDUP_TOOLS:
        return result_text
    key = _tool_call_sig(name, args)
    if key in seen:
        return DEDUP_PLACEHOLDER
    seen[key] = result_text
    return result_text


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {"_raw": raw}
        return parsed if isinstance(parsed, dict) else {"_raw": parsed}
    return {}


def _normalize_tool_calls(raw: Any) -> list[dict[str, Any]]:
    if not raw:
        return []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else None
        name = ""
        arguments: Any = {}
        if fn:
            name = str(fn.get("name") or "").strip()
            arguments = fn.get("arguments")
        else:
            name = str(item.get("name") or "").strip()
            arguments = item.get("arguments") or item.get("args")
        if not name:
            continue
        call_id = str(item.get("id") or item.get("tool_call_id") or f"call_{len(out) + 1}")
        out.append(
            {
                "id": call_id,
                "type": item.get("type") or "function",
                "function": {
                    "name": name,
                    "arguments": arguments
                    if isinstance(arguments, str)
                    else json.dumps(arguments or {}, ensure_ascii=False),
                },
                "_args": _parse_arguments(arguments),
            }
        )
    return out


async def _run_handler(
    name: str,
    arguments: dict[str, Any],
    allowlist: list[str] | None,
    context: dict[str, Any] | None = None,
) -> tuple[str, str | None]:
    """执行 ToolSpec.handler；异常收成错误文本。返回 (result_text, icon)。

    context.user_id 注入为 args['_user_id']，不改 handler 签名（现有工具忽略多余键）。
    """
    if allowlist is not None and name not in allowlist:
        return f"未知工具: {name}", None
    spec = TOOL_REGISTRY.get(name)
    if spec is None:
        return f"未知工具: {name}", None
    if isinstance(context, dict) and context.get("_readonly_tool_boundary"):
        allowed = context.get("_specialist_allowed_tools")
        allowed = {str(item) for item in allowed or []}
        if (
            name not in allowed
            or name in AUTOMATION_CHILD_DENIED_TOOLS
            or str(spec.access) != "read"
        ):
            return f"工具授权拒绝: readonly specialist boundary ({name})", None
    call_args = bind_tool_context_args(name, arguments, context)
    try:
        result = await spec.handler(call_args)
        return ("" if result is None else str(result)), (spec.icon or None)
    except Exception as exc:  # noqa: BLE001 - 工具异常不得打断循环
        return f"工具执行失败: {exc}", (spec.icon or None)


def extract_image_paths(
    prompt: str, extra: Iterable[str] | None = None
) -> list[str]:
    """从 ``[图片附件：绝对路径]`` 与 extra 收集去重后的本地路径。"""
    found = [
        m.group(1).strip()
        for m in _IMAGE_PATH_RE.finditer(prompt or "")
        if m.group(1).strip()
    ]
    if extra:
        found.extend(str(p).strip() for p in extra if str(p).strip())
    seen: set[str] = set()
    out: list[str] = []
    for path in found:
        if path in seen:
            continue
        seen.add(path)
        out.append(path)
    return out


def _is_allowed_image_path(path: Path) -> bool:
    """仅允许编码上传目录内的图片，禁止用户原文注入任意本地路径。"""
    try:
        resolved = path.resolve()
        root = Path(config.UPLOAD_DIR).resolve()
        resolved.relative_to(root)
        return True
    except (OSError, ValueError):
        return False


def _image_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _IMAGE_MIME:
        return _IMAGE_MIME[ext]
    guessed, _ = mimetypes.guess_type(path.name)
    if guessed and guessed.startswith("image/"):
        return guessed
    return "image/png"


def _encode_image_part(path_s: str) -> dict[str, Any] | None:
    path = Path(path_s)
    if not _is_allowed_image_path(path):
        logger.warning("vision image rejected (not under upload dir): %s", path_s)
        return None
    try:
        if not path.is_file():
            logger.warning("vision image missing: %s", path_s)
            return None
        size = path.stat().st_size
        if size <= 0 or size > IMAGE_MAX_BYTES:
            logger.warning("vision image skipped (size=%s): %s", size, path_s)
            return None
        raw = path.read_bytes()
    except OSError as exc:
        logger.warning("vision image unreadable %s: %s", path_s, exc)
        return None
    b64 = base64.b64encode(raw).decode("ascii")
    mime = _image_mime(path)
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{mime};base64,{b64}"},
    }


def _user_message_content(
    prompt: str, image_paths: list[str] | None
) -> str | list[dict[str, Any]]:
    paths = extract_image_paths(prompt, image_paths)
    parts = [_encode_image_part(p) for p in paths]
    encoded = [p for p in parts if p]
    if not encoded:
        return prompt
    return [{"type": "text", "text": prompt}, *encoded]


def parse_todo_items(raw: str) -> list[str] | None:
    """解析规划模型输出为 2–6 步；失败返回 None。"""
    text = (raw or "").strip()
    if not text:
        return None
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    candidates = [text]
    match = _TODO_ARRAY_RE.search(text)
    if match:
        candidates.append(match.group(0))
    for blob in candidates:
        try:
            obj = json.loads(blob)
        except (ValueError, TypeError):
            continue
        items = None
        if isinstance(obj, list):
            items = obj
        elif isinstance(obj, dict):
            for key in ("items", "steps", "plan", "todo"):
                if isinstance(obj.get(key), list):
                    items = obj[key]
                    break
        if not items:
            continue
        out = [str(x).strip()[:80] for x in items if str(x).strip()]
        if len(out) < 2:
            return None
        return out[:6]
    return None


async def plan_todo_items(user_prompt: str) -> list[str] | None:
    """flash 非流式规划；失败静默返回 None。"""
    prompt = (user_prompt or "").strip()
    if not prompt:
        return None
    try:
        resp = await chat_completion(
            "flash",
            [
                {"role": "system", "content": TODO_PLAN_SYSTEM},
                {"role": "user", "content": prompt[:2000]},
            ],
            stream=False,
            max_tokens=400,
        )
    except Exception:
        logger.debug("todo plan skipped", exc_info=True)
        return None
    if not isinstance(resp, dict):
        return None
    return parse_todo_items(str(resp.get("content") or ""))


def _emit(
    events: list[AgentEvent],
    kind: str,
    text: str,
    *,
    icon: str | None = None,
    label: str | None = None,
    items: list | None = None,
    index: int | None = None,
    total: int | None = None,
    duration_ms: int | None = None,
    status: str | None = None,
    metadata: dict[str, Any] | None = None,
    on_event: EventCallback | None = None,
) -> None:
    if kind == "thinking":
        text = strip_unparsed_tool_call_xml(text) or "分析中"
    ev = AgentEvent(
        kind=kind,
        text=text,
        icon=icon,
        label=label,
        items=items,
        index=index,
        total=total,
        duration_ms=duration_ms,
        metadata=metadata,
        status=status,
    )
    events.append(ev)
    if on_event is None:
        return
    try:
        on_event(ev)
    except Exception:
        logger.exception("on_event callback failed kind=%s", kind)


def _trace_tool_call(
    context: dict | None,
    *,
    name: str,
    arguments: Any,
    output: Any,
    duration_ms: float | None,
    status: str,
    round_no: int | None = None,
) -> None:
    """Forward raw tool I/O to an optional product trace sink."""
    callback = context.get("_trace_tool_call") if isinstance(context, dict) else None
    if not callable(callback):
        return
    try:
        callback(
            name=name,
            arguments=arguments,
            output=output,
            duration_ms=duration_ms,
            status=status,
            round_no=round_no,
            agent_run=(
                context.get("_agent_run")
                if isinstance(context.get("_agent_run"), Mapping)
                else None
            ),
        )
    except Exception:  # audit sink must never break tool execution
        logger.warning("tool trace callback failed name=%s", name, exc_info=True)


def _resume_tool_key(name: Any, arguments: Any) -> tuple[str, str]:
    payload = arguments if isinstance(arguments, dict) else {}
    return (
        str(name or "").strip(),
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ),
    )


def _resume_observations(context: dict | None) -> list[dict[str, Any]]:
    raw = context.get("_resume_tool_observations") if isinstance(context, dict) else None
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw[:128]:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("tool") or "").strip()
        arguments = item.get("arguments")
        output = item.get("output")
        if name and isinstance(arguments, dict) and isinstance(output, str):
            result.append({**dict(item), "tool": name, "arguments": dict(arguments)})
    return result


def _resume_tool_result(
    context: dict | None,
    name: str,
    arguments: dict[str, Any],
) -> str | None:
    if not isinstance(context, dict):
        return None
    index = context.get("_resume_tool_index")
    if not isinstance(index, dict):
        index = {
            _resume_tool_key(item["tool"], item["arguments"]): item["output"]
            for item in _resume_observations(context)
        }
        context["_resume_tool_index"] = index
    value = index.get(_resume_tool_key(name, arguments))
    return value if isinstance(value, str) else None


def _append_resume_messages(
    messages: list[dict[str, Any]],
    observations: list[dict[str, Any]],
) -> None:
    if not observations:
        return
    for index, item in enumerate(observations, 1):
        call_id = f"resume_call_{index:04d}"
        messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": item["tool"],
                            "arguments": json.dumps(
                                item["arguments"], ensure_ascii=False, default=str
                            ),
                        },
                    }
                ],
            }
        )
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call_id,
                "content": item["output"],
            }
        )


def _emit_todo_step(
    events: list[AgentEvent],
    todo_items: list[str],
    index: int,
    on_event: EventCallback | None = None,
) -> None:
    """仅发送能映射到真实计划项的 1-based todo_step。"""
    if not todo_items:
        return
    total = len(todo_items)
    if index < 1 or index > total:
        return
    if any(
        ev.kind == "todo_step" and ev.index == index and ev.total == total
        for ev in reversed(events)
    ):
        return
    _emit(
        events,
        "todo_step",
        f"{index}/{total}",
        index=index,
        total=total,
        on_event=on_event,
    )


def _failed_result(
    events: list[AgentEvent],
    usage: dict[str, int],
    tool_names: list[str],
    message: str,
    finish_reason: str,
    on_event: EventCallback | None = None,
    llm_round_ms: list[float] | None = None,
) -> AgentResult:
    _emit(events, "error", message, on_event=on_event)
    return AgentResult(
        answer="",
        events=events,
        usage=usage,
        tool_calls=tool_names,
        finish_reason=finish_reason,
        error=message,
        llm_round_ms=list(llm_round_ms or []),
    )


def _cancel_requested(context: dict | None) -> bool:
    ev = (context or {}).get("_cancel_event")
    is_set = getattr(ev, "is_set", None)
    return bool(is_set()) if callable(is_set) else False


def _event_requested(context: dict | None, *keys: str) -> bool:
    for key in keys:
        event = (context or {}).get(key)
        is_set = getattr(event, "is_set", None)
        if callable(is_set) and bool(is_set()):
            return True
    return False


def _deadline_remaining(context: dict | None, key: str) -> float | None:
    raw = (context or {}).get(key)
    if raw is None:
        return None
    try:
        return float(raw) - time.monotonic()
    except (TypeError, ValueError, OverflowError):
        return None


def _graceful_stop_requested(context: dict | None) -> bool:
    if _event_requested(
        context,
        "_graceful_stop_event",
        "_soft_stop_event",
        "_stop_event",
    ):
        return True
    if (
        str((context or {}).get("_agent_role") or "") == "automation_child"
        and _cancel_requested(context)
    ):
        # For a child, an externally-set event is a cooperative stop request.
        # Absolute cancellation is delivered by task.cancel()/hard deadline.
        return True
    remaining = _deadline_remaining(context, "_soft_deadline_monotonic")
    return remaining is not None and remaining <= 0


def _bounded_timeout(
    context: dict | None,
    cap: float,
    *,
    include_soft: bool,
) -> float:
    values = [max(0.0, float(cap))]
    hard = _deadline_remaining(context, "_hard_deadline_monotonic")
    if hard is not None:
        values.append(max(0.0, hard))
    if include_soft:
        soft = _deadline_remaining(context, "_soft_deadline_monotonic")
        if soft is not None:
            values.append(max(0.0, soft))
    return min(values)


def _tool_phase_timeout(context: dict | None, cap: float) -> float:
    """工具/规划只受统一单工具上限与主执行墙钟约束。"""
    return _bounded_timeout(context, cap, include_soft=False)


def _tool_timeout_cap(context: dict | None, name: str) -> float:
    """所有工具（含规划）读取同一个 120s 外层上限。"""
    _ = name
    fallback = 120.0
    try:
        return max(0.1, float((context or {}).get("_tool_timeout_sec", fallback)))
    except (TypeError, ValueError, OverflowError):
        return fallback


def _main_phase_expired(context: dict | None) -> bool:
    remaining = _deadline_remaining(context, "_hard_deadline_monotonic")
    return remaining is not None and remaining <= 0


def _tool_timeout_policy_enabled(context: dict | None) -> bool:
    """仅 chat 显式注入统一工具策略时启用工具级连续失败降级。"""
    return isinstance(context, dict) and "_tool_timeout_sec" in context


def _bounded_child_runtime(role_key: str, context: dict | None) -> bool:
    """Whether this invocation must obey child JSON, deadline and token rules."""

    return role_key == "automation_child" or bool(
        isinstance(context, dict) and context.get("_specialist_subagent")
    )


def _tool_failure_streak_limit(context: dict | None) -> int:
    try:
        return max(
            1,
            int(
                (context or {}).get(
                    "_tool_failure_streak_limit", TOOL_FAILURE_STREAK_LIMIT
                )
            ),
        )
    except (TypeError, ValueError, OverflowError):
        return TOOL_FAILURE_STREAK_LIMIT


def _finalization_timeout(context: dict | None, cap: float, role_key: str) -> float:
    """普通对话收尾使用独立 deadline；自动化 child 继续服从自身 hard deadline。"""
    bounded_child = _bounded_child_runtime(role_key, context)
    if not bounded_child:
        try:
            cap = max(
                0.0,
                float((context or {}).get("_finalization_timeout_sec", cap)),
            )
        except (TypeError, ValueError, OverflowError):
            pass
    key = (
        "_hard_deadline_monotonic"
        if bounded_child
        else "_final_deadline_monotonic"
    )
    remaining = _deadline_remaining(context, key)
    if remaining is None and key != "_hard_deadline_monotonic":
        remaining = _deadline_remaining(context, "_hard_deadline_monotonic")
    values = [max(0.0, float(cap))]
    if remaining is not None:
        values.append(max(0.0, remaining))
    return min(values)


def _observation_checkpoint(context: dict | None, event: str, **payload: Any) -> None:
    sink = (context or {}).get("_observation_sink")
    if sink is None:
        return
    item = {"event": event, "at_monotonic": time.monotonic(), **payload}
    try:
        checkpoint = getattr(sink, "checkpoint", None)
        if callable(checkpoint):
            checkpoint(item)
        elif callable(sink):
            sink(item)
        elif isinstance(sink, dict):
            sink.setdefault("events", []).append(item)
            sink["last_checkpoint"] = item
    except Exception:
        logger.debug("child observation checkpoint failed", exc_info=True)


async def _await_registered(
    awaitable,
    *,
    timeout: float,
    context: dict | None,
):
    if timeout <= 0:
        close = getattr(awaitable, "close", None)
        if callable(close):
            close()
        raise asyncio.TimeoutError
    task = asyncio.create_task(awaitable)
    registry = ensure_child_execution_registry(context)
    registry.register_task(task)
    try:
        return await asyncio.wait_for(task, timeout=timeout)
    finally:
        registry.unregister_task(task)


def _prepare_orchestration_context(role_key: str, context: dict | None) -> None:
    if not isinstance(context, dict):
        if role_key == "automation_child":
            raise AgentError("automation_child 缺少绑定的 child workspace 上下文")
        return
    context["_agent_role"] = role_key
    if role_key not in {"automation_child", "automation_parent"}:
        return
    context["_orchestration_context"] = True
    registry = ensure_child_execution_registry(context)
    run_root = context.get("_run_workspace")
    if role_key == "automation_parent":
        parent_root = context.get("_parent_run_workspace") or run_root
        if parent_root:
            try:
                from .run_workspace import run_identity, validate_run_workspace_root

                identity = run_identity(parent_root)
                for key in ("user_id", "task_id", "run_id"):
                    current = context.get(key)
                    if current is not None and str(current) != identity[key]:
                        raise AgentError(
                            f"automation_parent {key} 与 parent root 不匹配"
                        )
                    context[key] = identity[key]
                validated = validate_run_workspace_root(
                    parent_root,
                    user_id=identity["user_id"],
                    task_id=identity["task_id"],
                    run_id=identity["run_id"],
                    allow_child=False,
                    require_canonical=True,
                )
                context["_parent_run_workspace"] = str(validated)
                context["_run_workspace"] = str(validated)
            except AgentError:
                raise
            except Exception as exc:
                raise AgentError(
                    f"automation_parent workspace 校验失败: {exc}"
                ) from exc
        return
    if not run_root:
        raise AgentError("automation_child 缺少绑定的 child workspace")
    try:
        from .run_workspace import mark_child_started, run_identity

        identity = run_identity(run_root)
        for key in ("user_id", "task_id", "run_id"):
            current = context.get(key)
            if current is not None and str(current) != identity[key]:
                raise AgentError(f"automation_child {key} 与 child root 不匹配")
            context[key] = identity[key]
        mark_child_started(
            run_root,
            user_id=identity["user_id"],
            task_id=identity["task_id"],
            run_id=identity["run_id"],
        )
        expected_parent = str(Path(run_root).expanduser().resolve().parents[2])
        supplied_parent = context.get("_parent_run_workspace")
        if supplied_parent and str(Path(supplied_parent).expanduser().resolve()) != expected_parent:
            raise AgentError("automation_child parent root 与 child root 不匹配")
        context["_parent_run_workspace"] = expected_parent
    except AgentError:
        raise
    except Exception as exc:
        raise AgentError(f"automation_child workspace 校验失败: {exc}") from exc

    values = context.get("_automation_config")
    values = values if isinstance(values, dict) else {}
    now = time.monotonic()
    try:
        soft_sec = float(
            values.get(
                "child_soft_timeout_sec",
                values.get("child_timeout_soft", CHILD_SOFT_TIMEOUT_SEC),
            )
        )
        hard_sec = float(
            values.get(
                "child_hard_timeout_sec",
                values.get("child_timeout_hard", CHILD_HARD_TIMEOUT_SEC),
            )
        )
    except (TypeError, ValueError, OverflowError):
        soft_sec, hard_sec = CHILD_SOFT_TIMEOUT_SEC, CHILD_HARD_TIMEOUT_SEC
    context.setdefault(
        "_soft_deadline_monotonic",
        context.get("_child_soft_deadline_monotonic", now + max(0.001, soft_sec)),
    )
    context.setdefault(
        "_hard_deadline_monotonic",
        context.get(
            "_child_hard_deadline_monotonic",
            context.get(
                "_automation_deadline_monotonic",
                now + max(0.001, hard_sec),
            ),
        ),
    )
    try:
        if float(context["_soft_deadline_monotonic"]) >= float(
            context["_hard_deadline_monotonic"]
        ):
            raise AgentError("automation_child soft deadline 必须早于 hard deadline")
    except (TypeError, ValueError, OverflowError) as exc:
        raise AgentError("automation_child deadline 非法") from exc
    agent_thread = threading.current_thread()
    registry.register_thread(agent_thread, context.get("_cancel_event"))
    context["_agent_thread"] = agent_thread


def _persist_child_agent_result(
    context: dict | None,
    result: AgentResult,
) -> None:
    if not isinstance(context, dict) or context.get("_agent_role") != "automation_child":
        return
    if context.get("_child_result_written"):
        return
    answer = str(result.answer or "")
    status = "success"
    if result.error:
        if result.finish_reason == "hard_timeout":
            status = "timeout"
        elif result.finish_reason == "cancelled":
            status = "cancelled"
        else:
            status = "failed"
    else:
        try:
            parsed = json.loads(answer)
        except (TypeError, ValueError):
            parsed = None
        model_status = parsed.get("status") if isinstance(parsed, dict) else None
        if model_status in {"success", "partial"}:
            status = model_status
    runtime = {
        "tool_names": list(result.tool_calls),
        "llm_round_ms": list(result.llm_round_ms),
        "usage": dict(result.usage),
    }
    try:
        from .run_workspace import write_child_result

        dest = write_child_result(
            context["_run_workspace"],
            answer or None,
            status=status,
            finish_reason=result.finish_reason,
            runtime=runtime,
            error=result.error,
            user_id=context.get("user_id"),
            task_id=context.get("task_id"),
            run_id=context.get("run_id"),
        )
        context["_child_result_written"] = str(dest)
    except Exception as exc:
        logger.exception("persist automation child terminal failed")
        _observation_checkpoint(context, "persist_failed", error=str(exc)[:500])


def _bind_agent_task(context: dict | None) -> asyncio.Task | None:
    """把当前 asyncio.Task 挂到 context，供墙钟超时线程 call_soon_threadsafe 取消。"""
    if context is None:
        return None
    try:
        task = asyncio.current_task()
        context["_agent_task"] = task
        if task is not None:
            ensure_child_execution_registry(context).register_task(task)
        return task
    except Exception:
        return None


def _unbind_agent_task(context: dict | None, task: asyncio.Task | None) -> None:
    if not isinstance(context, dict):
        return
    registry = context.get("_child_execution_registry")
    if isinstance(registry, ChildExecutionRegistry):
        registry.unregister_task(task)
        registry.unregister_thread(context.get("_agent_thread"))
    if task is not None and context.get("_agent_task") is task:
        context.pop("_agent_task", None)
    context.pop("_agent_thread", None)


async def run_agent(
    backend_key: str,
    user_prompt: str,
    *,
    role: str = "invest",
    persona: str | None = None,
    symbols: list[str] | None = None,
    max_iter: int = 12,
    max_tokens: int | None = None,
    tools_allowlist: list[str] | None = None,
    image_paths: list[str] | None = None,
    history: list[dict] | None = None,
    context: dict | None = None,
    system_extra: str | None = None,
    mode: str | None = None,
    on_event: EventCallback | None = None,
) -> AgentResult:
    """非流式 function-calling 循环。

    system = AGENTS.{role}.md + persona + symbols（+ 可选 system_extra）。
    history 为先前 user/assistant 文本轮（无 tool_calls），插在 system 后、当前 user 前。
    context 透传给 handler（目前用于 user_id → memory_*）。
    每轮：thinking →（如有）逐个 tool；无工具调用时按 finish_reason 与内容
    分类，合法最终正文才结束，截断/协议异常最多注入一次收尾指令。
    含 [图片附件：路径] 或 image_paths 时切 vision，并把可读图片编成 openai image_url。
    """
    run_started_at = time.monotonic()
    events: list[AgentEvent] = []
    usage = _empty_usage()
    tool_names: list[str] = []
    structured_emits: list[str] = []
    resolved_images = extract_image_paths(user_prompt, image_paths)

    try:
        role_key = canonicalize_role(role)
    except UnknownAgentRoleError as exc:
        return _failed_result(
            events,
            usage,
            tool_names,
            str(exc),
            "role",
            on_event=on_event,
        )
    if context is None and role_key == "invest":
        context = {}
    effective_key = resolve_model_route(
        backend_key,
        has_vision=bool(resolved_images),
        prompt=user_prompt,
    ).key

    try:
        _prepare_orchestration_context(role_key, context)
    except AgentError as exc:
        failed = _failed_result(
            events,
            usage,
            tool_names,
            exc.message,
            "workspace",
            on_event=on_event,
        )
        _persist_child_agent_result(context, failed)
        _unbind_agent_task(context, None)
        return failed

    parent_stage = str(mode or "plan").strip().lower()
    if role_key == "automation_parent":
        if parent_stage in {"plan", "planning", "decompose", ""}:
            tools_allowlist = []
        elif parent_stage in {"synthesis", "synthesize", "summary", "finalize"}:
            automation_values = (context or {}).get("_automation_config")
            automation_values = (
                automation_values if isinstance(automation_values, dict) else {}
            )
            allowed = automation_parent_tools_for(
                automation_values.get("tool_groups")
            )
            if tools_allowlist is None:
                tools_allowlist = allowed
            else:
                requested = {str(name) for name in tools_allowlist}
                tools_allowlist = [name for name in allowed if name in requested]
        elif tools_allowlist is None:
            tools_allowlist = ["read_child_result"]
        else:
            tools_allowlist = [
                name for name in tools_allowlist if name == "read_child_result"
            ]
    elif role_key == "automation_child" and tools_allowlist is not None:
        tools_allowlist = [
            name
            for name in tools_allowlist
            if name != "read_child_result"
            and name not in AUTOMATION_CHILD_DENIED_TOOLS
        ]

    gate_prompt = user_prompt
    if isinstance(context, dict):
        # The outer chat runtime can append trusted specialist JSON to the model
        # prompt.  Input policy must keep scanning the original user-authored
        # segment rather than treating that machine material as a new request.
        gate_prompt = str(context.get("_input_gate_text") or user_prompt)
    gate = gate_for_role(role_key, gate_prompt)
    if not gate.get("ok"):
        return _failed_result(
            events,
            usage,
            tool_names,
            str(gate.get("error") or "该请求不在投资问询范围内，已拦截"),
            "gate",
            on_event=on_event,
        )

    system_prompt = _build_system_prompt(role_key, persona, symbols, mode=mode)
    extra = (system_extra or "").strip()
    if extra:
        system_prompt = f"{system_prompt}\n\n{extra}"
    if (tools_allowlist is not None and not tools_allowlist) or (
        tools_allowlist is None and role_key in NO_TOOLS_ROLES
    ):
        tools = []
        tools_allowlist = []
    else:
        try:
            await _await_registered(
                register_user_data_mcp(),
                timeout=_tool_phase_timeout(
                    context, _tool_timeout_cap(context, "mcp_registration")
                ),
                context=context,
            )
        except (asyncio.TimeoutError, Exception):
            logger.debug("user-data MCP register skipped", exc_info=True)
        try:
            await _await_registered(
                register_ifund_mcp(),
                timeout=_tool_phase_timeout(
                    context, _tool_timeout_cap(context, "mcp_registration")
                ),
                context=context,
            )
        except (asyncio.TimeoutError, Exception):
            logger.debug("ifund MCP register skipped", exc_info=True)
        tools = _tools_payload(tools_allowlist, role=role_key)
        # Handler authorization must use the exact same concrete names exposed
        # in the schema.  This also prevents a model from guessing a hidden tool
        # when the caller used the default metadata policy.
        tools_allowlist = [
            item["function"]["name"]
            for item in tools
            if item.get("function", {}).get("name")
        ]
    if role_key in {"invest", "executor", "automation_parent"} and (
        "dispatch_subagent" in (tools_allowlist or [])
    ):
        try:
            from .subagent_dispatch import (
                bind_subagent_dispatch_state,
                specialist_dispatch_prompt,
            )

            assert isinstance(context, dict)
            dispatch_task = str(context.get("_automation_task_prompt") or user_prompt)
            context["_dispatch_user_prompt"] = dispatch_task
            context["_dispatch_parent_backend"] = effective_key
            bind_subagent_dispatch_state(context, usage_target=usage)
            dispatch_prompt = specialist_dispatch_prompt(dispatch_task)
            if dispatch_prompt:
                system_prompt = f"{system_prompt}\n\n{dispatch_prompt}"
        except Exception:
            logger.warning("specialist dispatch prompt unavailable", exc_info=True)
    # 显式传参优先；None 时按「model 表字段（可配）→ _output_cap 默认值」兜底，
    # 不让 chat_completion 收到 None（避免 API 端静默默认 4096）
    max_tokens = max_tokens if max_tokens is not None else _resolve_max_tokens(effective_key)
    automation_values = (context or {}).get("_automation_config")
    max_rounds = max(1, int(max_iter))
    if role_key == "automation_child" and isinstance(automation_values, dict):
        try:
            max_rounds = max(
                4, int(automation_values.get("child_max_rounds", max_rounds))
            )
        except (TypeError, ValueError, OverflowError):
            max_rounds = max(4, max_rounds)
    # Reserve one model turn for the §5.1 result, while letting the evidence
    # budget scale with the configured child round budget instead of a global 6.
    child_evidence_round_limit = max(1, max_rounds - 1)
    timeout_fallback = 60.0
    if isinstance(automation_values, dict):
        try:
            timeout_fallback = max(
                1.0,
                float(automation_values.get("llm_timeout_fallback_sec", 60.0)),
            )
        except (TypeError, ValueError, OverflowError):
            timeout_fallback = 60.0
    single_llm_timeout = _resolve_llm_timeout(
        effective_key, fallback=timeout_fallback
    )
    context_compress_limit, context_input_limit = _automation_context_limits(context)

    resume_observations = (
        _resume_observations(context) if role_key == "invest" else []
    )
    if resume_observations:
        system_prompt += (
            "\n\n这是只读断点续传。随后附带的 tool Observation 已在原 trace 成功完成"
            "并通过完整性校验；把它们视为已完成步骤，直接继续剩余分析，不要重新调用相同工具和参数。"
        )
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    messages.extend(
        _prepare_history(
            history,
            thinking_with_tools=role_key == "invest" and bool(tools),
        )
    )
    messages.append(
        {"role": "user", "content": _user_message_content(user_prompt, resolved_images)}
    )
    _append_resume_messages(messages, resume_observations)
    tool_names.extend(item["tool"] for item in resume_observations)

    def _manage_run_context() -> None:
        _manage_context(
            messages,
            compress_limit=context_compress_limit,
            hard_limit=context_input_limit,
        )

    last_content = ""
    last_finish = ""
    last_final_candidate = ""
    last_final_finish = ""
    todo_items: list[str] = []
    seen_dedup: dict[tuple[str, str], str] = {}
    last_round_sig: tuple[tuple[str, str], ...] | None = None
    last_result_sig: tuple[str, ...] | None = None
    identical_streak = 0
    upstream_streak = 0
    empty_streak = 0
    wrapup_injected = False
    llm_timeout_injected = False
    answer_wrapup_injected = False
    finalization_attempted = False
    llm_round_ms: list[float] = []
    tool_output_sequence = 0
    material_previews: list[str] = []
    material_evidence: list[dict[str, Any]] = []
    completed_tool_rounds = 0
    tool_failure_streaks: dict[str, int] = {}
    disabled_tools: set[str] = set()
    answer_stream_enabled = bool(
        role_key == "invest"
        and isinstance(context, dict)
        and context.get("_answer_streaming_enabled") is True
        and on_event is not None
    )
    answer_stream_generation = 0
    active_answer_stream_id = ""

    def _answer_stream_event(kind: str, text: str, **metadata: Any) -> None:
        _emit(
            events,
            kind,
            text,
            metadata={
                "stream_id": active_answer_stream_id,
                "generation": answer_stream_generation,
                **metadata,
            },
            on_event=on_event,
        )

    async def _completion(
        *,
        tools_payload: list[dict[str, Any]] | None,
        max_tokens_value: int,
    ) -> Any:
        """Use upstream SSE for invest answers, with a same-round terminal fallback."""

        nonlocal answer_stream_generation, active_answer_stream_id
        completion_kwargs = {
            "stream": False,
            "tools": tools_payload,
            "max_tokens": max_tokens_value,
            "role": role_key,
        }
        if not answer_stream_enabled:
            return await chat_completion(effective_key, messages, **completion_kwargs)

        answer_stream_generation += 1
        active_answer_stream_id = f"answer-{answer_stream_generation}"
        _answer_stream_event("answer_reset", "", reason="new_generation")

        def forward_delta(delta: str) -> None:
            if delta:
                _answer_stream_event("answer_delta", delta)

        try:
            return await chat_completion(
                effective_key,
                messages,
                **completion_kwargs,
                on_delta=forward_delta,
            )
        except LLMError as exc:
            # Streaming support differs between OpenAI-compatible providers.
            # Reset any partial draft and preserve the proven non-stream terminal
            # behavior instead of failing the chat.
            _answer_stream_event("answer_reset", "", reason="stream_fallback")
            _answer_stream_event(
                "answer_stream_fallback",
                "实时正文不可用，已切换为终态交付",
                status_code=exc.status_code,
            )
            logger.warning(
                "answer stream unavailable role=%s backend=%s; falling back: %s",
                role_key,
                effective_key,
                exc,
            )
            return await chat_completion(effective_key, messages, **completion_kwargs)

    def _clean_runtime_answer(value: str) -> str:
        text = str(value or "").strip()
        return text if _bounded_child_runtime(role_key, context) else clean_answer(text)

    def _pack_result(
        answer: str,
        finish_reason: str,
        error: str | None = None,
    ) -> AgentResult:
        packed = AgentResult(
            answer=answer,
            events=events,
            usage=usage,
            tool_calls=tool_names,
            finish_reason=finish_reason,
            error=error,
            llm_round_ms=list(llm_round_ms),
        )
        _observation_checkpoint(
            context,
            "finished",
            finish_reason=finish_reason,
            tool_names=list(tool_names),
            usage=dict(usage),
        )
        _persist_child_agent_result(context, packed)
        return packed

    def _fail(message: str, finish_reason: str) -> AgentResult:
        failed = _failed_result(
            events,
            usage,
            tool_names,
            message,
            finish_reason,
            on_event=on_event,
            llm_round_ms=llm_round_ms,
        )
        _observation_checkpoint(
            context,
            "failed",
            finish_reason=finish_reason,
            error=message[:500],
            tool_names=list(tool_names),
            usage=dict(usage),
        )
        _persist_child_agent_result(context, failed)
        return failed

    def _child_partial_answer(reason: str, final_content: str = "") -> str:
        assignment = (context or {}).get("_automation_assignment")
        assignment = assignment if isinstance(assignment, dict) else {}
        result_limits = _automation_child_result_limits(context)
        required = [
            str(item)
            for item in assignment.get("required_dimensions") or ["task_result"]
            if str(item)
        ][: result_limits["required_dimensions"]]
        targets = [
            str(item)
            for item in assignment.get("target_gap_ids") or ["runtime:max_iter"]
            if str(item)
        ][: result_limits["target_gap_ids"]]
        if not required:
            required = ["task_result"]
        if not targets:
            targets = ["runtime:max_iter"]
        checkpoint_path = _record_child_checkpoint(
            context,
            tool_round=completed_tool_rounds,
            evidence=material_evidence,
        )
        material = list(material_previews[-4:])
        tail = re.sub(r"\s+", " ", str(final_content or "")).strip()[:240]
        if tail:
            material.append(tail)
        summary = "轮次耗尽，已保留现有工具材料"
        if tool_names:
            summary += "；已调用：" + ", ".join(dict.fromkeys(tool_names))[:240]
        if material:
            summary += "；材料摘要：" + " | ".join(material)
        summary = summary[: result_limits["summary_chars"]]
        as_of = time.strftime("%Y-%m-%d", time.gmtime())
        facts = [
            {
                "id": f"checkpoint_evidence_{int(item.get('sequence') or index):04d}",
                "fact": (
                    f"工具 {str(item.get('tool') or 'unknown')} 已完成，"
                    "其原始响应已在耗尽前落盘供最终化核验"
                ),
                "value": str(item.get("preview") or "已落盘")[:500],
                "unit": "text",
                "as_of": as_of,
                "confidence": 0.5,
                "evidence_path": str(item.get("path") or ""),
                "evidence_locator": "",
            }
            for index, item in enumerate(
                material_evidence[-min(8, result_limits["facts"]) :], 1
            )
            if str(item.get("path") or "").strip()
        ]
        if not facts and checkpoint_path:
            facts = [
                {
                    "id": "checkpoint_runtime_state",
                    "fact": "子任务在耗尽前已固化运行检查点，当前没有可用工具证据",
                    "value": "tool_evidence_empty",
                    "unit": "state",
                    "as_of": as_of,
                    "confidence": 1.0,
                    "evidence_path": checkpoint_path,
                    "evidence_locator": "",
                }
            ]
        return json.dumps(
            {
                "schema_version": 1,
                "status": "partial",
                "coverage": {
                    "required_dimensions": required,
                    "covered_dimensions": [],
                    "missing_dimensions": required,
                    "score": 0.0,
                },
                "facts": facts,
                "calculations": [],
                "gaps": [
                    {
                        "id": (
                            targets[index]
                            if index < len(targets)
                            else f"{targets[0]}:{index + 1}"
                        ),
                        "dimension": dimension,
                        "description": str(reason or "子 Agent 轮次耗尽")[:500],
                        "severity": "blocking",
                        "retryable": True,
                        "attempted_request_hashes": [],
                    }
                    for index, dimension in enumerate(required)
                ][: result_limits["gaps"]],
                "errors": [
                    {
                        "code": "MAX_ITER_INCOMPLETE",
                        "phase": "runtime",
                        "message": str(reason or "子 Agent 轮次耗尽")[:500],
                        "retryable": True,
                    }
                ],
                "summary": summary,
                "runtime": {},
            },
            ensure_ascii=False,
        )

    def _invest_partial_answer(reason: str, final_content: str = "") -> str:
        """Deterministic, evidence-only finalizer for the invest chat boundary."""
        _ = final_content  # Unvalidated LLM text is deliberately not treated as evidence.
        detail = str(reason or "执行未完整完成")
        if disabled_tools:
            detail += f"；连续失败后已降级工具：{', '.join(sorted(disabled_tools))[:300]}"
        answer = build_deterministic_chat_summary(
            user_prompt,
            events=events,
            tool_calls=tool_names,
            reason=detail,
            elapsed_sec=time.monotonic() - run_started_at,
        )
        return _append_structured_emits(
            answer, {"_structured_emits": structured_emits}
        )

    async def _run_finalization_round(
        instruction: str | None = None,
    ) -> tuple[str, str, str, str | None]:
        """轮次耗尽后只请求一次最终正文，不执行该轮返回的工具调用。"""
        final_instruction = instruction
        if not final_instruction:
            final_instruction = (
                CHILD_GRACEFUL_FINALIZE_INSTRUCTION
                if _bounded_child_runtime(role_key, context)
                else (
                    "当前已达到工具调用轮次上限。请现在直接输出最终报告正文，"
                    "基于已有信息给出结论、建议和风险；不要调用任何工具，"
                    "不要描述计划、过程或下一步动作。"
                )
            )
        if _cancel_requested(context) and not _bounded_child_runtime(role_key, context):
            return PROTOCOL_ERROR, "", "cancelled", "执行已取消（墙钟超时）"
        uid = (context or {}).get("user_id")
        if uid is not None:
            from .points import get_balance

            if get_balance(int(uid)) <= 0:
                return PROTOCOL_ERROR, "", "points", "点数不足，已中止"
        # Keep the contract at system priority and repeat it as the final user
        # turn.  Some OpenAI-compatible backends otherwise continue emitting
        # DSML-looking tool requests in ``content`` after tools are disabled.
        messages.append({"role": "system", "content": final_instruction})
        messages.append({"role": "user", "content": final_instruction})
        _manage_run_context()
        llm_started = time.monotonic()
        final_timeout = _finalization_timeout(
            context, single_llm_timeout, role_key
        )
        if final_timeout <= 0:
            return PROTOCOL_ERROR, "", "hard_timeout", "收尾阶段已到独立截止"
        final_max_tokens = max_tokens
        if _bounded_child_runtime(role_key, context):
            child_budget_state = _child_token_budget_state(context, usage)
            if child_budget_state is not None:
                final_max_tokens = min(
                    max_tokens, child_budget_state["final_output_remaining"]
                )
                if final_max_tokens <= 0:
                    return (
                        PROTOCOL_ERROR,
                        "",
                        "child_token_budget",
                        "child 输出 token 预算已耗尽",
                    )
        try:
            resp = await _await_registered(
                _completion(
                    tools_payload=None,
                    max_tokens_value=final_max_tokens,
                ),
                timeout=final_timeout,
                context=context,
            )
        except asyncio.TimeoutError:
            llm_round_ms.append(round((time.monotonic() - llm_started) * 1000, 1))
            _observation_checkpoint(
                context,
                "llm_timeout",
                phase="finalization",
                elapsed_ms=llm_round_ms[-1],
            )
            return (
                TRUNCATED,
                "",
                "hard_timeout"
                if _bounded_timeout(context, 1.0, include_soft=False) <= 0
                else "length",
                f"收尾 LLM 超时（>{final_timeout:g} 秒）",
            )
        llm_round_ms.append(round((time.monotonic() - llm_started) * 1000, 1))
        if not isinstance(resp, dict):
            return PROTOCOL_ERROR, "", "error", "chat_completion 返回非对象"
        _add_usage(usage, resp.get("usage"))
        _observation_checkpoint(
            context,
            "llm_completed",
            phase="finalization",
            elapsed_ms=llm_round_ms[-1],
            usage=dict(usage),
        )
        content = str(resp.get("content") or "").strip()
        finish_reason = _normalize_finish_reason(resp.get("finish_reason"))
        raw_tool_calls = resp.get("tool_calls")
        calls = _normalize_tool_calls(raw_tool_calls)
        _emit(events, "thinking", content or "分析中", on_event=on_event)
        return (
            (
                PROTOCOL_ERROR
                if raw_tool_calls and not calls
                else _classify_termination(finish_reason, calls, content)
            ),
            content,
            finish_reason,
            None,
        )

    async def _finish_invest(reason: str, *, finish_reason: str) -> AgentResult:
        """普通对话只做一次独立 LLM 收尾；失败时仍返回真实材料小结。"""
        nonlocal finalization_attempted
        final_content = ""
        final_error: str | None = None
        final_finish = ""
        kind = PROTOCOL_ERROR
        retryable_finalization_error = False
        if not finalization_attempted:
            finalization_attempted = True
            try:
                kind, final_content, final_finish, final_error = (
                    await _run_finalization_round(
                        FINALIZE_WITH_AVAILABLE_MATERIAL_INSTRUCTION
                    )
                )
            except Exception as exc:  # deterministic summary is mandatory
                final_error = str(exc)[:300] or exc.__class__.__name__
                retryable_finalization_error = isinstance(exc, LLMError)
                logger.warning("invest finalization failed; using deterministic summary: %s", exc)
        if (
            kind == FINAL
            and final_content
            and not _is_plan_like_content(final_content)
        ):
            answer = _append_structured_emits(
                _clean_runtime_answer(final_content),
                {"_structured_emits": structured_emits},
            )
            _emit(events, "answer", answer, on_event=on_event)
            return _pack_result(answer, final_finish or finish_reason)
        detail = reason
        if final_error:
            detail = f"{detail}；收尾调用未完成：{final_error}"
        answer = _invest_partial_answer(detail, final_content)
        if retryable_finalization_error:
            # Keep the provider retry signal while guaranteeing this attempt
            # itself already carries a non-empty deterministic answer.
            return _pack_result(answer, finish_reason, error=final_error)
        _emit(events, "answer", answer, on_event=on_event)
        return _pack_result(answer, finish_reason)

    async def _finish_gracefully(reason: str) -> AgentResult:
        nonlocal finalization_attempted
        if finalization_attempted:
            return _fail("子 Agent 收尾未产出合法 result.json", "graceful_stop")
        finalization_attempted = True
        _observation_checkpoint(context, "soft_finalize", reason=reason)
        kind, final_content, final_finish, final_error = await _run_finalization_round(
            CHILD_GRACEFUL_FINALIZE_INSTRUCTION
        )
        parsed_final = _child_json_object(final_content)
        valid_child_final = bool(
            isinstance(parsed_final, dict)
            and parsed_final.get("schema_version") == 1
            and str(parsed_final.get("status") or "").strip().lower()
            in {"success", "partial"}
        )
        if kind == FINAL and final_content and valid_child_final:
            if reason == "child_token_budget":
                parsed_final["status"] = "partial"
                errors = parsed_final.setdefault("errors", [])
                if isinstance(errors, list):
                    errors.append(
                        {
                            "code": "CHILD_TOKEN_BUDGET_REACHED",
                            "phase": "runtime",
                            "message": "child 达到自身 token 上限后停止取证并收尾",
                            "retryable": False,
                        }
                    )
                final_content = json.dumps(parsed_final, ensure_ascii=False)
            answer = _clean_runtime_answer(final_content)
            _emit(events, "answer", answer, on_event=on_event)
            return _pack_result(
                answer,
                "child_budget_partial"
                if reason == "child_token_budget"
                else final_finish or "graceful_stop",
            )
        finish = "hard_timeout" if final_finish == "hard_timeout" else "graceful_stop"
        detail = final_error or "子 Agent 收尾未产出合法 result.json"
        if finish == "hard_timeout":
            return _fail(detail, finish)
        answer = _child_partial_answer(detail)
        _emit(events, "answer", answer, on_event=on_event)
        return _pack_result(answer, "graceful_partial")

    def _emit_loop_guard(
        answer: str,
    ) -> "AgentResult":  # pylint: disable=cell-var-from-loop
        """loop_guard 两级：首次注入收尾指令让 agent 收尾；再次触发才硬停。"""
        nonlocal wrapup_injected
        if not wrapup_injected:
            wrapup_injected = True
            messages.append({"role": "system", "content": WRAPUP_INSTRUCTION})
            return None
        answer = _append_structured_emits(
            answer, {"_structured_emits": structured_emits}
        )
        _emit(events, "answer", answer, on_event=on_event)
        return _pack_result(answer, LOOP_GUARD_FINISH_REASON)

    bound_task: asyncio.Task | None = None
    try:
        bound_task = _bind_agent_task(context)
        if role_key == "invest":
            if _tool_timeout_policy_enabled(context):
                planning_cap = _tool_timeout_cap(context, "planning")
                try:
                    planned = await _await_registered(
                        plan_todo_items(user_prompt),
                        timeout=_tool_phase_timeout(context, planning_cap),
                        context=context,
                    )
                except asyncio.TimeoutError:
                    logger.warning("todo planning timed out role=%s", role_key)
                    planned = None
            else:
                planned = await plan_todo_items(user_prompt)
            if planned:
                todo_items = planned
                _emit(
                    events,
                    "todo",
                    json.dumps(todo_items, ensure_ascii=False),
                    label="计划",
                    items=todo_items,
                    on_event=on_event,
                )
        for _round in range(max_rounds):
            if _bounded_child_runtime(role_key, context) and _child_token_budget_exhausted(
                context, usage
            ):
                return await _finish_gracefully("child_token_budget")
            if role_key == "automation_child" and _graceful_stop_requested(context):
                return await _finish_gracefully("external_or_soft_stop")
            if _cancel_requested(context):
                return _fail("执行已取消（墙钟超时）", "cancelled")
            uid = (context or {}).get("user_id")
            if uid is not None:
                from .points import get_balance

                if get_balance(int(uid)) <= 0:
                    return _fail("点数不足，已中止", "points")
            if not _bounded_child_runtime(role_key, context) and _main_phase_expired(context):
                return await _finish_invest(
                    "主执行墙钟已耗尽",
                    finish_reason="wall_timeout_partial",
                )
            _manage_run_context()
            llm_started = time.monotonic()
            round_timeout = _bounded_timeout(
                context,
                single_llm_timeout,
                include_soft=_bounded_child_runtime(role_key, context),
            )
            if round_timeout <= 0:
                if role_key == "automation_child" and _graceful_stop_requested(context):
                    return await _finish_gracefully("soft_deadline")
                if _bounded_child_runtime(role_key, context):
                    return _fail("子 Agent 已到硬截止", "hard_timeout")
                return await _finish_invest(
                    "主执行墙钟已耗尽",
                    finish_reason="wall_timeout_partial",
                )
            round_max_tokens = max_tokens
            if _bounded_child_runtime(role_key, context):
                child_budget_state = _child_token_budget_state(context, usage)
                if child_budget_state is not None:
                    round_max_tokens = min(
                        max_tokens,
                        max(1, child_budget_state["evidence_output_remaining"]),
                    )
            try:
                resp = await _await_registered(
                    _completion(
                        tools_payload=tools or None,
                        max_tokens_value=round_max_tokens,
                    ),
                    timeout=round_timeout,
                    context=context,
                )
            except asyncio.TimeoutError:
                llm_round_ms.append(
                    round((time.monotonic() - llm_started) * 1000, 1)
                )
                logger.warning(
                    "single-round LLM timeout role=%s round=%s timeout=%ss",
                    role_key,
                    _round + 1,
                    single_llm_timeout,
                )
                _observation_checkpoint(
                    context,
                    "llm_timeout",
                    phase="round",
                    round=_round + 1,
                    elapsed_ms=llm_round_ms[-1],
                )
                if _bounded_child_runtime(role_key, context):
                    hard_remaining = _deadline_remaining(
                        context, "_hard_deadline_monotonic"
                    )
                    if hard_remaining is not None and hard_remaining <= 0:
                        return _fail("子 Agent 已到硬截止", "hard_timeout")
                    if _graceful_stop_requested(context):
                        return await _finish_gracefully("soft_deadline")
                elif _main_phase_expired(context):
                    return await _finish_invest(
                        "主执行墙钟已耗尽",
                        finish_reason="wall_timeout_partial",
                    )
                # 最小侵入：首超注入收尾指令再给一轮；再超按失败轮收尾。
                if not llm_timeout_injected:
                    llm_timeout_injected = True
                    messages.append(
                        {"role": "system", "content": LLM_TIMEOUT_INSTRUCTION}
                    )
                    continue
                return _fail(
                    f"单轮 LLM 超时（>{single_llm_timeout:g} 秒）",
                    "llm_timeout",
                )
            llm_round_ms.append(round((time.monotonic() - llm_started) * 1000, 1))
            if not isinstance(resp, dict):
                return _fail("chat_completion 返回非对象", "error")
            _add_usage(usage, resp.get("usage"))
            _observation_checkpoint(
                context,
                "llm_completed",
                phase="round",
                round=_round + 1,
                elapsed_ms=llm_round_ms[-1],
                usage=dict(usage),
            )
            last_content = str(resp.get("content") or "").strip()
            last_finish = _normalize_finish_reason(resp.get("finish_reason"))
            raw_tool_calls = resp.get("tool_calls")
            calls = _normalize_tool_calls(raw_tool_calls)
            if answer_stream_enabled and calls:
                # Some providers emit short prose before a tool-call delta. It is
                # process text, not the final answer, so remove it from the live
                # draft before the tool executes.
                _answer_stream_event("answer_reset", "", reason="tool_request")
            termination = (
                PROTOCOL_ERROR
                if raw_tool_calls and not calls
                else _classify_termination(last_finish, calls, last_content)
            )

            thinking_text = last_content or "分析中"
            _emit(events, "thinking", thinking_text, on_event=on_event)

            if (
                _bounded_child_runtime(role_key, context)
                and termination == TOOL_REQUEST
                and _child_token_budget_exhausted(context, usage)
            ):
                return await _finish_gracefully("child_token_budget")

            if termination != TOOL_REQUEST:
                # 正常 stop 也必须经过过程文本检查；ask_user/proposal 的短
                # 交互正文是既有合法收尾，不应被短文本启发式误拦。
                plan_like = (
                    False
                    if _bounded_child_runtime(role_key, context)
                    else _is_plan_like_content(last_content)
                )
                if structured_emits and last_content:
                    plan_like = False
                if termination == FINAL and not plan_like and last_content:
                    if _bounded_child_runtime(role_key, context):
                        # 子 Agent 契约要求输出 §5.1 result.json；无工具调用时
                        # 输出非 JSON 文本（如读文件感想/过程残留）不能当最终答案。
                        try:
                            _child_json_object(last_content)
                            _ = last_content  # valid JSON — fall through as answer
                        except Exception:
                            if not wrapup_injected:
                                wrapup_injected = True
                                messages.append(
                                    {
                                        "role": "system",
                                        "content": (
                                            "你的最终输出必须是符合 §5.1 契约的单个 JSON 对象"
                                            "（schema_version=1 的 result.json），"
                                            "不要输出任何其他文本或过程描述；"
                                            "未完成项写入 gaps/errors，禁止编造。"
                                        ),
                                    }
                                )
                                continue
                            return _fail(
                                "子 Agent 收尾未产出合法 result.json",
                                "child_json_contract",
                            )
                    last_final_candidate = last_content
                    last_final_finish = last_finish or "stop"
                    answer = _append_structured_emits(
                        _clean_runtime_answer(last_final_candidate),
                        {"_structured_emits": structured_emits},
                    )
                    _emit(events, "answer", answer, on_event=on_event)
                    return _pack_result(answer, last_final_finish)

                # 截断、过滤、协议异常，以及正常 stop 返回的计划/过程文本，
                # 首次只给一次明确收尾机会；再次出现绝不能把它当最终答案。
                if not answer_wrapup_injected:
                    answer_wrapup_injected = True
                    messages.append(
                        {"role": "system", "content": TRUNCATED_OUTPUT_INSTRUCTION}
                    )
                    continue
                if _bounded_child_runtime(role_key, context):
                    # Keep the child inside its bounded loop. If it never
                    # produces a valid §5.1 result, the MAX_ITER finalizer
                    # below persists checkpoint facts and explicit gaps.
                    continue
                if _tool_timeout_policy_enabled(context):
                    return await _finish_invest(
                        "模型连续返回过程文本或无效响应",
                        finish_reason="protocol_partial",
                    )
                return _fail(
                    "未产出合法最终答案（终态为过程文本或无效响应）",
                    last_finish or termination.lower(),
                )

            round_sig = _round_tool_signature(calls)
            live_round = _round_is_live(calls)
            if not _tool_timeout_policy_enabled(context) and not live_round:
                if round_sig == last_round_sig:
                    identical_streak += 1
                else:
                    last_round_sig = round_sig
                    identical_streak = 1
                if identical_streak >= LOOP_GUARD_STREAK:
                    guard = _emit_loop_guard(LOOP_GUARD_ANSWER)
                    if guard is not None:
                        return guard
                    # 软注入：跳过本轮工具执行，让 agent 下一轮直接基于已有数据收尾
                    continue
            elif not _tool_timeout_policy_enabled(context) and round_sig != last_round_sig:
                last_round_sig = round_sig
                last_result_sig = None
                identical_streak = 1

            openai_calls = [
                {
                    "id": c["id"],
                    "type": c["type"],
                    "function": c["function"],
                }
                for c in calls
            ]
            messages.append(
                {
                    "role": "assistant",
                    "content": last_content or None,
                    "tool_calls": openai_calls,
                    **(
                        {"reasoning_content": resp["reasoning_content"]}
                        if "reasoning_content" in resp
                        else {}
                    ),
                }
            )
            result_previews: list[str] = []
            for call in calls:
                name = call["function"]["name"]
                if role_key == "automation_child" and _graceful_stop_requested(context):
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": GRACEFUL_STOP_NOTICE,
                        }
                    )
                    continue
                cancelled = _cancel_requested(context)
                if cancelled:
                    result_text = CANCELLED_NOTICE
                    _trace_tool_call(
                        context,
                        name=name,
                        arguments=call["_args"],
                        output=result_text,
                        duration_ms=0,
                        status="cancelled",
                        round_no=_round + 1,
                    )
                    _emit(
                        events,
                        "tool",
                        result_text,
                        icon=None,
                        label=name,
                        status="failed",
                        on_event=on_event,
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": result_text,
                        }
                    )
                    continue
                tool_names.append(name)
                tool_started_at = time.monotonic()
                if name in disabled_tools:
                    failure_streak_limit = _tool_failure_streak_limit(context)
                    result_text = TOOL_SKIPPED_NOTICE.format(
                        name=name,
                        limit=failure_streak_limit,
                    )
                    spec = TOOL_REGISTRY.get(name)
                    icon = (spec.icon or None) if spec is not None else None
                    _observation_checkpoint(
                        context,
                        "tool_skipped",
                        round=_round + 1,
                        name=name,
                        reason="consecutive_failures",
                    )
                    _trace_tool_call(
                        context,
                        name=name,
                        arguments=call["_args"],
                        output=result_text,
                        duration_ms=0,
                        status="skipped",
                        round_no=_round + 1,
                    )
                    result_previews.append(_preview(result_text))
                    _emit(
                        events,
                        "tool",
                        result_previews[-1],
                        icon=icon,
                        label=name,
                        duration_ms=0,
                        status="failed",
                        on_event=on_event,
                    )
                    if todo_items:
                        _emit_todo_step(events, todo_items, len(tool_names), on_event)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": result_text,
                        }
                    )
                    continue
                resumed_result = _resume_tool_result(context, name, call["_args"])
                tool_trace_status = "completed"
                if resumed_result is not None:
                    result_text = resumed_result
                    spec = TOOL_REGISTRY.get(name)
                    icon = (spec.icon or None) if spec is not None else None
                    tool_trace_status = "reused"
                    _observation_checkpoint(
                        context,
                        "tool_reused",
                        round=_round + 1,
                        name=name,
                    )
                else:
                    _observation_checkpoint(
                        context,
                        "tool_started",
                        round=_round + 1,
                        name=name,
                    )
                if resumed_result is None and _bounded_child_runtime(role_key, context):
                    tool_timeout = _bounded_timeout(
                        context,
                        CHILD_HARD_TIMEOUT_SEC,
                        include_soft=False,
                    )
                    try:
                        result_text, icon = await _await_registered(
                            _run_handler(
                                name,
                                call["_args"],
                                tools_allowlist,
                                context,
                            ),
                            timeout=tool_timeout,
                            context=context,
                        )
                    except asyncio.TimeoutError:
                        _observation_checkpoint(
                            context,
                            "tool_timeout",
                            round=_round + 1,
                            name=name,
                        )
                        _trace_tool_call(
                            context,
                            name=name,
                            arguments=call["_args"],
                            output="子 Agent 工具调用达到硬截止",
                            duration_ms=max(
                                0,
                                round((time.monotonic() - tool_started_at) * 1000),
                            ),
                            status="timeout",
                            round_no=_round + 1,
                        )
                        return _fail("子 Agent 工具调用达到硬截止", "hard_timeout")
                elif resumed_result is None:
                    if _tool_timeout_policy_enabled(context):
                        tool_cap = _tool_timeout_cap(context, name)
                        tool_timeout = _tool_phase_timeout(context, tool_cap)
                        try:
                            result_text, icon = await _await_registered(
                                _run_handler(
                                    name,
                                    call["_args"],
                                    tools_allowlist,
                                    context,
                                ),
                                timeout=tool_timeout,
                                context=context,
                            )
                        except asyncio.TimeoutError:
                            _observation_checkpoint(
                                context,
                                "tool_timeout",
                                round=_round + 1,
                                name=name,
                            )
                            result_text = TOOL_TIMEOUT_NOTICE.format(
                                name=name,
                                timeout=max(0.0, tool_timeout),
                            )
                            spec = TOOL_REGISTRY.get(name)
                            icon = (spec.icon or None) if spec is not None else None
                    else:
                        result_text, icon = await _run_handler(
                            name, call["_args"], tools_allowlist, context
                        )
                _observation_checkpoint(
                    context,
                    "tool_completed",
                    round=_round + 1,
                    name=name,
                )
                if name in {"ask_user", "propose_task"}:
                    structured_emits.append(result_text)
                    if isinstance(context, dict):
                        context.setdefault("_structured_emits", []).append(result_text)
                if resumed_result is None and _tool_timeout_policy_enabled(context):
                    failure_streak_limit = _tool_failure_streak_limit(context)
                    if _tool_result_failed(result_text):
                        streak = tool_failure_streaks.get(name, 0) + 1
                        tool_failure_streaks[name] = streak
                        if streak >= failure_streak_limit:
                            disabled_tools.add(name)
                            result_text = (
                                f"{result_text}\n"
                                + TOOL_SKIPPED_NOTICE.format(
                                    name=name,
                                    limit=failure_streak_limit,
                                )
                            )
                    else:
                        tool_failure_streaks[name] = 0
                tool_duration_ms = max(
                    0, round((time.monotonic() - tool_started_at) * 1000)
                )
                tool_failed = resumed_result is None and _tool_result_failed(result_text)
                _trace_tool_call(
                    context,
                    name=name,
                    arguments=call["_args"],
                    output=result_text,
                    duration_ms=tool_duration_ms,
                    status="failed" if tool_failed else tool_trace_status,
                    round_no=_round + 1,
                )
                result_text = _maybe_dedup_tool_result(
                    name, call["_args"], result_text, seen_dedup
                )
                result_previews.append(_preview(result_text))
                material_previews.append(result_previews[-1])
                if len(material_previews) > 8:
                    del material_previews[:-8]
                _emit(
                    events,
                    "tool",
                    result_previews[-1],
                    icon=icon,
                    label=name,
                    duration_ms=tool_duration_ms,
                    status="failed" if tool_failed else "completed",
                    on_event=on_event,
                )
                if todo_items:
                    _emit_todo_step(
                        events, todo_items, len(tool_names), on_event
                    )
                message_result = _compact_series_json(result_text) or result_text
                persistable = (
                    role_key in {"executor", "automation_child"}
                    or (
                        role_key == "automation_parent"
                        and parent_stage
                        in {"synthesis", "synthesize", "summary", "finalize"}
                    )
                ) and (
                    (context or {}).get("_run_workspace")
                    and name not in {"read_run_file", "read_child_result"}
                )
                if _bounded_child_runtime(role_key, context) and persistable:
                    tool_output_sequence += 1
                    evidence_entry = _record_tool_result(
                        result_text,
                        name=name,
                        sequence=tool_output_sequence,
                        context=context,
                    )
                    if evidence_entry is not None:
                        evidence_path = str(evidence_entry.get("path") or "")
                        material_evidence.append(
                            {
                                "sequence": tool_output_sequence,
                                "tool": name,
                                "path": evidence_path,
                                "preview": result_previews[-1],
                            }
                        )
                        if len(material_evidence) > 32:
                            del material_evidence[:-32]
                        if len(result_text) > _tool_result_file_threshold(context):
                            message_result = (
                                f"[结果已落盘] path={evidence_path} "
                                f"size={evidence_entry.get('size')} "
                                f"预览: {result_text[:TOOL_RESULT_FILE_PREVIEW_CHARS]}"
                            )
                        else:
                            message_result = (
                                f"{message_result}\n[证据已落盘] path={evidence_path}"
                            )
                elif role_key == "automation_parent" and persistable:
                    # Report-harness supplements belong to this run's audit
                    # trail even when small; the published report still uses
                    # human-readable source names rather than these paths.
                    tool_output_sequence += 1
                    evidence_entry = _record_tool_result(
                        result_text,
                        name=name,
                        sequence=tool_output_sequence,
                        context=context,
                    )
                    if evidence_entry is not None:
                        evidence_path = str(evidence_entry.get("path") or "")
                        if len(result_text) > _tool_result_file_threshold(context):
                            message_result = (
                                f"[结果已落盘] path={evidence_path} "
                                f"size={evidence_entry.get('size')} "
                                f"预览: {result_text[:TOOL_RESULT_FILE_PREVIEW_CHARS]}"
                            )
                        else:
                            message_result = (
                                f"{message_result}\n[补充数据已落盘] path={evidence_path}"
                            )
                elif persistable and len(result_text) > _tool_result_file_threshold(
                    context
                ):
                    tool_output_sequence += 1
                    message_result = _offload_tool_result(
                        result_text,
                        name=name,
                        sequence=tool_output_sequence,
                        context=context,
                    )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": message_result,
                    }
                )
            if _bounded_child_runtime(role_key, context):
                completed_tool_rounds += 1
                _record_child_checkpoint(
                    context,
                    tool_round=completed_tool_rounds,
                    evidence=material_evidence,
                )
            if role_key == "automation_child" and _graceful_stop_requested(context):
                return await _finish_gracefully("signal_after_current_round")
            if (
                _bounded_child_runtime(role_key, context)
                and completed_tool_rounds >= child_evidence_round_limit
            ):
                return await _finish_gracefully("evidence_round_budget")
            if live_round and not _tool_timeout_policy_enabled(context):
                # 分类：故障（上游不可达）> 全空结果（正常业务）> 正常结果签名比对
                non_empty_previews = [
                    p
                    for p in result_previews
                    if not _tool_result_empty(p)
                ]
                if result_previews and all(
                    _result_matches_any(p, UPSTREAM_DOWN_MARKERS)
                    for p in result_previews
                ):
                    upstream_streak += 1
                    empty_streak = 0
                    identical_streak = 0
                elif result_previews and not non_empty_previews:
                    upstream_streak = 0
                    empty_streak += 1
                    identical_streak = 0
                else:
                    upstream_streak = 0
                    empty_streak = 0
                    result_sig = tuple(non_empty_previews)
                    if (
                        last_result_sig is not None
                        and result_sig == last_result_sig
                    ):
                        identical_streak += 1
                    else:
                        identical_streak = 1
                    last_result_sig = result_sig
                if (
                    identical_streak >= LOOP_GUARD_STREAK
                    or upstream_streak >= LOOP_GUARD_STREAK
                    or empty_streak >= EMPTY_RESULT_STREAK
                ):
                    guard = _emit_loop_guard(LOOP_GUARD_ANSWER)
                    if guard is not None:
                        return guard
        if last_final_candidate:
            answer = _append_structured_emits(
                _clean_runtime_answer(last_final_candidate),
                {"_structured_emits": structured_emits},
            )
            _emit(events, "answer", answer, on_event=on_event)
            return _pack_result(answer, last_final_finish or "stop")

        # 没有任何合法 FINAL 时，最多补一轮最终化请求。该轮只采纳正文，
        # 即使模型再次返回 tool_calls 也不执行，避免把工具前言当产物。
        if last_content and not finalization_attempted:
            if role_key == "invest" and _tool_timeout_policy_enabled(context):
                return await _finish_invest(
                    "轮次耗尽且未产出有效报告",
                    finish_reason="max_iter_partial",
                )
            finalization_attempted = True
            kind, final_content, final_finish, final_error = (
                await _run_finalization_round()
            )
            if (
                kind == FINAL
                and final_content
                and (
                    (
                        _bounded_child_runtime(role_key, context)
                        and _child_json_object(final_content) is not None
                    )
                    or (
                        not _bounded_child_runtime(role_key, context)
                        and not _is_plan_like_content(final_content)
                    )
                )
            ):
                last_final_candidate = final_content
                last_final_finish = final_finish or "stop"
                answer = _append_structured_emits(
                    _clean_runtime_answer(last_final_candidate),
                    {"_structured_emits": structured_emits},
                )
                _emit(events, "answer", answer, on_event=on_event)
                return _pack_result(answer, final_finish or "stop")
            detail = "轮次耗尽且未产出有效报告"
            if final_error:
                detail = f"{detail}：{final_error}"
            if _bounded_child_runtime(role_key, context):
                answer = _child_partial_answer(detail, final_content)
                _emit(events, "answer", answer, on_event=on_event)
                return _pack_result(answer, "max_iter_partial")
            if _tool_timeout_policy_enabled(context):
                answer = _invest_partial_answer(detail, final_content)
                _emit(events, "answer", answer, on_event=on_event)
                return _pack_result(answer, "max_iter_partial")
            return _fail(detail, "max_iter")

        if _bounded_child_runtime(role_key, context):
            answer = _child_partial_answer("轮次耗尽且未产出有效报告")
            _emit(events, "answer", answer, on_event=on_event)
            return _pack_result(answer, "max_iter_partial")
        if _tool_timeout_policy_enabled(context):
            answer = _invest_partial_answer("轮次耗尽且未产出有效报告")
            _emit(events, "answer", answer, on_event=on_event)
            return _pack_result(answer, "max_iter_partial")
        return _fail("轮次耗尽且未产出有效报告", "max_iter")
    except asyncio.CancelledError:
        logger.warning("agent task cancelled role=%s (wall-clock timeout)", role_key)
        hard_remaining = _deadline_remaining(context, "_hard_deadline_monotonic")
        if (
            _bounded_child_runtime(role_key, context)
            and hard_remaining is not None
            and hard_remaining <= 0
        ):
            return _fail("子 Agent 已到硬截止", "hard_timeout")
        return _fail("执行已取消（墙钟超时）", "cancelled")
    except LLMError as exc:
        logger.warning("agent llm error: %s", exc)
        return _fail(str(exc), "error")
    except Exception as exc:
        if not _bounded_child_runtime(role_key, context):
            raise
        logger.exception("bounded child failed unexpectedly role=%s", role_key)
        return _fail(f"子 Agent 异常: {exc}", "error")
    finally:
        _unbind_agent_task(context, bound_task)


def run_agent_sync(
    backend_key: str,
    user_prompt: str,
    *,
    role: str = "invest",
    persona: str | None = None,
    symbols: list[str] | None = None,
    max_iter: int = 12,
    max_tokens: int | None = None,
    tools_allowlist: list[str] | None = None,
    image_paths: list[str] | None = None,
    history: list[dict] | None = None,
    context: dict | None = None,
    system_extra: str | None = None,
    mode: str | None = None,
    on_event: EventCallback | None = None,
) -> AgentResult:
    """同步封装，供现有同步 handler 调用。

    每次 ``asyncio.run`` 结束后关闭「本 loop」的 llm / fin-data AsyncClient。
    两者均按 loop 隔离缓存，可被同进程反复调用，不伤 uvicorn 主 loop。
    """

    async def _once() -> AgentResult:
        from .llm import close_http_client as close_llm_client
        from .proxy import close_http_client as close_fin_data_client

        try:
            agent_kwargs = {
                "role": role,
                "persona": persona,
                "symbols": symbols,
                "max_iter": max_iter,
                "max_tokens": max_tokens,
                "tools_allowlist": tools_allowlist,
                "image_paths": image_paths,
                "history": history,
                "context": context,
                "system_extra": system_extra,
                "on_event": on_event,
            }
            if mode:
                agent_kwargs["mode"] = mode
            return await run_agent(backend_key, user_prompt, **agent_kwargs)
        finally:
            try:
                await close_llm_client()
            finally:
                await close_fin_data_client()

    return asyncio.run(_once())
