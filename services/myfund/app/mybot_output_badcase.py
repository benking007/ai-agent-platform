"""Private, bounded telemetry for MyBot output-quality failures.

Call after an owned run's accepted terminal commit, in a database worker thread.
The existing platform badcase table is reused without widening its CHECK enums.
This module never stores a user query, answer, tool body, or private context.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from urllib.parse import urlsplit, urlunsplit

from .db import _is_mysql_conn, transaction_scope
from .screen_badcase_store import _telemetry_writes_disabled, insert_screen_badcase

logger = logging.getLogger(__name__)
_POLICY_VERSION = "mybot-output-v1"
_MAX_DIAGNOSTICS = 8
_MAX_MESSAGE = 240
_TERMINAL = frozenset({"succeeded", "partial", "failed"})
_NORMAL_CAVEATS = frozenset({
    "market_risk", "investment_risk", "financial_risk", "market_uncertainty",
    "investment_uncertainty", "valuation_uncertainty", "scenario", "disclaimer",
})
_KIND_ALIASES = {
    "data_gap": "data_gap", "missing_data": "data_gap", "data_missing": "data_gap",
    "data_unavailable": "data_gap", "evidence_gap": "data_gap",
    "evidence_missing": "data_gap", "no_evidence": "data_gap",
    "missing_evidence": "data_gap", "evidence_incomplete": "data_gap",
    "interface_error": "interface_error", "api_error": "interface_error",
    "upstream_error": "interface_error", "provider_error": "interface_error",
    "tool_error": "interface_error", "tool_failure": "interface_error",
    "interface_unavailable": "interface_error", "endpoint_missing": "interface_error",
    "timeout": "timeout", "wall_timeout": "timeout", "upstream_timeout": "timeout",
    "platform_timeout": "timeout", "platform_configuration": "configuration",
    "deadline_exhausted": "timeout", "research_timeout": "timeout",
    "incomplete_analysis": "incomplete_analysis", "analysis_incomplete": "incomplete_analysis",
    "structured_findings_missing": "incomplete_analysis", "research_partial": "incomplete_analysis",
    "partial_report": "incomplete_analysis", "output_incomplete": "incomplete_analysis",
    "analysis_failed": "incomplete_analysis", "partial": "incomplete_analysis",
    "source_quality": "source_quality", "encoding_error": "source_quality",
    "garbled_text": "source_quality", "source_invalid": "source_quality",
    "unusable_evidence": "source_quality", "mojibake": "source_quality",
    "budget_exhausted": "budget_exhausted", "input_budget": "budget_exhausted",
    "technical_disclosure": "technical_disclosure", "internal_diagnostics": "technical_disclosure",
}
_LABELS = {
    "data_gap": "研究取数或证据校验未满足输出要求",
    "interface_error": "研究工具或上游接口调用异常",
    "timeout": "研究执行或收尾超过时间预算",
    "configuration": "模型或数据接口配置未满足研究运行要求",
    "incomplete_analysis": "研究结果未满足完整交付要求",
    "source_quality": "研究材料解码或质量校验未通过",
    "budget_exhausted": "研究输入或执行预算耗尽",
    "technical_disclosure": "结果中出现面向平台的技术诊断",
}
_FAULT_PATTERNS = (
    ("timeout", re.compile(r"超时|墙钟.*耗尽|截止.*耗尽|timeout|timed\s*out|deadline", re.I)),
    ("source_quality", re.compile(r"乱码|编码(?:损坏|错误|异常)|mojibake|decod(?:ing|e).*error", re.I)),
    ("interface_error", re.compile(r"接口(?:异常|失败|不可用|缺失)|工具(?:执行|调用)(?:异常|失败)|上游.*(?:异常|失败)|\b(?:HTTP\s*[45]\d\d|LLMError|APIError)\b", re.I)),
    ("data_gap", re.compile(r"数据(?:缺口|缺失|不足)|缺(?:少)?数据|证据(?:缺口|不足|缺失)|核验缺口|missing\s+(?:data|evidence)|data\s+gap", re.I)),
    ("incomplete_analysis", re.compile(r"分析(?:不完整|失败)|阶段性结论|未能完成(?:研究|分析)|incomplete\s+(?:analysis|research)|research.*partial", re.I)),
    ("budget_exhausted", re.compile(r"输入(?:超)?预算|预算已满|轮次耗尽|input\s+budget|budget\s+exhaust", re.I)),
)
_URL = re.compile(r"https?://[^\s<>\"']+", re.I)
_CREDENTIAL = re.compile(
    r"(?i)(?:\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|passwd|secret|authorization|cookie)\b[\"']?\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_SECRET_VALUE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|\b[A-Za-z0-9_~+/=-]{32,}\b")
_EMAIL = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,63}\Z")


def _safe_url(match: re.Match) -> str:
    try:
        parsed = urlsplit(match.group(0))
        # Paths can include signed identifiers too; hostname is sufficient to
        # identify the provider. Never persist URL userinfo/query/fragment.
        return urlunsplit((parsed.scheme, parsed.hostname or "", "/[path]", "", ""))
    except ValueError:
        return "[url]"


def _redact_message(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value[:4096]
    text = _BEARER.sub("Bearer [redacted]", text)
    text = re.sub(r"(?im)\bcookie\s*:\s*[^\r\n]+", "Cookie: [redacted]", text)
    text = _CREDENTIAL.sub("[credential redacted]", text)
    text = _SECRET_VALUE.sub("[secret redacted]", text)
    text = _URL.sub(_safe_url, text)
    text = _EMAIL.sub("[email redacted]", text)
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:_MAX_MESSAGE]


def _safe_token(value: object) -> str:
    if not isinstance(value, str):
        return ""
    token = value.strip()
    return token if _TOKEN.fullmatch(token) and _redact_message(token) == token else ""


def _diagnostic_items(diagnostics: object) -> list[dict]:
    from .mybot_public_delivery import diagnostic_marker
    if isinstance(diagnostics, (str, Mapping)):
        items = [diagnostics]
    elif isinstance(diagnostics, (tuple, list)):
        items = diagnostics[:32]
    else:
        return []
    result: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in items:
        if isinstance(item, str):
            raw_kind, raw_message, raw_tool = "", item, ""
        elif isinstance(item, Mapping):
            # No recursive serialization: body/result/payload/context/answer and
            # all other arbitrary keys are intentionally ignored.
            raw_kind = item.get("kind") or item.get("category") or item.get("code") or ""
            raw_message, raw_tool = item.get("message", ""), item.get("tool", "")
        else:
            continue
        token = _safe_token(raw_kind).casefold().replace("-", "_")
        if token in _NORMAL_CAVEATS:
            continue
        message = _redact_message(raw_message)
        kind = _KIND_ALIASES.get(token)
        if not kind:
            kind = next((name for name, pattern in _FAULT_PATTERNS if pattern.search(message)), None)
        if not kind:
            continue
        tool = _safe_token(raw_tool)
        # Raw text is inspected only to classify the fault. Even a future
        # caller accidentally passing a prompt/tool body cannot persist it.
        marker = diagnostic_marker(message)
        key = kind, tool, marker
        if key in seen:
            continue
        seen.add(key)
        result.append({"kind": kind, **({"tool": tool} if tool else {}),
                       **({"message": marker} if marker else {})})
        if len(result) >= _MAX_DIAGNOSTICS:
            break
    return result


def _failure_class(items: list[dict]) -> tuple[str, str]:
    kinds = {item["kind"] for item in items}
    if "timeout" in kinds:
        return "upstream_timeout", "upstream_io"
    if "interface_error" in kinds:
        if any(re.search(r"\b(?:HTTP\s*)?[45]\d\d\b", item.get("message", ""), re.I) for item in items):
            return "upstream_http_error", "upstream_io"
        return "tool_exception", "upstream_io"
    if kinds & {"budget_exhausted", "configuration"}:
        return "policy_blocked", "executor_route"
    return "semantic_mismatch", "executor_route"


def record_mybot_output_badcase(
    *, user_id: int, bot_id: int, run_id: int, diagnostics: object = None,
    finish_reason: str | None = None, status: str | None = None,
    task_id: int | None = None,
) -> int | None:
    """Record one private output-policy badcase per owned terminal run.

    ``diagnostics`` is a string or a list of {kind, message, tool} mappings.
    Only technical fault kinds/phrases are accepted, not financial uncertainty.
    Existing DB outcome, not caller status/task metadata, is authoritative.
    Fail-open by design: telemetry failures must never change a delivered run.
    """
    try:
        if _telemetry_writes_disabled():
            return None
        uid, bid, rid = int(user_id), int(bot_id), int(run_id)
        if min(uid, bid, rid) <= 0:
            return None
        items = _diagnostic_items(diagnostics)
        reason_token = _safe_token(finish_reason)
        # Preserve an outcome-only failure even when no diagnostic message was
        # available; never manufacture a data-provider error from that outcome.
        if not items and (status in {"partial", "failed"} or "partial" in reason_token):
            items = [{"kind": "incomplete_analysis"}]
        if not items:
            return None
        trace_id, call_id = f"mybot:run:{rid}", f"{_POLICY_VERSION}:{rid}"
        fail_code, stage = _failure_class(items)
        with transaction_scope() as conn:
            suffix = " FOR UPDATE" if _is_mysql_conn(conn) else ""
            # Match the application lock order. The row lock also serializes
            # cross-worker retries without introducing a new table or index.
            bot = conn.execute("SELECT id FROM mybot WHERE id=? AND user_id=?" + suffix,
                               (bid, uid)).fetchone()
            if bot is None:
                return None
            row = conn.execute("SELECT status,schedule_task_id FROM mybot_run WHERE id=? AND user_id=? AND bot_id=?" + suffix,
                               (rid, uid, bid)).fetchone()
            if row is None or row["status"] not in _TERMINAL:
                return None
            existing = conn.execute("SELECT id FROM screen_badcase WHERE trace_id=? AND call_id=? LIMIT 1",
                                    (trace_id, call_id)).fetchone()
            if existing is not None:
                return None
            # The run's scheduled task is authoritative; a caller cannot attach
            # another owner's automation task through telemetry metadata.
            scheduled_task = row["schedule_task_id"]
            actual_task = int(scheduled_task) if scheduled_task and int(scheduled_task) > 0 else None
            metadata = {"policy_version": _POLICY_VERSION, "bot_id": bid, "run_id": rid,
                        "status": str(row["status"]), "diagnostics": items}
            if reason_token:
                metadata["finish_reason"] = reason_token
            labels = list(dict.fromkeys(_LABELS[item["kind"]] for item in items))
            return insert_screen_badcase(
                user_id=uid, surface="automation" if actual_task else "chat",
                trace_id=trace_id, task_id=actual_task,
                raw_query="MyBot output diagnostics", tool="mybot_output",
                stage=stage, fail_code=fail_code, reason="；".join(labels),
                parsed_contract=metadata, upstream_response=None, call_id=call_id,
            )
    except Exception:
        # Do not interpolate diagnostic input into logs, including on failure.
        logger.warning("MyBot output badcase persistence failed", exc_info=True)
        return None
