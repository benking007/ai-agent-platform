"""Bounded, private recovery signals for a micro research coding session."""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from collections.abc import Awaitable, Callable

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


class NoProgressGuard:
    """Warn on an unchanged failure, then stop an ineffective repair loop."""

    def __init__(self):
        self._key = None
        self._repeats = 0

    def observe(self, *, fingerprint: str, operation: str, failure) -> str | None:
        if not failure:
            self._key = None
            self._repeats = 0
            return None
        encoded = json.dumps([fingerprint, operation, failure], ensure_ascii=False,
                             sort_keys=True, default=str, separators=(",", ":"))
        key = hashlib.sha256(encoded.encode()).hexdigest()
        self._repeats = self._repeats + 1 if key == self._key else 1
        self._key = key
        if self._repeats >= 5:
            raise RuntimeError("generation_no_progress")
        return "change_approach" if self._repeats >= 3 else None
