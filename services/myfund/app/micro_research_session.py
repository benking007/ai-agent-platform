"""Server-owned coding checkpoints and fenced worker leases.

Only trusted generation code calls these functions. HTTP/model tools never
submit checkpoints, worker identities, usage or file bytes. Interrupted model
requests reserve their full estimated allowance, but unknown tokens are never
invented for customer billing.
"""
from __future__ import annotations

import copy
import json
import os
import secrets
import re
import shutil
from datetime import timedelta
from pathlib import Path

from fastapi import HTTPException

from .db import get_conn, transaction_scope
from .time_semantics import format_utc_storage, parse_timestamp, utc_now

WORKER_LEASE_SECONDS = 60
MAX_STATE_BYTES = 2 * 1024 * 1024
MAX_FILES_BYTES = 2 * 1024 * 1024
_USAGE_KEYS = ("input_tokens", "output_tokens", "cached_input_tokens")


def _store():
    from . import micro_research_store
    return micro_research_store


def _encode(value, limit):
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(raw.encode()) > limit:
        raise ValueError("coding_session_capacity_exceeded")
    return raw


def _state(row):
    return json.loads(row["state"])


def _public_info(state):
    return _encode({"checkpoint_at": state.get("checkpoint_at"),
                    "unknown_calls": len(state.get("unknown_reservations", [])),
                    "has_inflight": bool(state.get("inflight")), "reserved_tokens": _budget(state)}, 2000)


def _row(conn, uid, app_id, run_id):
    return conn.execute("SELECT * FROM micro_research_session WHERE run_id=? AND app_id=? AND user_id=?",
                        (run_id, app_id, uid)).fetchone()


def assert_worker(conn, run, worker, *, now=None, require_live=True, include_state=True):
    """Called while holding the app lock for every mutable worker operation."""
    columns = "run_id,worker_token,epoch,lease_expires_at,deadline,workspace,revision"
    if include_state:
        columns += ",state"
    row = conn.execute("SELECT " + columns + " FROM micro_research_session WHERE run_id=? AND app_id=? AND user_id=?",
                       (run["id"], run["app_id"], run["user_id"])).fetchone()
    if row is None and worker is None:
        return None  # pre-session internal callers / historical runs
    now = utc_now() if now is None else now
    if (row is None or not isinstance(worker, dict) or run["status"] != "running"
            or worker.get("epoch") != row["epoch"] or not row["worker_token"]
            or not secrets.compare_digest(str(worker.get("token", "")), row["worker_token"])
            or (require_live and (row["lease_expires_at"] <= format_utc_storage(now)
                                  or row["deadline"] <= format_utc_storage(now)))):
        raise HTTPException(409, "coding_worker_fenced")
    return row


def _worker_snapshot(row, state, run, resumed):
    remaining = max(0, (parse_timestamp(row["deadline"]) - utc_now()).total_seconds())
    return {"worker": {"token": row["worker_token"], "epoch": row["epoch"]},
            "state": state, "revision": row["revision"], "workspace": row["workspace"],
            "deadline": row["deadline"], "remaining_seconds": remaining, "resumed": resumed, "reserved": _budget(state),
            "run": {**_store()._run_info(run, private=True), "workspace": row["workspace"]}}


def _prune_worker_directories(workspace: Path, previous: str):
    keep = {workspace.name, Path(previous).name}
    for path in workspace.parent.iterdir():
        if path.name in keep or not re.fullmatch(r"[0-9]+-[a-f0-9]{64}", path.name):
            continue
        try:
            if path.is_symlink():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
        except OSError:
            pass  # a fenced process may still be closing its private files


def purge_terminal_session(conn, run_id: str, status: str):
    """Release checkpoint bodies after a terminal transition, keep budget audit."""
    row = conn.execute("SELECT * FROM micro_research_session WHERE run_id=?", (run_id,)).fetchone()
    if row is None:
        return
    state = _state(row)
    retained = {key: state[key] for key in ("schema_version", "usage", "calls_used", "unknown_reservations", "model_key", "checkpoint_at") if key in state}
    if state.get("inflight"):
        retained.setdefault("unknown_reservations", []).append(state["inflight"])
    retained["inflight"] = None
    retained["terminal_status"] = status
    compaction = state.get("compaction")
    if isinstance(compaction, dict):
        retained["compaction"] = {"count": compaction.get("count", 0), "summary": str(compaction.get("summary") or "")[:8000]}
    conn.execute("UPDATE micro_research_session SET state=?,public_info=?,files='{}',worker_token=NULL,updated_at=? WHERE run_id=?",
                 (_encode(retained, MAX_STATE_BYTES), _public_info(retained), format_utc_storage(utc_now()), run_id))


def claim_coding_session(uid: int, app_id: str, run_id: str) -> dict | None:
    from .micro_research_tools import MicroWorkspace
    store = _store()
    store._ensure()
    with transaction_scope() as conn:
        store._own(conn, uid, app_id, lock=True)
        run = store._run(conn, uid, app_id, run_id)
        row = _row(conn, uid, app_id, run_id)
        now = utc_now()
        stamp = format_utc_storage(now)
        if run["status"] not in {"queued", "running"}:
            return None
        if row is None:
            if run["status"] != "queued":
                return None  # never assume an old, unfenced worker has died
            limits = store.run_limits({"progress": run["progress"]})
            deadline = format_utc_storage(now + timedelta(seconds=limits.max_seconds))
            original = MicroWorkspace(Path(run["workspace"]), run_id=run_id)
            fd = original._open_root()
            try:
                names = set(os.listdir(fd))
                if names - {"manifest.json", "index.html", ".workers"}:
                    raise ValueError("unexpected_checkpoint_source_file")
                files = {name: original._read_at(fd, name) for name in names & {"manifest.json", "index.html"}}
            finally:
                os.close(fd)
            state = {"schema_version": 1, "usage": {key: 0 for key in _USAGE_KEYS}, "calls_used": 0,
                     "unknown_reservations": [], "inflight": None}
            conn.execute("INSERT INTO micro_research_session(run_id,app_id,user_id,state,files,workspace,lease_expires_at,deadline,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (run_id, app_id, uid, _encode(state, MAX_STATE_BYTES), _encode(files, MAX_FILES_BYTES),
                          run["workspace"], stamp, deadline, stamp, stamp))
            row = _row(conn, uid, app_id, run_id)
            resumed = False
        else:
            if row["lease_expires_at"] > stamp or row["deadline"] <= stamp:
                return None
            files, state, resumed = json.loads(row["files"]), _state(row), True
            if state.get("inflight"):
                state["unknown_reservations"].append(state["inflight"])
                state["inflight"] = None
        token, epoch = secrets.token_hex(32), int(row["epoch"]) + 1
        workspace = Path(run["workspace"]) / ".workers" / f"{epoch}-{token}"
        # Every epoch restores committed bytes into a fresh directory. A late
        # old process can only change its own abandoned workspace.
        if workspace.parent.is_symlink() or workspace.resolve() != workspace:
            raise ValueError("unsafe_coding_worker_directory")
        restored = MicroWorkspace(workspace, run_id=run_id)
        for name, content in files.items():
            restored._write(name, content)
        _prune_worker_directories(workspace, row["workspace"])
        lease = min(row["deadline"], format_utc_storage(now + timedelta(seconds=WORKER_LEASE_SECONDS)))
        conn.execute("UPDATE micro_research_session SET worker_token=?,epoch=?,workspace=?,lease_expires_at=?,state=?,public_info=?,updated_at=? WHERE run_id=?",
                     (token, epoch, str(workspace), lease, _encode(state, MAX_STATE_BYTES), _public_info(state), stamp, run_id))
        # The sweeper sees worker liveness; the original absolute deadline is
        # independently retained in the session and never reset by a takeover.
        conn.execute("UPDATE micro_research_run SET status='running',lease_expires_at=?,updated_at=? WHERE id=?", (lease, stamp, run_id))
        return _worker_snapshot(_row(conn, uid, app_id, run_id), state, store._run(conn, uid, app_id, run_id), resumed)


def coding_session_is_active(uid, app_id, run_id, worker) -> bool:
    store = _store()
    with get_conn() as conn:
        row = conn.execute("SELECT r.id,r.app_id,r.user_id,r.status FROM micro_research_run r JOIN micro_research_app a ON a.id=r.app_id "
                           "WHERE r.id=? AND r.app_id=? AND r.user_id=? AND a.user_id=? AND a.deleted_at IS NULL",
                           (run_id, app_id, uid, uid)).fetchone()
        if row is None:
            return False
        try:
            assert_worker(conn, row, worker, include_state=False)
            return True
        except HTTPException:
            return False


def heartbeat_coding_session(uid, app_id, run_id, worker) -> bool:
    store = _store()
    with transaction_scope() as conn:
        store._own(conn, uid, app_id, lock=True)
        run = store._run(conn, uid, app_id, run_id)
        try:
            row = assert_worker(conn, run, worker, include_state=False)
        except HTTPException:
            return False
        now = utc_now()
        lease = min(row["deadline"], format_utc_storage(now + timedelta(seconds=WORKER_LEASE_SECONDS)))
        conn.execute("UPDATE micro_research_session SET lease_expires_at=?,updated_at=? WHERE run_id=?", (lease, format_utc_storage(now), run_id))
        conn.execute("UPDATE micro_research_run SET lease_expires_at=? WHERE id=?", (lease, run_id))
        return True


def release_coding_session(uid, app_id, run_id, worker) -> bool:
    """Relinquish on process shutdown without refunding or losing a checkpoint."""
    store = _store()
    with transaction_scope() as conn:
        store._own(conn, uid, app_id, lock=True)
        run = store._run(conn, uid, app_id, run_id)
        try:
            assert_worker(conn, run, worker, include_state=False)
        except HTTPException:
            return False
        stamp = format_utc_storage(utc_now())
        conn.execute("UPDATE micro_research_session SET worker_token=NULL,lease_expires_at=?,updated_at=? WHERE run_id=?", (stamp, stamp, run_id))
        conn.execute("UPDATE micro_research_run SET lease_expires_at=? WHERE id=?", (stamp, run_id))
        return True


def session_recovery_info(conn, run):
    row = conn.execute("SELECT revision,epoch,deadline,lease_expires_at,public_info FROM micro_research_session "
                       "WHERE run_id=? AND app_id=? AND user_id=?", (run["id"], run["app_id"], run["user_id"])).fetchone()
    if row is None:
        return None
    info, now = json.loads(row["public_info"]), utc_now()
    active = run["status"] == "running"
    remaining = max(0, int((parse_timestamp(row["deadline"]) - now).total_seconds()))
    resumable = active and remaining > 0 and row["lease_expires_at"] <= format_utc_storage(now)
    status = "closed" if not active else "expired" if not remaining else "resumable" if resumable else "running"
    return {"status": status, "resumable": resumable, "attempt": row["epoch"],
            "checkpoint_revision": row["revision"], "checkpoint_at": info.get("checkpoint_at"),
            "remaining_seconds": remaining, "unknown_calls": info.get("unknown_calls", 0) + int(resumable and info.get("has_inflight", False)),
            "reserved_tokens": info.get("reserved_tokens", {"input_tokens": 0, "output_tokens": 0})}


def validate_checkpoint_messages(messages):
    if not isinstance(messages, list) or not 1 <= len(messages) <= 2000:
        raise ValueError("invalid_checkpoint_messages")
    pending = set()
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in {"system", "user", "assistant", "tool"}:
            raise ValueError("invalid_checkpoint_messages")
        content = message.get("content")
        if content is not None and not isinstance(content, str):
            raise ValueError("checkpoint_images_not_allowed")
        role = message["role"]
        if role == "tool":
            identifier = message.get("tool_call_id")
            if identifier not in pending:
                raise ValueError("invalid_checkpoint_tool_protocol")
            pending.remove(identifier)
        else:
            if pending:
                raise ValueError("incomplete_checkpoint_tool_round")
            if role == "assistant":
                calls = message.get("tool_calls", [])
                if not isinstance(calls, list):
                    raise ValueError("invalid_checkpoint_tool_protocol")
                for call in calls:
                    if not isinstance(call, dict):
                        raise ValueError("invalid_checkpoint_tool_protocol")
                    identifier = call.get("id")
                    if not isinstance(identifier, str) or not identifier or identifier in pending:
                        raise ValueError("invalid_checkpoint_tool_protocol")
                    pending.add(identifier)
    if pending:
        raise ValueError("incomplete_checkpoint_tool_round")


def checkpoint_coding_session(uid, app_id, run_id, worker, *, state, workspace):
    store = _store()
    if not isinstance(state, dict) or set(state) & {"self_test", "reports", "green", "business_acceptance", "visual_qa"}:
        raise ValueError("invalid_coding_checkpoint")
    validate_checkpoint_messages(state.get("messages"))
    with transaction_scope() as conn:
        store._own(conn, uid, app_id, lock=True)
        run = store._run(conn, uid, app_id, run_id)
        row = assert_worker(conn, run, worker)
        previous = _state(row)
        if Path(workspace.root) != Path(row["workspace"]):
            raise ValueError("checkpoint_workspace_not_owned")
        snapshot = copy.deepcopy(state)
        snapshot["checkpoint_at"] = format_utc_storage(utc_now())
        for key in ("usage", "calls_used", "unknown_reservations", "inflight"):
            snapshot[key] = previous[key]
        files = workspace._files()
        conn.execute("UPDATE micro_research_session SET state=?,public_info=?,files=?,revision=revision+1,updated_at=? WHERE run_id=?",
                     (_encode(snapshot, MAX_STATE_BYTES), _public_info(snapshot), _encode(files, MAX_FILES_BYTES), format_utc_storage(), run_id))
        return {"revision": int(row["revision"]) + 1, "state": snapshot}


def recoverable_coding_sessions(now=None):
    """Internal recovery inventory; never return worker tokens or state bodies."""
    stamp = format_utc_storage(utc_now() if now is None else now)
    with get_conn() as conn:
        from .mybot_internal import legacy_micro_predicate
        rows = conn.execute("SELECT r.id,r.app_id,r.user_id FROM micro_research_run r "
                            "JOIN micro_research_app a ON a.id=r.app_id "
                            "JOIN micro_research_session s ON s.run_id=r.id "
                            "WHERE r.status='running' AND a.deleted_at IS NULL "
                            "AND s.lease_expires_at<=? AND s.deadline>? AND "+legacy_micro_predicate(conn)+" LIMIT 100", (stamp, stamp)).fetchall()
        return [{"run_id": row["id"], "app_id": row["app_id"], "user_id": row["user_id"]} for row in rows]


def coding_session_resumable(uid, app_id, run_id):
    store = _store()
    store._ensure()
    with get_conn() as conn:
        store._own(conn, uid, app_id)
        run = store._run(conn, uid, app_id, run_id)
        row = _row(conn, uid, app_id, run_id)
        stamp = format_utc_storage(utc_now())
        return bool(run["status"] == "running" and row is not None
                    and row["lease_expires_at"] <= stamp and row["deadline"] > stamp)


def _budget(state):
    unknown = list(state.get("unknown_reservations", []))
    if state.get("inflight"):
        unknown.append(state["inflight"])
    return {"input_tokens": sum(item["input_estimate"] for item in unknown),
            "output_tokens": sum(item["max_output_tokens"] for item in unknown)}


def reserve_model_call(uid, app_id, run_id, worker, reservation):
    if not isinstance(reservation, dict) or set(reservation) != {"input_estimate", "max_output_tokens", "kind", "model_key"}:
        raise ValueError("invalid_model_reservation")
    if any(type(reservation[key]) is not int or reservation[key] < 1 for key in ("input_estimate", "max_output_tokens")):
        raise ValueError("invalid_model_reservation")
    if any(not isinstance(reservation[key], str) or not 1 <= len(reservation[key]) <= 100 for key in ("kind", "model_key")):
        raise ValueError("invalid_model_reservation")
    store = _store()
    with transaction_scope() as conn:
        store._own(conn, uid, app_id, lock=True)
        run = store._run(conn, uid, app_id, run_id)
        row = assert_worker(conn, run, worker)
        state, limits = _state(row), store.run_limits({"progress": run["progress"]})
        reserved = _budget(state)
        if state.get("inflight") or state["calls_used"] >= limits.max_calls:
            raise ValueError("model_call_budget_exceeded")
        usage = state["usage"]
        if (usage["input_tokens"] + usage["output_tokens"] + sum(reserved.values())
                + reservation["input_estimate"] + reservation["max_output_tokens"] > limits.max_total_tokens
                or usage["output_tokens"] + reserved["output_tokens"] + reservation["max_output_tokens"] > limits.max_output_tokens
                or reservation["max_output_tokens"] > limits.max_reply_tokens):
            raise ValueError("model_token_budget_exceeded")
        state["calls_used"] += 1
        state["inflight"] = {**reservation, "call_index": state["calls_used"]}
        conn.execute("UPDATE micro_research_session SET state=?,public_info=?,updated_at=? WHERE run_id=?", (_encode(state, MAX_STATE_BYTES), _public_info(state), format_utc_storage(), run_id))
        return {"call_index": state["calls_used"], "state": state, "reserved": _budget(state)}


def complete_model_call(uid, app_id, run_id, worker, call_index, usage=None):
    store = _store()
    with transaction_scope() as conn:
        store._own(conn, uid, app_id, lock=True)
        run = store._run(conn, uid, app_id, run_id)
        row = assert_worker(conn, run, worker)
        state = _state(row)
        pending = state.get("inflight")
        if not pending or pending["call_index"] != call_index:
            raise ValueError("model_reservation_not_pending")
        if usage is None:
            state["unknown_reservations"].append(pending)
        else:
            if not isinstance(usage, dict) or any(type(usage.get(key, 0)) is not int or usage.get(key, 0) < 0 for key in _USAGE_KEYS):
                raise ValueError("model_usage_invalid")
            for key in _USAGE_KEYS:
                amount = usage.get(key, 0)
                if key == "cached_input_tokens":
                    amount = min(amount, usage.get("input_tokens", 0))
                state["usage"][key] += amount
            state["usage"]["cached_input_tokens"] = min(state["usage"]["cached_input_tokens"], state["usage"]["input_tokens"])
            if not usage.get("input_tokens") or not usage.get("output_tokens"):
                state["unknown_reservations"].append({**pending,
                    "input_estimate": max(0, pending["input_estimate"] - usage.get("input_tokens", 0)),
                    "max_output_tokens": max(0, pending["max_output_tokens"] - usage.get("output_tokens", 0))})
        state["inflight"] = None
        conn.execute("UPDATE micro_research_session SET state=?,public_info=?,updated_at=? WHERE run_id=?", (_encode(state, MAX_STATE_BYTES), _public_info(state), format_utc_storage(), run_id))
        conn.execute("UPDATE micro_research_run SET `usage`=?,updated_at=? WHERE id=?", (_encode(state["usage"], MAX_STATE_BYTES), format_utc_storage(), run_id))
        return {"state": state, "usage": state["usage"], "calls_used": state["calls_used"], "reserved": _budget(state)}
