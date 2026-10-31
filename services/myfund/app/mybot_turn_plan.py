"""Pure plan validation: immutable definitions, stable revisions and a DAG."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

TASK_KINDS = frozenset({"respond", "evidence", "research", "calculate", "verify", "report", "approval", "control"})
TASK_STATUSES = frozenset({"pending", "in_progress", "completed", "blocked", "waiting_user", "failed", "not_applicable", "cancelled"})
_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,95}$")


class PlanError(ValueError):
    code = "invalid_turn_plan"


def canonical_json(value: Any, maximum=1_000_000) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    if len(raw.encode("utf-8")) > maximum:
        raise PlanError("内容超过完整存储上限，不能静默截断")
    return raw


def _strings(value, name, *, empty=False, limit=100):
    if not isinstance(value, list) or len(value) > limit or (not empty and not value):
        raise PlanError(f"{name} 需要非空、有界字符串列表")
    if any(not isinstance(item, str) or not item.strip() or len(item) > 4000 for item in value):
        raise PlanError(f"{name} 包含无效字符串")
    return list(dict.fromkeys(item.strip() for item in value))


def bootstrap_plan(text: str, origin="message") -> dict:
    # Display summary is not a truncated execution prompt. The complete request
    # remains the owned input/run; the controller never substitutes this label.
    goal = str(text or "").strip()
    display = goal if len(goal) <= 2000 else "响应本轮完整用户请求（原文保存在回合输入中，不以此摘要替代）"
    return validate_plan({
        "schema_version": 1, "goal": display or "处理本轮控制输入",
        "must_answer": ["user_request"], "input_ids": ["initial"],
        "tasks": [{"task_id": "respond", "title": "理解本轮目标、完成必要核验并回应", "kind": "respond",
                   "question_ids": ["user_request"], "depends_on": [], "required": True,
                   "acceptance": ["直接回应本轮用户目标", "无法核验的内容保留明确缺口，不冒充完成"]}],
    })


def validate_plan(proposal: dict, previous: dict | None = None) -> dict:
    if not isinstance(proposal, dict):
        raise PlanError("计划必须是对象")
    forbidden = {"user_id", "bot_id", "run_id", "execution_owner", "fencing_token", "budget", "tool_scope", "permissions", "outcome"}
    if forbidden.intersection(proposal):
        raise PlanError("计划不得选择身份、权限、预算或最终状态")
    goal = proposal.get("goal")
    if not isinstance(goal, str) or not goal.strip() or len(goal) > 20_000:
        raise PlanError("goal 需要明确且有界的目标")
    must = _strings(proposal.get("must_answer"), "must_answer")
    if previous and not set(previous["must_answer"]).issubset(must):
        raise PlanError("原始必答问题不能被计划修订删除")
    tasks = proposal.get("tasks")
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 64:
        raise PlanError("计划需要1到64个实际任务，不使用长度衡量深度")
    old = {task["task_id"]: task for task in (previous or {}).get("tasks", [])}
    normalized, seen = [], set()
    for item in tasks:
        if not isinstance(item, dict) or forbidden.intersection(item):
            raise PlanError("任务不能携带权限或身份")
        task_id = item.get("task_id")
        if not isinstance(task_id, str) or not _IDENTIFIER.fullmatch(task_id) or task_id in seen:
            raise PlanError("task_id 必须稳定、唯一且符合标识格式")
        seen.add(task_id)
        if item.get("status", "pending") != "pending":
            raise PlanError("计划提案不能自行声称任务已完成；请提交验收申请")
        kind = str(item.get("kind") or "research")
        title = item.get("title")
        if kind not in TASK_KINDS or not isinstance(title, str) or not title.strip() or len(title) > 500:
            raise PlanError("任务类型或标题无效")
        questions = _strings(item.get("question_ids"), "question_ids")
        if not set(questions).issubset(must):
            raise PlanError("任务必须绑定本轮已声明问题或必要前置问题")
        dependencies = _strings(item.get("depends_on", []), "depends_on", empty=True)
        required = item.get("required", True)
        if type(required) is not bool:
            raise PlanError("required 必须为布尔值")
        result = {"task_id": task_id, "title": title.strip(), "kind": kind, "question_ids": questions,
                  "depends_on": dependencies, "required": required,
                  "acceptance": _strings(item.get("acceptance"), "acceptance", limit=20)}
        if item.get("supersedes_task_id"):
            replaced = str(item["supersedes_task_id"])
            if replaced not in old and (old.get(task_id) or {}).get("supersedes_task_id") != replaced:
                raise PlanError("supersedes_task_id 不存在于前版")
            result["supersedes_task_id"] = replaced
        prior = old.get(task_id)
        prior_def = {key: value for key, value in (prior or {}).items() if key != "task_revision"}
        result["task_revision"] = int(prior.get("task_revision", 1)) + int(prior_def != result) if prior else 1
        normalized.append(result)
    graph = {task["task_id"]: task["depends_on"] for task in normalized}
    if any(dep not in graph or dep == key for key, deps in graph.items() for dep in deps):
        raise PlanError("依赖缺失或自依赖")
    visited, active = set(), set()
    def visit(key):
        if key in active:
            raise PlanError("任务依赖不能有环")
        if key in visited:
            return
        active.add(key)
        for dep in graph[key]:
            visit(dep)
        active.remove(key)
        visited.add(key)
    for key in graph:
        visit(key)
    covered = {q for task in normalized if task["required"] for q in task["question_ids"]}
    if not set(must).issubset(covered):
        raise PlanError("所有必答项必须有必需任务承接")
    reports = [task for task in normalized if task["kind"] == "report"]
    if len(reports) > 1 or (reports and (not reports[0]["required"] or not set(must).issubset(reports[0]["question_ids"]))):
        raise PlanError("最多一份必需总报告，且必须覆盖全部必答问题")
    replaced = {task.get("supersedes_task_id") for task in normalized}
    if any(task["required"] and key not in seen and key not in replaced for key, task in old.items()):
        raise PlanError("不得静默删除必需任务；替换须显式声明 supersedes_task_id")
    result = {"schema_version": 1, "goal": goal.strip(), "must_answer": must,
              "input_ids": _strings(proposal.get("input_ids", ["initial"]), "input_ids"), "tasks": normalized}
    canonical_json(result, 250_000)
    return result


def plan_hash(plan):
    return hashlib.sha256(canonical_json(plan).encode()).hexdigest()


def ready_tasks(snapshot: dict, limit=1) -> list[dict]:
    tasks = snapshot.get("tasks") or []
    states = {task["task_id"]: task["status"] for task in tasks}
    return [task for task in tasks if task["status"] == "pending" and all(states.get(dep) == "completed" for dep in task["depends_on"])][:max(0, int(limit))]
