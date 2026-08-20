"""AI 金融分析师多会话：stdlib sqlite3 持久化 + REST。

库文件默认 ~/.system-dashboard/agent-sessions.db，可用
DASHBOARD_AGENT_SESSIONS_DB / DASHBOARD_HOME 覆盖。测试通过
configure_sessions_db() 指向临时库，不碰真实库。
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("dashboard.agent_sessions")

router = APIRouter(prefix="/api/agent/sessions", tags=["agent-sessions"])

DEFAULT_TITLE = "新会话"
TITLE_MAX = 20
LAST_MESSAGE_PREVIEW = 80
SID_RE = re.compile(r"^[a-fA-F0-9-]{8,64}$")
ALLOWED_ROLES = frozenset({"user", "assistant", "tool", "error", "system"})
DASHBOARD_HOME_DEFAULT = Path(os.path.expanduser("~/.system-dashboard"))
SESSIONS_DB_NAME = "agent-sessions.db"

_db_override: Path | None = None
_db_lock = threading.Lock()
_schema_ready: set[str] = set()


class CreateSessionBody(BaseModel):
    title: str | None = Field(default=None, max_length=200)


class PatchSessionBody(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)


class AppendMessageBody(BaseModel):
    role: str = Field(..., min_length=1, max_length=32)
    content: str = Field(default="", max_length=2_000_000)
    meta: dict[str, Any] | None = None
    seq: int | None = Field(default=None, ge=1)
    ts: int | None = None


def configure_sessions_db(path: Path | str | None = None) -> Path:
    """测试用：把库路径指到 tmp；传 None 恢复默认。"""
    global _db_override
    _db_override = Path(path) if path else None
    return sessions_db_path()


def sessions_db_path() -> Path:
    if _db_override is not None:
        return _db_override
    raw = os.getenv("DASHBOARD_AGENT_SESSIONS_DB", "").strip()
    if raw:
        return Path(raw)
    home = os.getenv("DASHBOARD_HOME", "").strip()
    base = Path(home) if home else DASHBOARD_HOME_DEFAULT
    return base / SESSIONS_DB_NAME


def now_ms() -> int:
    return int(time.time() * 1000)


def new_session_id() -> str:
    return uuid.uuid4().hex


def is_valid_session_id(sid: str) -> bool:
    return bool(sid and SID_RE.fullmatch(sid))


def normalize_title(text: str | None, fallback: str = DEFAULT_TITLE) -> str:
    s = re.sub(r"\s+", " ", (text or "")).strip()
    if not s:
        return fallback
    return s[:TITLE_MAX]


def _ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS agent_sessions (
          id            TEXT PRIMARY KEY,
          title         TEXT NOT NULL DEFAULT '新会话',
          created_at    INTEGER NOT NULL,
          updated_at    INTEGER NOT NULL,
          message_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_agent_sessions_updated
          ON agent_sessions(updated_at DESC);
        CREATE TABLE IF NOT EXISTS agent_messages (
          session_id  TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
          seq         INTEGER NOT NULL,
          role        TEXT NOT NULL,
          content     TEXT NOT NULL DEFAULT '',
          meta        TEXT NOT NULL DEFAULT '{}',
          ts          INTEGER NOT NULL,
          PRIMARY KEY (session_id, seq)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_messages_session
          ON agent_messages(session_id, seq);
        """
    )
    conn.commit()


def connect(path: Path | None = None) -> sqlite3.Connection:
    db = path or sessions_db_path()
    _ensure_parent(db)
    conn = sqlite3.connect(str(db), timeout=5.0)
    conn.row_factory = sqlite3.Row
    key = str(db)
    if key not in _schema_ready:
        with _db_lock:
            if key not in _schema_ready:
                _init_schema(conn)
                _schema_ready.add(key)
    else:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
    try:
        os.chmod(db, 0o600)
    except OSError:
        pass
    return conn


def _row_session(row: sqlite3.Row, last_message: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row["id"],
        "title": row["title"] or DEFAULT_TITLE,
        "created_at": int(row["created_at"] or 0),
        "updated_at": int(row["updated_at"] or 0),
        "message_count": int(row["message_count"] or 0),
    }
    if last_message is not None:
        out["last_message"] = last_message
    return out


def _parse_meta(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def _dumps_meta(meta: dict[str, Any] | None) -> str:
    try:
        return json.dumps(meta or {}, ensure_ascii=False, default=str)
    except TypeError:
        return "{}"


def _row_message(row: sqlite3.Row) -> dict[str, Any]:
    meta = _parse_meta(row["meta"])
    msg: dict[str, Any] = {
        "seq": int(row["seq"]),
        "role": row["role"],
        "content": row["content"] or "",
        "ts": int(row["ts"] or 0),
    }
    for key in (
        "tool_calls", "tool_call_id", "name", "args",
        "result_summary", "status", "retryable", "id",
    ):
        if key in meta:
            msg[key] = meta[key]
    if meta:
        msg["meta"] = meta
    return msg


def _preview(text: str) -> str:
    s = re.sub(r"\s+", " ", (text or "")).strip()
    if len(s) <= LAST_MESSAGE_PREVIEW:
        return s
    return s[:LAST_MESSAGE_PREVIEW] + "…"


def get_session(sid: str, *, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    own = conn is None
    db = conn or connect()
    try:
        row = db.execute("SELECT * FROM agent_sessions WHERE id = ?", (sid,)).fetchone()
        if not row:
            return None
        last = db.execute(
            "SELECT content FROM agent_messages WHERE session_id = ? ORDER BY seq DESC LIMIT 1",
            (sid,),
        ).fetchone()
        preview = _preview(last["content"] if last else "")
        return _row_session(row, preview)
    finally:
        if own:
            db.close()


def list_sessions() -> list[dict[str, Any]]:
    conn = connect()
    try:
        rows = conn.execute(
            """
            SELECT s.*,
                   (SELECT m.content FROM agent_messages m
                    WHERE m.session_id = s.id ORDER BY m.seq DESC LIMIT 1) AS last_message
            FROM agent_sessions s
            ORDER BY s.updated_at DESC
            """
        ).fetchall()
        return [_row_session(r, _preview(r["last_message"] or "")) for r in rows]
    finally:
        conn.close()


def create_session(title: str | None = None, *, session_id: str | None = None) -> dict[str, Any]:
    sid = session_id or new_session_id()
    if not is_valid_session_id(sid):
        sid = new_session_id()
    ts = now_ms()
    title_n = normalize_title(title, DEFAULT_TITLE)
    conn = connect()
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO agent_sessions (id, title, created_at, updated_at, message_count)
            VALUES (?, ?, ?, ?, 0)
            """,
            (sid, title_n, ts, ts),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM agent_sessions WHERE id = ?", (sid,)).fetchone()
        assert row is not None
        return _row_session(row, "")
    finally:
        conn.close()


def ensure_session(sid: str, *, title: str | None = None) -> dict[str, Any]:
    existing = get_session(sid)
    if existing:
        return existing
    return create_session(title, session_id=sid)


def _next_seq(conn: sqlite3.Connection, sid: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) AS mx FROM agent_messages WHERE session_id = ?",
        (sid,),
    ).fetchone()
    return int(row["mx"] or 0) + 1


def _refresh_session_stats(conn: sqlite3.Connection, sid: str, ts: int) -> None:
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM agent_messages WHERE session_id = ?",
        (sid,),
    ).fetchone()["n"]
    conn.execute(
        "UPDATE agent_sessions SET message_count = ?, updated_at = ? WHERE id = ?",
        (int(count), ts, sid),
    )


def append_message(
    sid: str,
    role: str,
    content: str,
    meta: dict[str, Any] | None = None,
    *,
    seq: int | None = None,
    ts: int | None = None,
) -> dict[str, Any]:
    """追加一条消息。seq 已存在则 INSERT OR IGNORE（幂等）。"""
    role_n = (role or "").strip().lower()
    if role_n not in ALLOWED_ROLES:
        raise ValueError(f"非法 role：{role}")
    stamp = int(ts) if ts else now_ms()
    conn = connect()
    try:
        row = conn.execute("SELECT id FROM agent_sessions WHERE id = ?", (sid,)).fetchone()
        if not row:
            raise KeyError(sid)
        use_seq = int(seq) if seq and int(seq) > 0 else _next_seq(conn, sid)
        conn.execute(
            """
            INSERT OR IGNORE INTO agent_messages (session_id, seq, role, content, meta, ts)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (sid, use_seq, role_n, content or "", _dumps_meta(meta), stamp),
        )
        _refresh_session_stats(conn, sid, stamp)
        if role_n == "user":
            sess = conn.execute(
                "SELECT title, message_count FROM agent_sessions WHERE id = ?", (sid,)
            ).fetchone()
            if sess and (sess["title"] or DEFAULT_TITLE) == DEFAULT_TITLE and int(sess["message_count"] or 0) <= 1:
                auto = normalize_title(content)
                if auto != DEFAULT_TITLE:
                    conn.execute(
                        "UPDATE agent_sessions SET title = ?, updated_at = ? WHERE id = ?",
                        (auto, stamp, sid),
                    )
        conn.commit()
        msg_row = conn.execute(
            "SELECT * FROM agent_messages WHERE session_id = ? AND seq = ?",
            (sid, use_seq),
        ).fetchone()
        return _row_message(msg_row) if msg_row else {
            "seq": use_seq, "role": role_n, "content": content or "", "ts": stamp,
        }
    finally:
        conn.close()


def list_messages(sid: str, *, after_seq: int = 0) -> list[dict[str, Any]] | None:
    conn = connect()
    try:
        if not conn.execute("SELECT 1 FROM agent_sessions WHERE id = ?", (sid,)).fetchone():
            return None
        rows = conn.execute(
            """
            SELECT * FROM agent_messages
            WHERE session_id = ? AND seq > ?
            ORDER BY seq ASC
            """,
            (sid, int(after_seq or 0)),
        ).fetchall()
        return [_row_message(r) for r in rows]
    finally:
        conn.close()


def get_session_detail(sid: str) -> dict[str, Any] | None:
    sess = get_session(sid)
    if not sess:
        return None
    messages = list_messages(sid) or []
    return {"session": sess, "messages": messages}


def update_title(sid: str, title: str) -> dict[str, Any] | None:
    title_n = normalize_title(title)
    conn = connect()
    try:
        cur = conn.execute(
            "UPDATE agent_sessions SET title = ?, updated_at = ? WHERE id = ?",
            (title_n, now_ms(), sid),
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
    finally:
        conn.close()
    return get_session(sid)


def delete_session(sid: str) -> bool:
    conn = connect()
    try:
        cur = conn.execute("DELETE FROM agent_sessions WHERE id = ?", (sid,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def _last_turn_already_stored(
    sid: str,
    user_content: str,
    assistant_content: str,
) -> bool:
    conn = connect()
    try:
        rows = conn.execute(
            """
            SELECT role, content FROM agent_messages
            WHERE session_id = ?
            ORDER BY seq DESC LIMIT 8
            """,
            (sid,),
        ).fetchall()
    finally:
        conn.close()
    roles_contents = [(r["role"], r["content"] or "") for r in reversed(rows)]
    has_user = any(r == "user" and c == (user_content or "") for r, c in roles_contents)
    has_asst = any(
        r == "assistant" and c == (assistant_content or "")
        for r, c in roles_contents
    )
    return has_user and (has_asst or not (assistant_content or "").strip())


def persist_chat_turn(
    session_id: str,
    user_content: str,
    assistant_content: str = "",
    *,
    tool_calls: list[dict[str, Any]] | None = None,
    tools: list[dict[str, Any]] | None = None,
    title_hint: str | None = None,
) -> dict[str, Any]:
    """SSE done 后落库本轮 user + assistant（含 tool 汇总）。幂等。"""
    sid = (session_id or "").strip()
    if not is_valid_session_id(sid):
        created = create_session(title_hint or user_content)
        sid = created["id"]
    else:
        ensure_session(sid, title=title_hint or user_content)
    if _last_turn_already_stored(sid, user_content, assistant_content):
        return get_session(sid) or ensure_session(sid)
    append_message(sid, "user", user_content or "")
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        meta = {
            k: tool[k]
            for k in (
                "tool_call_id", "id", "name", "args",
                "result_summary", "status",
            )
            if k in tool
        }
        append_message(
            sid,
            "tool",
            str(tool.get("content") or tool.get("result_summary") or ""),
            meta,
        )
    meta: dict[str, Any] = {}
    if tool_calls:
        meta["tool_calls"] = tool_calls
    if assistant_content or tool_calls:
        append_message(sid, "assistant", assistant_content or "", meta or None)
    return get_session(sid) or ensure_session(sid)


def _bad_sid() -> JSONResponse:
    return JSONResponse({"error": "非法 session_id"}, status_code=400)


def _not_found() -> JSONResponse:
    return JSONResponse({"error": "会话不存在"}, status_code=404)


@router.get("", response_model=None)
@router.get("/", response_model=None)
def api_list_sessions():
    return list_sessions()


@router.post("", response_model=None)
@router.post("/", response_model=None)
def api_create_session(body: CreateSessionBody | None = None):
    title = body.title if body else None
    return create_session(title)


@router.get("/{sid}", response_model=None)
def api_get_session(sid: str):
    if not is_valid_session_id(sid):
        return _bad_sid()
    detail = get_session_detail(sid)
    if not detail:
        return _not_found()
    return detail


@router.get("/{sid}/messages", response_model=None)
def api_list_messages(
    sid: str,
    after_seq: int = Query(default=0, ge=0),
):
    if not is_valid_session_id(sid):
        return _bad_sid()
    messages = list_messages(sid, after_seq=after_seq)
    if messages is None:
        return _not_found()
    return messages


@router.post("/{sid}/messages", response_model=None)
def api_append_message(sid: str, body: AppendMessageBody):
    if not is_valid_session_id(sid):
        return _bad_sid()
    try:
        msg = append_message(
            sid,
            body.role,
            body.content,
            body.meta,
            seq=body.seq,
            ts=body.ts,
        )
    except KeyError:
        return _not_found()
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    sess = get_session(sid)
    return {"ok": True, "message": msg, "message_count": (sess or {}).get("message_count", 0)}


@router.patch("/{sid}", response_model=None)
def api_patch_session(sid: str, body: PatchSessionBody):
    if not is_valid_session_id(sid):
        return _bad_sid()
    sess = update_title(sid, body.title)
    if not sess:
        return _not_found()
    return {"session": sess}


@router.delete("/{sid}", response_model=None)
def api_delete_session(sid: str):
    if not is_valid_session_id(sid):
        return _bad_sid()
    if not delete_session(sid):
        return _not_found()
    return {"ok": True}
