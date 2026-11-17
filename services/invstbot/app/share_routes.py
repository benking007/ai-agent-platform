"""Conversation sharing API backed by JSONL session history."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

from .analysis_artifacts import markdown_to_html
from .artifact_charts import (
    STATIC_ROOT,
    chart_script_csp,
    inject_chart_assets,
    markdown_charts_to_html,
)
from .artifacts import resolve_user_file, user_artifacts_dir
from .auth import get_current_user
from .db import get_conn
from .html_report import wrap_html_document
from .session_store import default_store

router = APIRouter(tags=["shares"])
CurrentUser = Annotated[dict, Depends(get_current_user)]

_TOKEN_BYTES = 12
_TOKEN_LENGTH = 16
_TOKEN_RETRIES = 8
_DEFAULT_TITLE = "对话分享"


@router.get("/share/static/vendor/echarts.min.js", include_in_schema=False)
def get_chart_runtime():
    """A fixed public asset path; no user-controlled filesystem paths."""
    return FileResponse(
        STATIC_ROOT / "vendor" / "echarts.min.js", media_type="text/javascript"
    )


@router.get("/share/static/artifact-charts.js", include_in_schema=False)
def get_chart_renderer():
    return FileResponse(
        STATIC_ROOT / "artifact-charts.js", media_type="text/javascript"
    )


def ensure_artifact_share(
    user_id: int, task_id: int, run_id: int, rel_path: str
) -> str:
    """Reuse the run/path token, including its revocation state; never reopen it."""
    path = resolve_user_file(user_id, rel_path)
    if not path.is_file():
        raise FileNotFoundError("产物文件不存在")
    rel_path = path.relative_to(user_artifacts_dir(user_id)).as_posix()
    identity = (int(user_id), int(task_id), int(run_id), rel_path)
    for _attempt in range(_TOKEN_RETRIES):
        with get_conn() as conn:
            row = conn.execute(
                "SELECT token, revoked_at FROM artifact_share "
                "WHERE user_id=? AND task_id=? AND run_id=? AND rel_path=?",
                identity,
            ).fetchone()
        if row is not None:
            if row["revoked_at"] is not None:
                raise ValueError("产物分享链接已撤销")
            token = row["token"]
            break
        token = secrets.token_urlsafe(24)
        try:
            with get_conn() as conn:
                conn.execute(
                    "INSERT INTO artifact_share (token, user_id, task_id, run_id, rel_path) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (token, *identity),
                )
            break
        except sqlite3.IntegrityError:
            # A concurrent sender may have inserted this run/path already.
            continue
    else:
        raise RuntimeError("产物分享链接生成失败")
    base = (
        os.getenv("MYFUND_PUBLIC_BASE_URL", "https://myfund.work").strip().rstrip("/")
    )
    return f"{base or 'https://myfund.work'}/share/artifact/{token}"


@router.get("/share/artifact/{token}")
def get_public_artifact(token: str):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM artifact_share WHERE token=?", (token,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="artifact_share_not_found")
    if row["revoked_at"] is not None:
        raise HTTPException(status_code=410, detail="artifact_share_revoked")
    try:
        path = resolve_user_file(int(row["user_id"]), row["rel_path"])
        content = path.read_bytes()
    except (OSError, HTTPException):
        raise HTTPException(status_code=404, detail="artifact_not_found") from None
    headers = {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        # Keep original HTML bytes while isolating active content from account cookies.
        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src https: data:",
        "Referrer-Policy": "no-referrer",
    }
    if path.suffix.lower() in {".md", ".markdown"}:
        body = markdown_to_html(content.decode("utf-8", errors="replace"))
        document = wrap_html_document(body, title=path.stem)
    elif path.suffix.lower() in {".html", ".htm"}:
        original = content.decode("utf-8", errors="replace")
        document = inject_chart_assets(markdown_charts_to_html(original))
        if document == original and 'class="mf-chart"' not in document:
            return Response(content, media_type="text/html", headers=headers)
    else:
        return Response(content, media_type="text/plain", headers=headers)
    if 'class="mf-chart"' in document:
        headers["Content-Security-Policy"] = (
            "sandbox allow-scripts; default-src 'none'; "
            "style-src 'unsafe-inline'; img-src https: data:; " + chart_script_csp()
        )
    return HTMLResponse(document, headers=headers)


@router.post("/api/shares/artifact/{token}/close")
def close_artifact_share(token: str, user: CurrentUser):
    """鉴权写接口统一挂在 /api 下，受维护中间件与反代 /api 约定覆盖。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT token FROM artifact_share WHERE token=? AND user_id=?",
            (token, int(user["id"])),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="artifact_share_not_found")
        conn.execute(
            "UPDATE artifact_share SET revoked_at=CURRENT_TIMESTAMP "
            "WHERE token=? AND revoked_at IS NULL",
            (token,),
        )
    return {"ok": True}


class ShareCreate(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message_ids: list[str]


def _share_not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="share_not_found_or_closed")


def _read_session(
    session_id: str,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | None]:
    store = default_store()
    try:
        head = store.get_session_head(session_id)
        messages = store.read_messages(session_id, limit=0, include_events=True)
    except (OSError, TypeError, ValueError):
        return None, None
    return head, messages


def _head_owner(head: dict[str, Any] | None) -> int | None:
    if head is None:
        return None
    try:
        return int(head.get("user_id"))
    except (TypeError, ValueError):
        return None


def _ordered_selection(
    messages: list[dict[str, Any]], requested_ids: list[str]
) -> tuple[list[str], list[dict[str, Any]]]:
    normalized_ids = [str(message_id).strip() for message_id in requested_ids]
    if any(not message_id for message_id in normalized_ids):
        raise HTTPException(
            status_code=400,
            detail="message_ids_not_in_session",
        )
    wanted = set(normalized_ids)
    selected = [
        message
        for message in messages
        if str(message.get("id") or "") in wanted
        and message.get("role") in {"user", "assistant"}
    ]
    selected_ids = [str(message["id"]) for message in selected]
    if len(wanted) != len(set(selected_ids)):
        raise HTTPException(
            status_code=400,
            detail="message_ids_not_in_session",
        )
    return selected_ids, selected


def _share_title(messages: list[dict[str, Any]]) -> str:
    for message in messages:
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            return " ".join(content.split())[:40]
    return _DEFAULT_TITLE


def _active_share_title(token: str) -> str | None:
    """Return chat_share.title for an active token, or None if missing/closed/error."""
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT title FROM chat_share WHERE token=? AND status='active'",
                (token,),
            ).fetchone()
    except Exception:  # noqa: BLE001 - miss/error must not leak token existence
        return None
    if row is None:
        return None
    try:
        title = row["title"]
    except (KeyError, IndexError, TypeError):
        return None
    if title is None:
        return None
    return str(title)


def _new_token() -> str:
    return secrets.token_urlsafe(_TOKEN_BYTES)[:_TOKEN_LENGTH]


def _insert_share(
    *, user_id: int, session_id: str, title: str, message_ids: list[str]
) -> str:
    encoded_ids = json.dumps(message_ids, ensure_ascii=False, separators=(",", ":"))
    for _attempt in range(_TOKEN_RETRIES):
        token = _new_token()
        try:
            with get_conn() as conn:
                conn.execute(
                    "INSERT INTO chat_share "
                    "(token, user_id, session_id, title, message_ids) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (token, user_id, session_id, title, encoded_ids),
                )
            return token
        except sqlite3.IntegrityError:
            continue
    raise HTTPException(status_code=503, detail="share_token_generation_failed")


def _decode_message_ids(value: Any) -> list[str]:
    if isinstance(value, list):
        parsed = value
    else:
        try:
            parsed = json.loads(value or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if str(item).strip()]


def _thinking_text(events: Any) -> str | None:
    if not isinstance(events, list):
        return None
    parts: list[str] = []
    for event in events:
        if not isinstance(event, dict) or event.get("kind") != "thinking":
            continue
        text = event.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
    combined = "\n".join(parts).strip()
    return combined[:200] or None


def _public_message(message: dict[str, Any]) -> dict[str, Any]:
    item: dict[str, Any] = {
        "role": message["role"],
        "content": message.get("content")
        if isinstance(message.get("content"), str)
        else "",
        "timestamp": message.get("timestamp"),
    }
    if message["role"] == "assistant":
        think = _thinking_text(message.get("events"))
        if think:
            item["think"] = think
    return item


@router.post("/api/shares")
def create_share(body: ShareCreate, user: CurrentUser):
    if not body.message_ids:
        raise HTTPException(status_code=400, detail="message_ids_required")
    session_id = body.session_id.strip()
    head, messages = _read_session(session_id)
    if head is None or messages is None or str(head.get("id") or "") != session_id:
        raise HTTPException(status_code=404, detail="session_not_found")
    user_id = int(user["id"])
    if _head_owner(head) != user_id:
        raise HTTPException(status_code=403, detail="session_forbidden")
    selected_ids, selected = _ordered_selection(messages, body.message_ids)
    token = _insert_share(
        user_id=user_id,
        session_id=session_id,
        title=_share_title(selected),
        message_ids=selected_ids,
    )
    return {"token": token, "url_path": f"/share/{token}"}


@router.get("/api/public/share/{token}")
def get_public_share(token: str):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT s.token, s.user_id, s.session_id, s.title, s.message_ids, "
            "s.created_at, u.display_name "
            "FROM chat_share s LEFT JOIN user u ON u.id = s.user_id "
            "WHERE s.token = ? AND s.status = 'active'",
            (token,),
        ).fetchone()
    if row is None:
        raise _share_not_found()

    session_id = str(row["session_id"])
    head, session_messages = _read_session(session_id)
    if (
        head is None
        or session_messages is None
        or str(head.get("id") or "") != session_id
        or _head_owner(head) != int(row["user_id"])
    ):
        raise _share_not_found()

    selected_ids = set(_decode_message_ids(row["message_ids"]))
    messages = [
        _public_message(message)
        for message in session_messages
        if str(message.get("id") or "") in selected_ids
        and message.get("role") in {"user", "assistant"}
    ]
    display_name = row["display_name"]
    if not isinstance(display_name, str) or not display_name.strip():
        display_name = "匿名用户"
    return {
        "token": row["token"],
        "title": row["title"],
        "created_at": row["created_at"],
        "session_id": session_id,
        "user": {"display_name": display_name},
        "messages": messages,
    }


@router.get("/api/shares")
def list_shares(
    user: CurrentUser,
    status: Annotated[Literal["active", "closed"] | None, Query()] = None,
):
    sql = (
        "SELECT token, title, status, created_at, message_ids "
        "FROM chat_share WHERE user_id = ?"
    )
    params: list[Any] = [int(user["id"])]
    if status is not None:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY created_at DESC, id DESC"
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [
        {
            "token": row["token"],
            "title": row["title"],
            "status": row["status"],
            "created_at": row["created_at"],
            "message_count": len(_decode_message_ids(row["message_ids"])),
        }
        for row in rows
    ]


@router.post("/api/shares/{token}/close")
def close_share(token: str, user: CurrentUser):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT status FROM chat_share WHERE token = ? AND user_id = ?",
            (token, int(user["id"])),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="share_not_found")
        if row["status"] != "closed":
            conn.execute(
                "UPDATE chat_share SET status = 'closed', "
                "closed_at = CURRENT_TIMESTAMP WHERE token = ? AND user_id = ?",
                (token, int(user["id"])),
            )
    return {"ok": True, "status": "closed"}
