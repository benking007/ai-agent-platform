"""Fenced plan scheduler and server-side acceptance for one owned work turn.

The controller does not grant tool capabilities or approve external writes.
Runtime continues to enforce current authorization/schema/approval separately.
"""
from __future__ import annotations

import copy
import hashlib
import uuid

from .db import transaction_scope, _TRANSACTION_CONNECTION
from .mybot_turn_plan import canonical_json, validate_plan, ready_tasks as select_ready
from .mybot_turn_store import (TurnError, TurnConflict, _guard, _load, _snapshot, _definition,
                               _insert_plan, _event, _release, _owned, _state, get_turn,
                               renew_turn, TERMINAL_PHASES)
from .time_semantics import format_utc_storage


def _digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _private_safe(value):
    """Credentials are never persisted, even in private execution receipts.

    This is deliberately key-based: arbitrary private source text is not rewritten
    because that would corrupt evidence/protocol. Runtime must keep credentials
    out of text/result bodies as it already does for model-bound observations.
    """
    secret = {"authorization", "proxy-authorization", "api_key", "apikey", "access_token", "refresh_token", "password", "cookie", "set-cookie"}
    if isinstance(value, dict):
        return {str(k): ("[credential omitted]" if str(k).lower() in secret else _private_safe(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_private_safe(v) for v in value]
    return value


class TurnController:
    def __init__(self, user_id, bot_id, run_id, owner, fencing_token, *, on_change=None):
        self.user_id, self.bot_id, self.run_id = int(user_id), int(bot_id), int(run_id)
        self.owner, self.fencing_token = str(owner), int(fencing_token)
        self.on_change = on_change
        self._pending_change = None
        self._waiting_delivery = None

    @classmethod
    def from_lease(cls, uid, bid, rid, lease, **kwargs):
        return cls(uid, bid, rid, lease.get("owner") or lease["execution_owner"], lease["fencing_token"], **kwargs)

    def _guard(self, conn, **kwargs):
        return _guard(conn, self.user_id, self.bot_id, self.run_id, self.owner, self.fencing_token, **kwargs)

    def _notify(self, snapshot):
        if _TRANSACTION_CONNECTION.get() is not None:
            # Root finalization may borrow an outer Page transaction. Never
            # announce its outcome before that transaction has committed.
            self._pending_change = copy.deepcopy(snapshot)
            return snapshot
        if self.on_change:
            # A delivery error must not roll back a committed authoritative change.
            try:
                self.on_change(copy.deepcopy(snapshot))
            except Exception:
                pass
        return snapshot

    def flush_changes(self):
        """Root calls after a shared outer transaction has successfully exited."""
        if _TRANSACTION_CONNECTION.get() is not None:
            raise TurnError("不能在未提交事务内发布计划变化")
        pending, self._pending_change = self._pending_change, None
        if pending is not None:
            # Re-read authority: a rolled-back transaction or newer control must
            # never emit the pending speculative outcome.
            return self._notify(self.snapshot())
        return self.snapshot()

    def snapshot(self):
        return get_turn(self.user_id, self.bot_id, self.run_id)

    def assert_active(self, expected_plan_version=None):
        """Fence guard. Wrap this and private Page writes in transaction_scope().

        Nested scopes borrow the root transaction, retaining Bot/run/state locks
        through Page persistence and terminal finalize. Outside a shared outer
        transaction this only verifies the instant, not future writes.
        """
        with transaction_scope() as conn:
            return _snapshot(conn, self._guard(conn, expected_plan=expected_plan_version))

    def rebind_task(self, binding):
        """Explicitly reaccept unchanged in-flight work after unrelated revision."""
        with transaction_scope() as conn:
            state = self._guard(conn)
            updated = dict(binding, plan_version=int(state["active_plan_version"]))
            self._task(conn, state, updated)
            return updated

    def ready_tasks(self, limit=1):
        with transaction_scope() as conn:
            state = self._guard(conn, allow_finalizing=False)
            return select_ready(_snapshot(conn, state), limit)

    def _task(self, conn, state, binding, *, check_state=True):
        if not isinstance(binding, dict) or int(binding.get("run_id", -1)) != self.run_id or int(binding.get("fencing_token", -1)) != self.fencing_token:
            raise TurnConflict("任务绑定不属于当前执行租约", code="stale_task_binding")
        if int(binding.get("plan_version", -1)) != int(state["active_plan_version"]):
            raise TurnConflict("任务结果属于旧计划，需要重新验收", code="stale_plan_version", plan=_snapshot(conn, state))
        task = next((t for t in _definition(conn, state)["tasks"] if t["task_id"] == binding.get("task_id") and t["task_revision"] == binding.get("task_revision")), None)
        if task is None:
            raise TurnConflict("任务已被修订或替换", code="stale_task_revision")
        row = conn.execute("SELECT * FROM mybot_turn_task WHERE run_id=? AND user_id=? AND bot_id=? AND task_id=? AND task_revision=?",
                           (self.run_id, self.user_id, self.bot_id, task["task_id"], task["task_revision"])).fetchone()
        if row is None:
            raise TurnError("任务状态不存在")
        row = dict(row)
        if row["status"] != "in_progress" or (check_state and int(row["task_state_version"]) != int(binding.get("task_state_version", -1))):
            raise TurnConflict("任务状态已变化，晚到结果不可推进计划", code="stale_task_state")
        return task, row

    def start_task(self, task_id, expected_plan_version=None, expected_task_state_version=None):
        with transaction_scope() as conn:
            state = self._guard(conn, expected_plan=expected_plan_version, allow_finalizing=False)
            snapshot = _snapshot(conn, state)
            task = next((t for t in select_ready(snapshot, 64) if t["task_id"] == task_id), None)
            if task is None:
                raise TurnConflict("任务尚未 ready、已领取或依赖未通过验收", code="task_not_ready", plan=snapshot)
            if expected_task_state_version is not None and int(expected_task_state_version) not in {int(task["task_state_version"]), int(snapshot["task_state_version"])}:
                raise TurnConflict("任务状态版本冲突", code="stale_task_state", plan=snapshot)
            seq = _event(conn, state, "task.started", {"task_revision": task["task_revision"]}, task_id)
            conn.execute("UPDATE mybot_turn_task SET status='in_progress',task_state_version=?,attempts=attempts+1,updated_at=? WHERE run_id=? AND task_id=? AND task_revision=? AND status='pending'",
                         (seq, format_utc_storage(), self.run_id, task_id, task["task_revision"]))
            conn.execute("UPDATE mybot_turn_state SET phase='running' WHERE run_id=?", (self.run_id,))
            state["phase"] = "running"
            binding = {"run_id": self.run_id, "task_id": task_id, "task_revision": task["task_revision"],
                       "plan_version": state["active_plan_version"], "task_state_version": seq, "fencing_token": self.fencing_token}
            snapshot = _snapshot(conn, state)
        self._notify(snapshot)
        return binding

    def authorize_tool_binding(self, binding):
        with transaction_scope() as conn:
            state = self._guard(conn)
            self._task(conn, state, binding)
            return True

    def is_finalizer_task(self, binding):
        with transaction_scope() as conn:
            state = self._guard(conn)
            task, _ = self._task(conn, state, binding)
            return task["kind"] == "report" and task["required"] and set(_definition(conn, state)["must_answer"]).issubset(task["question_ids"])

    def record_action(self, kind, action_id, payload, *, status="started", binding=None):
        if kind not in {"tool", "model", "external_io", "validation", "control"} or status not in {"started", "succeeded", "failed", "uncertain", "reused"}:
            raise TurnError("动作类型或状态无效")
        action_id = str(action_id or "")
        if not action_id or len(action_id) > 128:
            raise TurnError("动作需要稳定的有界 action_id")
        safe = _private_safe(payload)
        canonical_json(safe, 2_000_000)
        with transaction_scope() as conn:
            state = self._guard(conn)
            if binding:
                self._task(conn, state, binding)
            row = conn.execute("SELECT * FROM mybot_turn_action WHERE run_id=? AND action_id=?", (self.run_id, action_id)).fetchone()
            now = format_utc_storage()
            if row:
                old = _load(row["payload_json"])
                # Terminal facts are immutable; an uncertain side effect cannot be
                # silently converted to a replayed success by a later attempt.
                if row["status"] != "started":
                    if row["status"] == status and old == safe:
                        return dict(row, payload=old)
                    raise TurnConflict("动作已结算或结果不确定，不可重复覆盖", code="action_already_recorded")
                if row["kind"] != kind or row["task_id"] != (binding or {}).get("task_id"):
                    raise TurnConflict("动作身份不匹配", code="action_identity_conflict")
                for key in ("name", "arguments_hash", "schema_hash", "task_revision"):
                    if key in old and safe.get(key) != old[key]:
                        raise TurnConflict("动作参数或schema已改变", code="action_identity_conflict")
                conn.execute("UPDATE mybot_turn_action SET status=?,payload_json=?,updated_at=? WHERE run_id=? AND action_id=?",
                             (status, canonical_json(safe, 2_000_000), now, self.run_id, action_id))
            else:
                conn.execute("INSERT INTO mybot_turn_action(run_id,user_id,bot_id,action_id,kind,task_id,plan_version,fencing_token,status,payload_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                             (self.run_id, self.user_id, self.bot_id, action_id, kind, (binding or {}).get("task_id"), state["active_plan_version"], self.fencing_token, status, canonical_json(safe, 2_000_000), now, now))
            # Public events never contain private arguments, raw results or reasoning.
            _event(conn, state, "action." + status, {"action_id": action_id, "kind": kind}, (binding or {}).get("task_id"))
            snapshot = _snapshot(conn, state)
        self._notify(snapshot)
        return {"action_id": action_id, "status": status, "payload": safe, **safe}

    def record_tool_result(self, binding, *, name, arguments, result, status="succeeded", action_id=None, metadata=None):
        metadata = dict(metadata or {})
        actual_status = "failed" if isinstance(result, dict) and (result.get("isError") or result.get("ok") is False or result.get("status") in {"error", "failed"}) else status
        payload = {"name": str(name), "arguments_hash": _digest(arguments), "arguments": arguments,
                   "schema_hash": metadata.get("schema_hash"), "task_revision": binding["task_revision"],
                   "result": result, "metadata": metadata}
        return self.record_action("tool", action_id or uuid.uuid4().hex, payload, status=actual_status, binding=binding)

    def lookup_action(self, action_id):
        with transaction_scope() as conn:
            self._guard(conn)
            row = conn.execute("SELECT * FROM mybot_turn_action WHERE run_id=? AND user_id=? AND bot_id=? AND action_id=?",
                               (self.run_id, self.user_id, self.bot_id, action_id)).fetchone()
            return dict(row, **_load(row["payload_json"], {})) if row else None

    def find_tool_action(self, name, arguments, *, binding=None, schema_hash=None, task_id=None):
        with transaction_scope() as conn:
            state = self._guard(conn)
            if binding:
                self._task(conn, state, binding)
            task_id = (binding or {}).get("task_id") or task_id
            if not task_id:
                return None
            rows = conn.execute("SELECT * FROM mybot_turn_action WHERE run_id=? AND user_id=? AND bot_id=? AND kind='tool' AND task_id=? ORDER BY created_at DESC",
                                (self.run_id, self.user_id, self.bot_id, task_id)).fetchall()
            for row in rows:
                payload = _load(row["payload_json"], {})
                if (payload.get("name") == name and payload.get("arguments_hash") == _digest(arguments)
                        and payload.get("schema_hash") == schema_hash
                        and (not binding or payload.get("task_revision") == binding["task_revision"])):
                    return dict(row, **payload)
            return None

    def finish_task(self, binding, proposal, *, context=None, answer=None):
        from .research_evidence import observation_locator
        context = context or {}
        proposal = proposal if isinstance(proposal, dict) else {}
        requested = proposal.get("status", "completed")
        if requested not in {"completed", "blocked", "waiting_user", "failed", "not_applicable"}:
            raise TurnError("无效的任务验收申请")
        with transaction_scope() as conn:
            state = self._guard(conn)
            task, row = self._task(conn, state, binding)
            checks = []
            passed = False
            # Only trusted runtime arguments and validated artifact holders count.
            # Model 'checks passed' or successful tool counts are not evidence.
            findings_holder = context.get("_mybot_research_findings_state") or {}
            findings = findings_holder.get("record")
            provenance = findings_holder.get("provenance") or {}
            research_valid = bool(findings and provenance.get("ok") is True and not provenance.get("partial"))
            if research_valid:
                research_valid = not any(q.get("blocking") is True or q.get("priority") == "blocking" for q in findings.get("open_questions", []))
                research_valid = research_valid and not any(t.get("status") in {"unverified", "weakened"} for t in findings.get("theses", []))
            ledger = context.get("_mybot_research_evidence_state") or {}
            owner = {"user_id": self.user_id, "bot_id": self.bot_id, "run_id": self.run_id}
            records = {r.get("id"): r for r in ledger.get("records", []) if isinstance(r, dict)} if ledger.get("owner") == owner else {}
            refs = proposal.get("evidence_refs") or []
            if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
                refs = []
            refs = [ref.removeprefix("toolreceipt:").removeprefix("attachment:") for ref in refs]
            valid_refs = bool(refs) and all(ref in records and isinstance(records[ref].get("result"), str)
                and hashlib.sha256(records[ref]["result"].encode()).hexdigest() == records[ref].get("result_hash") for ref in refs)
            models = context.get("_research_models") or {}
            model_rows = list(models.values()) if isinstance(models, dict) else list(models) if isinstance(models, list) else []
            valid_model = any(isinstance(item, dict) and item.get("status") in {"ok", "complete", "completed"} for item in model_rows)
            actual_answer = isinstance(answer, str) and bool(answer.strip())
            if task["kind"] in {"respond", "report", "control"}:
                passed = actual_answer and (not context.get("_mybot_research") or research_valid)
                checks.append({"check": "actual_answer", "passed": actual_answer})
                if context.get("_mybot_research"):
                    checks.append({"check": "verified_research_record", "passed": research_valid})
            elif task["kind"] == "calculate":
                passed = valid_model
                checks.append({"check": "recalculable_model_snapshot", "passed": valid_model})
            elif task["kind"] in {"research", "verify", "evidence"}:
                # This accepts an actual work product, NOT the truth of its causal
                # judgment. Final findings still pass the independent provenance
                # and unresolved-gap gate. A receipt alone cannot complete analysis.
                covered = proposal.get("covered_question_ids") or []
                coverage = isinstance(covered, list) and all(isinstance(q, str) for q in covered) and set(task["question_ids"]).issubset(covered)
                passed = valid_refs and coverage and (task["kind"] == "evidence" or actual_answer)
                checks.extend([{"check": "observed_evidence_integrity", "passed": valid_refs},
                               {"check": "question_coverage", "passed": coverage},
                               {"check": "analysis_artifact", "passed": task["kind"] == "evidence" or actual_answer}])
            elif task["kind"] == "approval":
                approved = context.get("_mybot_turn_approval") or {}
                passed = bool(approved.get("confirmed") is True and approved.get("task_id") == task["task_id"] and approved.get("goal_revision") == state["goal_revision"])
                checks.append({"check": "server_approval", "passed": passed})
            status = requested
            if requested == "completed" and not passed:
                status = "blocked"
            if requested == "not_applicable" and task["required"]:
                status = "blocked"
                checks.append({"check": "required_question_cannot_be_waived", "passed": False})
            if requested == "not_applicable" and not proposal.get("reason"):
                status = "blocked"
            body = _load(row["state_json"], {})
            artifacts = list(body.get("artifact_refs") or [])
            if actual_answer:
                # Keep a private immutable work product. Public state contains
                # only its reference/hash, never reasoning or source originals.
                artifact_id = uuid.uuid4().hex
                raw_artifact = canonical_json({"kind": "task_analysis", "task_id": task["task_id"],
                    "task_revision": task["task_revision"], "answer": answer,
                    "evidence_refs": [observation_locator(records[ref]) for ref in refs] if valid_refs else []}, 4_000_000)
                artifact_hash = hashlib.sha256(raw_artifact.encode()).hexdigest()
                conn.execute("INSERT INTO mybot_turn_checkpoint(run_id,user_id,bot_id,checkpoint_id,plan_version,fencing_token,payload_json,content_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (self.run_id, self.user_id, self.bot_id, artifact_id, state["active_plan_version"], self.fencing_token,
                     raw_artifact, artifact_hash, format_utc_storage()))
                artifacts.append({"checkpoint_id": artifact_id, "content_hash": artifact_hash})
            body.update(validation={"status": "passed" if status == "completed" else "not_passed", "checks": checks},
                        evidence_refs=[observation_locator(records[ref]) for ref in refs] if valid_refs else [],
                        artifact_refs=artifacts,
                        blocker=None if status == "completed" else str(proposal.get("reason") or "缺少可信验收材料，保留未完成任务")[:2000])
            seq = _event(conn, state, "task.validated" if status == "completed" else "task." + status,
                         {"status": status, "validation": body["validation"], "blocker": body["blocker"]}, task["task_id"])
            conn.execute("UPDATE mybot_turn_task SET status=?,task_state_version=?,state_json=?,updated_at=? WHERE run_id=? AND task_id=? AND task_revision=? AND task_state_version=?",
                         (status, seq, canonical_json(body), format_utc_storage(), self.run_id, task["task_id"], task["task_revision"], row["task_state_version"]))
            if status == "waiting_user":
                _release(conn, state, "waiting_user")
                _event(conn, state, "turn.waiting_user", {"task_id": task["task_id"]})
                self._waiting_delivery = {"fencing_token": state["fencing_token"], "goal_revision": state["goal_revision"],
                                          "plan_version": state["active_plan_version"], "seq": state["event_seq"]}
            snapshot = _snapshot(conn, state)
        return self._notify(snapshot)

    def retry_empty_response(self, task_id, *, expected_plan_version, expected_task_state_version):
        """Reopen one server-rejected empty response, once per task revision.

        The retry is durable and fenced. Model-supplied reasons are not answer
        artifacts, and other validation failures cannot be waived by this path.
        """
        with transaction_scope() as conn:
            state = self._guard(conn, expected_plan=expected_plan_version, allow_finalizing=False)
            task = next((t for t in _snapshot(conn, state)["tasks"] if t["task_id"] == task_id), None)
            if not task or task["kind"] != "respond" or task["status"] != "blocked":
                return None
            if int(task["task_state_version"]) != int(expected_task_state_version):
                raise TurnConflict("任务状态版本冲突", code="stale_task_state")
            checks = (task.get("validation") or {}).get("checks") or []
            if not any(c.get("check") == "actual_answer" and c.get("passed") is False for c in checks):
                return None
            if task.get("response_body_retries", 0) >= 1:
                return None
            row = conn.execute("SELECT state_json FROM mybot_turn_task WHERE run_id=? AND task_id=? AND task_revision=?",
                               (self.run_id, task_id, task["task_revision"])).fetchone()
            body = _load(row["state_json"], {})
            body.update(response_body_retries=1, response_body_retry_reason="empty_response_body")
            seq = _event(conn, state, "task.response_retry", {"reason": "empty_response_body", "retry": 1}, task_id)
            conn.execute("UPDATE mybot_turn_task SET status='pending',task_state_version=?,state_json=?,updated_at=? WHERE run_id=? AND task_id=? AND task_revision=? AND task_state_version=? AND status='blocked'",
                         (seq, canonical_json(body), format_utc_storage(), self.run_id, task_id, task["task_revision"], expected_task_state_version))
            snapshot = _snapshot(conn, state)
        return self._notify(snapshot)

    def revise_plan(self, proposal, *, expected_plan_version, goal_revision=None, reason="model_proposal"):
        with transaction_scope() as conn:
            state = self._guard(conn, expected_plan=expected_plan_version, allow_finalizing=False)
            if goal_revision is not None and int(goal_revision) != int(state["goal_revision"]):
                raise TurnConflict("目标版本已变化", code="stale_goal_revision")
            previous = _definition(conn, state)
            normalized = validate_plan(proposal, previous)
            if not set(previous["input_ids"]).issubset(normalized["input_ids"]):
                raise TurnError("计划修订不得丢失原始或补充输入")
            state["active_plan_version"] += 1
            conn.execute("UPDATE mybot_turn_state SET active_plan_version=? WHERE run_id=?", (state["active_plan_version"], self.run_id))
            _insert_plan(conn, state, normalized, reason)
            prior_tasks = {t["task_id"]: t for t in previous["tasks"]}
            changed = {t["task_id"] for t in normalized["tasks"] if t["task_id"] not in prior_tasks
                       or t["task_revision"] != prior_tasks[t["task_id"]]["task_revision"]}
            affected = set(changed)
            while True:
                expanded = affected | {t["task_id"] for t in normalized["tasks"] if set(t["depends_on"]) & affected}
                if expanded == affected:
                    break
                affected = expanded
            seq = _event(conn, state, "plan.revised", {"reason": str(reason)[:1000], "changed_task_ids": sorted(changed), "invalidated_task_ids": sorted(affected)})
            # An unchanged downstream definition can depend on changed evidence.
            # Preserve its stable revision/artifact candidates, but invalidate its
            # old acceptance; unrelated tasks and in-flight bindings stay reusable.
            for task in normalized["tasks"]:
                if task["task_id"] not in affected or task["task_id"] in changed:
                    continue
                row = conn.execute("SELECT state_json,status FROM mybot_turn_task WHERE run_id=? AND task_id=? AND task_revision=?",
                                   (self.run_id, task["task_id"], task["task_revision"])).fetchone()
                body = _load(row["state_json"], {})
                body.update(validation={"status": "not_checked", "checks": [], "invalidated_by_plan_version": state["active_plan_version"]},
                            blocker="前置任务已修订，旧产物须重新验收")
                conn.execute("UPDATE mybot_turn_task SET status='pending',task_state_version=?,state_json=?,updated_at=? WHERE run_id=? AND task_id=? AND task_revision=?",
                             (seq, canonical_json(body), format_utc_storage(), self.run_id, task["task_id"], task["task_revision"]))
            snapshot = _snapshot(conn, state)
        return self._notify(snapshot)

    def checkpoint(self, payload, *, binding=None):
        safe = _private_safe(payload)
        raw = canonical_json(safe, 4_000_000)
        with transaction_scope() as conn:
            state = self._guard(conn)
            if binding:
                self._task(conn, state, binding)
            checkpoint_id = uuid.uuid4().hex
            conn.execute("INSERT INTO mybot_turn_checkpoint(run_id,user_id,bot_id,checkpoint_id,plan_version,fencing_token,payload_json,content_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                         (self.run_id, self.user_id, self.bot_id, checkpoint_id, state["active_plan_version"], self.fencing_token, raw, hashlib.sha256(raw.encode()).hexdigest(), format_utc_storage()))
            conn.execute("UPDATE mybot_turn_state SET checkpoint_id=? WHERE run_id=?", (checkpoint_id, self.run_id))
            _event(conn, state, "checkpoint.created", {"checkpoint_id": checkpoint_id})
            snapshot = _snapshot(conn, state)
        self._notify(snapshot)
        return {"checkpoint_id": checkpoint_id, "content_hash": hashlib.sha256(raw.encode()).hexdigest()}

    def restore_checkpoint(self):
        with transaction_scope() as conn:
            state = self._guard(conn)
            row = conn.execute("SELECT * FROM mybot_turn_checkpoint WHERE run_id=? AND user_id=? AND bot_id=? AND checkpoint_id=?",
                               (self.run_id, self.user_id, self.bot_id, state["checkpoint_id"])).fetchone() if state["checkpoint_id"] else None
            if not row:
                return None
            if int(row["plan_version"]) != int(state["active_plan_version"]):
                return None  # Old-goal protocol is not silently replayed into a new goal.
            raw = row["payload_json"]
            if hashlib.sha256(raw.encode()).hexdigest() != row["content_hash"]:
                raise TurnError("恢复检查点哈希不匹配")
            return _load(raw)

    def restore_artifacts(self):
        """Read old-goal artifact candidates, never its protocol or authority.

        Runtime must revalidate receipt/model integrity, current information
        cutoff and freshness before reuse. In particular, this method does not
        certify a prior quote/news observation as a new real-time observation.
        """
        with transaction_scope() as conn:
            state = self._guard(conn)
            row = conn.execute("SELECT * FROM mybot_turn_checkpoint WHERE run_id=? AND user_id=? AND bot_id=? AND checkpoint_id=?",
                (self.run_id, self.user_id, self.bot_id, state["checkpoint_id"])).fetchone() if state["checkpoint_id"] else None
            if row is None:
                return None
            raw = row["payload_json"]
            if hashlib.sha256(raw.encode()).hexdigest() != row["content_hash"]:
                raise TurnError("候选产物检查点哈希不匹配")
            payload = _load(raw)
            result = {key: copy.deepcopy(payload[key]) for key in ("_mybot_research_evidence_state", "_research_models") if key in payload}
            if not result:
                return None
            ledger = result.get("_mybot_research_evidence_state")
            owner = {"user_id": self.user_id, "bot_id": self.bot_id, "run_id": self.run_id}
            if ledger is not None and (not isinstance(ledger, dict) or ledger.get("owner") != owner):
                raise TurnConflict("候选证据不属于当前用户、Bot 和回合", code="artifact_owner_mismatch")
            result["_mybot_artifact_origin"] = {"source_plan_version": int(row["plan_version"]),
                "checkpoint_created_at": str(row["created_at"]), "freshness": "not_certified"}
            return result

    def inputs(self):
        with transaction_scope() as conn:
            state = self._guard(conn)
            return _load(state["input_json"], [])

    def budget_mutate(self, mutator):
        with transaction_scope() as conn:
            state = self._guard(conn)
            budget = _load(state["budget_json"], {})
            result = mutator(budget)
            conn.execute("UPDATE mybot_turn_state SET budget_json=?,updated_at=? WHERE run_id=?",
                         (canonical_json(budget, 2_000_000), format_utc_storage(), self.run_id))
            return result

    def set_phase(self, phase):
        if phase not in {"planning", "running", "finalizing"}:
            raise TurnError("执行器不能通过 set_phase 写入终态")
        with transaction_scope() as conn:
            state = self._guard(conn)
            if state["phase"] == "finalizing" and phase != "finalizing":
                raise TurnConflict("成稿阶段不可重新扩展研究")
            conn.execute("UPDATE mybot_turn_state SET phase=? WHERE run_id=?", (phase, self.run_id))
            state["phase"] = phase
            _event(conn, state, "turn." + phase, {})
            snapshot = _snapshot(conn, state)
        return self._notify(snapshot)

    prepare = set_phase

    def heartbeat(self, lease_seconds=300):
        return renew_turn(self.user_id, self.bot_id, self.run_id, self.owner, self.fencing_token, lease_seconds)

    def finalize(self, outcome=None, *, answer="", error="", partial=False):
        """Root finalizer ONLY: invoke after private Page persistence.

        The legacy status and outcome change in this same transaction. A stale
        worker cannot publish terminal content after pause, steer or cancellation.
        """
        with transaction_scope() as conn:
            _owned(conn, self.user_id, self.bot_id, self.run_id, locking=True)
            current = _state(conn, self.user_id, self.bot_id, self.run_id, locking=True)
            if current["phase"] in TERMINAL_PHASES:
                snapshot = _snapshot(conn, current); snapshot["changed"] = False
                return snapshot
            state = self._guard(conn)
            snapshot = _snapshot(conn, state)
            complete = all(t["status"] == "completed" for t in snapshot["tasks"] if t["required"])
            if outcome in {"cancelled", "failed"}:
                final = outcome
            elif not answer or not str(answer).strip():
                final = "failed"
            else:
                final = "completed" if complete and not partial and outcome != "partial" else "partial"
            for task in snapshot["tasks"]:
                if task["status"] != "in_progress":
                    continue
                stopped = "blocked" if final == "partial" else "failed" if final == "failed" else "cancelled"
                body = {key: copy.deepcopy(task.get(key)) for key in ("validation", "evidence_refs", "artifact_refs", "blocker")}
                body["blocker"] = str(error or "本轮已停止执行，此项尚未完成；已有产物仍保留")[:2000]
                seq = _event(conn, state, "task." + stopped, {"status": stopped, "blocker": body["blocker"]}, task["task_id"])
                conn.execute("UPDATE mybot_turn_task SET status=?,task_state_version=?,state_json=?,updated_at=? WHERE run_id=? AND task_id=? AND task_revision=? AND status='in_progress'",
                             (stopped, seq, canonical_json(body), format_utc_storage(), self.run_id, task["task_id"], task["task_revision"]))
            _release(conn, state, final, final)
            conn.execute("UPDATE mybot_run SET answer=?,error=?,finished_at=? WHERE id=? AND user_id=? AND bot_id=?",
                         (str(answer or ""), str(error or ""), format_utc_storage(), self.run_id, self.user_id, self.bot_id))
            _event(conn, state, "turn." + final, {"outcome": final, "unresolved_task_ids": [t["task_id"] for t in snapshot["tasks"] if t["required"] and t["status"] != "completed"]})
            snapshot = _snapshot(conn, state); snapshot["changed"] = True
        return self._notify(snapshot)

    def wait_for_approval(self, approval_ids):
        """Park this turn in waiting_user until the user decides staged tool calls.

        Delivery tasks reopen so the resumed turn answers again with the
        decided results; accepted research work stays as reusable evidence.
        """
        ids = sorted({int(item) for item in approval_ids or ()})
        if not ids:
            raise TurnError("没有待审批的工具调用")
        with transaction_scope() as conn:
            state = self._guard(conn)
            kinds = {(t["task_id"], t["task_revision"]): t["kind"] for t in _definition(conn, state)["tasks"]}
            rows = conn.execute("SELECT task_id,task_revision,state_json FROM mybot_turn_task WHERE run_id=? AND user_id=? AND bot_id=? AND status IN ('completed','blocked','in_progress')",
                                (self.run_id, self.user_id, self.bot_id)).fetchall()
            for row in rows:
                if kinds.get((row["task_id"], int(row["task_revision"]))) not in {"respond", "report", "control"}:
                    continue
                body = _load(row["state_json"], {})
                body.update(validation={"status": "not_checked", "checks": []}, blocker="等待用户审批后继续交付")
                seq = _event(conn, state, "task.reopened", {"reason": "tool_approval"}, row["task_id"])
                conn.execute("UPDATE mybot_turn_task SET status='pending',task_state_version=?,state_json=?,updated_at=? WHERE run_id=? AND task_id=? AND task_revision=?",
                             (seq, canonical_json(body), format_utc_storage(), self.run_id, row["task_id"], row["task_revision"]))
            _release(conn, state, "waiting_user")
            _event(conn, state, "turn.waiting_user", {"reason": "tool_approval", "approval_ids": ids})
            self._waiting_delivery = {"fencing_token": state["fencing_token"], "goal_revision": state["goal_revision"],
                                      "plan_version": state["active_plan_version"], "seq": state["event_seq"]}
            snapshot = _snapshot(conn, state)
        return self._notify(snapshot)

    def deliver_waiting(self, answer, error=""):
        """Project a just-issued clarification without creating a terminal run.

        Only this controller's server-accepted waiting transition may deliver;
        pause/steer/cancel or a later worker invalidates that exact hand-off.
        Root may include it in the same Page transaction as assert/finalize paths.
        """
        expected = self._waiting_delivery
        if not expected or not isinstance(answer, str) or not answer.strip():
            raise TurnConflict("没有当前执行器可交付的等待用户结果", code="waiting_delivery_not_available")
        with transaction_scope() as conn:
            run = _owned(conn, self.user_id, self.bot_id, self.run_id, locking=True)
            state = _state(conn, self.user_id, self.bot_id, self.run_id, locking=True)
            last = conn.execute("SELECT kind FROM mybot_turn_item WHERE run_id=? AND seq=?", (self.run_id, expected["seq"])).fetchone()
            if (state["phase"] != "waiting_user" or state["outcome"] is not None or state["execution_owner"] is not None
                    or run.get("execution_owner") is not None or run["status"] != "waiting_user"
                    or int(state["fencing_token"]) != self.fencing_token + 1
                    or any(int(state[key]) != int(expected[expected_key]) for key, expected_key in
                           (("fencing_token", "fencing_token"), ("goal_revision", "goal_revision"), ("active_plan_version", "plan_version"), ("event_seq", "seq")))
                    or not last or last["kind"] != "turn.waiting_user"):
                raise TurnConflict("等待用户状态已变化，禁止交付旧澄清结果", code="stale_waiting_delivery", plan=_snapshot(conn, state))
            conn.execute("UPDATE mybot_run SET answer=?,error=? WHERE id=? AND user_id=? AND bot_id=? AND status='waiting_user' AND execution_owner IS NULL",
                         (answer, str(error or ""), self.run_id, self.user_id, self.bot_id))
            _event(conn, state, "turn.waiting_delivered", {"has_answer": True})
            snapshot = _snapshot(conn, state); snapshot["changed"] = True
        self._waiting_delivery = None
        return self._notify(snapshot)
