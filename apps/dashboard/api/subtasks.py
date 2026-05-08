"""
subtask API — flatten subtask metadata across all im-hub session files.

Two storage formats coexist:

  legacy   — separate session file per subtask, marked by `isSubtask: true`.
             Older opencode-style flow.

  embedded — modern im-hub format: subtasks live inside the parent session's
             `subtasks: [...]` array. Each entry has `{id, agent, prompt,
             status, createdAt, completedAt?, result?}`.

We probe both and merge. Each row carries `source: "legacy" | "embedded"`
so the dashboard can label it.
"""

import json
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/api/subtasks", tags=["subtasks"])

SESSIONS_DIR = Path("/root/.im-hub/sessions").resolve()

# (mtime_ns, size) → cached parsed dict. The list endpoint used to
# `json.loads(read_text())` on every one of ~130+ session files for every
# request — sub-second on cold disk but multiplied by polling clients.
_FILE_CACHE: dict[Path, tuple[int, int, dict]] = {}


def _read_session(fpath: Path) -> dict | None:
    """Read + parse a session file, with mtime-based caching."""
    try:
        st = fpath.stat()
    except OSError:
        _FILE_CACHE.pop(fpath, None)
        return None
    cached = _FILE_CACHE.get(fpath)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    try:
        data = json.loads(fpath.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    _FILE_CACHE[fpath] = (st.st_mtime_ns, st.st_size, data)
    # Opportunistic prune so the cache doesn't grow without bound when
    # sessions are deleted.
    if len(_FILE_CACHE) > 4096:
        for k in list(_FILE_CACHE.keys()):
            if not k.exists():
                _FILE_CACHE.pop(k, None)
    return data


def _safe_session_file(stem: str) -> Path | None:
    """Resolve `<stem>.json` under SESSIONS_DIR and confirm containment.

    `stem` is operator-controlled (came in from {session_key:path}). Without
    this check, a `..%2F..%2Fetc%2Fpasswd` style stem can read arbitrary
    `.json` files (audit DB, ssh configs that happen to be json, etc.)."""
    target = (SESSIONS_DIR / f"{stem}.json").resolve()
    if not target.is_relative_to(SESSIONS_DIR):
        return None
    return target


def _infer_status_from_messages(messages: list[dict]) -> str:
    """Heuristic for legacy subtasks (no status field — read from text)."""
    status = "running"
    for m in reversed(messages):
        if m.get("role") != "assistant":
            continue
        content = m.get("content", "") or ""
        if "处理超时" in content:
            status = "timeout"
        elif "任务已被取消" in content and status != "timeout":
            status = "cancelled"
        elif "Error:" in content and status not in ("timeout", "cancelled"):
            status = "failed"
        elif status not in ("timeout", "cancelled", "failed"):
            status = "completed"
    return status


def _load_legacy_subtasks() -> list[dict]:
    """Read each `*.json` session file marked `isSubtask: true`."""
    if not SESSIONS_DIR.exists():
        return []
    rows = []
    for fpath in sorted(SESSIONS_DIR.glob("*.json")):
        data = _read_session(fpath)
        if data is None:
            continue
        if not data.get("isSubtask"):
            continue
        subtask_id = data.get("subtaskId", 0)
        parent_key = data.get("parentKey", "")
        agent = data.get("agent", "?")
        messages = data.get("messages", [])
        usage = data.get("usage", {})
        status = _infer_status_from_messages(messages)

        prompt = ""
        for m in messages:
            if m.get("role") == "user":
                prompt = m.get("content", "") or ""
                break

        rows.append({
            "source": "legacy",
            "id": f"#{subtask_id}",
            "subtask_id": subtask_id,
            "agent": agent,
            "status": status,
            "prompt": prompt,
            "prompt_short": prompt[:80],
            "parent_key": parent_key,
            "session_key": fpath.stem,
            "created_at": data.get("createdAt"),
            "last_activity": data.get("lastActivity"),
            "message_count": len(messages),
            "usage": usage,
            # Legacy-only — embedded subtasks don't have completedAt yet
            "completed_at": None,
            "result_preview": None,
        })
    return rows


def _load_embedded_subtasks() -> list[dict]:
    """Flatten parent session's `subtasks[]` array into rows."""
    if not SESSIONS_DIR.exists():
        return []
    rows = []
    for fpath in sorted(SESSIONS_DIR.glob("*.json")):
        data = _read_session(fpath)
        if data is None:
            continue
        subtasks = data.get("subtasks") or []
        if not subtasks:
            continue
        platform = data.get("platform", "")
        channel_id = data.get("channelId", "")
        thread_id = data.get("threadId", "")
        parent_agent = data.get("agent", "?")
        parent_session_id = data.get("id", "")
        parent_key = f"{platform}:{channel_id}:{thread_id}"
        for st in subtasks:
            sid = st.get("id", 0)
            agent = st.get("agent") or parent_agent
            prompt = st.get("prompt", "") or ""
            status = st.get("status") or "pending"
            result = st.get("result")
            rows.append({
                "source": "embedded",
                "id": f"#{sid}",
                "subtask_id": sid,
                "agent": agent,
                "status": status,
                "prompt": prompt,
                "prompt_short": prompt[:80],
                "parent_key": parent_key,
                "session_key": f"{fpath.stem}::{sid}",  # composite — see detail handler
                "platform": platform,
                "thread_id": thread_id,
                "parent_session_id": parent_session_id,
                "created_at": st.get("createdAt"),
                "last_activity": st.get("completedAt") or st.get("createdAt"),
                "completed_at": st.get("completedAt"),
                "message_count": 0,  # embedded subtasks don't carry message arrays here
                "usage": {},
                "result_preview": (result[:200] if isinstance(result, str) else None),
            })
    return rows


def _load_all_subtasks(source: Optional[str] = None) -> list[dict]:
    if source == "legacy":
        rows = _load_legacy_subtasks()
    elif source == "embedded":
        rows = _load_embedded_subtasks()
    else:
        rows = _load_legacy_subtasks() + _load_embedded_subtasks()
    rows.sort(key=lambda s: s.get("subtask_id", 0), reverse=True)
    return rows


# ─── list ───────────────────────────────────────────────────

@router.get("/list")
async def list_subtasks(
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    source: Optional[str] = Query(None, description="legacy | embedded | all (default)"),
    agent: Optional[str] = Query(None, description="claude-code | opencode | codex"),
):
    if source == "all":
        source = None
    subtasks = _load_all_subtasks(source if source in ("legacy", "embedded") else None)

    if status:
        subtasks = [s for s in subtasks if s["status"] == status]
    if agent and agent not in ("all", ""):
        subtasks = [s for s in subtasks if (s.get("agent") or "") == agent]
    if search:
        q = search.lower()
        subtasks = [s for s in subtasks if q in s["prompt"].lower()]

    total = len(subtasks)
    timeout_count = sum(1 for s in subtasks if s["status"] == "timeout")
    failed_count = sum(1 for s in subtasks if s["status"] == "failed")
    completed_count = sum(1 for s in subtasks if s["status"] == "completed")
    cancelled_count = sum(1 for s in subtasks if s["status"] == "cancelled")
    running_count = sum(1 for s in subtasks if s["status"] == "running")
    pending_count = sum(1 for s in subtasks if s["status"] == "pending")
    by_source = {
        "legacy": sum(1 for s in subtasks if s["source"] == "legacy"),
        "embedded": sum(1 for s in subtasks if s["source"] == "embedded"),
    }
    unique_parents = len(set(s["parent_key"] for s in subtasks))

    return {
        "subtasks": subtasks,
        "stats": {
            "total": total,
            "running": running_count,
            "pending": pending_count,
            "completed": completed_count,
            "failed": failed_count,
            "timeout": timeout_count,
            "cancelled": cancelled_count,
            "timeout_rate": round(timeout_count / total * 100, 1) if total else 0,
            "unique_parents": unique_parents,
            "by_source": by_source,
        },
    }


# ─── detail ─────────────────────────────────────────────────

@router.get("/detail/{session_key:path}")
async def subtask_detail(session_key: str):
    """
    For legacy: session_key is the file stem.
    For embedded: session_key is `<parent-stem>::<subtask-id>`.
    """
    if "::" in session_key:
        # Embedded — locate parent file and pluck the right subtask
        parent_stem, sid_str = session_key.rsplit("::", 1)
        try:
            sid = int(sid_str)
        except ValueError:
            return JSONResponse({"error": "bad subtask id"}, 400)
        fpath = _safe_session_file(parent_stem)
        if fpath is None:
            return JSONResponse({"error": "invalid session key"}, 400)
        if not fpath.exists():
            return JSONResponse({"error": "parent session not found"}, 404)
        data = _read_session(fpath)
        if data is None:
            return JSONResponse({"error": "cannot read parent session"}, 500)
        for st in data.get("subtasks") or []:
            if st.get("id") == sid:
                # Shape it like a session detail so the existing UI can render it.
                return {
                    "id": session_key,
                    "source": "embedded",
                    "subtask": st,
                    "agent": st.get("agent") or data.get("agent"),
                    "platform": data.get("platform"),
                    "channelId": data.get("channelId"),
                    "threadId": data.get("threadId"),
                    "parentKey": f"{data.get('platform','')}:{data.get('channelId','')}:{data.get('threadId','')}",
                    "parentSessionId": data.get("id"),
                    "createdAt": st.get("createdAt"),
                    "lastActivity": st.get("completedAt") or st.get("createdAt"),
                    # Synthesize a 2-message conversation so the existing
                    # dashboard renderer (prompt/result) works unchanged.
                    "messages": [
                        {"role": "user", "content": st.get("prompt", "") or "", "timestamp": st.get("createdAt")},
                        *([{"role": "assistant", "content": st.get("result", "") or "", "timestamp": st.get("completedAt")}] if st.get("result") else []),
                    ],
                    "usage": {},
                }
        return JSONResponse({"error": "subtask not found in parent"}, 404)

    # Legacy
    fpath = _safe_session_file(session_key)
    if fpath is None:
        return JSONResponse({"error": "invalid session key"}, 400)
    if not fpath.exists():
        return JSONResponse({"error": "subtask not found"}, 404)
    data = _read_session(fpath)
    if data is None:
        return JSONResponse({"error": "cannot read subtask file"}, 500)
    # Don't mutate the cached dict — shallow-copy so the source tag is
    # request-scoped.
    out = dict(data)
    out["source"] = "legacy"
    return out
