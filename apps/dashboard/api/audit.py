"""
审计日志 API — 记录面板操作

Note on path: previous code hard-coded /root/.openclaw/... but the actual
data lives under /root/.config/opencode. Reading server.py's CONFIG would be
ideal but introduces a circular import; instead we honor the OPENCODE_HOME
env (or its default) here, matching server.py.
"""

import json, logging, os
from pathlib import Path
from datetime import datetime

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from api.common import internal_error

router = APIRouter(prefix="/api/audit", tags=["audit"])
logger = logging.getLogger("dashboard.audit")

# Aligns with server.py's CONFIG defaults. /root/.openclaw was a stale path
# that meant audit logging was silently a no-op for months.
_OPENCODE_HOME = Path(os.getenv("OPENCODE_HOME", "/root/.config/opencode"))
LOG_FILE = Path(os.getenv(
    "DASHBOARD_AUDIT_LOG",
    str(_OPENCODE_HOME / "plugins" / "system-dashboard" / "audit.log"),
))
MAX_LOGS = 1000


def _client_addr(request: Request | None) -> str:
    if not request or not request.client:
        return "?"
    return f"{request.client.host}:{request.client.port}"


def log_action(action: str, detail: str = "", source: str = "dashboard", request: Request | None = None):
    """Append one audit entry. Failures are swallowed but `entry` is returned
    so callers can confirm what they intended to log."""
    entry = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "action": action,
        "detail": detail[:1000] if isinstance(detail, str) else str(detail)[:1000],
        "source": source,
        "addr": _client_addr(request),
    }
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as e:
        # Visible in stderr/uvicorn log but doesn't break the calling handler.
        print(f"[audit] write failed: {e}")
    return entry


@router.get("/log")
async def get_logs(limit: int = Query(50, ge=1, le=MAX_LOGS)):
    """Return the most recent `limit` log entries (newest first)."""
    if not LOG_FILE.exists():
        return {"logs": [], "total": 0, "path": str(LOG_FILE)}
    try:
        logs = []
        for line in reversed(LOG_FILE.read_text(encoding="utf-8").strip().split("\n")):
            if not line.strip():
                continue
            try:
                logs.append(json.loads(line))
            except json.JSONDecodeError:
                continue
            if len(logs) >= max(1, min(limit, MAX_LOGS)):
                break
        return {"logs": logs, "total": len(logs), "path": str(LOG_FILE)}
    except OSError as e:
        return internal_error(logger, "failed to read audit log", error=e)


@router.post("/clear")
async def clear_logs(request: Request, body: dict | None = None):
    """Clear the audit log.

    Two layers of friction:
      1. The auth middleware already requires a valid token to even reach here.
      2. The body must include `{"confirm": "yes"}` so accidental fetches and
         CSRF-style cross-origin POSTs (when the operator runs over plain
         HTTP without proper CORS-credentials handling) don't truncate the log.

    Whatever happens, we record the act of clearing in the (now empty) log
    so the operator can see who/when/where did it on next page load."""
    try:
        body = body or {}
        if not isinstance(body, dict) or body.get("confirm") != "yes":
            return JSONResponse(
                {"error": "audit clear requires {\"confirm\":\"yes\"} in the body"},
                400,
            )
        had_data = LOG_FILE.exists() and LOG_FILE.stat().st_size > 0
        if LOG_FILE.exists():
            LOG_FILE.write_text("", encoding="utf-8")
        # Self-audit immediately so the truncation isn't invisible.
        log_action(
            "audit.clear",
            detail=f"had_data={had_data}",
            source="dashboard",
            request=request,
        )
        return {"ok": True, "cleared": had_data}
    except OSError as e:
        return internal_error(logger, "failed to clear audit log", error=e)
