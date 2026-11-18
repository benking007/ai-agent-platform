"""Bounded, private recovery signals for a micro research coding session."""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from collections.abc import Awaitable, Callable
from pathlib import Path

from .llm import LLMError

TRANSIENT_MODEL_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
MAX_TRANSIENT_RETRIES = 2


def bounded_failure_evidence(report: dict) -> dict:
    """Never let an oversized diagnostic roll back a required refund.

    This is for terminal failures only. Successful evidence is validated in
    full and cannot be truncated into a passing report. The accepted plan also
    remains in the private run's prepare metadata.
    """
    encoded = json.dumps(report, ensure_ascii=False, default=str)
    if len(encoded.encode("utf-8")) <= 110 * 1024:
        return report
    summary = {"status": "failed", "evidence_truncated": True,
               "errors": ["failure_evidence_too_large"]}
    for name in ("test", "visual_qa", "business_acceptance"):
        check = report.get(name)
        if isinstance(check, dict):
            summary[name] = {"ok": False, "status": check.get("status", "failed"),
                             "errors": [str(error)[:300] for error in (check.get("errors") or [])[:12]]}
            if name == "business_acceptance":
                summary[name]["unverified"] = [
                    {"id": str(item.get("id", ""))[:80], "reason": str(item.get("reason", ""))[:300]}
                    for item in (check.get("unverified") or [])[:20] if isinstance(item, dict)]
    return summary


def retryable_model_error(error: BaseException) -> bool:
    # Arbitrary exceptions, authentication failures and invalid requests are not
    # repaired by sending the same request again. Never expose provider text.
    return isinstance(error, LLMError) and error.status_code in TRANSIENT_MODEL_STATUSES


async def await_active(operation: Awaitable, is_active: Callable[[], Awaitable[bool]],
                       *, poll_seconds: float = 0.5):
    """Interrupt slow model/browser work after a persisted stop, across workers.

    The database status is the authority; cancelling a local task alone cannot
    fence a worker running in another process. Successful settlement is handled
    separately under the app/account transaction and is never cancelled here.
    """
    task = None
    try:
        if not await is_active():
            raise RuntimeError("generation_stopped")
        task = asyncio.ensure_future(operation)
        while True:
            if not await is_active():
                raise RuntimeError("generation_stopped")
            done, _ = await asyncio.wait({task}, timeout=poll_seconds)
            if done:
                result = await task
                if not await is_active():
                    raise RuntimeError("generation_stopped")
                return result
    finally:
        if task is None:
            if inspect.iscoroutine(operation):
                operation.close()
        else:
            if not task.done():
                task.cancel()
            # Retrieve the terminal exception and close network/browser work.
            await asyncio.gather(task, return_exceptions=True)


STRUCTURAL_ACCEPTANCE = "structural-acceptance"
OBLIGATION_SLOTS = ("tool", "policy", "acceptance")
CONTINUATION_ERRORS = frozenset({"self_test_failed", "generation_no_progress"})
# Engine codes stay on invstbot_microapp_run.error_code. The product column
# only ever receives a FAILURES code, and an unsealed build is not an
# infrastructure interrupt.
ENGINE_PRODUCT_ERRORS = {
    "MICRO_NATIVE_INCOMPLETE": "generation_failed",
    "MICRO_CANDIDATE_INVALID": "self_test_failed",
    "MICRO_CANDIDATE_REQUIRED": "generation_failed",
    "MICRO_CANDIDATE_STALE": "self_test_failed",
    "MICRO_CANDIDATE_INTEGRITY": "self_test_failed",
    "MICRO_ABSOLUTE_EXPIRY": "generation_timeout",
    "MICRO_DOMAIN_REVOKED": "generation_stopped",
    "MICRO_EXECUTION_CLOSED": "generation_failed",
    "MICRO_BASE_CHANGED": "generation_failed",
    "MICRO_BASE_INVALID": "generation_failed",
}


def _error_items(value):
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _stable_codes(value) -> list[str]:
    """Error identity is the code text, not the page that produced it."""
    rows = []
    seen = set()
    for item in _error_items(value):
        code = str(item)[:300]
        if not code or code in seen:
            continue
        seen.add(code)
        rows.append(code)
    rows.sort()
    return rows


def _unverified_gaps(unverified) -> list[dict]:
    """Same id and reason are one gap, whatever order the report listed them."""
    if not isinstance(unverified, list):
        return []
    seen = set()
    rows = []
    for item in unverified:
        if isinstance(item, dict):
            key = (str(item.get("id", ""))[:80], str(item.get("reason", ""))[:300])
        else:
            key = (str(item)[:80], "")
        if key in seen or not key[0]:
            continue
        seen.add(key)
        rows.append({"id": key[0], "reason": key[1]})
    rows.sort(key=lambda row: (row["id"], row["reason"]))
    return rows


def _failure_present(failure) -> bool:
    if not isinstance(failure, dict):
        return bool(failure)
    return any(bool(value) for value in failure.values())


def obligation_identity(*, slot: str, fingerprint: str | None = None, tool: str | None = None,
                        error=None, test_errors=None, visual_errors=None,
                        business_errors=None, unverified=None) -> dict:
    """One failure identity, shared by both generation loops.

    The identity is the obligation: gap id plus reason, or a stable error code.
    ``fingerprint`` only records which file bytes the report was computed
    against. It is not hashed into the identity, so editing the page does not
    make the same obligation look new.

    ``slot`` keeps tool failures, platform page/visual policy, and the model's
    acceptance contract from clearing one another.
    """
    if slot not in OBLIGATION_SLOTS:
        raise ValueError("unknown_obligation_slot")
    gaps = _unverified_gaps(unverified)
    codes = {"test": _stable_codes(test_errors), "visual": _stable_codes(visual_errors),
             "business": _stable_codes(business_errors)}
    if slot == "tool":
        failure = {"tool": str(tool or "")[:80], "error": _stable_codes(error) or ["tool_failed"]}
        stop_at = 5
    elif slot == "policy":
        # The same stable code is one obligation whether test or visual reported it.
        failure = {"errors": sorted(set(codes["test"]) | set(codes["visual"]))}
        stop_at = 5
    else:
        failure = {"business": codes["business"], "unverified": gaps}
        # The same uncovered contract stops on the second sighting. A concrete
        # business error still gets the longer streak, but the code, not the
        # file bytes, is what has to change.
        stop_at = 2 if gaps and not codes["business"] else 5
    return {"slot": slot, "failure": failure, "stop_at": stop_at,
            "present": _failure_present(failure), "report_fingerprint": fingerprint}


def acceptance_stall_key(*, fingerprint: str, test_errors=None, visual_errors=None,
                         business_errors=None, unverified=None) -> dict:
    """Classify one acceptance round onto the policy or acceptance slot.

    Page bytes stay on ``report_fingerprint``. Callers that have both a
    platform-policy failure and an acceptance gap must observe the two slots
    separately; this helper picks the contract that is actually failing.
    """
    policy = obligation_identity(slot="policy", fingerprint=fingerprint, test_errors=test_errors,
                                 visual_errors=visual_errors)
    acceptance = obligation_identity(slot="acceptance", fingerprint=fingerprint,
                                     business_errors=business_errors, unverified=unverified)
    chosen = acceptance if acceptance["present"] or not policy["present"] else policy
    identity = STRUCTURAL_ACCEPTANCE if chosen["slot"] == "acceptance" and chosen["stop_at"] == 2 else chosen["slot"]
    return {"identity": identity, "slot": chosen["slot"], "failure": chosen["failure"],
            "stop_at": chosen["stop_at"], "present": chosen["present"],
            "report_fingerprint": fingerprint}


def product_failure_code(reason, product_error=None, *, cancelled: bool = False) -> str:
    """Map an engine reason onto one FAILURES code for micro_research_run.error."""
    from .micro_research_state import FAILURES, failure_code
    if cancelled:
        return "generation_stopped"
    engine = str(reason or "")
    # An unsealed native build is not an infrastructure retry.
    if engine == "MICRO_NATIVE_INCOMPLETE":
        return "generation_failed"
    if product_error in FAILURES and not (product_error == "generation_interrupted" and engine in ENGINE_PRODUCT_ERRORS):
        return product_error
    mapped = ENGINE_PRODUCT_ERRORS.get(engine)
    if mapped:
        return mapped
    if engine in FAILURES:
        return engine
    if product_error:
        folded = failure_code(product_error)
        if folded in FAILURES and folded != "generation_interrupted":
            return folded
    return "generation_failed"


def workspace_package_files(workspace) -> dict[str, str]:
    """Read whichever of the two artifact files are actually on disk.

    A missing or unreadable file is omitted. Callers must not invent the
    other half, and a symlink is never followed.
    """
    if not isinstance(workspace, (str, Path)) or not str(workspace):
        return {}
    root = Path(workspace)
    try:
        if root.is_symlink() or not root.is_dir():
            return {}
    except OSError:
        return {}
    files: dict[str, str] = {}
    for name in ("index.html", "manifest.json"):
        path = root / name
        try:
            if path.is_symlink() or not path.is_file():
                continue
            files[name] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
    return files


def _acceptance_descriptions(requirements, acceptance_suite) -> dict[str, str]:
    cases = []
    if isinstance(acceptance_suite, dict) and isinstance(acceptance_suite.get("cases"), list):
        cases = acceptance_suite["cases"]
    elif isinstance(requirements, dict) and isinstance(requirements.get("acceptance"), list):
        cases = requirements["acceptance"]
    descriptions = {}
    for case in cases:
        if not isinstance(case, dict):
            continue
        identifier = str(case.get("id", ""))[:80]
        text = case.get("description")
        if identifier and isinstance(text, str) and text.strip() and identifier not in descriptions:
            descriptions[identifier] = text.strip()[:400]
    return descriptions


def _gaps_with_descriptions(unverified, requirements, acceptance_suite) -> list[dict]:
    gaps = _unverified_gaps(unverified)
    descriptions = _acceptance_descriptions(requirements, acceptance_suite)
    for gap in gaps:
        text = descriptions.get(gap["id"])
        if text:
            gap["description"] = text
    return gaps


def continuation_baseline(*, files, report=None, requirements=None, acceptance_suite=None) -> dict | None:
    """Two files plus the gap set, usable as the next create_run baseline.

    This is not a green candidate: ``passed`` is false and nothing here
    satisfies save or publish. A partial pair or a package that fails
    validation is not a draft; the caller must not invent the missing file.
    """
    if not isinstance(files, dict):
        return None
    html, manifest = files.get("index.html"), files.get("manifest.json")
    if not isinstance(html, str) or not isinstance(manifest, str) or not html or not manifest:
        return None
    try:
        from .micro_research_validation import validate_package
        validate_package({"index.html": html, "manifest.json": manifest})
    except (TypeError, ValueError):
        return None
    business = report.get("business_acceptance") if isinstance(report, dict) else None
    if not isinstance(business, dict):
        business = {}
    if requirements is None and isinstance(report, dict) and isinstance(report.get("requirements"), dict):
        requirements = report["requirements"]
    if acceptance_suite is None and isinstance(report, dict):
        suite = report.get("acceptance_suite")
        if not isinstance(suite, dict):
            suite = business.get("suite")
        if isinstance(suite, dict):
            acceptance_suite = suite
    if acceptance_suite is None and isinstance(requirements, dict) and isinstance(requirements.get("acceptance"), list):
        acceptance_suite = {"schema_version": 1, "cases": requirements["acceptance"]}
    seed = {"kind": "failure_baseline", "passed": False,
            "files": {"index.html": html, "manifest.json": manifest},
            "gaps": _gaps_with_descriptions(business.get("unverified"), requirements, acceptance_suite)}
    if isinstance(requirements, dict):
        seed["requirements"] = requirements
    if isinstance(acceptance_suite, dict):
        seed["acceptance_suite"] = acceptance_suite
    return seed


def with_continuation(report, seed) -> dict:
    body = dict(report or {})
    if seed:
        body["continuation"] = seed
        body["status"] = "failed"
    return body


class NoProgressGuard:
    """Count one obligation streak. The page fingerprint is not part of the key."""

    def __init__(self, *, key=None, repeats: int = 0):
        self._key = key
        self._repeats = int(repeats or 0)

    def export(self) -> dict:
        return {"key": self._key, "repeats": self._repeats}

    def observe(self, *, fingerprint: str = "", operation: str, failure, stop_at: int = 5) -> str | None:
        # ``fingerprint`` records the file the caller was looking at. The same
        # obligation on a new file keeps this streak.
        del fingerprint
        if not failure:
            self._key = None
            self._repeats = 0
            return None
        encoded = json.dumps([operation, failure], ensure_ascii=False,
                             sort_keys=True, default=str, separators=(",", ":"))
        key = hashlib.sha256(encoded.encode()).hexdigest()
        self._repeats = self._repeats + 1 if key == self._key else 1
        self._key = key
        if self._repeats >= stop_at:
            raise RuntimeError("generation_no_progress")
        return "change_approach" if self._repeats >= 3 else None


class ObligationLedger:
    """Per-slot obligation counts that survive a checkpoint or control_json.

    Tool failures, platform page/visual policy, and the acceptance contract
    each have their own streak. Observing one slot does not reset the others.
    ``acceptance_repairs`` and ``policy_repairs`` are not one shared round:
    a repair is recorded only for an explicit seal failure or a repeated
    obligation, and a coverage edit does not call either path.
    """

    def __init__(self, saved=None):
        saved = saved if isinstance(saved, dict) else {}
        slots = saved.get("slots") if isinstance(saved.get("slots"), dict) else {}
        self._guards = {}
        for name in OBLIGATION_SLOTS:
            row = slots.get(name) if isinstance(slots.get(name), dict) else {}
            self._guards[name] = NoProgressGuard(key=row.get("key"), repeats=int(row.get("repeats") or 0))
        self.acceptance_repairs = int(saved.get("acceptance_repairs") or saved.get("repairs") or 0)
        self.policy_repairs = int(saved.get("policy_repairs") or 0)
        self._turn_bumped: set[str] = set()

    def export(self) -> dict:
        return {"slots": {name: guard.export() for name, guard in self._guards.items()},
                "acceptance_repairs": self.acceptance_repairs,
                "policy_repairs": self.policy_repairs}

    def begin_turn(self) -> None:
        """One model turn records at most one repair per contract."""
        self._turn_bumped = set()

    def rounds(self, max_repairs: int) -> dict:
        return {"policy": self.policy_repairs, "acceptance": self.acceptance_repairs,
                "max_repairs": max_repairs}

    def exceeded(self, max_repairs: int) -> bool:
        return self.acceptance_repairs > max_repairs or self.policy_repairs > max_repairs

    def _bump(self, slot: str) -> None:
        if slot not in {"policy", "acceptance"} or slot in self._turn_bumped:
            return
        self._turn_bumped.add(slot)
        if slot == "policy":
            self.policy_repairs += 1
        else:
            self.acceptance_repairs += 1

    def note_seal_failure(self, slots) -> None:
        for slot in slots:
            self._bump(slot)

    def observe(self, identity: dict, *, count_repeat: bool = True) -> str | None:
        slot = identity["slot"]
        guard = self._guards[slot]
        if not identity.get("present", True) or not _failure_present(identity.get("failure")):
            guard.observe(fingerprint="", operation=slot, failure=None)
            return None
        try:
            advice = guard.observe(fingerprint="", operation=slot, failure=identity["failure"],
                                   stop_at=int(identity.get("stop_at") or 5))
        except RuntimeError:
            if count_repeat and guard._repeats >= 2:
                self._bump(slot)
            raise
        if count_repeat and guard._repeats >= 2:
            self._bump(slot)
        return advice
