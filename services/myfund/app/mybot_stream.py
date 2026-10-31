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
from .db import get_conn, table_columns, transaction_scope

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
    # Keep original sequence numbers. A reader may already have acknowledged
    # any delta in the group, so retain character boundaries for suffix replay.
    kept: list[dict[str, Any]] = []
    chunks: list[str] = []
    ends: list[int] = []
    start = 0
    last = 0
    size = 0

    def flush() -> None:
        nonlocal chunks, ends, start, last, size
        if not chunks:
            return
        payload: dict[str, Any] = {
            "kind": "answer_delta", "text": "".join(chunks), "seq": last,
        }
        if len(ends) > 1:
            payload.update(seq_start=start, chunk_ends=ends)
        kept.append(payload)
        chunks, ends, start, last, size = [], [], 0, 0, 0

    for event in events:
        if event.get("kind") == "answer_delta":
            text = str(event.get("text") or "")
            seq = int(event.get("seq") or 0)
            first, boundaries = _delta_boundaries(event)
            if chunks and first != last + 1:
                flush()
            if not chunks:
                start = first
            chunks.append(text)
            ends.extend(size + end for end in boundaries)
            size += len(text)
            last = seq
            continue
        flush()
        kept.append(event)
    flush()
    return kept


def _delta_boundaries(event: dict[str, Any]) -> tuple[int, list[int]]:
    """Read internal compaction metadata, falling back to an ordinary delta."""
    seq = int(event.get("seq") or 0)
    text = str(event.get("text") or "")
    first = event.get("seq_start")
    ends = event.get("chunk_ends")
    if (
        isinstance(first, int) and first > 0
        and isinstance(ends, list) and ends
        and first + len(ends) - 1 == seq
        and all(isinstance(end, int) and end >= 0 for end in ends)
        and ends == sorted(ends) and ends[-1] == len(text)
    ):
        return first, ends
    return seq, [len(text)]


def _event_after(event: dict[str, Any], after: int) -> dict[str, Any] | None:
    """Expose the existing SSE protocol, without replaying acknowledged text."""
    seq = int(event.get("seq") or 0)
    if seq <= after:
        return None
    if event.get("kind") != "answer_delta":
        return event
    first, ends = _delta_boundaries(event)
    offset = ends[after - first] if first <= after else 0
    return {"kind": "answer_delta", "seq": seq, "text": str(event.get("text") or "")[offset:]}


def _persist(run_id: int, events: list[dict[str, Any]], closed: bool, controller=None) -> None:
    payload = json.dumps(
        {"events": events, "closed": closed},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    try:
        with transaction_scope() as conn:
            cols = table_columns(conn, "mybot_run") or set()
            if "stream_json" not in cols:
                return
            if controller is not None:
                from .mybot_turn_store import _owned, _state, ACTIVE_PHASES
                _owned(conn, controller.user_id, controller.bot_id, run_id, locking=True)
                state = _state(conn, controller.user_id, controller.bot_id, run_id, locking=True)
                active = (state["phase"] in ACTIVE_PHASES and state["execution_owner"] == controller.owner
                          and int(state["fencing_token"]) == controller.fencing_token)
                released = (closed and not state["execution_owner"] and
                            int(state["fencing_token"]) == controller.fencing_token + 1)
                if not (active or released):
                    return
            stored = conn.execute("SELECT stream_json FROM mybot_run WHERE id=?", (int(run_id),)).fetchone()
            try:
                prior_events = json.loads(str(stored["stream_json"] or "{}" )).get("events", []) if stored else []
                prior_seq = max((int(e.get("seq") or 0) for e in prior_events), default=0)
                new_seq = max((int(e.get("seq") or 0) for e in events), default=0)
                if prior_seq > new_seq:
                    return
            except (TypeError, ValueError, AttributeError):
                pass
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


def invalidate_run_stream(run_id: int) -> None:
    """After orphan recovery, readers must reload the persisted terminal state.

    Do not publish a fresh stream (which would rewind existing cursors) or
    overwrite stream_json. load_run_stream synthesizes the next done event.
    """
    rid = int(run_id)
    with _LOCK:
        _RUNS.pop(rid, None)
    _kick(rid)


def publish_run_event(
    run_id: int, payload: dict[str, Any], *, closed: bool = False,
    expected_bucket: dict[str, Any] | None = None,
    controller=None,
) -> dict[str, Any]:
    rid = int(run_id)
    # Restore the persisted high-water mark after close/restart. Never reset a
    # resumed run to seq=1 or clients using Last-Event-ID lose its new answer.
    previous, previous_closed = load_run_stream(rid)
    with _LOCK:
        bucket = _RUNS.get(rid)
        if expected_bucket is not None and bucket is not expected_bucket:
            return {}
        lease_key = (controller.owner, controller.fencing_token) if controller else None
        if bucket is None or (lease_key is not None and bucket.get("lease_key") != lease_key):
            high = max((int(e.get("seq") or 0) for e in previous), default=0)
            bucket = {"events": [e for e in previous if e.get("kind") != "done"],
                      "closed": False, "last_seq": high, "lease_key": lease_key}
            _RUNS[rid] = bucket
        event = dict(payload)
        event["seq"] = int(bucket.get("last_seq") or (bucket["events"][-1]["seq"] if bucket["events"] else 0)) + 1
        bucket["last_seq"] = event["seq"]
        bucket["events"].append(event)
        if closed:
            bucket["closed"] = True
        if len(bucket["events"]) > _MAX_EVENTS:
            bucket["events"] = _compact(bucket["events"])
        snapshot = list(bucket["events"])
        is_closed = bool(bucket["closed"])
        if is_closed:
            _RUNS.pop(rid, None)
    if controller is None:
        _persist(rid, snapshot, is_closed)
    else:
        _persist(rid, snapshot, is_closed, controller=controller)
    _kick(rid)
    return event


def load_run_stream(run_id: int) -> tuple[list[dict[str, Any]], bool]:
    rid = int(run_id)
    with _LOCK:
        bucket = _RUNS.get(rid)
        if bucket is not None and not bucket.get("lease_key"):
            return list(bucket["events"]), bool(bucket["closed"])
    if bucket is not None:
        # Another worker can replace the lease while this process still owns a
        # stale memory bucket. SQL authority must win on SSE readers as well.
        with get_conn() as conn:
            state = conn.execute("SELECT execution_owner,fencing_token FROM mybot_turn_state WHERE run_id=?", (rid,)).fetchone()
        if state and (state["execution_owner"], int(state["fencing_token"])) == bucket["lease_key"]:
            return list(bucket["events"]), bool(bucket["closed"])
        with _LOCK:
            if _RUNS.get(rid) is bucket:
                _RUNS.pop(rid, None)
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
    end_statuses = {"succeeded", "failed", "cancelled", "paused", "waiting_user"}
    if status in end_statuses and not any(item.get("kind") == "done" and item.get("status") == status for item in events):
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
    return events, status in end_statuses or (closed and status not in {"running", "queued"})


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
    plan_seq = -1
    try:
        while True:
            waiter.clear()
            events, closed = load_run_stream(rid)
            # Existing clients learn execution from meta before any optional
            # V2 projection. Independent plan events never consume this cursor.
            if events and events[0].get("kind") == "meta" and int(events[0].get("seq") or 0) > last:
                yield encode_sse(events[0])
                last = int(events[0]["seq"])
            try:
                from .mybot_turn_worker import plan_for_run
                with get_conn() as conn:
                    row = conn.execute("SELECT id,user_id,bot_id FROM mybot_run WHERE id=?", (rid,)).fetchone()
                plan = plan_for_run(row)
                if plan is not None and int(plan["task_state_version"]) > plan_seq:
                    plan_seq = int(plan["task_state_version"])
                    # Deliberately no SSE id: this is not an answer cursor.
                    data = json.dumps({"kind": "turn_plan", "plan": plan}, ensure_ascii=False, separators=(",", ":"))
                    yield f"event: turn_plan\ndata: {data}\n\n"
            except Exception:
                logger.debug("turn-plan stream projection deferred run_id=%s", rid, exc_info=True)
            emitted = False
            for event in events:
                outgoing = _event_after(event, last)
                if outgoing is None:
                    continue
                yield encode_sse(outgoing)
                last = int(outgoing["seq"])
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

    def __init__(self, run_id: int, *, controller=None) -> None:
        self.run_id = int(run_id)
        self.state = AdaptState()
        self._opened = False
        self._closed = False
        self._bucket: dict[str, Any] | None = None
        self.controller = controller

    def open(self, *, execution: str) -> None:
        if self._opened:
            return
        self._opened = True
        opened = publish_run_event(
            self.run_id,
            {"kind": "meta", "execution": "expert" if execution == "expert" else "local"},
            controller=self.controller,
        )
        with _LOCK:
            bucket = _RUNS.get(self.run_id)
            if bucket is not None and any(item is opened for item in bucket["events"]):
                self._bucket = bucket
            else:
                self._closed = True

    def handle(self, event: AgentEvent) -> None:
        if self._closed:
            return
        try:
            if self.controller is not None:
                self.controller.assert_active()
            if not self._opened:
                self.open(execution="local")
            if self._closed:
                return
            for payload in adapt_agent_event(self.state, event):
                publish_run_event(self.run_id, payload, expected_bucket=self._bucket, controller=self.controller)
        except Exception:  # noqa: BLE001 - 流式失败不挡终态回答
            logger.exception("mybot stream event failed run_id=%s", self.run_id)

    def close(self, *, status: str, answer: str = "", error: str = "") -> None:
        if self._closed:
            return
        if not self._opened:
            self.open(execution="local")
        if self._closed:
            return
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
            expected_bucket=self._bucket,
            controller=self.controller,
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
        if self.controller is not None and status in {"running", "queued"}:
            return  # Infrastructure suspension is not a terminal answer.
        if status == "running":
            status = "failed"
            error = error or "stream_closed"
        self.close(status=status, answer=answer, error=error)
