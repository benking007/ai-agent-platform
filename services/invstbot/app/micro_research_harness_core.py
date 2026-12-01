"""DeepSeek harness core for a micro-research coding run.

The loop is the one on the harness design: plan, tools, check, revise the
same draft after a failure, then seal an artifact. ``generate_app`` and the
native microapp tools both call this module for those decisions. It is not a
second product generator, and it does not start the dsh Web UI or a Node
runtime.

Routes, the app library, billing, browser gates and the two-file package stay
where they are. This module does not decide whether a gap is covered.
"""
from __future__ import annotations

PHASES = ("plan", "tools", "check", "revise", "artifact")
PIPELINE = ("pre_execute", "execute", "post_execute")

# Profile invstbot-microapp, the patch on top of a dsh-base shaped loop.
# Schedule, plugin install, teams and a private-network fetch stay out.
# Public reads stay on the platform bridge, which already refuses private hosts.
PROFILE = {
    "name": "invstbot-microapp",
    "base": "dsh-base",
    "workspace": "run-directory",
    "publish": "two-file-package",
    "gates": "server",
    "denied": ("schedule", "plugin_manager", "plugin_market", "agent_teams", "ralph", "private_web_fetch"),
}

CHECK_TOOLS = frozenset({"invstbot_test", "invstbot_visual_qa", "invstbot_business_acceptance"})
SEAL_TOOL = "invstbot_micro_candidate"
REVISE_TOOL = "invstbot_revise_acceptance"
LEGACY_CODING_TOOLS = frozenset({
    "invstbot_write_file", "invstbot_edit_file", "invstbot_test", "invstbot_visual_qa",
    "invstbot_bash", "invstbot_business_acceptance", REVISE_TOOL, SEAL_TOOL,
})

_DENIED_PREFIXES = ("schedule_", "plugin_")
_DENIED_EXACT = frozenset({"agent_teams", "ralph", "private_web_fetch", "web_fetch"})
# These refusals mean the model has not reached the step yet. They are not a
# repeated obligation, and a handful of them must not end a new run.
PLAN_GATE_ERRORS = frozenset({
    "submit_structured_requirements_before_coding",
    "submit_structured_requirements_and_wait_before_coding",
    "read_saved_files_and_wait_for_results_before_planning",
    "submit_edit_plan_and_wait_for_acceptance_before_editing",
    "inspect_saved_files_and_history_before_planning",
    "accepted_plan_and_prior_read_required_before_edit",
    "edit_plan_requires_saved_base",
})

TURN_WITHOUT_TOOLS = (
    "这一轮没有调用工具。服务器不会因此跑页面、视觉或业务验收，也不会记一次修复。"
    "请调用 invstbot_test、invstbot_visual_qa、invstbot_business_acceptance；"
    "覆盖不足时用 invstbot_revise_acceptance 补用例（不计入修复）；"
    "三项都通过后再调用 invstbot_micro_candidate 封存。"
)

STRUCTURAL_ACCEPTANCE_FEEDBACK = (
    "业务验收仍是未验证，而且是同一组缺口。请补上场景专属断言："
    "空数据、缺字段、上游失败各自要有自己的提示；"
    "慢请求必须在初始阶段断言加载状态。"
    "只改样式不算修复。\n"
)

SEAL_RECOVERY_ADVICE = "相同产物已连续验收失败，请改变修复思路：先读取失败涉及的代码与数据契约，避免原样重复提交。\n"


def allow_model_tool(name: str) -> bool:
    """Tools the microapp profile is willing to show the model."""
    if not isinstance(name, str) or not name:
        return False
    if name in _DENIED_EXACT or name.startswith(_DENIED_PREFIXES):
        return False
    return True


def filter_model_tools(tools: list) -> list:
    kept = []
    for tool in tools:
        name = tool.get("name") if isinstance(tool, dict) and "name" in tool else None
        if name is None and isinstance(tool, dict):
            function = tool.get("function")
            if isinstance(function, dict):
                name = function.get("name")
        if allow_model_tool(str(name or "")):
            kept.append(tool)
    return kept


def _result_reason(result) -> str:
    if not isinstance(result, dict):
        return ""
    reason = result.get("policy_reason") or result.get("error") or ""
    return reason if isinstance(reason, str) else ""


_DISPLAY_TOOL_ERROR = "操作未通过微投研安全检查"


def stable_tool_error(result) -> str:
    """Identity of a tool failure is its stable code, not a display sentence.

    The in-process workspace reports one Chinese sentence for every policy
    refusal. Counting that sentence would merge different ``policy_reason``
    values into a single streak. Both transports pass this code to the ledger.
    """
    if not isinstance(result, dict):
        return ""
    reason = result.get("policy_reason")
    if isinstance(reason, str) and reason:
        return reason
    error = result.get("error")
    if isinstance(error, str) and error and error != _DISPLAY_TOOL_ERROR:
        return error
    return ""


def silent_model_step(stop_reason) -> bool:
    """The model ended this step without calling a tool.

    That is not a failed generation. The in-process loop appends
    ``TURN_WITHOUT_TOOLS`` and continues; the native runtime is requeued with
    the same sentence. A seal failure after a page already validates is a
    different stop and is not this case.
    """
    return stop_reason == "model_stopped"


def skips_progress_streak(result) -> bool:
    """Plan gates and checks before a valid package are not a repeated obligation.

    A new run may call write or test several times while it is still assembling
    the two files. That is not the same obligation failing again. A repeated
    tool error, or the same check on a package that already validates, still counts.
    """
    if not isinstance(result, dict):
        return False
    if result.get("stage") == "contract":
        return True
    return _result_reason(result) in PLAN_GATE_ERRORS


def check_identity(name: str, result: dict, fingerprint: str | None):
    from .micro_research_recovery import obligation_identity
    if name == "invstbot_test":
        return obligation_identity(slot="policy", fingerprint=fingerprint, test_errors=result.get("errors"))
    if name == "invstbot_visual_qa":
        return obligation_identity(slot="policy", fingerprint=fingerprint, visual_errors=result.get("errors"))
    return obligation_identity(slot="acceptance", fingerprint=fingerprint,
                               business_errors=result.get("errors"), unverified=result.get("unverified"))


def apply_check(ledger, name: str, result: dict, fingerprint: str | None):
    """Record one check. Raises ``generation_no_progress`` from the ledger.

    Both transports clear a streak only when ``ok`` is exactly true. A missing
    or non-boolean ``ok`` keeps the repeated obligation.
    """
    identity = check_identity(name, result if isinstance(result, dict) else {}, fingerprint)
    advice = None
    if not isinstance(result, dict) or skips_progress_streak(result):
        return identity, advice
    success = result.get("ok") is True
    if success:
        ledger.observe({**identity, "present": False, "failure": {}})
    elif identity["present"]:
        advice = ledger.observe(identity)
    return identity, advice


def apply_tool_failure(ledger, name: str, error):
    from .micro_research_recovery import obligation_identity
    if error in PLAN_GATE_ERRORS:
        return {"slot": "tool", "present": False, "failure": {}, "stop_at": 5}, None
    identity = obligation_identity(slot="tool", tool=name, error=error)
    return identity, ledger.observe(identity)


def _report_ok(report) -> bool:
    return isinstance(report, dict) and report.get("ok") is True


def _report_errors(report, missing):
    if not isinstance(report, dict):
        return missing
    return report.get("errors")


def seal_contracts(fingerprint: str, test, visual, business, *, missing_page_errors: bool = False):
    """Page/visual policy and the acceptance contract for one seal attempt."""
    from .micro_research_recovery import obligation_identity
    missing = ["not_run"] if missing_page_errors else None
    policy = obligation_identity(slot="policy", fingerprint=fingerprint,
                                 test_errors=_report_errors(test, missing),
                                 visual_errors=_report_errors(visual, missing))
    acceptance = obligation_identity(
        slot="acceptance", fingerprint=fingerprint,
        business_errors=_report_errors(business, None),
        unverified=business.get("unverified") if isinstance(business, dict) else None)
    slots = []
    if not (_report_ok(test) and _report_ok(visual)):
        slots.append("policy")
    if not _report_ok(business):
        slots.append("acceptance")
    if not slots:
        slots.append("policy")
    return policy, acceptance, slots


def apply_seal_failure(ledger, policy: dict, acceptance: dict, slots: list, *,
                       skip_slots=(), max_repairs: int | None = None, fold_no_progress: bool = False):
    """Count an explicit seal failure. Coverage edits do not call this.

    Both transports pass slots already counted in this model step as
    ``skip_slots``, and both fold a no-progress stop into ``self_test_failed``
    once the repair cap is spent. A gap that is not yet over the cap still
    stops as ``generation_no_progress``.
    """
    ledger.note_seal_failure(slots)
    recovery = None
    for identity in (policy, acceptance):
        if identity["slot"] in skip_slots or not identity["present"]:
            continue
        try:
            recovery = ledger.observe(identity, count_repeat=False) or recovery
        except RuntimeError as exc:
            if str(exc) != "generation_no_progress":
                raise
            if fold_no_progress and max_repairs is not None and ledger.exceeded(max_repairs):
                raise RuntimeError("self_test_failed") from None
            raise
    if fold_no_progress and max_repairs is not None and ledger.exceeded(max_repairs):
        raise RuntimeError("self_test_failed")
    return recovery


def revise_advice(acceptance: dict, recovery) -> str:
    if acceptance.get("present") and acceptance.get("stop_at") == 2:
        return STRUCTURAL_ACCEPTANCE_FEEDBACK
    if recovery:
        return SEAL_RECOVERY_ADVICE
    return ""


def legacy_plan_refusal(name: str, *, requirements_planned: bool, continuing: bool,
                        inspected: bool, plan_accepted: bool) -> dict | None:
    """Plan gate for the in-process loop. A refusal is not a repair."""
    if not requirements_planned and name in LEGACY_CODING_TOOLS:
        return {"ok": False, "error": "submit_structured_requirements_before_coding"}
    if continuing and name == "invstbot_plan_edit" and not inspected:
        return {"ok": False, "error": "read_saved_files_and_wait_for_results_before_planning"}
    if continuing and name == "invstbot_edit_file" and not plan_accepted:
        return {"ok": False, "error": "submit_edit_plan_and_wait_for_acceptance_before_editing"}
    return None


def native_plan_error(name: str, *, requirements_ready: bool, coding: bool) -> str | None:
    """Plan gate for a native tool call. Same refusal as the in-process loop.

    The caller still withholds coding until a later model step. The refusal
    code itself is the legacy sentence, so the two transports skip the same
    obligation.
    """
    if coding and not requirements_ready:
        return "submit_structured_requirements_before_coding"
    return None


class HarnessTurn:
    """One model turn inside the microapp profile.

    Opening the turn does not run a check. Silence stays on the tool phase.
    A seal request moves to the artifact phase; a failed seal moves to revise.
    """

    def __init__(self, ledger):
        self.ledger = ledger
        self.phase = "plan"
        self.observed_slots: set[str] = set()
        self.needs_recovery = False
        self.seal_requested = False

    def open(self) -> None:
        self.ledger.begin_turn()
        self.phase = "plan"
        self.observed_slots = set()
        self.needs_recovery = False
        self.seal_requested = False

    def pre_execute(self, name: str) -> str:
        if name in {"invstbot_plan_requirements", "invstbot_plan_edit"}:
            self.phase = "plan"
        elif name in CHECK_TOOLS:
            self.phase = "check"
        elif name == REVISE_TOOL:
            self.phase = "revise"
        elif name == SEAL_TOOL:
            self.phase = "artifact"
        else:
            self.phase = "tools"
        return "pre_execute"

    def request_seal(self) -> None:
        self.seal_requested = True
        self.phase = "artifact"

    def record(self, name: str, result, *, fingerprint: str | None, max_repairs: int) -> None:
        """Post-execute. Check failures can stop the run; a revise does not."""
        if not isinstance(result, dict):
            return
        if name in CHECK_TOOLS:
            self.phase = "check"
            if skips_progress_streak(result):
                return
            identity, advice = apply_check(self.ledger, name, result, fingerprint)
            if result.get("ok") is not True and identity["present"]:
                self.observed_slots.add(identity["slot"])
                if advice:
                    self.needs_recovery = True
                if self.ledger.exceeded(max_repairs):
                    raise RuntimeError("self_test_failed")
            return
        if result.get("ok") is False and name != REVISE_TOOL:
            self.phase = "tools"
            if skips_progress_streak(result):
                return
            _identity, advice = apply_tool_failure(self.ledger, name, stable_tool_error(result))
            if advice:
                self.needs_recovery = True

    def close_without_tools(self) -> str:
        self.phase = "tools"
        return TURN_WITHOUT_TOOLS

    def begin_revise(self) -> None:
        self.phase = "revise"
        self.seal_requested = False
