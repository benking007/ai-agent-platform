# -*- coding: utf-8 -*-
"""按 bot 索引资料：上传、对话里的链接、自动化产物。

上传走现有 save_bytes。链接和产物在列表时补进 library_item，
不另做触发器。预览覆盖图片、文本和链接。
"""
from __future__ import annotations

import hashlib
import mimetypes
import re
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from fastapi.responses import FileResponse

from .artifacts import TEXT_EXTS, resolve_user_file
from .db import get_conn, table_columns
from .time_semantics import format_utc_storage
from .uploads import IMAGE_EXTS, resolve_upload_path, save_bytes

_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_TEXT_UPLOAD_EXTS = frozenset({"txt", "md", "csv", "tsv", "json"})
_PREVIEW_CHARS = 8000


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
        ).fetchone()
    )


def list_library(conn, user_id: int, bot_id: int) -> dict[str, Any]:
    _sync_links(conn, user_id, bot_id)
    _sync_artifacts(conn, user_id, bot_id)
    rows = conn.execute(
        "SELECT * FROM library_item WHERE user_id = ? AND bot_id = ? "
        "ORDER BY created_at DESC, id DESC",
        (int(user_id), int(bot_id)),
    ).fetchall()
    return {"items": [_item_dict(row) for row in rows]}


def library_preview(conn, user_id: int, bot_id: int, item_id: int) -> dict[str, Any]:
    row = _own_item(conn, user_id, bot_id, item_id)
    item = _item_dict(row)
    kind = item["kind"]
    if kind == "link":
        item["preview"] = {
            "type": "link",
            "url": item["url"],
            "text": item["summary"] or item["url"],
        }
        return item
    path = _resolve_item_path(row, user_id)
    if path is None or not path.is_file():
        item["preview"] = {"type": "missing", "text": "文件不在了"}
        return item
    ext = path.suffix.lower().lstrip(".")
    if ext in IMAGE_EXTS or kind == "image":
        item["preview"] = {"type": "image", "text": ""}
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
    if row is None:
        raise HTTPException(status_code=404, detail="资料不存在")
    return row


def _item_dict(row) -> dict[str, Any]:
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
        "size_bytes": int(row["size_bytes"] or 0),
        "source": str(row["source"] or ""),
        "created_at": str(row["created_at"] or ""),
    }


def _mime_for_ext(ext: str) -> str:
    guessed = mimetypes.guess_type(f"file.{ext}")[0]
    return guessed or ""


def _ref_for_url(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]


def _clean_url(raw: str) -> str:
    return raw.rstrip(".,);，。；、)>）]」")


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
) -> int:
    existing = conn.execute(
        "SELECT id FROM library_item "
        "WHERE user_id = ? AND bot_id = ? AND source = ? AND source_ref = ?",
        (int(user_id), int(bot_id), source, source_ref),
    ).fetchone()
    if existing is not None:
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
    rows = conn.execute(
        "SELECT id, user_message, answer, created_at FROM mybot_run "
        "WHERE user_id = ? AND bot_id = ? ORDER BY id DESC LIMIT 80",
        (int(user_id), int(bot_id)),
    ).fetchall()
    for row in rows:
        blob = f"{row['user_message'] or ''}\n{row['answer'] or ''}"
        created = str(row["created_at"] or "") or format_utc_storage()
        seen: set[str] = set()
        for match in _URL_RE.findall(blob):
            url = _clean_url(match)
            if not url or url in seen:
                continue
            seen.add(url)
            _upsert(
                conn,
                user_id=user_id,
                bot_id=bot_id,
                kind="link",
                title=url[:80],
                summary=url,
                url=url,
                storage_key="",
                mime="",
                size_bytes=0,
                source="message",
                source_ref=_ref_for_url(url),
                created_at=created,
            )


def _sync_artifacts(conn, user_id: int, bot_id: int) -> None:
    if "output_path" not in table_columns(conn, "automation_run"):
        return
    if "bot_id" not in table_columns(conn, "automation_task"):
        return
    rows = conn.execute(
        "SELECT r.id, r.output_path, r.output_name, r.started_at, t.name "
        "FROM automation_run r "
        "JOIN automation_task t ON t.id = r.task_id "
        "WHERE t.user_id = ? AND t.bot_id = ? "
        "AND r.output_path IS NOT NULL AND r.output_path != '' "
        "ORDER BY r.id DESC LIMIT 40",
        (int(user_id), int(bot_id)),
    ).fetchall()
    for row in rows:
        rel = str(row["output_path"] or "").strip()
        if not rel:
            continue
        title = str(row["output_name"] or row["name"] or Path(rel).name)
        ext = Path(rel).suffix.lower().lstrip(".")
        if ext in IMAGE_EXTS:
            kind = "image"
        elif ext in TEXT_EXTS or ext in _TEXT_UPLOAD_EXTS:
            kind = "doc"
        else:
            kind = "file"
        _upsert(
            conn,
            user_id=user_id,
            bot_id=bot_id,
            kind=kind,
            title=title,
            summary="",
            url="",
            storage_key=rel,
            mime=_mime_for_ext(ext),
            size_bytes=0,
            source="artifact",
            source_ref=f"ar:{int(row['id'])}",
            created_at=str(row["started_at"] or "") or format_utc_storage(),
        )


def _resolve_item_path(row, user_id: int) -> Path | None:
    source = str(row["source"] or "")
    key = str(row["storage_key"] or "").strip()
    if source == "upload":
        return resolve_upload_path(key, int(user_id))
    if source == "artifact" and key:
        try:
            return resolve_user_file(int(user_id), key)
        except HTTPException:
            return None
    return None


def store_upload(user_id: int, bot_id: int, filename: str | None, content_type: str | None, data: bytes) -> dict:
    saved = save_bytes(data, filename, content_type, int(user_id))
    with get_conn() as conn:
        item = record_upload(conn, int(user_id), int(bot_id), saved)
    item["file_id"] = str(saved.get("id") or "")
    return item
