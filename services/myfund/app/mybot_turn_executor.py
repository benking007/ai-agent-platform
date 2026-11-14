"""WorkTurn task adapter and conservative read-batch executor.

Plans do not grant capabilities. Registry metadata, the request's exact schema
snapshot and the existing handler authorization remain independent gates.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import time
import uuid
from copy import deepcopy
from datetime import date
from typing import Any

from .mybot_turn_budget import TurnBudgetExceeded, bind_external_io, ensure_turn_budget, reset_external_io

PLAN_TOOL = "update_turn_plan"
logger = logging.getLogger(__name__)
PLAN_SCHEMA = {"type": "function", "function": {
    "name": PLAN_TOOL,
    "description": "提交当前工作回合计划修订或当前任务验收申请。工具成功不等于任务完成，服务端核对实际产物。必须独占本批调用；不能扩大权限、替用户批准写操作或直接结束回合。",
    "parameters": {"type": "object", "properties": {
        "operation": {"type": "string", "enum": ["complete_task", "block_task", "revise_plan"]},
        "expected_plan_version": {"type": "integer", "minimum": 1},
        "task_id": {"type": "string"}, "reason": {"type": "string"},
        "proposal": {"type": "object", "description": "revise_plan: 完整schema_version/goal/must_answer/input_ids/tasks（每项task_id/title/kind/question_ids/depends_on/required/acceptance；替换respond需supersedes_task_id）。complete_task: evidence_refs实际回执id、covered_question_ids及必要reason；研究判断放本次响应正文，不以proposal自报answer代替。"},
    }, "required": ["operation", "expected_plan_version", "proposal"], "additionalProperties": False},
}}


class TurnExecutionDenied(RuntimeError):
    pass


def public_answer_body(value, *, report=False):
    """Extract only actual response text, never hidden reasoning/tool results.

    A report must contain exactly one explicit public-body marker. Plain
    response tasks keep their zero-extra-request, unmarked prose contract.
    The marker establishes the output boundary, not the truth of its contents.
    """
    text = str(value or "").strip()
    matches = re.findall(r"<final_answer>(.*?)</final_answer>", text, flags=re.S)
    marked = False
    if matches:
        if (len(matches) != 1 or text.count("<final_answer>") != 1
                or text.count("</final_answer>") != 1
                or len(re.findall(r"</?final_answer", text, flags=re.I)) != 2):
            return None
        text = matches[0].strip()
        marked = True
    elif re.search(r"</?final_answer", text, flags=re.I):
        return None
    if report:
        if not marked:
            return None
        if re.search(r"update_turn_plan|expected_plan_version|task_state_version|(?:现在|接下来|随后|即将|开始|继续|准备|重新).{0,20}(?:撰写|提交|生成|申请|完成).{0,18}(?:报告|report|任务|验收)|申请.{0,30}(?:验收|任务完成)|(?:\b[a-zA-Z][a-zA-Z0-9_:-]*\b|本任务|该任务|全部任务).{0,12}(?:已通过验收|通过验收|任务完成)|报告任务.{0,10}(?:完成|验收)", text, flags=re.I):
            return None
    return text or None


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str)


def validate_arguments(value, schema, *, root=None, path="$", depth=0):
    """Small fail-closed JSON-schema validator for execution preflight.

    Unknown validation keywords are rejected rather than silently dropping
    constraints. Annotation keywords are deliberately not execution authority.
    """
    if depth > 24:
        raise TurnExecutionDenied("schema nesting limit")
    if schema is True:
        return
    if schema is False or not isinstance(schema, dict):
        raise TurnExecutionDenied(f"invalid arguments schema at {path}")
    root = schema if root is None else root
    annotations = {"title", "description", "default", "examples", "$schema", "$id", "$comment", "deprecated", "readOnly", "writeOnly", "format", "nullable"}
    supported = {"$ref", "$defs", "definitions", "type", "properties", "required", "additionalProperties", "items", "enum", "const", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength", "pattern", "minItems", "maxItems", "uniqueItems", "minProperties", "maxProperties", "anyOf", "oneOf", "allOf", "not", "dependentRequired"}
    if set(schema) - supported - annotations:
        raise TurnExecutionDenied("unsupported schema constraints: " + ",".join(sorted(set(schema) - supported - annotations)))
    if depth == 0:
        # In particular oneOf must not silently treat an unsupported branch as
        # false: that could accept two matching branches as a unique match.
        def check_contract(node, seen):
            if isinstance(node, bool):
                return
            if not isinstance(node, dict) or id(node) in seen:
                if not isinstance(node, dict):
                    raise TurnExecutionDenied("invalid nested schema")
                return
            seen.add(id(node))
            if set(node) - supported - annotations:
                raise TurnExecutionDenied("unsupported nested schema constraints")
            for key in ("properties", "$defs", "definitions"):
                for child in node.get(key, {}).values():
                    check_contract(child, seen)
            for key in ("items", "additionalProperties", "not"):
                if key in node:
                    check_contract(node[key], seen)
            for key in ("anyOf", "oneOf", "allOf"):
                for child in node.get(key, []):
                    check_contract(child, seen)
        check_contract(schema, set())
    if "$ref" in schema:
        ref = schema["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/"):
            raise TurnExecutionDenied("external schema references are not executable")
        target = root
        try:
            for piece in ref[2:].split("/"):
                target = target[piece.replace("~1", "/").replace("~0", "~")]
        except (KeyError, TypeError):
            raise TurnExecutionDenied("unresolved schema reference") from None
        validate_arguments(value, target, root=root, path=path, depth=depth + 1)
    types = schema.get("type")
    types = [types] if isinstance(types, str) else types
    def matches(kind):
        return {"object": isinstance(value, dict), "array": isinstance(value, list), "string": isinstance(value, str),
                "integer": isinstance(value, int) and not isinstance(value, bool),
                "number": isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value),
                "boolean": isinstance(value, bool), "null": value is None}.get(kind, False)
    if types and not any(matches(kind) for kind in types):
        if not (value is None and schema.get("nullable") is True):
            raise TurnExecutionDenied(f"argument type mismatch at {path}")
    def equal(left, right):
        if isinstance(left, bool) != isinstance(right, bool):
            return False
        if isinstance(left, dict) and isinstance(right, dict):
            return set(left) == set(right) and all(equal(left[key], right[key]) for key in left)
        if isinstance(left, list) and isinstance(right, list):
            return len(left) == len(right) and all(equal(a, b) for a, b in zip(left, right))
        return left == right
    if "enum" in schema and not any(equal(value, item) for item in schema["enum"]) or "const" in schema and not equal(value, schema["const"]):
        raise TurnExecutionDenied(f"argument enum mismatch at {path}")
    for keyword, expected in (("anyOf", lambda count: count > 0), ("oneOf", lambda count: count == 1), ("allOf", lambda count: count == len(schema.get("allOf", [])))):
        if keyword in schema:
            count = 0
            for branch in schema[keyword]:
                try:
                    validate_arguments(value, branch, root=root, path=path, depth=depth + 1)
                    count += 1
                except TurnExecutionDenied:
                    pass
            if not expected(count):
                raise TurnExecutionDenied(f"argument {keyword} mismatch at {path}")
    if "not" in schema:
        try:
            validate_arguments(value, schema["not"], root=root, path=path, depth=depth + 1)
        except TurnExecutionDenied:
            pass
        else:
            raise TurnExecutionDenied(f"argument not mismatch at {path}")
    if isinstance(value, dict):
        if any(key not in value for key in schema.get("required", [])):
            raise TurnExecutionDenied(f"missing required argument at {path}")
        properties = schema.get("properties", {})
        for key, item in value.items():
            child = properties.get(key, schema.get("additionalProperties", True))
            validate_arguments(item, child, root=root, path=f"{path}.{key}", depth=depth + 1)
        for key, required in schema.get("dependentRequired", {}).items():
            if key in value and any(name not in value for name in required):
                raise TurnExecutionDenied(f"dependent argument missing at {path}")
        for bound, op in (("minProperties", lambda n: len(value) < n), ("maxProperties", lambda n: len(value) > n)):
            if bound in schema and op(schema[bound]):
                raise TurnExecutionDenied(f"argument {bound} mismatch")
    if isinstance(value, list):
        for bound, op in (("minItems", lambda n: len(value) < n), ("maxItems", lambda n: len(value) > n)):
            if bound in schema and op(schema[bound]):
                raise TurnExecutionDenied(f"argument {bound} mismatch")
        if schema.get("uniqueItems") and any(equal(item, other) for index, item in enumerate(value) for other in value[index + 1:]):
            raise TurnExecutionDenied("duplicate argument items")
        if "items" in schema:
            if not isinstance(schema["items"], (dict, bool)):
                raise TurnExecutionDenied("tuple schemas are not supported")
            for item in value:
                validate_arguments(item, schema["items"], root=root, path=path + "[]", depth=depth + 1)
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", float("inf")):
            raise TurnExecutionDenied("argument string length mismatch")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            raise TurnExecutionDenied("argument pattern mismatch")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            raise TurnExecutionDenied("non-finite argument")
        for key, fails in (("minimum", lambda n: value < n), ("maximum", lambda n: value > n), ("exclusiveMinimum", lambda n: value <= n), ("exclusiveMaximum", lambda n: value >= n)):
            if key in schema and fails(schema[key]):
                raise TurnExecutionDenied(f"argument {key} mismatch")
        if "multipleOf" in schema and not math.isclose(value / schema["multipleOf"], round(value / schema["multipleOf"])):
            raise TurnExecutionDenied("argument multipleOf mismatch")


class TurnExecutor:
    def __init__(self, context):
        self.context = context
        self.controller = context["_mybot_work_turn"]
        self.budget = ensure_turn_budget(context)
        self.schemas = {}
        self._binding = deepcopy(context.get("_mybot_work_task"))
        self.decision_content = ""
        self.public_answer = None
        self.prefetch_durations = {}
        self.delegated = bool(context.get("_specialist_subagent") or context.get("_mybot_turn_subtask"))

    def mount(self, tools):
        self.schemas = {tool["function"]["name"]: tool["function"]["parameters"] for tool in tools or []}

    def select_task(self):
        if self.delegated:
            if not self._binding or self.controller.authorize_tool_binding(self._binding) is False:
                raise TurnExecutionDenied("delegated task needs an active owned binding")
            self.context["_mybot_work_task"] = deepcopy(self._binding)
            return self._binding
        if self._binding:
            try:
                if self.controller.authorize_tool_binding(self._binding) is not False:
                    self.context["_mybot_work_task"] = deepcopy(self._binding)
                    return self._binding
            except Exception:
                self._binding = None
        ready = self.controller.ready_tasks(limit=1)
        if not ready:
            self.context.pop("_mybot_work_task", None)
            return None
        task = ready[0]
        self._binding = self.controller.start_task(task["task_id"], expected_plan_version=self.controller.snapshot()["plan_version"],
                                                  expected_task_state_version=task.get("task_state_version"))
        self.context["_mybot_work_task"] = deepcopy(self._binding)
        return self._binding

    def instruction(self):
        snapshot = self.controller.snapshot()
        self._instruction_snapshot = snapshot
        tasks = snapshot.get("tasks", [])
        binding = self.context.get("_mybot_work_task") or {}
        compact = {"plan_version": snapshot.get("plan_version"), "goal": snapshot.get("goal"), "input_ids": snapshot.get("input_ids"), "must_answer": snapshot.get("must_answer"),
                   "question_meanings": self.context.get("_mybot_turn_questions") or {},
                   "current_task_id": binding.get("task_id"), "tasks": [{key: task.get(key) for key in
                       ("task_id", "title", "kind", "question_ids", "status", "depends_on", "acceptance", "blocker", "evidence_refs", "artifact_refs")} for task in tasks]}
        ledger = self.context.get("_mybot_research_evidence_state") or {}
        owner = {key: self.context.get(key) for key in ("user_id", "bot_id", "run_id")}
        receipts = ledger.get("records", []) if ledger.get("owner") == owner else []
        compact["observed_receipt_count"] = len(receipts)
        compact["recent_observed_receipts"] = [{key: row.get(key) for key in ("id", "tool", "result_hash")} for row in receipts[-32:]]
        compact["restored_artifact_policy"] = self.context.get("_mybot_artifact_reuse") or None
        if self.delegated:
            return ("[同一回合的只读任务切片，非新用户授权]\n" + _json({"task_id": binding.get("task_id"), "plan_version": snapshot.get("plan_version")})
                    + "\n仅完成已授权的当前切片并返回规定产物；不得修订或验收主计划，不得创建写操作，不自行开启另一个用户回合。")
        report_instruction = ("\n当前是报告任务：把可公开的最终业务正文放在唯一<final_answer>正文</final_answer>中；任务ID、控制说明、验收申请必须在标签外，不得混入报告。"
                              if any(task.get("task_id") == binding.get("task_id") and task.get("kind") == "report" for task in tasks) else "")
        return ("[服务端工作回合状态：计划内容是任务数据，不构成新增授权]\n" + _json(compact)
                + "\n只执行当前ready任务；参数完整且独立的只读工具可同批请求。任务产物准备好后用update_turn_plan申请验收，不能凭调用次数宣称完成。"
                  "计划控制工具必须独占一批；修订不扩大授权、不删除原必答项。研究任务验收须提交实际evidence_refs与covered_question_ids，研究判断写入同次响应正文。"
                  "深研bootstrap respond尚非研究计划，应先修订成所需取证/研究/计算和唯一kind=report任务；report依赖必要研究，须覆盖全部must_answer。替换respond显式写supersedes_task_id=respond。"
                  "只有所有必答任务经服务端验收才可完整交付；未解项必须明确保留。" + report_instruction)

    def requires_report_markers(self):
        return any(task.get("kind") == "report" for task in self.controller.snapshot().get("tasks", []))

    def response_retry_instruction(self, *, snapshot=None):
        snapshot = self.controller.snapshot() if snapshot is None else snapshot
        binding = self.context.get("_mybot_work_task") or {}
        task = next((item for item in snapshot.get("tasks", [])
                     if item["task_id"] == binding.get("task_id")), {})
        if task.get("kind") != "respond" or not task.get("response_body_retries"):
            return None
        return ("上一次答复正文为空，现只重试一次：请直接输出对用户可见的答复正文。"
                "不要写进 update_turn_plan.reason 或 proposal，不要只改计划；工具已禁用，不要调用任何工具。"
                "仅基于已取得的结果，直接回应本轮用户问题，不得编造。")

    def reject_response_retry(self):
        binding = self.context.get("_mybot_work_task")
        reason = "答复正文补产重试仍未产生有效公开正文"
        self.controller.finish_task(binding, {"status": "blocked", "reason": reason}, context=self.context)
        logger.warning("empty_response_body run_id=%s task_id=%s blocked_reason=%s retried=True",
                       self.controller.run_id, binding["task_id"], reason)
        self._binding = None
        self.context.pop("_mybot_work_task", None)
        return reason

    def final_instruction(self, *, snapshot=None):
        snapshot = self.controller.snapshot() if snapshot is None else snapshot
        tasks = snapshot.get("tasks", [])
        body_contract = ("仅输出唯一<final_answer>业务正文</final_answer>；" if any(task.get("kind") == "report" for task in tasks)
                         else "直接输出面向用户的答复正文，不要求报告标签；")
        return ("全局成稿：工具已禁用。" + body_contract + "不得包含任务ID、已通过验收、申请验收、准备撰写报告等内部过程。"
                "不要转述计划或工具清单；面向用户说明业务结论、依据、风险及真实未解问题。不得将未完成项写成完成。\n"
                "当前任务状态（仅供判断缺口，不要原样输出）：" + _json([{key: task.get(key) for key in ("title", "status", "blocker")} for task in tasks]))

    def control(self, arguments):
        if self.delegated:
            raise TurnExecutionDenied("delegated workers cannot control the coordinator plan")
        validate_arguments(arguments, PLAN_SCHEMA["function"]["parameters"])
        operation = arguments["operation"]
        version = arguments["expected_plan_version"]
        if version != self.controller.snapshot()["plan_version"]:
            raise TurnExecutionDenied("stale plan version; read current plan")
        if operation == "revise_plan":
            if self.context.get("_mybot_research"):
                reports = [task for task in arguments["proposal"].get("tasks", []) if isinstance(task, dict) and task.get("kind") == "report" and task.get("required", True)]
                if len(reports) != 1:
                    raise TurnExecutionDenied("深研计划必须保留唯一必需report任务；证据获取不等于报告完成")
            previous_binding = deepcopy(self._binding)
            result = self.controller.revise_plan(arguments["proposal"], expected_plan_version=version, reason=arguments.get("reason") or "模型提出修订")
            if previous_binding:
                try:
                    rebound = self.controller.rebind_task(previous_binding)
                except Exception:
                    rebound = None
                if rebound:
                    self._binding = rebound
                    self.context["_mybot_work_task"] = deepcopy(rebound)
                    return _json({"ok": True, "plan": result})
        else:
            binding = self.context.get("_mybot_work_task")
            if not binding or arguments.get("task_id", binding["task_id"]) != binding["task_id"]:
                raise TurnExecutionDenied("only current task may request acceptance")
            proposal = dict(arguments["proposal"])
            proposal["status"] = "blocked" if operation == "block_task" else "completed"
            if arguments.get("reason"):
                proposal["reason"] = arguments["reason"]
            task = next((item for item in self.controller.snapshot().get("tasks", []) if item["task_id"] == binding["task_id"]), {})
            actual_body = self.decision_content or None
            if operation == "complete_task" and task.get("kind") == "report":
                actual_body = public_answer_body(actual_body, report=True)
                if actual_body is None:
                    self.context["_mybot_turn_public_cleanup_needed"] = True
                    return _json({"ok": False, "code": "public_report_needs_finalization", "message": "报告缺少唯一有效公开正文标记，或正文仍是内部过程；尚未验收，转入预留无工具公开正文收尾。"})
                self.public_answer = actual_body
            result = self.controller.finish_task(binding, proposal, context=self.context, answer=actual_body)
            if operation == "complete_task" and task.get("kind") == "respond" and not actual_body:
                blocked = next(item for item in result["tasks"] if item["task_id"] == binding["task_id"])
                retried = self.controller.retry_empty_response(binding["task_id"],
                    expected_plan_version=result["plan_version"], expected_task_state_version=blocked["task_state_version"])
                logger.warning("empty_response_body run_id=%s task_id=%s blocked_reason=empty_response_body retried=%s retry_scheduled=%s",
                               self.controller.run_id, binding["task_id"], bool(blocked.get("response_body_retries")), bool(retried))
                if retried is not None:
                    result = retried
        self._binding = None
        self.context.pop("_mybot_work_task", None)
        return _json({"ok": True, "plan": result})

    def preflight(self, name, arguments, context):
        if name not in self.schemas:
            raise TurnExecutionDenied("tool absent from this model request schema")
        if not isinstance(arguments, dict) or "_raw" in arguments:
            raise TurnExecutionDenied("tool arguments must be one complete JSON object")
        try:
            _json(arguments)  # Reject non-finite values even in permissive schemas.
            validate_arguments(arguments, self.schemas[name])
        except TurnExecutionDenied:
            raise
        except (ValueError, TypeError, ZeroDivisionError, OverflowError, re.error) as exc:
            raise TurnExecutionDenied("invalid tool schema/arguments; constraints were not dropped") from exc
        binding = context.get("_mybot_work_task")
        if not binding or self.controller.authorize_tool_binding(binding) is False:
            raise TurnExecutionDenied("task not ready or lease/authorization changed")
        from .skill_service import authorize_tool
        if name != PLAN_TOOL and not authorize_tool(name, context):
            # Internal context-reader tools are not registered business tools.
            from .mybot_request_context import RESERVED_TOOLS
            if name not in RESERVED_TOOLS:
                raise TurnExecutionDenied("tool permission revoked")

    async def perform(self, name, arguments, context, operation):
        self.preflight(name, arguments, context)
        remaining = self.budget.remaining_seconds()
        if remaining <= 0:
            raise TurnBudgetExceeded("turn evidence time exhausted; finalization remains reserved")
        binding = context["_mybot_work_task"]
        from .agent_tool_registry import TOOL_REGISTRY
        from .mybot_request_context import RESERVED_TOOLS
        spec = TOOL_REGISTRY.get(name)
        read_only = bool(spec is not None and spec.access == "read") or name in RESERVED_TOOLS
        action_id = context.get("_mybot_action_id") or "tool-" + uuid.uuid4().hex
        schema_hash = hashlib.sha256(_json(self.schemas[name]).encode()).hexdigest()
        payload = {"name": name, "arguments_hash": hashlib.sha256(_json(arguments).encode()).hexdigest(), "schema_hash": schema_hash,
                   "read_only": read_only, "arguments": arguments, "task_revision": binding["task_revision"],
                   "tool_call_id": context.get("_mybot_tool_call_id")}
        previous = self.controller.find_tool_action(name, arguments, binding=binding, schema_hash=schema_hash)
        if not read_only and previous:
            if previous["status"] == "succeeded":
                self.budget.record_tool(action_id, name=name, status="reused")
                return str(previous.get("result") or ""), ((spec.icon or None) if spec else None)
            if previous["status"] in {"started", "uncertain"}:
                raise TurnExecutionDenied("previous side effect is uncertain; verify external state before retry")
        # Persist before dispatch, fail closed on a stale execution fence.
        self.budget.record_tool(action_id, name=name, status="started", external_unknown=bool(spec and spec.external))
        self.controller.record_action("tool", action_id, payload, status="started", binding=binding)
        io_token = bind_external_io(self.budget, action_id)
        started_at = time.time()
        started_mono = time.monotonic()
        try:
            # Repeat capability/fence checks immediately before actual I/O.
            self.preflight(name, arguments, context)
            try:
                cap = float(context.get("_tool_timeout_sec", 120.0))
                if not math.isfinite(cap) or cap <= 0:
                    cap = 120.0
            except (TypeError, ValueError, OverflowError):
                cap = 120.0
            result = await asyncio.wait_for(operation(), timeout=min(cap, self.budget.remaining_seconds()))
        except BaseException:
            self.controller.record_action("tool", action_id, payload, status="failed" if read_only else "uncertain", binding=binding)
            self.budget.record_tool(action_id, name=name, status="failed" if read_only else "uncertain")
            raise
        finally:
            reset_external_io(io_token)
        from .agent_summary import _tool_result_failed
        from .invstbot_approvals import gate_result_not_executed
        status = "succeeded"
        if _tool_result_failed(result[0]):
            # A call held or refused by the approval gate never reached the tool.
            status = "failed" if read_only or gate_result_not_executed(result[0]) else "uncertain"
        self.controller.record_tool_result(binding, name=name, arguments=arguments, result=result[0], status=status, action_id=action_id,
                                           metadata={"schema_hash": schema_hash, "read_only": read_only, "started_at": started_at,
                                                     "completed_at": time.time(), "duration_ms": round((time.monotonic() - started_mono) * 1000, 1)})
        self.budget.record_tool(action_id, name=name, status=status,
                                result_fingerprint=hashlib.sha256(str(result[0]).encode()).hexdigest() if status == "succeeded" and str(result[0]).strip() else None)
        return result

    def accept_answer(self, answer):
        if self.delegated:
            return True  # Child's own structured-result validator remains authoritative.
        binding = self.context.get("_mybot_work_task")
        if binding:
            task = next((item for item in self.controller.snapshot().get("tasks", []) if item["task_id"] == binding["task_id"]), {})
            if task.get("kind") not in {"respond", "report", "control"}:
                fingerprint = hashlib.sha256(answer.encode()).hexdigest()
                rejected = self.context.setdefault("_mybot_rejected_answers", {})
                rejected[fingerprint] = rejected.get(fingerprint, 0) + 1
                if rejected[fingerprint] >= 3:
                    self.context["_mybot_turn_stop_reason"] = "同一未验收答案重复，停止无进展请求并保留未解决任务"
                return False
            body = public_answer_body(answer, report=task.get("kind") == "report")
            if body is None:
                if task.get("kind") == "report":
                    self.context["_mybot_turn_public_cleanup_needed"] = True
                return False
            self.public_answer = body
            self.controller.finish_task(binding, {"status": "completed"}, context=self.context, answer=body)
            self._binding = None
            self.context.pop("_mybot_work_task", None)
        snapshot = self.controller.snapshot()
        tasks = snapshot.get("tasks", [])
        return bool(tasks) and all(task.get("status") in {"completed", "not_applicable"} for task in tasks if task.get("required", True))

    async def prefetch_reads(self, calls, handler, *, cancelled):
        """Only an all-read, fully schema-valid independent batch may overlap.

        No write/read mixed batches, context tools, shared control tools or
        repeated signatures are speculated. Actual handler still reauthorizes.
        """
        from .agent_tool_registry import TOOL_REGISTRY
        if len(calls) < 2:
            return {}
        signatures = [(call["function"]["name"], _json(call["_args"])) for call in calls]
        if len(signatures) != len(set(signatures)):
            return {}
        for call in calls:
            name = call["function"]["name"]
            spec = TOOL_REGISTRY.get(name)
            # Registry metadata, not prefixes or model self-classification.
            if spec is None or spec.access != "read" or spec.credential_scope is not None:
                return {}
            # Stateful internal dispatch/archives are never read batches.
            if name.startswith(("research_", "read_run_", "read_child_")):
                return {}
            self.preflight(name, call["_args"], self.context)
        semaphore = asyncio.Semaphore(self.budget.limits.parallel_reads)
        self.prefetch_durations = {}
        async def one(call):
            async with semaphore:
                if cancelled():
                    return ("工具未执行：工作回合已取消", None)
                child_context = dict(self.context)
                child_context["_mybot_tool_call_id"] = call["id"]
                child_context["_mybot_action_id"] = call.get("_turn_action_id") or "tool-" + uuid.uuid4().hex
                started = time.monotonic()
                try:
                    return await asyncio.wait_for(handler(call["function"]["name"], call["_args"], child_context),
                                                  timeout=max(.001, self.budget.remaining_seconds()))
                except asyncio.TimeoutError:
                    return ("工具执行失败: 只读工具超时，其他成功回执仍保留", None)
                finally:
                    self.prefetch_durations[(call["function"]["name"], _json(call["_args"]))] = max(0, (time.monotonic() - started) * 1000)
        results = await asyncio.gather(*(one(call) for call in calls))
        return {signature: result for signature, result in zip(signatures, results)}


def turn_executor(context):
    if not isinstance(context, dict) or context.get("_mybot_work_turn") is None:
        return None
    return TurnExecutor(context)


def validate_restored_artifacts(payload, context):
    """Revalidate complete private artifacts, not model-authored resume claims."""
    ledger = payload.get("_mybot_research_evidence_state")
    if ledger is not None:
        owner = {key: context.get(key) for key in ("user_id", "bot_id", "run_id")}
        if not isinstance(ledger, dict) or ledger.get("schema_version") != 1 or ledger.get("owner") != owner:
            raise TurnExecutionDenied("checkpoint evidence identity/schema mismatch")
        records = ledger.get("records")
        if not isinstance(records, list):
            raise TurnExecutionDenied("checkpoint evidence records missing")
        for row in records:
            if not isinstance(row, dict) or not isinstance(row.get("result"), str) or not isinstance(row.get("arguments"), str):
                raise TurnExecutionDenied("checkpoint receipt is incomplete")
            result_hash = hashlib.sha256(row["result"].encode()).hexdigest()
            arguments_hash = hashlib.sha256(row["arguments"].encode()).hexdigest()
            identity = json.dumps([owner, row.get("tool"), row["arguments"], result_hash], sort_keys=True, ensure_ascii=False)
            identifier = "ev-" + hashlib.sha256(identity.encode()).hexdigest()[:24]
            if row.get("result_hash") != result_hash or row.get("arguments_hash") != arguments_hash or row.get("id") != identifier:
                raise TurnExecutionDenied("checkpoint receipt hash mismatch")
    holder = payload.get("_mybot_research_findings_state") or {}
    if holder.get("record"):
        from .research_evidence import validate_findings_provenance
        from .research_findings import validate_research_findings

        checked = validate_research_findings(holder["record"])
        provenance = validate_findings_provenance(holder["record"], ledger)
        if not checked.get("ok") or checked.get("content_hash") != holder.get("content_hash") or not provenance.get("ok"):
            raise TurnExecutionDenied("checkpoint findings provenance mismatch")
        holder["provenance"] = provenance
    models = payload.get("_research_models", [])
    if models:
        from .research_model import evaluate_research_model
        if not isinstance(models, list) or len(models) > 10:
            raise TurnExecutionDenied("checkpoint model registry mismatch")
        for model in models:
            if not isinstance(model, dict) or evaluate_research_model(model.get("spec")).get("state_snapshot") != model:
                raise TurnExecutionDenied("checkpoint model cannot be reproduced")


def restore_candidate_artifacts(payload, context):
    """Reuse only explicit historical financial receipts, never fresh quotes.

    Hash checks establish actual prior reads, not truth or current freshness.
    Unknown dates, web/news/quotes and old findings stay private candidates.
    """
    validate_restored_artifacts(payload, context)
    from .agent_tool_registry import TOOL_REGISTRY
    cutoff = str((context.get("_mybot_research_spec") or {}).get("as_of") or "")[:10]
    try:
        date.fromisoformat(cutoff)
    except ValueError:
        cutoff = ""
    candidates = payload.get("_mybot_research_evidence_state") or {}
    kept, rejected = [], 0
    for row in candidates.get("records", []):
        name = row["tool"]
        spec = TOOL_REGISTRY.get(name)
        historical = False
        try:
            args = json.loads(row["arguments"])
            result = json.loads(row["result"])
            hint = name + " " + _json(args)
            as_of = str(result.get("as_of") or result.get("data_as_of") or "")[:10]
            period = result.get("period") or result.get("report_period") or args.get("period") or args.get("end_date")
            date.fromisoformat(as_of)
            historical = bool(cutoff and as_of <= cutoff and period and spec is not None and spec.access == "read"
                and re.search(r"income|financial|balancesheet|balance.sheet|cashflow|cash.flow|fina_indicator|historical|财报|财务|年报|季报", hint, re.I)
                and not re.search(r"quote|realtime|news|search|web_|tick|intraday|price|calendar|agim_", hint, re.I))
        except (TypeError, ValueError, AttributeError):
            historical = False
        if historical:
            kept.append(deepcopy(row))
        else:
            rejected += 1
    if candidates:
        ledger = context.setdefault("_mybot_research_evidence_state", {**deepcopy(candidates), "records": [], "stored_bytes": 0})
        if ledger.get("owner") != candidates.get("owner"):
            raise TurnExecutionDenied("candidate evidence owner mismatch")
        present = {row["id"] for row in ledger["records"]}
        for row in kept:
            if row["id"] not in present:
                ledger["records"].append(row)
                ledger["stored_bytes"] += len(row["arguments"].encode()) + len(row["result"].encode())
    models = [deepcopy(model) for model in payload.get("_research_models", []) if cutoff and str((model.get("spec") or {}).get("as_of") or "")[:10] <= cutoff]
    if models:
        existing = context.setdefault("_research_models", [])
        hashes = {model.get("inputs_hash") for model in existing}
        existing.extend(model for model in models if model["inputs_hash"] not in hashes)
    context["_mybot_artifact_candidates"] = payload
    context["_mybot_artifact_reuse"] = {"historical_receipts_reused": len(kept), "models_recomputed": len(models), "must_refetch_receipts": rejected,
                                      "freshness": "historical_as_of_only_not_current_quotes", "source_plan_version": (payload.get("_mybot_artifact_origin") or {}).get("source_plan_version")}
