"""Owned, transactional WorkTurn persistence. SSE is a projection, not state.

Lock order is Bot -> legacy run -> WorkTurn. SQLite uses BEGIN IMMEDIATE;
MySQL uses locking reads before any ordinary read to avoid stale RR snapshots.
"""
from __future__ import annotations

import copy
import hashlib
import json
import time
import uuid
from datetime import timedelta

from .db import get_conn, transaction_scope, _is_mysql_conn
from .mybot_turn_plan import bootstrap_plan, canonical_json, plan_hash
from .time_semantics import utc_now, format_utc_storage, parse_timestamp
from .mybot_harness_binding import get_run_binding, is_legacy_run, legacy_run_predicate, renew_execution_lease

ACTIVE_PHASES = frozenset({"planning", "running", "finalizing"})
TERMINAL_PHASES = frozenset({"completed", "partial", "cancelled", "failed"})


class TurnError(ValueError):
    code = "invalid_turn_operation"


class TurnConflict(TurnError):
    code = "turn_conflict"

    def __init__(self, message, *, code=None, plan=None):
        super().__init__(message)
        self.message = message
        self.code = code or type(self).code
        self.plan = plan


class TurnOwnershipError(TurnError):
    code = "turn_not_found"


def _load(raw, default=None):
    try:
        return json.loads(raw) if raw else copy.deepcopy(default)
    except (TypeError, ValueError):
        raise TurnError("持久状态损坏，不能猜测恢复")


def _suffix(conn):
    return " FOR UPDATE" if _is_mysql_conn(conn) else ""


def _owned(conn, uid, bid, rid, *, locking=False):
    suffix = _suffix(conn) if locking else ""
    bot = conn.execute("SELECT * FROM mybot WHERE id=? AND user_id=?" + suffix, (bid, uid)).fetchone()
    if bot is None:
        raise TurnOwnershipError("回合不存在或无权访问")
    row = conn.execute("SELECT * FROM mybot_run WHERE id=? AND user_id=? AND bot_id=?" + suffix,
                       (rid, uid, bid)).fetchone()
    if row is None:
        raise TurnOwnershipError("回合不存在或无权访问")
    result = dict(row)
    result["_bot_enabled"] = bool(dict(bot).get("enabled", 1))
    return result


def _state(conn, uid, bid, rid, *, locking=False):
    row = conn.execute("SELECT * FROM mybot_turn_state WHERE run_id=? AND user_id=? AND bot_id=?" +
                       (_suffix(conn) if locking else ""), (rid, uid, bid)).fetchone()
    if row is None:
        raise TurnOwnershipError("该回合尚无工作计划")
    return dict(row)


def _guard(conn, uid, bid, rid, owner, fence, *, expected_plan=None, allow_finalizing=True):
    run = _owned(conn, uid, bid, rid, locking=True)
    state = _state(conn, uid, bid, rid, locking=True)
    expires = parse_timestamp(state["expires_at"])
    lease = parse_timestamp(state["lease_until"])
    if (not owner or state["execution_owner"] != owner or int(state["fencing_token"]) != int(fence)
            or run.get("execution_owner") != owner or run.get("status") != "running"
            or not run["_bot_enabled"] or state["executor_version"] != "work-turn-v2"
            or state["phase"] not in ACTIVE_PHASES or not lease or lease <= utc_now()
            or not expires or expires <= utc_now()):
        raise TurnConflict("执行租约已失效，禁止旧执行器继续提交", code="stale_turn_fence")
    if not allow_finalizing and state["phase"] == "finalizing":
        raise TurnConflict("回合已进入成稿阶段，不再扩展研究")
    if expected_plan is not None and int(state["active_plan_version"]) != int(expected_plan):
        raise TurnConflict("计划版本已更新", code="stale_plan_version", plan=_snapshot(conn, state))
    return state


def _event(conn, state, kind, payload, task_id=None):
    seq = int(state["event_seq"]) + 1
    now = format_utc_storage()
    conn.execute("UPDATE mybot_turn_state SET event_seq=?,updated_at=? WHERE run_id=? AND user_id=? AND bot_id=?",
                 (seq, now, state["run_id"], state["user_id"], state["bot_id"]))
    event_id = uuid.uuid4().hex
    conn.execute("INSERT INTO mybot_turn_item(run_id,user_id,bot_id,seq,event_id,kind,plan_version,task_id,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (state["run_id"], state["user_id"], state["bot_id"], seq, event_id, kind,
                  state["active_plan_version"], task_id, canonical_json(payload, 100_000), now))
    state["event_seq"], state["updated_at"] = seq, now
    return seq


def _definition(conn, state):
    row = conn.execute("SELECT definition_json FROM mybot_turn_plan_revision WHERE run_id=? AND user_id=? AND bot_id=? AND plan_version=?",
                       (state["run_id"], state["user_id"], state["bot_id"], state["active_plan_version"])).fetchone()
    if row is None:
        raise TurnError("活动计划缺失")
    return _load(row["definition_json"])


def _snapshot(conn, state):
    plan = _definition(conn, state)
    rows = conn.execute("SELECT * FROM mybot_turn_task WHERE run_id=? AND user_id=? AND bot_id=?",
                        (state["run_id"], state["user_id"], state["bot_id"])).fetchall()
    indexed = {(r["task_id"], int(r["task_revision"])): dict(r) for r in rows}
    tasks = []
    for task in plan["tasks"]:
        row = indexed.get((task["task_id"], task["task_revision"]))
        if row is None:
            raise TurnError("活动任务状态缺失")
        item = dict(task)
        item.update(_load(row["state_json"], {}))
        item.update(status=row["status"], attempts=int(row["attempts"]), task_state_version=int(row["task_state_version"]))
        tasks.append(item)
    revisions = conn.execute("SELECT plan_version,goal_revision,reason,content_hash,created_at FROM mybot_turn_plan_revision WHERE run_id=? AND user_id=? AND bot_id=? ORDER BY plan_version DESC LIMIT 20",
                             (state["run_id"], state["user_id"], state["bot_id"])).fetchall()
    result = dict(plan)
    result.update(bot_id=int(state["bot_id"]), run_id=int(state["run_id"]), turn_id=f"run:{state['run_id']}",
                  plan_id=f"plan:{state['run_id']}", plan_version=int(state["active_plan_version"]),
                  goal_revision=int(state["goal_revision"]), phase=state["phase"], outcome=state["outcome"],
                  task_state_version=int(state["event_seq"]), seq=int(state["event_seq"]), tasks=tasks,
                  executor_version=state["executor_version"], expires_at=state["expires_at"],
                  revisions=[dict(row) for row in reversed(revisions)])
    # Full input and private checkpoints are intentionally absent from public state.
    return result


def _insert_plan(conn, state, plan, reason):
    now = format_utc_storage()
    conn.execute("INSERT INTO mybot_turn_plan_revision(run_id,user_id,bot_id,plan_version,goal_revision,definition_json,content_hash,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                 (state["run_id"], state["user_id"], state["bot_id"], state["active_plan_version"], state["goal_revision"],
                  canonical_json(plan, 250_000), plan_hash(plan), str(reason)[:1000], now))
    for task in plan["tasks"]:
        exists = conn.execute("SELECT 1 FROM mybot_turn_task WHERE run_id=? AND task_id=? AND task_revision=?",
                              (state["run_id"], task["task_id"], task["task_revision"])).fetchone()
        if not exists:
            conn.execute("INSERT INTO mybot_turn_task(run_id,user_id,bot_id,task_id,task_revision,task_state_version,status,attempts,state_json,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (state["run_id"], state["user_id"], state["bot_id"], task["task_id"], task["task_revision"],
                          0, "pending", 0, canonical_json({"validation": {"status": "not_checked", "checks": []}, "evidence_refs": [], "artifact_refs": [], "blocker": None}), now))


def ensure_turn(uid, bid, rid, *, text, origin="message", expires_at=None):
    with transaction_scope() as conn:
        _owned(conn, uid, bid, rid, locking=True)
        row = conn.execute("SELECT * FROM mybot_turn_state WHERE run_id=? AND user_id=? AND bot_id=?" + _suffix(conn), (rid, uid, bid)).fetchone()
        if row:
            return _snapshot(conn, dict(row))
        now = format_utc_storage()
        from . import config
        expiry = expires_at or format_utc_storage(utc_now() + timedelta(seconds=config.MYBOT_WORK_TURN_EXPIRES_SECONDS))
        if not parse_timestamp(expiry) or parse_timestamp(expiry) <= utc_now():
            raise TurnError("expires_at 必须是明确的未来 UTC 时间")
        inputs = [{"input_id": "initial", "text": str(text or ""), "origin": str(origin)}]
        state = dict(run_id=rid, user_id=uid, bot_id=bid, phase="queued", outcome=None,
                     goal_revision=1, active_plan_version=1, execution_attempt=0, fencing_token=0,
                     execution_owner=None, lease_until=None, event_seq=0, input_json=canonical_json(inputs),
                     budget_json="{}", executor_version="work-turn-v2", expires_at=expiry,
                     checkpoint_id=None, created_at=now, updated_at=now)
        columns = list(state)
        conn.execute(f"INSERT INTO mybot_turn_state({','.join(columns)}) VALUES({','.join('?' for _ in columns)})", tuple(state.values()))
        _insert_plan(conn, state, bootstrap_plan(text, origin), "initial_input")
        _event(conn, state, "plan.created", {"reason": "initial_input"})
        return _snapshot(conn, state)


def get_turn(uid, bid, rid):
    with get_conn() as conn:
        _owned(conn, uid, bid, rid)
        return _snapshot(conn, _state(conn, uid, bid, rid))


def claim_turn(uid, bid, rid, *, owner=None, lease_seconds=300, runtime_backend="legacy"):
    if runtime_backend not in {"legacy", "agim"}:
        raise TurnError("未知执行后端")
    with transaction_scope() as conn:
        run = _owned(conn, uid, bid, rid, locking=True)
        state = _state(conn, uid, bid, rid, locking=True)
        binding = get_run_binding(conn, rid, locking=True)
        if (binding or {}).get("runtime_backend", "legacy") != runtime_backend:
            return None
        if binding and (int(binding["user_id"]) != int(uid) or int(binding["bot_id"]) != int(bid)):
            raise TurnOwnershipError("执行绑定归属不匹配")
        if state["phase"] in TERMINAL_PHASES | {"paused", "waiting_user"}:
            return None
        if not run["_bot_enabled"] or state["executor_version"] != "work-turn-v2":
            return None
        if parse_timestamp(state["expires_at"]) <= utc_now():
            return None
        if run["status"] not in {"running", "queued"}:
            return None
        if run.get("execution_owner") and run["execution_owner"] != owner:
            return None  # Never clobber an existing or newer claim.
        if state["execution_owner"] and parse_timestamp(state["lease_until"]) and parse_timestamp(state["lease_until"]) > utc_now():
            return None
        other = conn.execute("SELECT run_id FROM mybot_turn_state WHERE user_id=? AND bot_id=? AND run_id<>? AND phase IN ('planning','running','finalizing') AND lease_until>? LIMIT 1" + _suffix(conn),
                             (uid, bid, rid, format_utc_storage())).fetchone()
        earlier = conn.execute("SELECT run_id FROM mybot_turn_state WHERE user_id=? AND bot_id=? AND phase='queued' AND run_id<? AND expires_at>? ORDER BY run_id LIMIT 1" + _suffix(conn),
                               (uid, bid, rid, format_utc_storage())).fetchone()
        if other or earlier:
            return None
        token = owner or uuid.uuid4().hex
        lease_until = format_utc_storage(utc_now() + timedelta(seconds=max(5, min(int(lease_seconds), 3600))))
        state.update(execution_owner=token, lease_until=lease_until, fencing_token=int(state["fencing_token"]) + 1,
                     execution_attempt=int(state["execution_attempt"]) + 1, phase="planning")
        conn.execute("UPDATE mybot_turn_state SET execution_owner=?,lease_until=?,fencing_token=?,execution_attempt=?,phase='planning' WHERE run_id=? AND user_id=? AND bot_id=?",
                     (token, lease_until, state["fencing_token"], state["execution_attempt"], rid, uid, bid))
        conn.execute("UPDATE mybot_run SET status='running',execution_owner=?,execution_lease_until=? WHERE id=? AND user_id=? AND bot_id=?",
                     (token, lease_until, rid, uid, bid))
        budget = _load(state["budget_json"], {})
        if budget and budget.get("active_started_at") is None:
            budget["active_started_at"] = time.time()
            conn.execute("UPDATE mybot_turn_state SET budget_json=? WHERE run_id=?", (canonical_json(budget, 2_000_000), rid))
        # Work in progress is revalidated/restarted, never optimistically completed.
        conn.execute("UPDATE mybot_turn_task SET status='pending',updated_at=? WHERE run_id=? AND user_id=? AND bot_id=? AND status='in_progress'", (format_utc_storage(), rid, uid, bid))
        _event(conn, state, "turn.started", {"execution_attempt": state["execution_attempt"]})
        return {"run_id": rid, "owner": token, "execution_owner": token, "fencing_token": state["fencing_token"],
                "execution_attempt": state["execution_attempt"], "lease_until": lease_until}


def renew_turn(uid, bid, rid, owner, fence, lease_seconds=300):
    with transaction_scope() as conn:
        state = _guard(conn, uid, bid, rid, owner, fence)
        until = format_utc_storage(utc_now() + timedelta(seconds=max(5, min(int(lease_seconds), 3600))))
        conn.execute("UPDATE mybot_turn_state SET lease_until=? WHERE run_id=?", (until, rid))
        conn.execute("UPDATE mybot_run SET execution_lease_until=? WHERE id=? AND execution_owner=?", (until, rid, owner))
        renew_execution_lease(conn, uid, bid, rid, owner, fence, until)
        return True


def queue_candidates(uid=None, bid=None, limit=50):
    clauses, values = ["s.phase='queued'", "s.executor_version='work-turn-v2'", "b.enabled=1", "s.expires_at>?"] , [format_utc_storage()]
    # Select one eligible head per Bot, not the first N rows from one owner's
    # backlog. Otherwise a restart can starve unrelated Bots behind 50 queued
    # items belonging to an already busy coordinator.
    clauses.extend([
        "NOT EXISTS (SELECT 1 FROM mybot_turn_state older WHERE older.user_id=s.user_id AND older.bot_id=s.bot_id AND older.phase='queued' AND older.run_id<s.run_id AND older.expires_at>?)",
        "NOT EXISTS (SELECT 1 FROM mybot_turn_state active WHERE active.user_id=s.user_id AND active.bot_id=s.bot_id AND active.phase IN ('planning','running','finalizing') AND active.lease_until>?)",
    ])
    values.extend([format_utc_storage(), format_utc_storage()])
    if uid is not None:
        clauses.append("s.user_id=?"); values.append(uid)
    if bid is not None:
        clauses.append("s.bot_id=?"); values.append(bid)
    values.append(max(1, min(200, int(limit))))
    with get_conn() as conn:
        clauses.append(legacy_run_predicate(conn, "s.run_id"))
        return [dict(row) for row in conn.execute("SELECT s.user_id,s.bot_id,s.run_id FROM mybot_turn_state s JOIN mybot_run r ON r.id=s.run_id AND r.user_id=s.user_id AND r.bot_id=s.bot_id JOIN mybot b ON b.id=s.bot_id AND b.user_id=s.user_id WHERE " + " AND ".join(clauses) + " ORDER BY s.created_at,s.run_id LIMIT ?", tuple(values)).fetchall()]


def events_since(uid, bid, rid, after=0, limit=200):
    with get_conn() as conn:
        _owned(conn, uid, bid, rid)
        rows = conn.execute("SELECT * FROM mybot_turn_item WHERE run_id=? AND user_id=? AND bot_id=? AND seq>? ORDER BY seq LIMIT ?",
                            (rid, uid, bid, max(0, int(after)), max(1, min(500, int(limit))))).fetchall()
        return [{"turn_id": f"run:{rid}", "run_id": rid, "bot_id": bid, "seq": int(r["seq"]), "event_id": r["event_id"],
                 "kind": r["kind"], "plan_version": r["plan_version"], "task_id": r["task_id"], "payload": _load(r["payload_json"]), "created_at": r["created_at"]} for r in rows]


def _release(conn, state, phase, outcome=None):
    budget = _load(state["budget_json"], {})
    # A control/fence boundary cannot know whether an issued external request
    # already took effect. Preserve cost/token exposure, never refund unknowns.
    conn.execute("UPDATE mybot_turn_action SET status='uncertain',updated_at=? WHERE run_id=? AND kind IN ('tool','external_io','model') AND status='started'",
                 (format_utc_storage(), state["run_id"]))
    if budget:
        for attempt in (budget.get("attempts") or {}).values():
            if isinstance(attempt, dict) and attempt.get("status") == "in_flight":
                attempt.update(status="unknown", usage_known=False, interruption_reason=phase)
        for step in (budget.get("steps") or {}).values():
            if isinstance(step, dict) and step.get("status") == "started":
                step["status"] = "interrupted"
    if budget and budget.get("active_started_at") is not None:
        budget["active_used_seconds"] = float(budget.get("active_used_seconds", 0)) + max(0.0, time.time() - float(budget["active_started_at"]))
        budget["active_started_at"] = None
    if budget:
        state["budget_json"] = canonical_json(budget, 2_000_000)
        conn.execute("UPDATE mybot_turn_state SET budget_json=? WHERE run_id=?", (state["budget_json"], state["run_id"]))
    state.update(phase=phase, outcome=outcome, execution_owner=None, lease_until=None,
                 fencing_token=int(state["fencing_token"]) + 1)
    conn.execute("UPDATE mybot_turn_state SET phase=?,outcome=?,execution_owner=NULL,lease_until=NULL,fencing_token=? WHERE run_id=? AND user_id=? AND bot_id=?",
                 (phase, outcome, state["fencing_token"], state["run_id"], state["user_id"], state["bot_id"]))
    # Partial research is terminal, but not a successful complete answer. Keep
    # this projection consistent with the typed work-turn outcome and V1 rows.
    legacy = "succeeded" if phase == "completed" else phase
    conn.execute("UPDATE mybot_run SET status=?,execution_owner=NULL,execution_lease_until=NULL WHERE id=? AND user_id=? AND bot_id=?",
                 (legacy, state["run_id"], state["user_id"], state["bot_id"]))


def fail_unclaimed_turn(uid, bid, rid, *, error):
    """Terminally fail a queued turn that no worker has claimed."""
    with transaction_scope() as conn:
        _owned(conn, uid, bid, rid, locking=True)
        if not is_legacy_run(conn, rid, locking=True):
            return False
        state = _state(conn, uid, bid, rid, locking=True)
        if state is None or state["phase"] != "queued" or state["execution_owner"]:
            return False
        _release(conn, state, "failed", "interrupted")
        conn.execute("UPDATE mybot_run SET error=?,finished_at=? WHERE id=? AND user_id=? AND bot_id=?",
                     (str(error)[:2000], format_utc_storage(), rid, uid, bid))
        _event(conn, state, "turn.failed", {"reason": "enqueue_rejected"})
        return True


def release_slot(uid, bid, rid, owner, fence, phase="paused"):
    if phase not in {"paused", "waiting_user", "queued"}:
        raise TurnError("无效的释放阶段")
    with transaction_scope() as conn:
        state = _guard(conn, uid, bid, rid, owner, fence)
        _release(conn, state, phase)
        _event(conn, state, "turn." + phase, {})
        return _snapshot(conn, state)


def control_turn(uid, bid, rid, action, *, expected_plan_version, client_request_id, text="", return_applied=False):
    if action not in {"pause", "resume", "steer", "cancel"}:
        raise TurnError("未知控制操作")
    request_id = str(client_request_id or "").strip()
    if not request_id or len(request_id) > 100:
        raise TurnError("控制操作需要有界的 client_request_id")
    if action == "steer" and (not str(text).strip() or len(str(text)) > 200_000):
        raise TurnError("补充内容不能为空或超限")
    payload = {"action": action, "text": str(text), "expected_plan_version": int(expected_plan_version)}
    aid = "control:" + request_id
    with transaction_scope() as conn:
        run = _owned(conn, uid, bid, rid, locking=True)
        state = _state(conn, uid, bid, rid, locking=True)
        prior = conn.execute("SELECT payload_json FROM mybot_turn_action WHERE run_id=? AND action_id=?", (rid, aid)).fetchone()
        if prior:
            if _load(prior["payload_json"]) != payload:
                raise TurnConflict("相同请求标识对应不同操作", code="idempotency_conflict", plan=_snapshot(conn, state))
            snapshot = _snapshot(conn, state)
            return (snapshot, False) if return_applied else snapshot
        if int(expected_plan_version) != int(state["active_plan_version"]):
            raise TurnConflict("计划版本已更新", code="stale_plan_version", plan=_snapshot(conn, state))
        if state["phase"] in TERMINAL_PHASES:
            raise TurnConflict("回合已结束，不能覆盖历史终态", plan=_snapshot(conn, state))
        if action in {"resume", "steer"} and not run["_bot_enabled"]:
            raise TurnConflict("Bot 已停用，请先启用后再恢复工作回合", code="bot_disabled", plan=_snapshot(conn, state))
        if action in {"resume", "steer"} and parse_timestamp(state["expires_at"]) <= utc_now():
            raise TurnConflict("回合已过绝对有效期，请创建续接回合", code="turn_expired", plan=_snapshot(conn, state))
        now = format_utc_storage()
        if action == "steer":
            plan = _definition(conn, state)
            input_id = "steer_" + hashlib.sha256(request_id.encode()).hexdigest()[:16]
            inputs = _load(state["input_json"], [])
            inputs.append({"input_id": input_id, "text": str(text), "origin": "user_steer"})
            state["goal_revision"] += 1; state["active_plan_version"] += 1
            plan["input_ids"].append(input_id); plan["must_answer"].append(input_id)
            # Preserve prior achievements as candidates, not fresh approval of a changed goal.
            # Definitions that did not change retain stable IDs/revisions; server revalidation
            # may reuse their receipts after the newly requested constraint is understood.
            plan["tasks"].append({"task_id": input_id, "task_revision": 1, "title": "核对并落实本轮补充要求", "kind": "control",
                                  "question_ids": [input_id], "depends_on": [], "required": True,
                                  "acceptance": ["按原文核对补充要求，并复核受影响的结论和任务"]})
            conn.execute("UPDATE mybot_turn_state SET goal_revision=?,active_plan_version=?,input_json=? WHERE run_id=?",
                         (state["goal_revision"], state["active_plan_version"], canonical_json(inputs), rid))
            _insert_plan(conn, state, plan, "user_steer")
            # In-flight results are invalidated by the new fence. Completed unrelated
            # tasks remain visible, with a required steer task preventing premature finish.
            conn.execute("UPDATE mybot_turn_task SET status='pending',updated_at=? WHERE run_id=? AND status='in_progress'", (now, rid))
            _release(conn, state, "queued")
            _event(conn, state, "plan.revised", {"reason": "user_steer", "input_id": input_id})
        elif action == "resume":
            if state["phase"] not in {"paused", "waiting_user"}:
                raise TurnConflict("只有暂停或等待用户的回合可以恢复", plan=_snapshot(conn, state))
            conn.execute("UPDATE mybot_turn_task SET status='pending',updated_at=? WHERE run_id=? AND status IN ('in_progress','waiting_user')", (now, rid))
            _release(conn, state, "queued")
            _event(conn, state, "turn.queued", {"reason": "user_resume", "authorization_recheck_required": True})
        elif action == "pause":
            _release(conn, state, "paused")
            _event(conn, state, "turn.paused", {"reason": "user_pause"})
        else:
            _release(conn, state, "cancelled", "cancelled")
            conn.execute("UPDATE mybot_turn_task SET status='cancelled',updated_at=? WHERE run_id=? AND status IN ('pending','in_progress','blocked','waiting_user')", (now, rid))
            conn.execute("UPDATE mybot_run SET finished_at=?,error=? WHERE id=?", (now, "用户停止本轮工作", rid))
            from .mybot_wake import prevent_cancelled_one_shot
            prevent_cancelled_one_shot(conn, rid)
            _event(conn, state, "turn.cancelled", {"reason": "user_cancel", "external_side_effects_not_undone": True})
        conn.execute("INSERT INTO mybot_turn_action(run_id,user_id,bot_id,action_id,kind,task_id,plan_version,fencing_token,status,payload_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (rid, uid, bid, aid, "control", None, state["active_plan_version"], state["fencing_token"], "succeeded", canonical_json(payload), now, now))
        snapshot = _snapshot(conn, state)
        return (snapshot, True) if return_applied else snapshot


def requeue_expired(uid=None, bid=None, limit=50):
    """Recover leases and enforce every nonterminal turn's fixed expiry.

    Started external/tool actions become uncertain, never successful. A new
    coordinator must reconcile side effects before retrying. Complete protocol
    checkpoints remain private and are only restored after a new fenced claim.
    """
    clauses = ["phase NOT IN ('completed','partial','cancelled','failed')",
               "(expires_at<=? OR (phase IN ('planning','running','finalizing') AND lease_until<=?))"]
    values = [format_utc_storage(), format_utc_storage()]
    if uid is not None:
        clauses.append("user_id=?"); values.append(uid)
    if bid is not None:
        clauses.append("bot_id=?"); values.append(bid)
    values.append(max(1, min(200, int(limit))))
    with get_conn() as conn:
        clauses.append(legacy_run_predicate(conn, "mybot_turn_state.run_id"))
        candidates = [dict(row) for row in conn.execute("SELECT user_id,bot_id,run_id FROM mybot_turn_state WHERE " + " AND ".join(clauses) + " ORDER BY run_id LIMIT ?", tuple(values)).fetchall()]
    recovered = []
    for candidate in candidates:
        with transaction_scope() as conn:
            u, b, r = candidate["user_id"], candidate["bot_id"], candidate["run_id"]
            run = _owned(conn, u, b, r, locking=True)
            state = _state(conn, u, b, r, locking=True)
            if not is_legacy_run(conn, r, locking=True):
                continue  # A candidate may have been pinned after the scan.
            lease = parse_timestamp(state["lease_until"])
            expired = parse_timestamp(state["expires_at"]) <= utc_now()
            if state["phase"] in TERMINAL_PHASES or (not expired and (state["phase"] not in ACTIVE_PHASES or not lease or lease > utc_now())):
                continue
            conn.execute("UPDATE mybot_turn_action SET status='uncertain',updated_at=? WHERE run_id=? AND kind IN ('tool','external_io','model') AND status='started'", (format_utc_storage(), r))
            conn.execute("UPDATE mybot_turn_task SET status='pending',updated_at=? WHERE run_id=? AND status='in_progress'", (format_utc_storage(), r))
            phase = "partial" if expired else "queued"
            prior_snapshot = _snapshot(conn, state)
            _release(conn, state, phase, "partial" if expired else None)
            if expired:
                done = [t["title"] for t in prior_snapshot["tasks"] if t["status"] == "completed"]
                unresolved = [t["title"] for t in prior_snapshot["tasks"] if t["required"] and t["status"] != "completed"]
                # Deterministic closure, not a new model request or invented
                # research report. Original private receipts/artifacts survive.
                answer = "本轮工作已超过有效期，已停止继续执行。"
                if done:
                    answer += "\n\n已验收的工作：\n" + "\n".join("- " + title for title in done)
                if unresolved:
                    answer += "\n\n尚未完成：\n" + "\n".join("- " + title for title in unresolved)
                answer += "\n\n已有材料与未解任务仍保留。继续研究请发起新的续接回合；旧授权不会自动恢复。"
                conn.execute("UPDATE mybot_run SET answer=?,finished_at=?,error=? WHERE id=?",
                             (answer, format_utc_storage(), "work_turn_expired", r))
            _event(conn, state, "turn." + phase, {"reason": "absolute_expiry" if expired else "expired_execution_lease", "authorization_recheck_required": True})
            recovered.append(candidate)
    return recovered
