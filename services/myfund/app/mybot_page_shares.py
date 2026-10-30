"""Owner-managed, immutable snapshots of Bot library Markdown/text Pages.

This is deliberately separate from myfund's conversation-turn shares. Public
readers must render Markdown without raw HTML, images or private attachment URLs;
the JSON API never resolves or publishes attachments alongside the snapshot.
"""
from __future__ import annotations

import re
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .auth import get_current_user
from .db import _is_mysql_conn, get_conn, table_columns, transaction_scope
from .mybot_delete import lock_owned_bot
from .mybot_library import _resolve_item_path
from .time_semantics import format_utc_storage

router = APIRouter(tags=["mybot-page-shares"])
CurrentUser = Annotated[dict, Depends(get_current_user)]
MAX_PAGE_SHARE_BYTES = 2 * 1024 * 1024
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_PAGE_EXTENSIONS = frozenset({".md", ".markdown", ".txt"})
_METADATA_COLUMNS = "id, bot_id, library_item_id, title, token, created_at, revoked_at"
_PUBLIC_HEADERS = {
    "Cache-Control": "no-store, no-cache, max-age=0, must-revalidate",
    "Pragma": "no-cache",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS mybot_page_share (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    bot_id INTEGER NOT NULL,
    library_item_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    markdown TEXT NOT NULL,
    token TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    revoked_at TEXT
)
"""
_MYSQL_DDL = """
CREATE TABLE IF NOT EXISTS mybot_page_share (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    library_item_id BIGINT NOT NULL,
    title VARCHAR(191) NOT NULL,
    markdown MEDIUMTEXT NOT NULL,
    token VARCHAR(43) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    revoked_at DATETIME NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mybot_page_share_token (token),
    KEY idx_mybot_page_share_owner (user_id, bot_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""


class PageShareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    library_item_id: int = Field(ge=1)


def ensure_mybot_page_share_schema(conn) -> None:
    """Upgrade old databases before any owner transaction is entered."""
    if table_columns(conn, "mybot_page_share"):
        return
    if _is_mysql_conn(conn):
        conn.execute(_MYSQL_DDL)
    else:
        conn.execute(_SQLITE_DDL)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mybot_page_share_owner "
            "ON mybot_page_share(user_id, bot_id, id)"
        )


def _metadata(row) -> dict:
    token = str(row["token"])
    return {
        "id": int(row["id"]),
        "bot_id": int(row["bot_id"]),
        "library_item_id": int(row["library_item_id"]),
        "title": str(row["title"]),
        "token": token,
        "status": "revoked" if row["revoked_at"] is not None else "active",
        "created_at": str(row["created_at"]),
        "revoked_at": str(row["revoked_at"]) if row["revoked_at"] is not None else None,
        "share_path": f"/share/{token}",
    }


def _own_bot(conn, user_id: int, bot_id: int) -> None:
    row = conn.execute(
        "SELECT id FROM mybot WHERE id = ? AND user_id = ?", (bot_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="bot 不存在")


def _own_share(conn, user_id: int, bot_id: int, share_id: int):
    row = conn.execute(
        f"SELECT {_METADATA_COLUMNS} FROM mybot_page_share WHERE id = ? AND user_id = ? AND bot_id = ?",
        (share_id, user_id, bot_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="分享不存在")
    return row


def _page_snapshot(row, user_id: int) -> tuple[str, str]:
    if row["source"] not in {"bot", "upload"} or row["kind"] != "file":
        raise HTTPException(status_code=415, detail="仅支持分享资料库中的 Markdown 或纯文本 Page")
    path = _resolve_item_path(row, user_id)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="Page 文件不存在")
    if path.suffix.lower() not in _PAGE_EXTENSIONS:
        raise HTTPException(status_code=415, detail="仅支持分享 Markdown 或纯文本 Page")
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_PAGE_SHARE_BYTES + 1)
    except OSError:
        raise HTTPException(status_code=404, detail="Page 文件不存在") from None
    if len(raw) > MAX_PAGE_SHARE_BYTES:
        raise HTTPException(status_code=413, detail="Page 超过 2 MiB 分享上限，请缩小内容后重试")
    try:
        markdown = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=415, detail="Page 必须是 UTF-8 文本") from None
    if "\x00" in markdown:
        raise HTTPException(status_code=415, detail="Page 必须是文本文件")
    if not markdown.strip():
        raise HTTPException(status_code=400, detail="Page 内容为空")
    title = str(row["title"] or "Page").strip()
    if Path(title).suffix.lower() in _PAGE_EXTENSIONS:
        title = str(Path(title).with_suffix(""))
    return (title or "Page")[:191], markdown


@router.post("/api/mybots/{bot_id}/page-shares", status_code=201)
def create_page_share(bot_id: int, body: PageShareIn, user: CurrentUser):
    uid = int(user["id"])
    with transaction_scope() as conn:
        # Deletion, library writes and share changes all serialize on this bot.
        lock_owned_bot(conn, uid, bot_id)
        item = conn.execute(
            "SELECT * FROM library_item WHERE id = ? AND user_id = ? AND bot_id = ?"
            + (" FOR UPDATE" if _is_mysql_conn(conn) else ""),
            (body.library_item_id, uid, bot_id),
        ).fetchone()
        if item is None:
            raise HTTPException(status_code=404, detail="Page 不存在")
        title, markdown = _page_snapshot(item, uid)
        token = secrets.token_urlsafe(32)
        result = conn.execute(
            "INSERT INTO mybot_page_share "
            "(user_id, bot_id, library_item_id, title, markdown, token, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (uid, bot_id, body.library_item_id, title, markdown, token, format_utc_storage()),
        )
        metadata = _metadata(_own_share(conn, uid, bot_id, int(result.lastrowid)))
    return JSONResponse(metadata, status_code=201, headers=_PUBLIC_HEADERS)


@router.get("/api/mybots/{bot_id}/page-shares")
def list_page_shares(bot_id: int, user: CurrentUser):
    uid = int(user["id"])
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
        rows = conn.execute(
            f"SELECT {_METADATA_COLUMNS} FROM mybot_page_share WHERE user_id = ? AND bot_id = ? ORDER BY id DESC",
            (uid, bot_id),
        ).fetchall()
    return JSONResponse({"items": [_metadata(row) for row in rows]}, headers=_PUBLIC_HEADERS)


@router.post("/api/mybots/{bot_id}/page-shares/{share_id}/revoke")
def revoke_page_share(bot_id: int, share_id: int, user: CurrentUser):
    uid = int(user["id"])
    with transaction_scope() as conn:
        lock_owned_bot(conn, uid, bot_id)
        _own_share(conn, uid, bot_id, share_id)
        conn.execute(
            "UPDATE mybot_page_share SET revoked_at = ? "
            "WHERE id = ? AND user_id = ? AND bot_id = ? AND revoked_at IS NULL",
            (format_utc_storage(), share_id, uid, bot_id),
        )
        metadata = _metadata(_own_share(conn, uid, bot_id, share_id))
    return JSONResponse(metadata, headers=_PUBLIC_HEADERS)


@router.delete("/api/mybots/{bot_id}/page-shares/{share_id}")
def delete_page_share(bot_id: int, share_id: int, user: CurrentUser):
    uid = int(user["id"])
    with transaction_scope() as conn:
        lock_owned_bot(conn, uid, bot_id)
        _own_share(conn, uid, bot_id, share_id)
        conn.execute(
            "DELETE FROM mybot_page_share WHERE id = ? AND user_id = ? AND bot_id = ?",
            (share_id, uid, bot_id),
        )
    return JSONResponse({"ok": True}, headers=_PUBLIC_HEADERS)


@router.get("/api/mybot-shares/{token}")
def get_public_page_share(token: str):
    # A non-existent/revoked/deleted token is indistinguishable and never cached.
    row = None
    if _TOKEN_RE.fullmatch(token):
        with get_conn() as conn:
            row = conn.execute(
                "SELECT s.title, s.markdown, s.created_at FROM mybot_page_share s "
                "JOIN mybot b ON b.id = s.bot_id AND b.user_id = s.user_id "
                "WHERE s.token = ? AND s.revoked_at IS NULL", (token,),
            ).fetchone()
    if row is None:
        return JSONResponse({"detail": "分享不存在或已停止"}, status_code=404, headers=_PUBLIC_HEADERS)
    return JSONResponse({
        "title": str(row["title"]), "markdown": str(row["markdown"]),
        "created_at": str(row["created_at"]),
    }, headers=_PUBLIC_HEADERS)
