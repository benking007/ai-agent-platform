# -*- coding: utf-8 -*-
"""MyBot 本地回合的逐步事件。

把 agent_runtime 的 todo / tool / thinking / answer_delta 收成一条可重放的
SSE。终态正文仍写在 ``mybot_run.answer``。专家研报的 token 流不在这里做，
专家路径只发 ``meta.execution=expert`` 和 ``done``，阶段气泡继续走
``progress_json``。
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from .agent_types import AgentEvent
from .db import get_conn, table_columns

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_RUNS: dict[int, dict[str, Any]] = {}
_WAITERS: dict[int, list[asyncio.Event]] = {}
_MAX_EVENTS = 1500
_STREAM_CHARS = 180_000


@dataclass
class AdaptState:
    draft: str = ""
    think_partial: str = ""
    moved_draft: str = ""
    plan_items: list[str] = field(default_factory=list)
    saw_delta: bool = False


def _step(step: str, text: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"kind": "step", "step": step, "text": text}
    for key, value in extra.items():
        if value is None or value == "":
            continue
        payload[key] = value
    return payload


def adapt_agent_event(state: AdaptState, event: AgentEvent) -> list[dict[str, Any]]:
    """把一轮 runtime 事件拆成用户可见的步骤或正文增量。

    已经流式出现过的终稿不再额外发一条完整 thinking / answer，避免等循环
    结束后倒出一整段。
    """

    kind = str(event.kind or "")
    meta = event.metadata if isinstance(event.metadata, dict) else {}
    if kind == "thinking" and meta.get("partial"):
        chunk = str(event.text or "")
        if not chunk:
            return []
        state.think_partial += chunk
        return [_step("think", chunk, partial=True)]
    if kind == "thinking":
        text = str(event.text or "").strip()
        if not text or text == "分析中":
            return []
        if text in {state.draft.strip(), state.think_partial.strip(), state.moved_draft.strip()}:
            return []
        state.think_partial = text
        return [_step("think", text)]
    if kind == "todo":
        items = [str(item).strip() for item in (event.items or []) if str(item).strip()]
        if not items:
            return []
        state.plan_items = items
        return [_step("plan", "、".join(items), items=items)]
    if kind == "todo_step":
        index = int(event.index or 0)
        label = ""
        if 1 <= index <= len(state.plan_items):
            label = state.plan_items[index - 1]
        text = label or str(event.text or "").strip()
        if not text:
            return []
        return [_step("todo", text, index=index or None, total=event.total)]
    if kind == "tool":
        label = str(event.label or "").strip()
        text = str(event.text or "").strip()
        shown = label or text or "工具"
        if label and text and text != label:
            shown = f"{label}：{text[:180]}"
        return [_step("tool", shown, label=label, status=event.status or "completed")]
    if kind == "answer_delta":
        chunk = str(event.text or "")
        if not chunk:
            return []
        state.draft += chunk
        state.saw_delta = True
        return [{"kind": "answer_delta", "text": chunk}]
    if kind == "answer_reset":
        moved = state.draft.strip()
        state.draft = ""
        out: list[dict[str, Any]] = []
        if moved and moved not in {state.think_partial.strip(), state.moved_draft.strip()}:
            state.moved_draft = moved
            out.append(_step("think", moved))
        elif moved:
            state.moved_draft = moved
        out.append({"kind": "answer_reset", "reason": str(meta.get("reason") or "")})
        return out
    if kind == "answer":
        text = str(event.text or "")
        if state.saw_delta and text.strip() == state.draft.strip():
            return []
        if text.strip() and not state.saw_delta:
            state.draft = text
            state.saw_delta = True
            return [{"kind": "answer_delta", "text": text}]
        return []
    if kind in {"answer_stream_fallback", "error"}:
        text = str(event.text or "").strip() or "出错"
        return [_step("error", text)]
    return []


def _compact(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(events) <= _MAX_EVENTS:
        raw = json.dumps(events, ensure_ascii=False)
        if len(raw) <= _STREAM_CHARS:
            return events
    kept: list[dict[str, Any]] = []
    answer = ""
    for event in events:
        if event.get("kind") == "answer_delta":
            answer += str(event.get("text") or "")
            continue
        if answer:
            kept.append({"kind": "answer_delta", "text": answer, "seq": event.get("seq")})
            answer = ""
        kept.append(event)
    if answer:
        kept.append({"kind": "answer_delta", "text": answer})
    for index, event in enumerate(kept, 1):
        event["seq"] = index
    return kept


def _persist(run_id: int, events: list[dict[str, Any]], closed: bool) -> None:
    payload = json.dumps(
        {"events": events, "closed": closed},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    try:
        with get_conn() as conn:
            cols = table_columns(conn, "mybot_run") or set()
            if "stream_json" not in cols:
                return
            conn.execute(
                "UPDATE mybot_run SET stream_json = ? WHERE id = ?",
                (payload, int(run_id)),
            )
    except Exception:  # noqa: BLE001 - 流式落库失败不挡回答
        logger.warning("mybot stream persist failed run_id=%s", run_id, exc_info=True)


def _kick(run_id: int) -> None:
    with _LOCK:
        waiters = list(_WAITERS.get(int(run_id), ()))
    for waiter in waiters:
        waiter.set()


def publish_run_event(run_id: int, payload: dict[str, Any], *, closed: bool = False) -> dict[str, Any]:
    rid = int(run_id)
    with _LOCK:
        bucket = _RUNS.setdefault(rid, {"events": [], "closed": False})
        event = dict(payload)
        event["seq"] = len(bucket["events"]) + 1
        bucket["events"].append(event)
        if closed:
            bucket["closed"] = True
        if len(bucket["events"]) > _MAX_EVENTS:
            bucket["events"] = _compact(bucket["events"])
        snapshot = list(bucket["events"])
        is_closed = bool(bucket["closed"])
        if is_closed:
            _RUNS.pop(rid, None)
    _persist(rid, snapshot, is_closed)
    _kick(rid)
    return event


def load_run_stream(run_id: int) -> tuple[list[dict[str, Any]], bool]:
    rid = int(run_id)
    with _LOCK:
        bucket = _RUNS.get(rid)
        if bucket is not None:
            return list(bucket["events"]), bool(bucket["closed"])
    try:
        with get_conn() as conn:
            cols = table_columns(conn, "mybot_run") or set()
            if "stream_json" not in cols:
                return [], False
            row = conn.execute(
                "SELECT stream_json, status, answer, error FROM mybot_run WHERE id = ?",
                (rid,),
            ).fetchone()
    except Exception:  # noqa: BLE001
        logger.debug("mybot stream load failed run_id=%s", rid, exc_info=True)
        return [], False
    if row is None:
        return [], False
    events: list[dict[str, Any]] = []
    closed = False
    raw = str(row["stream_json"] or "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            items = parsed.get("events")
            if isinstance(items, list):
                events = [item for item in items if isinstance(item, dict)]
            closed = bool(parsed.get("closed"))
    status = str(row["status"] or "")
    if status in {"succeeded", "failed"} and not any(item.get("kind") == "done" for item in events):
        events = [
            *events,
            {
                "seq": (int(events[-1]["seq"]) + 1) if events else 1,
                "kind": "done",
                "status": status,
                "answer": str(row["answer"] or ""),
                "error": str(row["error"] or ""),
            },
        ]
        closed = True
    return events, closed or status in {"succeeded", "failed"}


def publish_task_approval_event(run_id: int, card: dict[str, Any]) -> None:
    """把一张确认卡推进当前回合的 SSE。

    只在本进程已经打开的流上追加，避免冷内存用一张卡覆盖已经落库的事件。
    同一 ``approval_id`` 在这一回合只发一次。刷新后的卡从审批行读取。
    """

    try:
        approval_id = int(card.get("approval_id") or 0)
    except (TypeError, ValueError):
        return
    if approval_id <= 0 or not card.get("approval_required"):
        return
    actions = card.get("actions") if isinstance(card.get("actions"), list) else []
    slim = {
        "type": "task_approval",
        "approval_id": approval_id,
        "approval_required": True,
        "kind": str(card.get("kind") or ""),
        "status": str(card.get("status") or "pending"),
        "title": str(card.get("title") or ""),
        "summary": str(card.get("summary") or card.get("message") or ""),
        "message": str(card.get("message") or card.get("summary") or ""),
        "actions": actions,
        "reuse_task_id": card.get("reuse_task_id"),
    }
    rid = int(run_id)
    with _LOCK:
        bucket = _RUNS.get(rid)
        if bucket is None:
            return
        for event in bucket["events"]:
            if event.get("kind") != "task_approval":
                continue
            existing = event.get("card") if isinstance(event.get("card"), dict) else {}
            try:
                if int(existing.get("approval_id") or 0) == approval_id:
                    return
            except (TypeError, ValueError):
                continue
    publish_run_event(rid, {"kind": "task_approval", "card": slim})


def encode_sse(event: dict[str, Any]) -> str:
    seq = int(event.get("seq") or 0)
    kind = str(event.get("kind") or "message")
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    return f"id: {seq}\nevent: {kind}\ndata: {data}\n\n"


async def iter_run_sse(run_id: int, after: int = 0) -> AsyncIterator[str]:
    """同一进程里靠内存唤醒；别的 worker 靠短轮询读 ``stream_json``。"""

    rid = int(run_id)
    last = max(0, int(after or 0))
    waiter = asyncio.Event()
    with _LOCK:
        _WAITERS.setdefault(rid, []).append(waiter)
    misses = 0
    try:
        while True:
            waiter.clear()
            events, closed = load_run_stream(rid)
            emitted = False
            for event in events:
                seq = int(event.get("seq") or 0)
                if seq <= last:
                    continue
                yield encode_sse(event)
                last = seq
                emitted = True
            if closed and (not events or last >= int(events[-1].get("seq") or 0)):
                break
            if emitted:
                continue
            try:
                await asyncio.wait_for(waiter.wait(), timeout=0.4)
                misses = 0
            except asyncio.TimeoutError:
                misses += 1
                if misses >= 40:
                    misses = 0
                    yield ": ping\n\n"
    finally:
        with _LOCK:
            waiters = _WAITERS.get(rid, [])
            if waiter in waiters:
                waiters.remove(waiter)
            if not waiters:
                _WAITERS.pop(rid, None)


class RunEventSink:
    """一次 mybot_run 的发布器。``handle`` 给 ``run_agent(..., on_event=)``。"""

    def __init__(self, run_id: int) -> None:
        self.run_id = int(run_id)
        self.state = AdaptState()
        self._opened = False
        self._closed = False

    def open(self, *, execution: str) -> None:
        if self._opened:
            return
        self._opened = True
        publish_run_event(
            self.run_id,
            {"kind": "meta", "execution": "expert" if execution == "expert" else "local"},
        )

    def handle(self, event: AgentEvent) -> None:
        try:
            if not self._opened:
                self.open(execution="local")
            for payload in adapt_agent_event(self.state, event):
                publish_run_event(self.run_id, payload)
        except Exception:  # noqa: BLE001 - 流式失败不挡终态回答
            logger.exception("mybot stream event failed run_id=%s", self.run_id)

    def close(self, *, status: str, answer: str = "", error: str = "") -> None:
        if self._closed:
            return
        if not self._opened:
            self.open(execution="local")
        self._closed = True
        publish_run_event(
            self.run_id,
            {
                "kind": "done",
                "status": status or "failed",
                "answer": str(answer or "")[:200_000],
                "error": str(error or "")[:500],
            },
            closed=True,
        )

    def close_from_row(self) -> None:
        if self._closed:
            return
        status = "failed"
        answer = ""
        error = ""
        try:
            with get_conn() as conn:
                row = conn.execute(
                    "SELECT status, answer, error FROM mybot_run WHERE id = ?",
                    (self.run_id,),
                ).fetchone()
            if row is not None:
                status = str(row["status"] or status)
                answer = str(row["answer"] or "")
                error = str(row["error"] or "")
        except Exception:  # noqa: BLE001
            logger.debug("mybot stream close lookup failed", exc_info=True)
        if status == "running":
            status = "failed"
            error = error or "stream_closed"
        self.close(status=status, answer=answer, error=error)
