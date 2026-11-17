# -*- coding: utf-8 -*-
"""MyBot 本地回合的逐步事件。

把 agent_runtime 的 todo / tool / thinking / answer_delta 收成一条可重放的
SSE。终态正文仍写在 ``mybot_run.answer``。
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from .agent_types import AgentEvent
from .db import get_conn, transaction_scope, _TRANSACTION_CONNECTION, _is_mysql_conn
from .mybot_public_delivery import public_run_text, public_turn_plan

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_RUNS: dict[int, dict[str, Any]] = {}
_WAITERS: dict[int, list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]] = {}
_MAX_EVENTS = 1500
_STREAM_CHARS = 180_000
_WRITE_INTERVAL = 0.2
# One latest snapshot per live run, not one task / database transaction per token.
_PENDING_WRITES: dict[tuple[asyncio.AbstractEventLoop, int], dict[str, Any]] = {}


def _fresh_io(fn, *args, **kwargs):
    """A thread must never inherit and borrow an event-loop DB transaction."""
    token = _TRANSACTION_CONNECTION.set(None)
    try:
        return fn(*args, **kwargs)
    finally:
        _TRANSACTION_CONNECTION.reset(token)


async def _write_pending(key, state) -> None:
    try:
        while True:
            # Coalesce a token burst before serializing its full replay snapshot.
            if not state.get("urgent"):
                try:
                    await asyncio.wait_for(state["wake"].wait(), _WRITE_INTERVAL)
                except asyncio.TimeoutError:
                    pass
            state["wake"].clear()
            request = state.pop("latest", None)
            state["urgent"] = False
            if request is not None:
                events, closed, controller = request
                await asyncio.to_thread(_fresh_io, _persist, key[1], events, closed, controller)
            if state.get("latest") is None:
                return
    finally:
        if _PENDING_WRITES.get(key) is state:
            _PENDING_WRITES.pop(key, None)


def _schedule_persist(run_id, events, closed, controller) -> None:
    loop = asyncio.get_running_loop()
    key = (loop, int(run_id))
    state = _PENDING_WRITES.get(key)
    if state is None:
        state = {"wake": asyncio.Event()}
        _PENDING_WRITES[key] = state
        state["task"] = loop.create_task(_write_pending(key, state))
    state["latest"] = (events, closed, controller)
    if closed:
        state["urgent"] = True
        state["wake"].set()


async def flush_run_stream(run_id: int) -> None:
    """Await the latest durable snapshot, including terminal writes.

    Shield the writer from the cancelled analysis task: Stop / lease loss may
    cancel its caller, but must not turn a terminal flush into a lost snapshot.
    The SQL authority still rejects cancelled or stale-owner writes.
    """
    key = (asyncio.get_running_loop(), int(run_id))
    while (state := _PENDING_WRITES.get(key)) is not None:
        state["urgent"] = True
        state["wake"].set()
        await asyncio.shield(state["task"])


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
    if kind == "notice":
        text = str(event.text or "").strip()
        return [_step("notice", text, notice_kind=str(meta.get("kind") or ""))] if text else []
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
    new_seq = max((int(e.get("seq") or 0) for e in events), default=0)
    payload = json.dumps(
        {"events": events, "closed": closed, "last_seq": new_seq},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    try:
        with transaction_scope() as conn:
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
            # New snapshots expose a tiny high-water projection. Old snapshots
            # are parsed once on their first replacement, not on every token.
            stored = conn.execute(
                "SELECT CASE WHEN JSON_VALID(stream_json) THEN JSON_EXTRACT(stream_json, '$.last_seq') "
                "ELSE NULL END AS stream_seq FROM mybot_run WHERE id=?" + (" FOR UPDATE" if _is_mysql_conn(conn) else ""),
                (int(run_id),),
            ).fetchone()
            try:
                prior_seq = int(stored["stream_seq"]) if stored and stored["stream_seq"] is not None else None
                if prior_seq is None:
                    prior = conn.execute("SELECT stream_json FROM mybot_run WHERE id=?", (int(run_id),)).fetchone()
                    prior_events = json.loads(str(prior["stream_json"] or "{}" )).get("events", []) if prior else []
                    prior_seq = max((int(e.get("seq") or 0) for e in prior_events), default=0)
                if prior_seq > new_seq:
                    return
            except (TypeError, ValueError, AttributeError):
                pass
            condition = "status <> 'cancelled'" if closed else "status IN ('running','queued')"
            values = [payload, int(run_id)]
            conn.execute("UPDATE mybot_run SET stream_json = ? WHERE id = ? AND " + condition, values)
    except Exception:  # noqa: BLE001 - 流式落库失败不挡回答
        logger.warning("mybot stream persist failed run_id=%s", run_id, exc_info=True)


def _kick(run_id: int) -> None:
    with _LOCK:
        waiters = list(_WAITERS.get(int(run_id), ()))
    for loop, waiter in waiters:
        try:
            loop.call_soon_threadsafe(waiter.set)
        except RuntimeError:
            pass  # The subscriber loop may close between registration and wake.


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
    _defer_persist: bool = False,
) -> dict[str, Any]:
    rid = int(run_id)
    lease_key = (controller.owner, controller.fencing_token) if controller else None
    # Restore the persisted high-water mark after close/restart. Never reset a
    # resumed run to seq=1 or clients using Last-Event-ID lose its new answer.
    # The conditional SQL write below rejects cancelled runs. Publishers may
    # use their existing bucket without an extra database read per token;
    # readers still verify cross-worker cancellation before showing a bucket.
    with _LOCK:
        current = _RUNS.get(rid)
        if expected_bucket is not None and current is not expected_bucket:
            return {}
        restore = current is None or (lease_key is not None and current.get("lease_key") != lease_key)
    previous = []
    if restore:
        previous, _ = load_run_stream(rid, _verify_legacy_status=False)
    with _LOCK:
        bucket = _RUNS.get(rid)
        if expected_bucket is not None and bucket is not expected_bucket:
            return {}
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
    if _defer_persist:
        _schedule_persist(rid, snapshot, is_closed, controller)
    elif controller is None:
        _persist(rid, snapshot, is_closed)
    else:
        _persist(rid, snapshot, is_closed, controller=controller)
    _kick(rid)
    return event


_REMOTE_STREAM_READER = None


def register_remote_stream_reader(reader):
    """Product projection only; the API never connects to an agent runtime."""
    global _REMOTE_STREAM_READER
    if not callable(reader):
        raise TypeError("stream reader must be callable")
    _REMOTE_STREAM_READER = reader


def load_run_stream(run_id: int, *, _verify_legacy_status=True, _cache=None) -> tuple[list[dict[str, Any]], bool]:
    rid = int(run_id)
    if _REMOTE_STREAM_READER is not None:
        # Called on the existing SSE I/O thread, never on the asyncio loop.
        with get_conn() as conn:
            remote = _REMOTE_STREAM_READER(conn, rid, cache=_cache)
            if remote is not None:
                events, closed = remote
                row = conn.execute("SELECT status,answer,error FROM mybot_run WHERE id=?", (rid,)).fetchone()
                if row is None:
                    return [], False
                status = str(row["status"])
                terminal = status not in {"queued", "running"}
                if terminal and not any(e.get("kind") == "done" and e.get("status") == status for e in events):
                    events = [*events, {"seq": (int(events[-1]["seq"]) + 1) if events else 1,
                        "kind": "done", "status": status, "answer": str(row["answer"] or ""), "error": str(row["error"] or "")}]
                return events, terminal or closed
    with _LOCK:
        bucket = _RUNS.get(rid)
    if bucket is not None and not bucket.get("lease_key"):
        if not _verify_legacy_status:
            return list(bucket["events"]), bool(bucket["closed"])
        # A cancel request may have committed in another web worker. Its
        # durable terminal row must beat this process's old legacy SSE bucket.
        with get_conn() as conn:
            legacy = conn.execute("SELECT status FROM mybot_run WHERE id=?", (rid,)).fetchone()
        if legacy is not None and legacy["status"] in {"running", "queued"}:
            return list(bucket["events"]), bool(bucket["closed"])
        with _LOCK:
            if _RUNS.get(rid) is bucket:
                _RUNS.pop(rid, None)
        bucket = None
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
    fingerprint = None
    try:
        with get_conn() as conn:
            if _cache is not None:
                head = conn.execute(
                    "SELECT status, CASE WHEN JSON_VALID(stream_json) THEN JSON_EXTRACT(stream_json, '$.last_seq') "
                    "ELSE NULL END AS stream_seq FROM mybot_run WHERE id=?", (rid,),
                ).fetchone()
                if head is not None and head["stream_seq"] is not None:
                    fingerprint = (str(head["status"]), int(head["stream_seq"]))
                    if _cache.get("fingerprint") == fingerprint:
                        return _cache["result"]
                else:
                    _cache.pop("fingerprint", None)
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
    end_statuses = {
        "succeeded",
        "partial",
        "failed",
        "insufficient_points",
        "cancelled",
        "paused",
        "waiting_user",
    }
    if status in end_statuses and not any(item.get("kind") == "done" and item.get("status") == status for item in events):
        from .mybot_failure import failure_code_for_run

        failure_code = failure_code_for_run(
            status=status, error=str(row["error"] or "")
        )
        done = {
            "seq": (int(events[-1]["seq"]) + 1) if events else 1,
            "kind": "done",
            "status": status,
            "answer": str(row["answer"] or ""),
            "error": str(row["error"] or ""),
        }
        if failure_code:
            done["failure_code"] = failure_code
        events = [*events, done]
        closed = True
    result = events, status in end_statuses or (closed and status not in {"running", "queued"})
    if _cache is not None:
        if fingerprint is not None:
            _cache["fingerprint"] = fingerprint
        _cache["result"] = result
    return result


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


def _public_done(event: dict[str, Any]) -> dict[str, Any]:
    """Project a terminal answer without exposing a private exception field."""
    shown = dict(event)
    response = public_run_text(str(event.get("answer") or ""),
                               status=str(event.get("status") or ""),
                               error=str(event.get("error") or ""))
    if "answer" in event or response.text:
        shown["answer"] = response.text
    if "error" in event:
        shown["error"] = ""
    return shown


def _public_replay_guard(events: list[dict[str, Any]]) -> tuple[bool, set[int]]:
    """Inspect complete persisted drafts, not individual provider chunks.

    A diagnostic split across two chunks must not evade the presentation
    boundary. All answer drafts in this snapshot are withheld if any draft
    contains one; the terminal full answer remains authoritative. This never
    changes private persistence, original sequence IDs, or compaction metadata.
    """
    drafts: list[str] = []
    current: list[str] = []
    think_chunks: list[str] = []
    think_sequences: list[int] = []
    hidden_thinking: set[int] = set()

    def flush_thinking():
        if think_chunks and public_run_text("".join(think_chunks)).issue_categories:
            hidden_thinking.update(think_sequences)
        think_chunks.clear()
        think_sequences.clear()

    for event in events:
        kind = event.get("kind")
        if kind == "answer_delta":
            current.append(str(event.get("text") or ""))
        elif kind == "answer_reset":
            drafts.append("".join(current))
            current.clear()
            # Reset reasons are presentation metadata, not a safe place to
            # replay an old diagnostic discarded by the analysis runtime.
            drafts.append(str(event.get("reason") or ""))
        elif kind == "done":
            drafts.append(str(event.get("answer") or ""))
        if kind == "step" and event.get("step") == "think" and event.get("partial"):
            think_chunks.append(str(event.get("text") or ""))
            think_sequences.append(int(event.get("seq") or 0))
        else:
            flush_thinking()
    flush_thinking()
    drafts.append("".join(current))
    hide_answers = any(public_run_text(draft).issue_categories for draft in drafts if draft)
    return hide_answers, hidden_thinking


def _public_stream_event(event: dict[str, Any], *, hide_answers: bool, hidden_thinking: set[int]):
    """Pure outgoing-only projection; SQL and internal cancellation stay raw."""
    kind = event.get("kind")
    if kind in {"answer_delta", "answer_reset"} and hide_answers:
        return None
    if kind == "done":
        return _public_done(event)
    if kind != "step":
        return event
    if int(event.get("seq") or 0) in hidden_thinking:
        return None
    fields = [str(event.get(key) or "") for key in ("text", "label", "error")]
    fields.extend(item for item in (event.get("items") or []) if isinstance(item, str))
    technical = any(public_run_text(value).issue_categories for value in fields if value)
    failed = event.get("step") == "error" or event.get("status") in {"error", "failed"}
    if technical or failed:
        shown = {key: value for key, value in event.items()
                 if key in {"kind", "seq", "step", "status", "index", "total", "partial"}}
        shown["text"] = "正在整理分析结果"
        return shown
    # Legacy step payloads may include an exception field not copied into text.
    # Keep ordinary financial reasoning and task labels byte-for-byte.
    return {key: value for key, value in event.items() if key not in {"error", "exception", "detail", "traceback"}}


def _load_public_stream_snapshot(run_id: int, *, _cache: dict):
    """Keep long historical-draft classification off the asyncio event loop."""
    events, closed = load_run_stream(run_id, _cache=_cache)
    # SQL replay already returns the identical cached event list when its
    # durable head is unchanged. Avoid rescanning that long draft on each poll.
    if _cache.get("public_events") is not events:
        hide_answers, hidden_thinking = _public_replay_guard(events)
        _cache["public_projection"] = [(event, _public_stream_event(event,
            hide_answers=hide_answers, hidden_thinking=hidden_thinking)) for event in events]
        _cache["public_events"] = events
    return events, closed, _cache["public_projection"]


def _public_initial_stream_plan(run_id: int):
    plan, identity = _initial_stream_plan(run_id)
    return public_turn_plan(plan), identity


def _public_continuing_stream_plan(identity):
    from .mybot_turn_store import get_turn
    return public_turn_plan(get_turn(*identity))


async def iter_run_sse(run_id: int, after: int = 0) -> AsyncIterator[str]:
    """同一进程里靠内存唤醒；别的 worker 靠短轮询读 ``stream_json``。"""

    from .runtime_shutdown import is_shutting_down, register_shutdown_waiter

    if is_shutting_down():
        return
    rid = int(run_id)
    last = max(0, int(after or 0))
    waiter = asyncio.Event()
    unregister_shutdown = register_shutdown_waiter(waiter)
    with _LOCK:
        _WAITERS.setdefault(rid, []).append((asyncio.get_running_loop(), waiter))
    misses = 0
    plan_seq = -1
    plan_identity = None
    plan_checked = False
    next_plan_poll = 0.0
    replay_cache = {}
    try:
        while not is_shutting_down():
            waiter.clear()
            events, closed, public_projection = await asyncio.to_thread(
                _fresh_io, _load_public_stream_snapshot, rid, _cache=replay_cache)
            if is_shutting_down():
                break
            # Existing clients learn execution from meta before any optional
            # V2 projection. Independent plan events never consume this cursor.
            if events and events[0].get("kind") == "meta" and int(events[0].get("seq") or 0) > last:
                yield encode_sse(events[0])
                last = int(events[0]["seq"])
            try:
                # Execution version is pinned before submission returns. A V1
                # run with no durable plan never needs another schema/plan probe.
                plan = None
                now = asyncio.get_running_loop().time()
                if not plan_checked and now >= next_plan_poll:
                    next_plan_poll = now + 1.0
                    plan, plan_identity = await asyncio.to_thread(_fresh_io, _public_initial_stream_plan, rid)
                    plan_checked = True
                elif plan_identity is not None and (closed or now >= next_plan_poll):
                    plan = await asyncio.to_thread(_fresh_io, _public_continuing_stream_plan, plan_identity)
                    next_plan_poll = now + 1.0
                if plan is not None and int(plan["task_state_version"]) > plan_seq:
                    plan_seq = int(plan["task_state_version"])
                    # Deliberately no SSE id: this is not an answer cursor.
                    data = json.dumps({"kind": "turn_plan", "plan": plan}, ensure_ascii=False, separators=(",", ":"))
                    yield f"event: turn_plan\ndata: {data}\n\n"
            except Exception:
                logger.debug("turn-plan stream projection deferred run_id=%s", rid, exc_info=True)
            emitted = False
            for event, projected in public_projection:
                previous_last = last
                outgoing = _event_after(event, last)
                if outgoing is None:
                    continue
                # Consumed private events still advance our local high-water
                # mark. Never synthesize IDs or rewind a Last-Event-ID cursor.
                last = int(outgoing["seq"])
                outgoing = _event_after(projected, previous_last) if projected is not None else None
                if outgoing is None:
                    continue
                yield encode_sse(outgoing)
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
        unregister_shutdown()
        with _LOCK:
            waiters = _WAITERS.get(rid, [])
            waiters[:] = [entry for entry in waiters if entry[1] is not waiter]
            if not waiters:
                _WAITERS.pop(rid, None)


def _initial_stream_plan(run_id):
    from .mybot_turn_worker import plan_for_run
    with get_conn() as conn:
        row = conn.execute("SELECT id,user_id,bot_id FROM mybot_run WHERE id=?", (run_id,)).fetchone()
    # plan_for_run handles absent additive tables. Other DB failures propagate
    # so the SSE retries later, rather than caching an outage as a V1 decision.
    plan = plan_for_run(row)
    identity = (int(row["user_id"]), int(row["bot_id"]), int(row["id"])) if plan is not None else None
    return plan, identity


class RunEventSink:
    """一次 mybot_run 的发布器。``handle`` 给 ``run_agent(..., on_event=)``。"""

    def __init__(self, run_id: int, *, controller=None) -> None:
        self.run_id = int(run_id)
        self.state = AdaptState()
        self._opened = False
        self._closed = False
        self._deferred = False
        self._opening: asyncio.Task | None = None
        self._bucket: dict[str, Any] | None = None
        self.controller = controller

    def open(self, *, execution: str) -> None:
        if self._opened:
            return
        self._opened = True
        opened = publish_run_event(
            self.run_id,
            {
                "kind": "meta",
                "execution": (
                    "peer" if execution == "peer"
                    else "expert" if execution == "expert"
                    else "local"
                ),
            },
            controller=self.controller,
        )
        with _LOCK:
            bucket = _RUNS.get(self.run_id)
            if bucket is not None and any(item is opened for item in bucket["events"]):
                self._bucket = bucket
            else:
                self._closed = True

    async def aopen(self, *, execution: str) -> None:
        if self._opened:
            return
        await flush_run_stream(self.run_id)
        self._opening = asyncio.create_task(asyncio.to_thread(_fresh_io, self.open, execution=execution))
        try:
            await asyncio.shield(self._opening)
        except asyncio.CancelledError:
            # to_thread cannot stop its running function. Reap opening before
            # the caller's finally closes the sink, or it could resurrect a
            # bucket after that final close.
            await asyncio.shield(self._opening)
            raise
        self._deferred = True

    async def flush(self) -> None:
        await flush_run_stream(self.run_id)

    def handle(self, event: AgentEvent) -> None:
        if self._closed:
            return
        try:
            if self.controller is not None and not self._deferred:
                self.controller.assert_active()
            if not self._opened:
                self.open(execution="local")
            if self._closed:
                return
            for payload in adapt_agent_event(self.state, event):
                publish_run_event(self.run_id, payload, expected_bucket=self._bucket, controller=self.controller,
                                  _defer_persist=self._deferred)
        except Exception:  # noqa: BLE001 - 流式失败不挡终态回答
            logger.exception("mybot stream event failed run_id=%s", self.run_id)

    def close(self, *, status: str, answer: str = "", error: str = "") -> None:
        self._close(status=status, answer=answer, error=error, defer=False)

    def _close(self, *, status: str, answer: str = "", error: str = "", defer: bool) -> None:
        if self._closed:
            return
        if not self._opened:
            self.open(execution="local")
        if self._closed:
            return
        self._closed = True
        publish_run_event(
            self.run_id,
            _public_done({
                "kind": "done",
                "status": status or "failed",
                "answer": str(answer or "")[:200_000],
                "error": str(error or "")[:500],
            }),
            closed=True,
            expected_bucket=self._bucket,
            controller=self.controller,
            _defer_persist=defer,
        )

    async def aclose(self, *, status: str, answer: str = "", error: str = "") -> None:
        if self._opening is not None:
            await asyncio.shield(self._opening)
        if not self._opened:
            await self.aopen(execution="local")
        self._close(status=status, answer=answer, error=error, defer=True)
        await self.flush()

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

    async def aclose_from_row(self) -> None:
        if self._opening is not None:
            await asyncio.shield(self._opening)
        if not self._closed:
            await asyncio.to_thread(_fresh_io, self.close_from_row)
        await self.flush()
