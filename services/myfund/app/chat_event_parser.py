# -*- coding: utf-8 -*-
"""Event-log parsing: placeholder filtering, reason dedup, payload extraction."""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from .points import normalize_usage

_PLACEHOLDER_REASON_RE = re.compile(r"^(?:分析[:：]\s*(?:思考(?:研究)?)?|思考)$")
_TRACE_PREFIX_RE = re.compile(r"^(?:推理|操作)\s*[·•.\-—]?\s*")
_TRACE_ICON_RE = re.compile(r"^[💭🔍📚🌐🔄📰📈]\s*")
_MEANINGFUL_CHAR_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_MODEL_LOG_RE = re.compile(
    r"\[myfund\] model:\s*(pro|flash|auto|vision)\b", re.IGNORECASE
)


def _reason_core_text(text: str) -> str:
    s = str(text or "").strip()
    s = _TRACE_PREFIX_RE.sub("", s)
    s = _TRACE_ICON_RE.sub("", s)
    return s.strip()


def _is_meaningful_reason_text(text: str) -> bool:
    core = _reason_core_text(text)
    if not core or _PLACEHOLDER_REASON_RE.match(core):
        return False
    chars = _MEANINGFUL_CHAR_RE.sub("", core)
    return len(chars) >= 6


def _reason_texts_related(a: str, b: str) -> bool:
    x = _reason_core_text(a)
    y = _reason_core_text(b)
    if not x or not y:
        return False
    return x == y or x.startswith(y) or y.startswith(x)


def _is_reason_event(ev: dict) -> bool:
    kind = str((ev or {}).get("kind") or (ev or {}).get("type") or "")
    if kind in (
        "op",
        "tool",
        "skill",
        "agent",
        "proposal",
        "clarification",
        "ask_user",
        "todo",
        "todo_step",
        "todo_clear",
        "denied",
        "answer",
        "answer_delta",
        "answer_reset",
        "answer_draft_progress",
        "answer_stream_fallback",
        "error",
    ):
        return False
    if kind in ("reason", "reflect", "status", "think", "thinking"):
        return True
    text = str((ev or {}).get("text") or "")
    return bool(text) and not (
        text.startswith("操作")
        or "查询行情" in text
        or "检索资讯" in text
        or "查询基金" in text
    )


def _is_placeholder_event(ev: dict) -> bool:
    if not isinstance(ev, dict):
        return True
    if not _is_reason_event(ev):
        return False
    blob = ev.get("text") or ev.get("detail") or ev.get("label") or ""
    return not _is_meaningful_reason_text(str(blob))


def _merge_reason_event(prev: dict, ev: dict) -> dict:
    prev_text = str(prev.get("text") or "")
    ev_text = str(ev.get("text") or "")
    keep = ev if len(ev_text) >= len(prev_text) else prev
    other = prev if keep is ev else ev
    if keep is not prev:
        prev.clear()
        prev.update(keep)
    other_detail = str(other.get("detail") or "")
    if len(other_detail) > len(str(prev.get("detail") or "")):
        prev["detail"] = other_detail
    return prev


def _upsert_activity_event(events: list, ev: dict) -> None:
    if not isinstance(ev, dict):
        return
    kind = str(ev.get("kind") or ev.get("type") or "")
    if kind in {"answer_delta", "answer_reset"}:
        events.append(ev)
        return
    if kind == "answer_draft_progress":
        # 每秒一条的字数进度只保留最新一条，长初稿不会撑大轮询快照。
        events[:] = [
            prev
            for prev in events
            if not (isinstance(prev, dict) and prev.get("kind") == kind)
        ]
        events.append(ev)
        return
    if _is_placeholder_event(ev):
        return
    if kind == "answer":
        return
    last = events[-1] if events else None
    if (
        isinstance(last, dict)
        and _is_reason_event(last)
        and _is_reason_event(ev)
        and _reason_texts_related(
            str(last.get("text") or ""), str(ev.get("text") or "")
        )
    ):
        _merge_reason_event(last, ev)
        return
    events.append(ev)


def _compact_activity_events(events) -> list:
    out: list = []
    for ev in events or []:
        if isinstance(ev, dict):
            _upsert_activity_event(out, ev)
        else:
            out.append(ev)
    return out


def _answer_stream_from_events(events: Any) -> dict[str, Any]:
    """Fold ordered delta/reset events into an additive running-status snapshot."""

    answer = ""
    last_seq = 0
    generation = 0
    started = False
    seen: set[tuple[Any, ...]] = set()
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("kind") or event.get("type") or "")
        if kind not in {"answer_delta", "answer_reset"}:
            continue
        seq = event.get("seq")
        key = (
            seq if isinstance(seq, int) else None,
            kind,
            event.get("stream_id"),
            event.get("text"),
        )
        if key in seen:
            continue
        seen.add(key)
        started = True
        try:
            last_seq = max(last_seq, int(seq or 0))
            generation = max(generation, int(event.get("generation") or 0))
        except (TypeError, ValueError, OverflowError):
            pass
        if kind == "answer_reset":
            answer = ""
        else:
            answer += str(event.get("text") or "")
    return {
        "started": started,
        "answer_so_far": answer,
        "answer_delta_seq": last_seq,
        "answer_generation": generation,
    }


def _normalize_research_shadow(value: Any) -> Optional[dict]:
    if not isinstance(value, dict):
        return None
    recommended = str(value.get("recommended_mode") or "")
    effective = str(value.get("effective_mode") or "")
    if recommended not in {"single", "orchestrated"}:
        return None
    if effective not in {"single", "deep_research", "orchestrated"}:
        return None
    score = value.get("score")
    if isinstance(score, bool):
        return None
    try:
        safe_score = max(0, int(score))
    except (TypeError, ValueError, OverflowError):
        return None
    raw_reasons = value.get("reasons")
    if not isinstance(raw_reasons, list):
        return None
    reasons = [str(item)[:120] for item in raw_reasons if str(item).strip()][:16]
    normalized = {
        "recommended_mode": recommended,
        "score": safe_score,
        "reasons": reasons,
        "effective_mode": effective,
    }
    depth = str(value.get("depth") or "")
    if depth in {"quick", "focused", "comprehensive"}:
        normalized["depth"] = depth
    if isinstance(value.get("asset_research"), bool):
        normalized["asset_research"] = value["asset_research"]
    return normalized


def _research_shadow_from_events(events: Any) -> Optional[dict]:
    if not isinstance(events, list):
        return None
    for event in reversed(events):
        if isinstance(event, dict):
            shadow = _normalize_research_shadow(event.get("research_shadow"))
            if shadow:
                return shadow
    return None


def _parse_event_line(raw: str) -> Optional[dict]:
    text = (raw or "").strip()
    if not text.startswith("[event] "):
        return None
    payload = text[len("[event] ") :].strip()
    if not payload:
        return None
    if payload.startswith("{"):
        try:
            obj = json.loads(payload)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and (obj.get("text") or obj.get("kind")):
            return obj
    return {"kind": "status", "text": payload}


def _extract_model_from_log(log_text: str) -> Optional[str]:
    last = None
    for match in _MODEL_LOG_RE.finditer(log_text or ""):
        last = match.group(1).lower()
    return last


def _extract_payload_from_log(log_text: str) -> dict:
    """从旧 jobs 日志中提取最后一个成功或失败终态对象及 events。

    实时阶段：解析 [event] JSON，过滤占位思考，合并连续前缀重复。
    终态：若有完整 payload.events，以其为准再压一遍。
    """
    answer = None
    events: list = []
    model = _extract_model_from_log(log_text)
    usage = None
    error = None
    finish_reason = None
    tool_calls = []
    research_shadow = None
    research_decision = None
    orchestration = None
    specialist_dispatch = None
    agent_run = None
    partial = False
    for line in (log_text or "").splitlines():
        raw = line.strip()
        if raw.startswith("[event] "):
            ev = _parse_event_line(raw)
            if ev:
                event_shadow = _normalize_research_shadow(ev.get("research_shadow"))
                if event_shadow:
                    research_shadow = event_shadow
                _upsert_activity_event(events, ev)
            continue
        if not raw.startswith("{"):
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("ok"), bool):
            partial = obj.get("partial") is True
            if isinstance(obj.get("answer"), str):
                answer = obj["answer"]
            if isinstance(obj.get("error"), str):
                error = obj["error"]
            if isinstance(obj.get("events"), list):
                events = _compact_activity_events(obj["events"])
            usage = normalize_usage(obj.get("usage"))
            if isinstance(obj.get("finish_reason"), str):
                finish_reason = obj["finish_reason"]
            if isinstance(obj.get("tool_calls"), list):
                tool_calls = obj["tool_calls"]
            terminal_shadow = _normalize_research_shadow(obj.get("research_shadow"))
            if terminal_shadow:
                research_shadow = terminal_shadow
            if isinstance(obj.get("research_decision"), dict):
                research_decision = dict(obj["research_decision"])
            if isinstance(obj.get("orchestration"), dict):
                orchestration = dict(obj["orchestration"])
            if isinstance(obj.get("specialist_dispatch"), dict):
                specialist_dispatch = dict(obj["specialist_dispatch"])
            if isinstance(obj.get("agent_run"), dict):
                agent_run = dict(obj["agent_run"])
            alias = obj.get("model")
            if isinstance(alias, str) and alias.strip() and len(alias) <= 64:
                model = alias.strip()
    return {
        "answer": answer,
        "events": _compact_activity_events(events),
        "model": model,
        "usage": usage,
        "error": error,
        "finish_reason": finish_reason,
        "tool_calls": tool_calls,
        "research_shadow": research_shadow,
        "research_decision": research_decision,
        "orchestration": orchestration,
        "specialist_dispatch": specialist_dispatch,
        "agent_run": agent_run,
        "partial": partial,
    }


def _extract_answer_from_log(log_text: str) -> Optional[str]:
    """兼容旧调用：只取 answer 文本。"""
    return _extract_payload_from_log(log_text).get("answer")


def _extract_json_object(text: str, start: int) -> Optional[str]:
    """从 start（须为 '{'）起做括号匹配，返回完整 JSON 对象字符串。"""
    if start < 0 or start >= len(text) or text[start] != "{":
        return None
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None
