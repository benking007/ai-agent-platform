"""Micro research run state machine and failure taxonomy.

Database statuses stay as they are (``queued`` … ``published``); this module is
the single authority for which transitions are legal and how a stored run is
presented as a product phase:

    drafting → generating → validating → candidate → draft_saved → published
    failure:  failed_retryable | failed_terminal   (plus stopped / discarded)

``generating`` and ``validating`` carry ``interrupted`` when a checkpointed
session lost its worker and can be resumed by the owner.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from fastapi import HTTPException

RUN_STATUSES = ("queued", "running", "passed", "failed", "stopped", "discarded", "saved", "published")
ACTIVE_STATUSES = frozenset({"queued", "running"})
TERMINAL_STATUSES = frozenset({"failed", "stopped", "discarded", "published"})

# Self-transitions are always allowed (lease renewals, progress updates). A
# published run's version may be republished on rollback without a status
# change, so ``published`` has no exits.
TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "failed", "stopped"}),
    "running": frozenset({"passed", "failed", "stopped"}),
    "passed": frozenset({"saved", "discarded"}),
    "saved": frozenset({"published"}),
    "failed": frozenset(),
    "stopped": frozenset(),
    "discarded": frozenset(),
    "published": frozenset(),
}

PHASES = ("drafting", "generating", "validating", "candidate", "draft_saved", "published",
          "failed_retryable", "failed_terminal", "stopped", "discarded")

# Worker progress stages that belong to the validation half of a run.
VALIDATION_STAGES = frozenset({"testing", "business_acceptance", "vision_review", "edit_summary"})


class InvalidRunTransition(HTTPException):
    def __init__(self, current: str, target: str):
        super().__init__(409, "生成记录状态已变化，请刷新后重试")
        self.current = current
        self.target = target


def can_transition(current: str, target: str) -> bool:
    if current not in TRANSITIONS or target not in TRANSITIONS:
        return False
    return current == target or target in TRANSITIONS[current]


def assert_transition(current: str, target: str) -> None:
    if not can_transition(current, target):
        raise InvalidRunTransition(current, target)


@dataclass(frozen=True)
class FailureInfo:
    code: str
    retryable: bool
    # What the owner can do next: retry the same request, resume the same
    # run, change the request, top up points, or ask an administrator.
    action: str
    category: str

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "retryable": self.retryable, "action": self.action, "category": self.category}


def _failure(code: str, retryable: bool, action: str, category: str) -> tuple[str, FailureInfo]:
    return code, FailureInfo(code, retryable, action, category)


FAILURES: dict[str, FailureInfo] = dict([
    # Infrastructure: nothing about the request is wrong; the same request may pass later.
    _failure("browser_unavailable", True, "retry", "infrastructure"),
    _failure("browser_pool_exhausted", True, "retry", "infrastructure"),
    _failure("audit_unavailable", True, "retry", "infrastructure"),
    _failure("model_usage_unavailable", True, "retry", "infrastructure"),
    _failure("generation_interrupted", True, "retry", "infrastructure"),
    _failure("service_restarting", True, "retry", "infrastructure"),
    _failure("visual_review_unverified", True, "retry", "infrastructure"),
    # The request outgrew its budget or the model went in circles; narrowing it helps.
    _failure("generation_timeout", True, "edit_request", "budget"),
    _failure("token_budget_exceeded", True, "edit_request", "budget"),
    _failure("generation_budget_exceeded", True, "edit_request", "budget"),
    _failure("tool_budget_exceeded", True, "edit_request", "budget"),
    _failure("context_budget_exceeded", True, "edit_request", "budget"),
    _failure("coding_session_capacity_exceeded", True, "edit_request", "budget"),
    _failure("self_test_failed", True, "edit_request", "quality"),
    _failure("generation_no_progress", True, "edit_request", "quality"),
    _failure("generation_failed", True, "edit_request", "quality"),
    # Retrying the same request cannot succeed without an outside change.
    _failure("insufficient_points", False, "recharge", "account"),
    _failure("coding_model_unavailable", False, "contact_admin", "configuration"),
    _failure("release_storage_full", False, "new_app", "account"),
    _failure("no_changes", False, "edit_request", "quality"),
    _failure("generation_stopped", False, "edit_request", "user"),
])

UNKNOWN_FAILURE = FailureInfo("generation_failed", True, "edit_request", "quality")


def classify_failure(code: Any) -> FailureInfo:
    return FAILURES.get(str(code or ""), UNKNOWN_FAILURE)


def failure_code(code: Any) -> str:
    """Return a code safe to persist and show; free text collapses to generation_failed."""
    return classify_failure(code).code


def _latest_stage(progress: Any) -> str:
    if not isinstance(progress, list):
        return ""
    for entry in reversed(progress):
        if isinstance(entry, Mapping) and isinstance(entry.get("stage"), str):
            return entry["stage"]
    return ""


def run_phase(run: Mapping[str, Any]) -> dict[str, Any]:
    """Project one serialized run onto the product state machine."""
    status = str(run.get("status") or "")
    stage = _latest_stage(run.get("progress"))
    result: dict[str, Any] = {"phase": "generating", "stage": stage or "queued",
                              "terminal": status in TERMINAL_STATUSES, "interrupted": False}
    if status in ACTIVE_STATUSES:
        result["phase"] = "validating" if stage in VALIDATION_STAGES else "generating"
        recovery = run.get("recovery")
        if isinstance(recovery, Mapping) and recovery.get("resumable") is True:
            result["interrupted"] = True
            result["action"] = "resume"
        return result
    if status == "passed":
        result["phase"] = "candidate"
    elif status == "saved":
        result["phase"] = "draft_saved"
    elif status == "published":
        result["phase"] = "published"
    elif status in {"stopped", "discarded"}:
        result["phase"] = status
    else:
        failure = classify_failure(run.get("error"))
        result["phase"] = "failed_retryable" if failure.retryable else "failed_terminal"
        result["failure"] = failure.as_dict()
        result["action"] = failure.action
    return result


def app_phase(latest_version: int, published_version: int, latest_run: Mapping[str, Any] | None) -> str:
    """The app card shows the newest thing the owner has to act on."""
    run = run_phase(latest_run) if latest_run else None
    if run and run["phase"] in {"generating", "validating", "candidate"}:
        return run["phase"]
    if latest_version > 0:
        return "published" if published_version == latest_version else "draft_saved"
    if run and run["phase"] in {"failed_retryable", "failed_terminal", "stopped"}:
        return run["phase"]
    return "drafting"
