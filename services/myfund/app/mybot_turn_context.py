"""Trusted per-worker turn binding; no global user or model-controlled owner."""
from __future__ import annotations

from contextvars import ContextVar, Token
import hashlib
from typing import Any

_CURRENT = ContextVar("mybot_work_turn_controller", default=None)


def work_turn_enabled(bot_id: int) -> bool:
    from . import config

    if not config.MYBOT_WORK_TURN_ENABLED:
        return False
    configured = str(config.MYBOT_WORK_TURN_BOT_IDS or "").strip()
    if not configured:
        return True
    allowed = {int(value.strip()) for value in configured.split(",") if value.strip().isdigit() and int(value.strip()) > 0}
    return int(bot_id) in allowed


def bind_turn_controller(controller, *, user_id: int, bot_id: int, run_id: int) -> Token:
    return _CURRENT.set((int(user_id), int(bot_id), int(run_id), controller))


def reset_turn_controller(token: Token) -> None:
    _CURRENT.reset(token)


def current_turn_controller():
    bound = _CURRENT.get()
    return bound[3] if bound is not None else None


def attach_turn_context(context: dict[str, Any]):
    bound = _CURRENT.get()
    if bound is None:
        return None
    actual = tuple(int(context.get(key) or 0) for key in ("user_id", "bot_id", "run_id"))
    if actual != bound[:3] or context.get("surface") != "mybot_local":
        raise PermissionError("工作回合上下文与当前执行身份不一致")
    from . import config
    from .mybot_turn_budget import ensure_turn_budget

    context["_mybot_work_turn"] = bound[3]
    context["_mybot_turn_started_at"] = getattr(bound[3], "information_time", "")
    context["_skip_todo_plan"] = True
    context["_mybot_turn_limits"] = {
        "active_seconds": config.MYBOT_WORK_TURN_ACTIVE_SECONDS,
        "final_seconds": config.MYBOT_WORK_TURN_FINAL_SECONDS,
        "input_tokens": config.MYBOT_WORK_TURN_INPUT_TOKENS,
        "output_tokens": config.MYBOT_WORK_TURN_OUTPUT_TOKENS,
        "model_steps": config.MYBOT_WORK_TURN_MODEL_STEPS,
        "api_attempts": config.MYBOT_WORK_TURN_API_ATTEMPTS,
        "tool_calls": config.MYBOT_WORK_TURN_TOOL_CALLS,
        "parallel_reads": config.MYBOT_WORK_TURN_PARALLEL_READS,
        "expires_seconds": config.MYBOT_WORK_TURN_EXPIRES_SECONDS,
        "final_input_tokens": 32000,
        "final_output_tokens": 12000,
    }
    ensure_turn_budget(context)
    return bound[3]


def seed_research_questions(context, questions):
    """Bind server-derived research questions, without a second planner call."""
    controller = context.get("_mybot_work_turn")
    if controller is None:
        return
    mapping = {"research_q_" + hashlib.sha256(str(q).encode()).hexdigest()[:16]: str(q) for q in questions}
    context["_mybot_turn_questions"] = mapping
    snapshot = controller.snapshot()
    missing = [key for key in mapping if key not in snapshot["must_answer"]]
    if not missing:
        return
    proposal = {key: snapshot[key] for key in ("schema_version", "goal", "must_answer", "input_ids")}
    proposal["must_answer"] = [*snapshot["must_answer"], *missing]
    fields = {"task_id", "title", "kind", "question_ids", "depends_on", "required", "acceptance", "supersedes_task_id"}
    proposal["tasks"] = [{key: value for key, value in task.items() if key in fields} for task in snapshot["tasks"]]
    for task in proposal["tasks"]:
        if task["kind"] in {"respond", "report"} and task["required"]:
            task["question_ids"] = list(dict.fromkeys([*task["question_ids"], *missing]))
            task["acceptance"] = [*task["acceptance"], *[f"必答 {key}: {mapping[key]}" for key in missing]]
    controller.revise_plan(proposal, expected_plan_version=snapshot["plan_version"],
                           goal_revision=snapshot["goal_revision"], reason="server_research_questions")
