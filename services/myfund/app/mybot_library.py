# -*- coding: utf-8 -*-
"""按 bot 索引用户交给资料库的内容。

只收录用户上传，以及用户消息里的链接。助手回复里的链接、
自动化产物不进资料库。链接标题用页面名或主机名，不把原始 URL 当标题。
"""
from __future__ import annotations

import hashlib
import mimetypes
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException
from fastapi.responses import FileResponse

from .artifacts import TEXT_EXTS
from .db import get_conn
from .time_semantics import format_utc_storage
from .uploads import IMAGE_EXTS, resolve_upload_path, save_bytes

_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_MD_LINK_RE = re.compile(r"\[([^\]\n]{1,120})\]\((https?://[^)\s]+)\)")
_TEXT_UPLOAD_EXTS = frozenset({"txt", "md", "csv", "tsv", "json"})
_OFFICE_EXTS = frozenset({"doc", "docx", "xls", "xlsx"})
_PREVIEW_CHARS = 8000
_LINK_SCAN_LIMIT = 80
_USER_TEXT_SCAN_LIMIT = 500
_MIME_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "application/pdf": "pdf",
    "text/markdown": "md",
    "text/plain": "txt",
    "text/csv": "csv",
    "application/json": "json",
    "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
}


def record_upload(conn, user_id: int, bot_id: int, saved: dict) -> dict[str, Any]:
    file_id = str(saved.get("id") or "").strip()
    kind = "image" if str(saved.get("kind") or "") == "image" else "file"
    title = str(saved.get("filename") or file_id or "附件")
    item_id = _upsert(
        conn,
        user_id=user_id,
        bot_id=bot_id,
        kind=kind,
        title=title,
        summary="",
        url="",
        storage_key=file_id,
        mime=_mime_for_ext(str(saved.get("ext") or "")),
        size_bytes=int(saved.get("size") or 0),
        source="upload",
        source_ref=file_id,
        created_at=format_utc_storage(),
    )
    return _item_dict(
        conn.execute(
            "SELECT * FROM library_item WHERE id = ?",
            (item_id,),
        ).fetchone(),
        author=_author_label(conn, user_id),
    )


def list_library(conn, user_id: int, bot_id: int) -> dict[str, Any]:
    _sync_links(conn, user_id, bot_id)
    author = _author_label(conn, user_id)
    rows = conn.execute(
        "SELECT * FROM library_item WHERE user_id = ? AND bot_id = ? "
        "AND source != 'artifact' ORDER BY created_at DESC, id DESC",
        (int(user_id), int(bot_id)),
    ).fetchall()
    return {"items": [_item_dict(row, author=author) for row in rows]}


def library_preview(conn, user_id: int, bot_id: int, item_id: int) -> dict[str, Any]:
    row = _own_item(conn, user_id, bot_id, item_id)
    item = _item_dict(row, author=_author_label(conn, user_id))
    kind = item["kind"]
    if kind == "link":
        item["preview"] = {
            "type": "link",
            "url": item["url"],
            "text": item["title"] or _host_label(item["url"]),
        }
        return item
    path = _resolve_item_path(row, user_id)
    if path is None or not path.is_file():
        item["preview"] = {"type": "missing", "text": "文件不在了"}
        return item
    ext = path.suffix.lower().lstrip(".") or item["ext"]
    if ext in IMAGE_EXTS or kind == "image":
        item["preview"] = {"type": "image", "text": ""}
        return item
    if ext == "pdf":
        item["preview"] = {"type": "pdf", "text": ""}
        return item
    if ext in _OFFICE_EXTS:
        item["preview"] = {"type": "office", "text": item["title"]}
        return item
    if ext in _TEXT_UPLOAD_EXTS or ext in TEXT_EXTS or ext in {"markdown"}:
        text = path.read_text(encoding="utf-8", errors="replace")[:_PREVIEW_CHARS]
        item["preview"] = {"type": "text", "text": text}
        return item
    item["preview"] = {"type": "binary", "text": item["title"]}
    return item


def library_file(conn, user_id: int, bot_id: int, item_id: int) -> FileResponse:
    row = _own_item(conn, user_id, bot_id, item_id)
    if str(row["kind"] or "") == "link":
        raise HTTPException(status_code=404, detail="链接没有文件")
    path = _resolve_item_path(row, user_id)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(
        path,
        media_type=media,
        filename=str(row["title"] or path.name),
        content_disposition_type="inline",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


def _own_item(conn, user_id: int, bot_id: int, item_id: int):
    row = conn.execute(
        "SELECT * FROM library_item WHERE id = ? AND user_id = ? AND bot_id = ?",
        (int(item_id), int(user_id), int(bot_id)),
    ).fetchone()
    if row is None or str(row["source"] or "") == "artifact":
        raise HTTPException(status_code=404, detail="资料不存在")
    return row


def _item_dict(row, author: str = "") -> dict[str, Any]:
    if row is None:
        return {}
    return {
        "id": int(row["id"]),
        "bot_id": int(row["bot_id"]),
        "kind": str(row["kind"] or ""),
        "title": str(row["title"] or ""),
        "summary": str(row["summary"] or ""),
        "url": str(row["url"] or ""),
        "mime": str(row["mime"] or ""),
        "ext": _ext_of(row),
        "size_bytes": int(row["size_bytes"] or 0),
        "source": str(row["source"] or ""),
        "author": author,
        "created_at": str(row["created_at"] or ""),
    }


def _ext_of(row) -> str:
    if str(row["kind"] or "") == "link":
        return ""
    suffix = Path(str(row["title"] or "")).suffix.lower().lstrip(".")
    if suffix.isascii() and suffix.isalnum() and 1 <= len(suffix) <= 8:
        return suffix
    mime = str(row["mime"] or "").split(";")[0].strip().lower()
    return _MIME_EXT.get(mime, "")


def _mime_for_ext(ext: str) -> str:
    guessed = mimetypes.guess_type(f"file.{ext}")[0]
    return guessed or ""


def _ref_for_url(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]


def _clean_url(raw: str) -> str:
    return raw.rstrip(".,);，。；、)>）]」")


def _looks_like_raw_url(value: str) -> bool:
    text = str(value or "").strip()
    return text.startswith("http://") or text.startswith("https://")


def _host_label(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return (host or "链接")[:80]


def _markdown_title(url: str, message: str) -> str:
    for label, raw in _MD_LINK_RE.findall(message or ""):
        if _clean_url(raw) != url:
            continue
        text = re.sub(r"[*_`]+", "", label)
        text = re.sub(r"\s+", " ", text).strip()
        if text and not _looks_like_raw_url(text):
            return text[:80]
    return ""


def _title_for_url(url: str, message: str) -> tuple[str, bool]:
    titled = _markdown_title(url, message)
    if titled:
        return titled, True
    return _host_label(url), False


def _author_label(conn, user_id: int) -> str:
    row = conn.execute(
        "SELECT display_name, username FROM user WHERE id = ?",
        (int(user_id),),
    ).fetchone()
    if row is None:
        return ""
    return str(row["display_name"] or "").strip() or str(row["username"] or "").strip()


def _urls_in(text: str) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for match in _URL_RE.findall(text or ""):
        url = _clean_url(match)
        if not url or url in seen:
            continue
        seen.add(url)
        ordered.append(url)
    return ordered


def _upsert(
    conn,
    *,
    user_id: int,
    bot_id: int,
    kind: str,
    title: str,
    summary: str,
    url: str,
    storage_key: str,
    mime: str,
    size_bytes: int,
    source: str,
    source_ref: str,
    created_at: str,
    prefer_title: bool = False,
) -> int:
    existing = conn.execute(
        "SELECT id FROM library_item "
        "WHERE user_id = ? AND bot_id = ? AND source = ? AND source_ref = ?",
        (int(user_id), int(bot_id), source, source_ref),
    ).fetchone()
    if existing is not None:
        if title and source == "message":
            if prefer_title:
                conn.execute(
                    "UPDATE library_item SET title = ? WHERE id = ?",
                    (title[:191], int(existing["id"])),
                )
            else:
                conn.execute(
                    "UPDATE library_item SET title = ? WHERE id = ? AND ("
                    "title = '' OR title = url OR title LIKE 'http://%' OR title LIKE 'https://%'"
                    ")",
                    (title[:191], int(existing["id"])),
                )
        return int(existing["id"])
    cur = conn.execute(
        "INSERT INTO library_item ("
        "user_id, bot_id, kind, title, summary, url, storage_key, mime, "
        "size_bytes, source, source_ref, created_at"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            int(user_id),
            int(bot_id),
            kind,
            title[:191],
            summary[:500],
            url[:2000],
            storage_key[:255],
            mime[:128],
            int(size_bytes or 0),
            source,
            source_ref[:64],
            created_at or format_utc_storage(),
        ),
    )
    return int(cur.lastrowid)


def _sync_links(conn, user_id: int, bot_id: int) -> None:
    """只从用户消息抽链接。回复里单独出现的链接会从资料库里清掉。"""
    rows = conn.execute(
        "SELECT id, user_message, answer, created_at FROM mybot_run "
        "WHERE user_id = ? AND bot_id = ? ORDER BY id DESC LIMIT ?",
        (int(user_id), int(bot_id), _LINK_SCAN_LIMIT),
    ).fetchall()
    indexed: set[str] = set()
    reply_only: set[str] = set()
    for row in rows:
        user_text = str(row["user_message"] or "")
        answer = str(row["answer"] or "")
        created = str(row["created_at"] or "") or format_utc_storage()
        user_urls = _urls_in(user_text)
        user_set = set(user_urls)
        for url in user_urls:
            if url in indexed:
                continue
            indexed.add(url)
            title, prefer_title = _title_for_url(url, user_text)
            _upsert(
                conn,
                user_id=user_id,
                bot_id=bot_id,
                kind="link",
                title=title,
                summary=title,
                url=url,
                storage_key="",
                mime="",
                size_bytes=0,
                source="message",
                source_ref=_ref_for_url(url),
                created_at=created,
                prefer_title=prefer_title,
            )
        for url in _urls_in(answer):
            if url not in user_set:
                reply_only.add(url)
    stale = [url for url in reply_only if url not in indexed]
    if not stale:
        return
    user_rows = conn.execute(
        "SELECT user_message FROM mybot_run WHERE user_id = ? AND bot_id = ? "
        "ORDER BY id DESC LIMIT ?",
        (int(user_id), int(bot_id), _USER_TEXT_SCAN_LIMIT),
    ).fetchall()
    blob = "\n".join(str(item["user_message"] or "") for item in user_rows)
    for url in stale:
        if url in blob:
            continue
        conn.execute(
            "DELETE FROM library_item WHERE user_id = ? AND bot_id = ? "
            "AND source = 'message' AND url = ?",
            (int(user_id), int(bot_id), url),
        )


def _resolve_item_path(row, user_id: int) -> Path | None:
    if str(row["source"] or "") != "upload":
        return None
    key = str(row["storage_key"] or "").strip()
    if not key:
        return None
    return resolve_upload_path(key, int(user_id))


def store_upload(user_id: int, bot_id: int, filename: str | None, content_type: str | None, data: bytes) -> dict:
    saved = save_bytes(data, filename, content_type, int(user_id))
    with get_conn() as conn:
        item = record_upload(conn, int(user_id), int(bot_id), saved)
    item["file_id"] = str(saved.get("id") or "")
    return item
