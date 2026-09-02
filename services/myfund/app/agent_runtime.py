# -*- coding: utf-8 -*-
"""自建 function-calling agent 循环。事件字段与 chat.py 解析对齐：kind / text / icon / label。"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config

from .agent_prompts import (
    NO_TOOLS_ROLES,
    AgentsConstraintsError,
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
    openai_tools,
    register_ifund_mcp,
    register_user_data_mcp,
)
from .llm import LLMError, chat_completion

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


_IMAGE_MARKER_RE = re.compile(r"\[图片附件[:：]")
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
#   todo_step → 显式非 reason（仅本轮执行过工具时：index=进行中步 1-based，N+1=全完成；纯对话轮不发）
EVENT_KINDS = ("thinking", "tool", "answer", "error", "todo", "todo_step")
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


def _tools_payload(allowlist: list[str] | None) -> list[dict[str, Any]]:
    if allowlist is not None and not allowlist:
        return []
    payload = openai_tools()
    if allowlist is None:
        return payload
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
    return total


def _messages_chars(messages: list[dict[str, Any]]) -> int:
    return sum(_message_chars(m) for m in messages)


def _clip_history_content(content: str) -> str:
    """单条历史超 HISTORY_ITEM_CHAR_LIMIT 时保留头部并注明截断。"""
    raw = content or ""
    if len(raw) <= HISTORY_ITEM_CHAR_LIMIT:
        return raw
    return raw[:HISTORY_ITEM_CHAR_LIMIT] + _HISTORY_TRUNCATE_NOTE


def _prepare_history(history: list[dict] | None) -> list[dict[str, str]]:
    """只保留 user/assistant 文本轮；先截超长单条，再从最近往前吃满预算。"""
    if not history:
        return []
    cleaned: list[dict[str, str]] = []
    for item in history:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        if role not in ("user", "assistant"):
            continue
        content = item.get("content")
        if content is None:
            continue
        if not isinstance(content, str):
            content = str(content)
        if not content.strip():
            continue
        cleaned.append({"role": role, "content": _clip_history_content(content)})

    selected: list[dict[str, str]] = []
    total = 0
    for item in reversed(cleaned):
        n = len(item["content"])
        if selected and total + n > HISTORY_CHAR_LIMIT:
            break
        selected.append(item)
        total += n
    selected.reverse()
    return selected


def _is_tool_call_assistant(message: dict[str, Any]) -> bool:
    return message.get("role") == "assistant" and bool(message.get("tool_calls"))


def _is_compress_summary(message: dict[str, Any]) -> bool:
    if message.get("role") != "assistant" or message.get("tool_calls"):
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
    messages[start:end] = [
        {"role": "assistant", "content": _build_compress_summary(1, lines)}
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
    call_args = dict(arguments)
    if context and context.get("user_id") is not None:
        call_args["_user_id"] = context["user_id"]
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
    on_event: EventCallback | None = None,
) -> None:
    ev = AgentEvent(
        kind=kind,
        text=text,
        icon=icon,
        label=label,
        items=items,
        index=index,
        total=total,
    )
    events.append(ev)
    if on_event is None:
        return
    try:
        on_event(ev)
    except Exception:
        logger.exception("on_event callback failed kind=%s", kind)


def _emit_todo_step(
    events: list[AgentEvent],
    todo_items: list[str],
    index: int,
    on_event: EventCallback | None = None,
) -> None:
    """仅当本轮存在非空计划时发送 todo_step。调用方须保证无工具轮不发 N+1。"""
    if not todo_items:
        return
    total = len(todo_items)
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


def _bind_agent_task(context: dict | None) -> None:
    """把当前 asyncio.Task 挂到 context，供墙钟超时线程 call_soon_threadsafe 取消。"""
    if context is None:
        return
    try:
        context["_agent_task"] = asyncio.current_task()
    except Exception:
        return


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
    events: list[AgentEvent] = []
    usage = _empty_usage()
    tool_names: list[str] = []
    structured_emits: list[str] = []
    role_key = canonicalize_role(role)
    effective_key = (backend_key or "pro").strip() or "pro"
    resolved_images = extract_image_paths(user_prompt, image_paths)

    if resolved_images or _IMAGE_MARKER_RE.search(user_prompt or ""):
        effective_key = "vision"

    gate = gate_for_role(role_key, user_prompt)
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
    else:
        try:
            await register_user_data_mcp()
        except Exception:
            logger.debug("user-data MCP register skipped", exc_info=True)
        try:
            await register_ifund_mcp()
        except Exception:
            logger.debug("ifund MCP register skipped", exc_info=True)
        tools = _tools_payload(tools_allowlist)
    # 显式传参优先；None 时按「model 表字段（可配）→ _output_cap 默认值」兜底，
    # 不让 chat_completion 收到 None（避免 API 端静默默认 4096）
    max_tokens = max_tokens if max_tokens is not None else _resolve_max_tokens(effective_key)
    max_rounds = max(1, int(max_iter))
    automation_values = (context or {}).get("_automation_config")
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

    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    messages.extend(_prepare_history(history))
    messages.append(
        {"role": "user", "content": _user_message_content(user_prompt, resolved_images)}
    )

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

    def _pack_result(
        answer: str,
        finish_reason: str,
        error: str | None = None,
    ) -> AgentResult:
        return AgentResult(
            answer=answer,
            events=events,
            usage=usage,
            tool_calls=tool_names,
            finish_reason=finish_reason,
            error=error,
            llm_round_ms=list(llm_round_ms),
        )

    def _fail(message: str, finish_reason: str) -> AgentResult:
        return _failed_result(
            events,
            usage,
            tool_names,
            message,
            finish_reason,
            on_event=on_event,
            llm_round_ms=llm_round_ms,
        )

    async def _run_finalization_round() -> tuple[str, str, str, str | None]:
        """轮次耗尽后只请求一次最终正文，不执行该轮返回的工具调用。"""
        final_instruction = (
            "当前已达到工具调用轮次上限。请现在直接输出最终报告正文，"
            "基于已有信息给出结论、建议和风险；不要调用任何工具，"
            "不要描述计划、过程或下一步动作。"
        )
        if _cancel_requested(context):
            return PROTOCOL_ERROR, "", "cancelled", "执行已取消（墙钟超时）"
        uid = (context or {}).get("user_id")
        if uid is not None:
            from .points import get_balance

            if get_balance(int(uid)) <= 0:
                return PROTOCOL_ERROR, "", "points", "点数不足，已中止"
        messages.append({"role": "system", "content": final_instruction})
        _manage_run_context()
        llm_started = time.monotonic()
        try:
            resp = await asyncio.wait_for(
                chat_completion(
                    effective_key,
                    messages,
                    stream=False,
                    tools=None,
                    max_tokens=max_tokens,
                ),
                timeout=single_llm_timeout,
            )
        except asyncio.TimeoutError:
            llm_round_ms.append(round((time.monotonic() - llm_started) * 1000, 1))
            return (
                TRUNCATED,
                "",
                "length",
                f"单轮 LLM 超时（>{single_llm_timeout:g} 秒）",
            )
        llm_round_ms.append(round((time.monotonic() - llm_started) * 1000, 1))
        if not isinstance(resp, dict):
            return PROTOCOL_ERROR, "", "error", "chat_completion 返回非对象"
        _add_usage(usage, resp.get("usage"))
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
        if tool_names and '{"ask_user"' not in (answer or ""):
            _emit_todo_step(events, todo_items, len(todo_items) + 1, on_event)
        _emit(events, "answer", answer, on_event=on_event)
        return _pack_result(answer, LOOP_GUARD_FINISH_REASON)

    try:
        _bind_agent_task(context)
        if role_key == "invest":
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
            if _cancel_requested(context):
                return _fail("执行已取消（墙钟超时）", "cancelled")
            uid = (context or {}).get("user_id")
            if uid is not None:
                from .points import get_balance

                if get_balance(int(uid)) <= 0:
                    return _fail("点数不足，已中止", "points")
            _manage_run_context()
            llm_started = time.monotonic()
            try:
                resp = await asyncio.wait_for(
                    chat_completion(
                        effective_key,
                        messages,
                        stream=False,
                        tools=tools or None,
                        max_tokens=max_tokens,
                    ),
                    timeout=single_llm_timeout,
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
            last_content = str(resp.get("content") or "").strip()
            last_finish = _normalize_finish_reason(resp.get("finish_reason"))
            raw_tool_calls = resp.get("tool_calls")
            calls = _normalize_tool_calls(raw_tool_calls)
            termination = (
                PROTOCOL_ERROR
                if raw_tool_calls and not calls
                else _classify_termination(last_finish, calls, last_content)
            )

            thinking_text = last_content or "分析中"
            _emit(events, "thinking", thinking_text, on_event=on_event)

            if termination != TOOL_REQUEST:
                # 正常 stop 也必须经过过程文本检查；ask_user/proposal 的短
                # 交互正文是既有合法收尾，不应被短文本启发式误拦。
                plan_like = _is_plan_like_content(last_content)
                if structured_emits and last_content:
                    plan_like = False
                if termination == FINAL and not plan_like and last_content:
                    last_final_candidate = last_content
                    last_final_finish = last_finish or "stop"
                    answer = _append_structured_emits(
                        clean_answer(last_final_candidate),
                        {"_structured_emits": structured_emits},
                    )
                    if tool_names and '{"ask_user"' not in (answer or ""):
                        _emit_todo_step(events, todo_items, len(todo_items) + 1, on_event)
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
                return _fail(
                    "未产出合法最终答案（终态为过程文本或无效响应）",
                    last_finish or termination.lower(),
                )

            round_sig = _round_tool_signature(calls)
            live_round = _round_is_live(calls)
            if not live_round:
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
            elif round_sig != last_round_sig:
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
                }
            )
            result_previews: list[str] = []
            for call in calls:
                name = call["function"]["name"]
                tool_names.append(name)
                cancelled = _cancel_requested(context)
                if cancelled:
                    result_text = CANCELLED_NOTICE
                    _emit(
                        events,
                        "tool",
                        result_text,
                        icon=None,
                        label=name,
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
                result_text, icon = await _run_handler(
                    name, call["_args"], tools_allowlist, context
                )
                if name in {"ask_user", "propose_task"}:
                    structured_emits.append(result_text)
                    if isinstance(context, dict):
                        context.setdefault("_structured_emits", []).append(result_text)
                result_text = _maybe_dedup_tool_result(
                    name, call["_args"], result_text, seen_dedup
                )
                result_previews.append(_preview(result_text))
                _emit(
                    events,
                    "tool",
                    result_previews[-1],
                    icon=icon,
                    label=name,
                    on_event=on_event,
                )
                if todo_items:
                    k = min(len(tool_names), len(todo_items))
                    _emit_todo_step(events, todo_items, k, on_event)
                message_result = _compact_series_json(result_text) or result_text
                if (
                    role_key == "executor"
                    and (context or {}).get("_run_workspace")
                    and len(result_text) > _tool_result_file_threshold(context)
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
            if live_round:
                # 分类：故障（上游不可达）> 全空结果（正常业务）> 正常结果签名比对
                non_empty_previews = [
                    p
                    for p in result_previews
                    if not _result_matches_any(p, EMPTY_RESULT_MARKERS)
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
                clean_answer(last_final_candidate),
                {"_structured_emits": structured_emits},
            )
            if tool_names and '{"ask_user"' not in (answer or ""):
                _emit_todo_step(events, todo_items, len(todo_items) + 1, on_event)
            _emit(events, "answer", answer, on_event=on_event)
            return _pack_result(answer, last_final_finish or "stop")

        # 没有任何合法 FINAL 时，最多补一轮最终化请求。该轮只采纳正文，
        # 即使模型再次返回 tool_calls 也不执行，避免把工具前言当产物。
        if last_content and not finalization_attempted:
            finalization_attempted = True
            kind, final_content, final_finish, final_error = (
                await _run_finalization_round()
            )
            if (
                kind == FINAL
                and final_content
                and not _is_plan_like_content(final_content)
            ):
                last_final_candidate = final_content
                last_final_finish = final_finish or "stop"
                answer = _append_structured_emits(
                    clean_answer(last_final_candidate),
                    {"_structured_emits": structured_emits},
                )
                if tool_names and '{"ask_user"' not in (answer or ""):
                    _emit_todo_step(events, todo_items, len(todo_items) + 1, on_event)
                _emit(events, "answer", answer, on_event=on_event)
                return _pack_result(answer, final_finish or "stop")
            detail = "轮次耗尽且未产出有效报告"
            if final_error:
                detail = f"{detail}：{final_error}"
            return _fail(detail, "max_iter")

        return _fail("轮次耗尽且未产出有效报告", "max_iter")
    except asyncio.CancelledError:
        logger.warning("agent task cancelled role=%s (wall-clock timeout)", role_key)
        return _fail("执行已取消（墙钟超时）", "cancelled")
    except LLMError as exc:
        logger.warning("agent llm error: %s", exc)
        return _fail(str(exc), "error")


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

    每次 ``asyncio.run`` 结束后关闭「本 loop」的 llm AsyncClient。
    llm 按 loop 隔离缓存，可被同进程反复调用，不伤 uvicorn 主 loop。
    """

    async def _once() -> AgentResult:
        from .llm import close_http_client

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
            await close_http_client()

    return asyncio.run(_once())
