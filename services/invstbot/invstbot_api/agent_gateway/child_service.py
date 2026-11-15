"""Platform-owned child admission, joining and evidence acceptance.

The native runtime proposes work and text. This service freezes the task slice,
narrows capabilities, checks real receipts, and grants accepted facts back to
the parent. A child can never finish a product task or publish a product page.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import time

from app.db import get_conn, transaction_scope
from invstbot_api.harness.children import ChildStore
from invstbot_api.harness.store import EngineConflict
from .contract import canonical, controller, decode, digest, GatewayError, plan_snapshot_body, timestamp, validate
from .ledger import _transaction_retry

_TERMINAL = frozenset({"closed", "cancelled", "unknown", "quarantined"})
_RESEARCH_KINDS = frozenset({"research", "evidence", "calculate", "verify"})
_NON_MATERIAL = frozenset({
    "data_index_search", "fin_data_catalog", "mybot_tool_catalog", "list_skills", "read_skill", "read_skill_resource",
    "load_analysis_guide", "research_state_read", "research_record_findings", "research_evidence_read",
    "list_delivery_channels", "micro_app_list", "read_child_result", "read_snapshot_file",
})
_UNSAFE_LEAF = frozenset({"read_run_file", "read_child_result", "read_snapshot_file", "micro_app_card"})


class ChildService:
    def __init__(self, store, *, children=None):
        self.store = store
        self.children = children or ChildStore()

    def _parent(self, conn, claims):
        if claims.get("child_id"):
            raise GatewayError("CAPABILITY_DENIED", 403)
        self.store.guard(conn, claims)
        return controller(claims)

    @staticmethod
    def _translate(exc):
        code = getattr(exc, "code", "CHILD_SCOPE_INVALID")
        if code in {"CHILD_NOT_FOUND", "OBJECT_NOT_FOUND"}:
            return GatewayError("NOT_FOUND", 404)
        if code in {"CHILD_LIMIT_REACHED", "CHILD_LIMIT_EXCEEDED"}:
            return GatewayError("CHILD_LIMIT_EXCEEDED", 429)
        if code == "IDEMPOTENCY_CONFLICT":
            return GatewayError(code)
        if code == "BUDGET_EXHAUSTED":
            return GatewayError(code, 429)
        return GatewayError("CHILD_SCOPE_INVALID", 403)

    @_transaction_retry
    def dispatch(self, claims, request):
        validate("ChildDispatchRequest", request)
        command, asked = request["command_id"], request["request"]
        try:
            with transaction_scope() as conn:
                ctrl = self._parent(conn, claims)
                existing = self.children.get_by_command(conn, ctrl.user_id, ctrl.bot_id, ctrl.run_id, command, locking=True)
                if existing:
                    if existing["request_hash"] != digest(asked):
                        raise GatewayError("IDEMPOTENCY_CONFLICT")
                    return self._receipt(conn, ctrl, claims, existing)
                state = ctrl._guard(conn, allow_finalizing=False)
                if state["phase"] not in {"planning", "running"}:
                    raise GatewayError("CAPABILITY_DENIED", 403)
                from app.mybot_harness_binding import get_execution_binding
                parent = get_execution_binding(conn, claims["execution_id"], locking=True)
                limits = self.store.get_snapshot(claims, claims["limits_ref"], expected_kind="limits")["body"]
                if limits["max_child_depth"] != 1 or limits["max_children"] < 1 or limits["max_parallel_children"] < 1:
                    raise GatewayError("CAPABILITY_DENIED", 403)
                plan = ctrl.snapshot()
                task = next((task for task in plan["tasks"] if task["task_id"] == asked["task_id"]), None)
                if task is None or task["kind"] not in _RESEARCH_KINDS:
                    raise GatewayError("CHILD_SCOPE_INVALID", 403)
                if task["status"] == "pending":
                    binding = ctrl.start_task(task["task_id"], expected_plan_version=plan["plan_version"],
                                              expected_task_state_version=task["task_state_version"])
                    plan = ctrl.snapshot()
                    task = next(task for task in plan["tasks"] if task["task_id"] == asked["task_id"])
                elif task["status"] == "in_progress":
                    binding = {"run_id": ctrl.run_id, "fencing_token": ctrl.fencing_token,
                        "plan_version": plan["plan_version"], "task_id": task["task_id"],
                        "task_revision": task["task_revision"], "task_state_version": task["task_state_version"]}
                else:
                    raise GatewayError("CHILD_SCOPE_INVALID", 403)
                descriptor = conn.execute("SELECT payload_json FROM invstbot_engine_delivery WHERE execution_id=? AND kind='create' LIMIT 1",
                                          (claims["execution_id"],)).fetchone()
                if not descriptor:
                    raise GatewayError("CHILD_SCOPE_INVALID", 403)
                model_ref = validate("ExecutionCreate", decode(descriptor["payload_json"]))["model_binding_ref"]
                parent_caps = self.store.get_snapshot(claims, claims["capabilities_ref"], expected_kind="capabilities")["body"]
                from .contract import control_tool_schemas
                from .tool_adapter import LEGACY_AGENT_TOOLS
                excluded = _UNSAFE_LEAF | set(control_tool_schemas()) | set(LEGACY_AGENT_TOOLS)
                capabilities = {"profile": "subagent_slice", "tools": [copy.deepcopy(tool) for tool in parent_caps["tools"]
                    if tool["read_only"] and not tool["approval_required"] and tool["name"] not in excluded],
                    "max_parallel_reads": min(2, parent_caps["max_parallel_reads"], limits["parallel_reads"])}
                child_limits = copy.deepcopy(limits)
                for key, maximum in {"active_seconds": 180, "input_tokens": 64000, "output_tokens": 8192,
                    "model_steps": 8, "api_attempts": 12, "tool_calls": 16, "parallel_reads": 2,
                    "expires_seconds": 300, "max_blob_bytes": 2 * 1024 * 1024}.items():
                    child_limits[key] = min(child_limits[key], maximum)
                child_limits.update(max_child_depth=0, max_children=0, max_parallel_children=0,
                    final_seconds=min(limits["final_seconds"], max(1, child_limits["active_seconds"] / 4)),
                    final_input_tokens=min(limits["final_input_tokens"], child_limits["input_tokens"]),
                    final_output_tokens=min(limits["final_output_tokens"], child_limits["output_tokens"]))
                attachments = self._input_sources(conn, claims, asked["evidence_refs"])
                narrowed = plan_snapshot_body(plan)
                narrowed["definition"].update(goal=asked["objective"], must_answer=list(task["question_ids"]))
                narrowed["definition"]["tasks"] = [copy.deepcopy(t) for t in narrowed["definition"]["tasks"] if t["task_id"] == task["task_id"]]
                narrowed["definition"]["tasks"][0]["depends_on"] = []
                narrowed["tasks"] = [t for t in narrowed["tasks"] if t["task_id"] == task["task_id"]]
                uid, bid, rid = ctrl.user_id, ctrl.bot_id, ctrl.run_id
                bodies = {
                    "input": {"origin": "child", "text": asked["objective"], "attachment_refs": attachments, "history_seed_ref": None},
                    "plan": narrowed, "capabilities": capabilities, "limits": child_limits,
                }
                saved = {kind: self.store.publish_snapshot(uid, bid, rid, kind, body, revision=plan["plan_version"])
                         for kind, body in bodies.items()}
                child_id = "child_" + hashlib.sha256(canonical([str(uid), str(bid), str(rid), command])).hexdigest()[:32]
                row = self.children.admit(ctrl, parent_execution_id=claims["execution_id"], child_id=child_id,
                    command_id=command, request_hash=digest(asked), task_binding=binding,
                    input_ref=saved["input"]["ref"], plan_ref=saved["plan"]["ref"], task_slice_ref=saved["plan"]["ref"],
                    capabilities_ref=saved["capabilities"]["ref"], policy_ref=parent["policy_ref"],
                    limits_ref=saved["limits"]["ref"], model_binding_ref=model_ref, root_budget_ref=limits["root_budget_ref"],
                    instance_id=parent["instance_id"])
                ctrl.record_action("control", "dispatch:" + child_id, {"operation": "dispatch_child", "child_id": child_id,
                    "task_id": task["task_id"], "objective_sha256": digest(asked["objective"])}, binding=binding)
                return self._receipt(conn, ctrl, claims, row)
        except EngineConflict as exc:
            raise self._translate(exc) from exc

    def _input_sources(self, conn, claims, refs):
        if len(refs) > 32:
            raise GatewayError("CHILD_SCOPE_INVALID", 403)
        result = []
        parent_input = self.store.input_snapshot(claims)["body"]
        uploads = {a["original_ref"]["object_id"]: a for a in parent_input["attachment_refs"]}
        uploads.update({a["content_ref"]["object_id"]: a for a in parent_input["attachment_refs"] if a["content_ref"]})
        for number, ref in enumerate(refs):
            row = self.store._get(conn, claims, ref)
            if ref in uploads:
                source = copy.deepcopy(uploads[ref])
                # Historical means already injected into the parent's session;
                # this leaf has an independent session and has not seen it.
                source["historical"] = False
                result.append(source); continue
            if row["kind"] != "tool_result":
                raise GatewayError("CHILD_SCOPE_INVALID", 403)
            receipt = self.store.read_tool_receipt_by_ref(int(claims["user_id"]), int(claims["bot_id"]), int(claims["run_id"]), ref)
            if receipt["status"] != "succeeded" or receipt["executed"] is not True:
                raise GatewayError("CHILD_SCOPE_INVALID", 403)
            raw = self.store.raw(row)
            try:
                raw.decode("utf-8", errors="strict")
            except UnicodeError as exc:
                raise GatewayError("CHILD_SCOPE_INVALID", 403) from exc
            blob = self.store.blob_ref(row)
            result.append({"source_id": hashlib.sha256(ref.encode()).hexdigest()[:32], "name": f"父任务资料{number + 1}.txt",
                "mime": "text/plain", "kind": "text", "original_ref": blob, "content_ref": blob,
                "truncated": False, "historical": False})
        return list({item["source_id"]: item for item in result}.values())

    @_transaction_retry
    def read(self, claims, *, child_id=None, command_id=None):
        try:
            with transaction_scope() as conn:
                ctrl = self._parent(conn, claims)
                row = self.children.inspect(ctrl, child_id=child_id, command_id=command_id)
                return self._receipt(conn, ctrl, claims, row)
        except EngineConflict as exc:
            raise self._translate(exc) from exc

    async def join(self, claims, request):
        validate("ChildJoinRequest", request)
        deadline = time.monotonic() + request["timeout_seconds"]
        while True:
            result = await asyncio.to_thread(self._join_once, claims, request)
            if result["all_closed"] or request["mode"] == "cancel" or time.monotonic() >= deadline:
                return result
            await asyncio.sleep(min(.2, max(.01, deadline - time.monotonic())))

    @_transaction_retry
    def _join_once(self, claims, request):
        try:
            with transaction_scope() as conn:
                ctrl = self._parent(conn, claims)
                command_key = "child_join_" + digest(request["command_id"])
                request_hash = digest(request)
                previous = conn.execute("SELECT request_hash FROM invstbot_gateway_command WHERE execution_id=? AND command_id=?",
                                        (claims["execution_id"], command_key)).fetchone()
                if previous and previous["request_hash"] != request_hash:
                    raise GatewayError("IDEMPOTENCY_CONFLICT")
                if not previous:
                    conn.execute("INSERT INTO invstbot_gateway_command(execution_id,command_id,request_hash,result_json) VALUES(?,?,?,'{}')",
                                 (claims["execution_id"], command_key, request_hash))
                receipts = []
                for child_id in request["child_ids"]:
                    row = self.children.inspect(ctrl, child_id=child_id)
                    if request["mode"] == "cancel" and row["status"] not in _TERMINAL:
                        if row["parent_execution_id"] != claims["execution_id"]:
                            raise GatewayError("CAPABILITY_DENIED", 403)
                        row = self.children.cancel(row["execution_id"], error_code="PARENT_JOIN_CANCELLED")
                    receipts.append(self._receipt(conn, ctrl, claims, row))
                return validate("ChildJoinResult", {"children": receipts, "all_closed": all(r["status"] == "closed" for r in receipts)})
        except EngineConflict as exc:
            raise self._translate(exc) from exc

    def _receipt(self, conn, ctrl, claims, row):
        if row["status"] in _TERMINAL and not row["result_json"]:
            row = self._accept(conn, ctrl, claims, row)
        result = decode(row["result_json"]) if row["result_json"] else None
        if result and result["acceptance"] in {"accepted", "partial"}:
            if result["answer_ref"]:
                self.store.grant_ref(claims["execution_id"], result["answer_ref"]["object_id"], "blob")
            for ref in result["evidence_refs"]:
                self.store.grant_ref(claims["execution_id"], ref, "blob")
        from app.mybot_harness_binding import get_execution_binding
        parent = get_execution_binding(conn, row["parent_execution_id"])
        limits = self.store.control_read_snapshot(row["user_id"], row["bot_id"], row["run_id"], row["parent_execution_id"], parent["limits_ref"])["body"]
        return validate("ChildReceipt", {"child_id": row["child_id"], "child_execution_id": row["execution_id"],
            "child_session_id": row["session_id"], "root_budget_ref": row["root_budget_ref"],
            "parent_execution_id": row["parent_execution_id"], "task_slice_ref": row["task_slice_ref"], "depth": 1,
            "parallel_limit": min(4, max(1, limits["max_parallel_children"])), "capabilities_ref": row["capabilities_ref"],
            "model_policy_ref": row["model_binding_ref"], "limits_ref": row["limits_ref"],
            "status": "closed" if row["status"] in _TERMINAL else "running" if row["status"] == "running" else "accepted",
            "result": result})

    def _accept(self, conn, ctrl, claims, row):
        codes = []
        result = {"outcome": "failed", "acceptance": "rejected", "answer_ref": None, "evidence_refs": [], "validation_codes": codes}
        current = self.children.guard(conn, row["execution_id"], require_active=False)
        packet = decode(row["candidate_json"]) if row["candidate_json"] else {}
        candidate = packet.get("candidate") if isinstance(packet, dict) and packet.get("outcome") == "candidate" else None
        if row["status"] == "cancelled":
            result["outcome"] = "cancelled"; codes.append("CHILD_CANCELLED")
        elif row["status"] in {"unknown", "quarantined"} or packet.get("outcome") == "interrupted":
            result["outcome"] = "interrupted"; codes.append("CHILD_INTERRUPTED")
        elif not row["candidate_live"] or not current["parent_active"]:
            codes.append("PARENT_OR_SLICE_CHANGED")
        elif not candidate:
            codes.append("CHILD_NO_CANDIDATE")
        else:
            self._candidate_result(row, candidate, result)
        validate("ChildResult", result)
        if current["parent_active"] and row["candidate_live"] and row["status"] == "closed":
            self.children.accept_result(ctrl, row["execution_id"], result)
        else:
            # Revoked/private candidates are retained for audit, not exposed as
            # facts. This mutation cannot advance the current product goal.
            conn.execute("UPDATE invstbot_harness_child SET result_json=?,joined_at=? WHERE execution_id=? AND result_json IS NULL",
                         (canonical(result).decode(), timestamp(), row["execution_id"]))
        return self.children.get(conn, row["execution_id"])

    def _candidate_result(self, row, candidate, result):
        codes = result["validation_codes"]
        try:
            validate("TerminalCandidate", candidate)
        except GatewayError:
            codes.append("CHILD_INVALID_CANDIDATE")
            return
        try:
            text = candidate["answer_text"]
            if candidate["answer_ref"]:
                text = self.store.read_owned_blob(row["user_id"], row["bot_id"], row["run_id"], row["execution_id"], candidate["answer_ref"]).decode("utf-8", errors="strict")
        except (GatewayError, UnicodeError):
            codes.append("CHILD_INVALID_ANSWER")
            return
        try:
            task_plan = self.store.control_read_snapshot(row["user_id"], row["bot_id"], row["run_id"], row["execution_id"], row["plan_ref"])["body"]
            kind = task_plan["definition"]["tasks"][0]["kind"]
            with get_conn() as conn:
                refs, invalid = self._evidence(conn, row, candidate["evidence_refs"], kind)
        except (GatewayError, UnicodeError):
            codes.append("CHILD_INVALID_EVIDENCE")
            return
        if not text.strip() or len(text.encode()) > 1024 * 1024:
            codes.append("CHILD_EMPTY_OR_OVERSIZED_ANSWER")
        elif candidate["proposed_outcome"] == "failed":
            codes.append("CHILD_PROPOSED_FAILURE")
        elif invalid:
            codes.append("CHILD_INVALID_EVIDENCE")
        elif not refs:
            codes.append("CHILD_NO_MATERIAL_RECEIPT")
        else:
            partial = candidate["proposed_outcome"] != "succeeded" or bool(candidate["unresolved_task_ids"])
            answer = self.store.publish_blob(row["user_id"], row["bot_id"], row["run_id"], "artifact", text.encode(),
                                             key="child-accepted:" + row["child_id"] + ":" + digest(text))
            result.update(outcome="partial" if partial else "succeeded", acceptance="partial" if partial else "accepted",
                          answer_ref=answer, evidence_refs=refs)
            codes.append("OWNED_READ_RECEIPTS_VERIFIED")

    def _evidence(self, conn, row, proposed, task_kind):
        from app.agent_summary import _tool_result_empty, _tool_result_failed
        from app.research_evidence import _EXCLUDED
        from app.text_quality import text_quality_issue
        excluded = _NON_MATERIAL | (_EXCLUDED - {"agim_now", "research_calculate_model"})
        original = self.store.control_read_snapshot(row["user_id"], row["bot_id"], row["run_id"], row["execution_id"], row["input_ref"])["body"]
        parent_create = conn.execute("SELECT payload_json FROM invstbot_engine_delivery WHERE execution_id=? AND kind='create' LIMIT 1",
                                     (row["parent_execution_id"],)).fetchone()
        parent_input = self.store.control_read_snapshot(row["user_id"], row["bot_id"], row["run_id"], row["parent_execution_id"],
            decode(parent_create["payload_json"])["input_ref"])["body"] if parent_create else {"attachment_refs": []}
        uploads = {ref["object_id"] for item in parent_input["attachment_refs"]
                   for ref in (item["original_ref"], item["content_ref"]) if ref}
        material = conn.execute("SELECT descriptor_json,receipt_json FROM invstbot_gateway_call WHERE user_id=? AND bot_id=? AND run_id=? AND kind='tool' AND status='succeeded' AND receipt_json IS NOT NULL",
                                (row["user_id"], row["bot_id"], row["run_id"])).fetchall()
        provenance = {decode(call["receipt_json"])["receipt_ref"]: decode(call["descriptor_json"])
                      for call in material if decode(call["receipt_json"]).get("executed") is True}
        seeds = set()
        for item in original["attachment_refs"]:
            for ref in (item["original_ref"], item["content_ref"]):
                if not ref:
                    continue
                source = conn.execute("SELECT kind FROM invstbot_gateway_object WHERE object_id=? AND user_id=? AND bot_id=?",
                                      (ref["object_id"], row["user_id"], row["bot_id"])).fetchone()
                if not source:
                    continue
                # Wrapping directory metadata in a text attachment does not
                # turn it into financial evidence. Preserve source provenance.
                if source["kind"] == "tool_result":
                    matched = provenance.get(ref["object_id"])
                    if not matched or matched["tool"] in excluded:
                        continue
                    if task_kind in {"research", "evidence"} and matched["tool"] in {"agim_now", "research_calculate_model"}:
                        continue
                elif source["kind"] != "artifact" or ref["object_id"] not in uploads:
                    continue
                if item["truncated"]:
                    continue
                raw = self.store.read_owned_blob(row["user_id"], row["bot_id"], row["run_id"], row["execution_id"], ref)
                if not raw:
                    continue
                if item["kind"] != "image":
                    # Original binary documents are transport, not readable
                    # evidence. The extracted text has its own explicit ref.
                    if ref != item["content_ref"]:
                        continue
                    try:
                        text = raw.decode("utf-8", errors="strict")
                    except UnicodeError:
                        continue
                    if not text.strip() or text_quality_issue(text) or _tool_result_empty(text) or _tool_result_failed(text):
                        continue
                seeds.add(ref["object_id"])
        calls = conn.execute("SELECT descriptor_json,receipt_json FROM invstbot_gateway_call WHERE run_id=? AND execution_id=? AND kind='tool' AND status='succeeded' LIMIT 128",
                             (row["run_id"], row["execution_id"])).fetchall()
        known = {}
        for call in calls:
            receipt = decode(call["receipt_json"])
            descriptor = decode(call["descriptor_json"])
            name = descriptor["tool"]
            if receipt["status"] != "succeeded" or receipt["executed"] is not True or not receipt["receipt_ref"] or name in excluded:
                continue
            if task_kind in {"research", "evidence"} and name in {"agim_now", "research_calculate_model"}:
                continue
            raw = self.store.read_owned_blob(row["user_id"], row["bot_id"], row["run_id"], row["execution_id"], receipt["receipt_ref"]).decode("utf-8", errors="strict")
            if not raw.strip() or text_quality_issue(raw) or _tool_result_empty(raw) or _tool_result_failed(raw):
                continue
            known[receipt["receipt_ref"]] = True
        selected = list(dict.fromkeys(proposed))
        return [ref for ref in selected if ref in known or ref in seeds], any(ref not in known and ref not in seeds for ref in selected)
