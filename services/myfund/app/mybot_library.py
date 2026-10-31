# -*- coding: utf-8 -*-
"""按 bot 索引管理页资料库（library_item）。

收录用户上传、用户消息里的链接，以及对话里 library_save 写入的
Markdown / 纯文本（source=bot）。助手回复里的链接、自动化产物
（source=artifact）不进可见列表。链接标题用页面名或主机名，不把原始 URL 当标题。
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import re
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response

from .agent_tool_registry import _reg, _schema
from .artifacts import TEXT_EXTS
from .db import get_conn
from .mybot_task_gate import SelfTalkDenied, refuse_unless_user_turn, turn_from_tool_args
from .time_semantics import format_utc_storage
from .uploads import IMAGE_EXTS, resolve_upload_path, sanitize_filename, save_bytes

_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_MD_LINK_RE = re.compile(r"\[([^\]\n]{1,120})\]\((https?://[^)\s]+)\)")
_TEXT_UPLOAD_EXTS = frozenset({"txt", "md", "csv", "tsv", "json"})
_OFFICE_EXTS = frozenset({"doc", "docx", "xls", "xlsx"})
_PREVIEW_CHARS = 8000
_PAGE_READ_MAX_BYTES = 2 * 1024 * 1024
_PAGE_READ_EXTS = frozenset({"md", "markdown", "txt"})
_LINK_SCAN_LIMIT = 80
# 对话写入用独立来源，管理页列表只排除 artifact，因此 source=bot 会显示出来。
SOURCE_BOT = "bot"
_FILE_SOURCES = frozenset({"upload", SOURCE_BOT})
LIBRARY_READ_TOOLS = ("library_list", "library_search", "library_preview")
LIBRARY_WRITE_TOOLS = ("library_save",)
BOT_TEXT_MAX_CHARS = 200_000
_TITLE_MAX = 191
_LIST_TOOL_CAP = 40
_SEARCH_TOOL_CAP = 20
_BOT_EXTS = frozenset({"md", "txt"})
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\ufeff]")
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
_LIBRARY_DIAGNOSTICS: ContextVar[tuple | None] = ContextVar("mybot_library_output_diagnostics", default=None)


def bind_library_diagnostics(*, user_id: int, bot_id: int, run_id: int | None, callback) -> Token:
    """Bind a private run accumulator, never a model-controlled tool argument.

    The caller resets the token in ``finally`` around the model/tool execution.
    Only accepted terminal run delivery may later write these diagnostics to
    the platform badcase table; the library tool itself never does so.
    """
    try:
        owner = (int(user_id), int(bot_id), int(run_id or 0))
    except (TypeError, ValueError):
        owner = (0, 0, 0)
    binding = (*owner, callback) if min(owner) > 0 and callable(callback) else None
    return _LIBRARY_DIAGNOSTICS.set(binding)


def reset_library_diagnostics(token: Token) -> None:
    _LIBRARY_DIAGNOSTICS.reset(token)


def _note_saved_output_diagnostics(args: dict, *, title: str, body: str, summary: str) -> None:
    binding = _LIBRARY_DIAGNOSTICS.get()
    if binding is None:
        return
    try:
        owner = tuple(int(args.get(key) or 0) for key in ("_user_id", "_bot_id", "_run_id"))
    except (TypeError, ValueError):
        return
    if owner != binding[:3]:
        return
    from .mybot_public_response import sanitize_public_response
    categories = {
        category
        for value in (title, body, summary)
        for category in sanitize_public_response(value).issue_categories
    }
    for category in sorted(categories):
        # The diagnostic is metadata only. Never copy the generated document,
        # tool arguments, uploaded bytes or user prompt into telemetry.
        try:
            binding[3](category, "library_saved_body_diagnostic", "library_save")
        except Exception:
            pass  # Private telemetry cannot turn an accepted save into failure.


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
    """管理页资料库。source=artifact 不出现；source=bot 的文档留在列表里。"""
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
        if row["source"] == SOURCE_BOT:
            from .mybot_public_response import sanitize_public_response
            text = sanitize_public_response(text).text
        item["preview"] = {"type": "text", "text": text}
        return item
    item["preview"] = {"type": "binary", "text": item["title"]}
    return item


def library_file(conn, user_id: int, bot_id: int, item_id: int) -> Response:
    row = _own_item(conn, user_id, bot_id, item_id)
    if str(row["kind"] or "") == "link":
        raise HTTPException(status_code=404, detail="链接没有文件")
    path = _resolve_item_path(row, user_id)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    ext = path.suffix.lower().lstrip(".") or _ext_of(row)
    if str(row["source"] or "") == SOURCE_BOT and ext in _PAGE_READ_EXTS:
        # The Page dialog consumes this full-file endpoint, not the 8k preview.
        # Publish a bounded projection without rewriting the research document
        # used by internal history/tool pagination or touching uploaded files.
        try:
            with path.open("rb") as stream:
                data = stream.read(_PAGE_READ_MAX_BYTES + 1)
        except OSError as exc:
            raise HTTPException(status_code=404, detail="文件不存在") from exc
        if len(data) > _PAGE_READ_MAX_BYTES:
            raise HTTPException(status_code=413, detail="文件过大，暂时无法预览")
        from .mybot_public_response import sanitize_public_response
        text = sanitize_public_response(data.decode("utf-8-sig", errors="replace")).text
        media = "text/markdown" if ext in {"md", "markdown"} else "text/plain"
        filename = str(row["title"] or path.name)
        quoted = quote(filename)
        disposition = f"inline; filename*=utf-8''{quoted}" if quoted != filename else f'inline; filename="{filename}"'
        return Response(text, media_type=media, headers={**headers, "Content-Disposition": disposition})
    return FileResponse(
        path,
        media_type=media,
        filename=str(row["title"] or path.name),
        content_disposition_type="inline",
        headers=headers,
    )


def _own_item(conn, user_id: int, bot_id: int, item_id: int):
    row = conn.execute(
        "SELECT * FROM library_item WHERE id = ? AND user_id = ? AND bot_id = ?",
        (int(item_id), int(user_id), int(bot_id)),
    ).fetchone()
    if row is None or str(row["source"] or "") == "artifact":
        raise HTTPException(status_code=404, detail="资料不存在")
    return row


def _item_dict(row, author: str = "", *, _public: bool = True) -> dict[str, Any]:
    if row is None:
        return {}
    title, summary = str(row["title"] or ""), str(row["summary"] or "")
    if _public and str(row["source"] or "") == SOURCE_BOT:
        from .mybot_public_response import sanitize_public_response
        title = sanitize_public_response(title).text
        summary = sanitize_public_response(summary).text
    return {
        "id": int(row["id"]),
        "bot_id": int(row["bot_id"]),
        "kind": str(row["kind"] or ""),
        "title": title,
        "summary": summary,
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
    _require_owned_bot(conn, int(user_id), int(bot_id))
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
    # 用户上传和 bot 写入的正文都在该用户的上传目录。链接和自动化产物没有这份文件。
    if str(row["source"] or "") not in _FILE_SOURCES:
        return None
    key = str(row["storage_key"] or "").strip()
    if not key:
        return None
    return resolve_upload_path(key, int(user_id))


def store_upload(user_id: int, bot_id: int, filename: str | None, content_type: str | None, data: bytes) -> dict:
    with get_conn() as conn:
        _require_owned_bot(conn, int(user_id), int(bot_id))
        saved = save_bytes(data, filename, content_type, int(user_id))
        item = record_upload(conn, int(user_id), int(bot_id), saved)
    item["file_id"] = str(saved.get("id") or "")
    return item


def _require_owned_bot(conn, user_id: int, bot_id: int) -> None:
    from .mybot_delete import lock_owned_bot

    try:
        lock_owned_bot(conn, user_id, bot_id)
    except HTTPException as exc:
        raise ValueError("bot 不存在") from exc


def _title_ext(title: str) -> str:
    suffix = Path(str(title or "")).suffix.lower().lstrip(".")
    if suffix == "markdown":
        return "md"
    if suffix in _BOT_EXTS:
        return suffix
    return ""


def _normalize_bot_ext(ext: str | None, title: str) -> str:
    if ext is not None and not isinstance(ext, str):
        raise ValueError("只能把 Markdown 或纯文本存进资料库")
    raw = str(ext or "").strip().lower().lstrip(".")
    if raw in {"markdown", "md"}:
        return "md"
    if raw in {"text", "txt", "plain"}:
        return "txt"
    if raw:
        raise ValueError("只能把 Markdown 或纯文本存进资料库")
    return _title_ext(title) or "md"


def _display_title(title: str, ext: str) -> str:
    text = _CTRL_RE.sub(" ", str(title or ""))
    text = text.replace("/", " ").replace("\\", " ")
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        raise ValueError("标题不能为空")
    current = _title_ext(text)
    if current:
        if current != ext:
            raise ValueError("标题扩展名和正文格式不一致")
        text = text[: -len(Path(text).suffix)].strip()
    stem = text.strip(" .") or "资料"
    suffix = f".{ext}"
    room = _TITLE_MAX - len(suffix)
    if room < 1:
        raise ValueError("标题不能为空")
    if len(stem) > room:
        stem = stem[:room].rstrip(" .") or "资料"
    return f"{stem}{suffix}"


def _normalize_bot_body(body: str) -> str:
    if not isinstance(body, str):
        raise ValueError("正文需要是文本")
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    text = _CTRL_RE.sub("", text)
    if not text.strip():
        raise ValueError("正文不能为空")
    if len(text) > BOT_TEXT_MAX_CHARS:
        raise ValueError(f"正文超过 {BOT_TEXT_MAX_CHARS} 字，请缩短后再存入资料库")
    return text


def _summary_line(given: str, body: str) -> str:
    text = str(given or "").strip()
    if not text:
        text = body.strip().split("\n", 1)[0].strip()
    text = _CTRL_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:180]


def save_bot_text(
    user_id: int,
    bot_id: int,
    *,
    title: str,
    body: str,
    ext: str | None = None,
    summary: str = "",
) -> dict[str, Any]:
    """把 bot 生成的 Markdown / 纯文本存进管理页资料库。

    来源固定为 ``bot``，因此会出现在资料库列表里。不改用户上传那条路径。
    """
    uid = int(user_id)
    bid = int(bot_id)
    if uid <= 0 or bid <= 0:
        raise ValueError("缺少当前用户或 bot")
    text = _normalize_bot_body(body)
    chosen = _normalize_bot_ext(ext, title)
    display = _display_title(title, chosen)
    filename = sanitize_filename(display)
    if not filename.lower().endswith(f".{chosen}"):
        filename = sanitize_filename(f"{Path(display).stem or '资料'}.{chosen}")
    data = text.encode("utf-8")
    mime = "text/markdown" if chosen == "md" else "text/plain"
    with get_conn() as conn:
        _require_owned_bot(conn, uid, bid)
    try:
        saved = save_bytes(data, filename, mime, uid)
    except HTTPException as exc:
        detail = exc.detail
        raise ValueError(str(detail or "资料没有写成")) from exc
    file_id = str(saved.get("id") or "").strip()
    if not file_id:
        raise ValueError("资料没有写成")
    with get_conn() as conn:
        item_id = _upsert(
            conn,
            user_id=uid,
            bot_id=bid,
            kind="file",
            title=display,
            summary=_summary_line(summary, text),
            url="",
            storage_key=file_id,
            mime=mime,
            size_bytes=len(data),
            source=SOURCE_BOT,
            source_ref=file_id,
            created_at=format_utc_storage(),
        )
        row = conn.execute(
            "SELECT * FROM library_item WHERE id = ?",
            (item_id,),
        ).fetchone()
        return _item_dict(row, author=_author_label(conn, uid))


def turn_source_ref(run_id: int) -> str:
    """一个回合只对应一条资料页。重试复用同一 source_ref。"""
    return f"turn:{int(run_id)}"[:64]


def save_turn_library_page(
    user_id: int,
    bot_id: int,
    run_id: int,
    *,
    title: str,
    body: str,
    summary: str = "",
) -> dict[str, Any]:
    """把这一回合的可见正文存成 source=bot 的 Markdown。

    ``source_ref`` 固定为 ``turn:{run_id}``，同一回合再次写入会换文件并更新这一行，
    不会在资料库里堆出第二份。
    """
    uid = int(user_id)
    bid = int(bot_id)
    rid = int(run_id)
    if uid <= 0 or bid <= 0 or rid <= 0:
        raise ValueError("缺少当前用户、bot 或回合")
    text = _normalize_bot_body(body)
    display = _display_title(title, "md")
    filename = sanitize_filename(display)
    if not filename.lower().endswith(".md"):
        filename = sanitize_filename(f"{Path(display).stem or '资料'}.md")
    data = text.encode("utf-8")
    mime = "text/markdown"
    with get_conn() as conn:
        _require_owned_bot(conn, uid, bid)
    try:
        saved = save_bytes(data, filename, mime, uid)
    except HTTPException as exc:
        detail = exc.detail
        raise ValueError(str(detail or "资料没有写成")) from exc
    file_id = str(saved.get("id") or "").strip()
    if not file_id:
        raise ValueError("资料没有写成")
    ref = turn_source_ref(rid)
    summary_text = _summary_line(summary, text)
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM library_item "
            "WHERE user_id = ? AND bot_id = ? AND source = ? AND source_ref = ?",
            (uid, bid, SOURCE_BOT, ref),
        ).fetchone()
        if existing is not None:
            item_id = int(existing["id"])
            conn.execute(
                "UPDATE library_item SET kind = 'file', title = ?, summary = ?, "
                "storage_key = ?, mime = ?, size_bytes = ? WHERE id = ?",
                (
                    display[:191],
                    summary_text,
                    file_id[:255],
                    mime[:128],
                    len(data),
                    item_id,
                ),
            )
        else:
            item_id = _upsert(
                conn,
                user_id=uid,
                bot_id=bid,
                kind="file",
                title=display,
                summary=summary_text,
                url="",
                storage_key=file_id,
                mime=mime,
                size_bytes=len(data),
                source=SOURCE_BOT,
                source_ref=ref,
                created_at=format_utc_storage(),
            )
        row = conn.execute(
            "SELECT * FROM library_item WHERE id = ?",
            (item_id,),
        ).fetchone()
        return _item_dict(row, author=_author_label(conn, uid))


def search_library_by_title(conn, user_id: int, bot_id: int, title: str) -> list[dict[str, Any]]:
    """按标题子串查找当前 bot 可见资料。不搜正文。"""
    needle = str(title or "").strip()
    if not needle:
        raise ValueError("请提供标题关键词")
    if len(needle) > 80:
        raise ValueError("标题关键词过长")
    folded = needle.casefold()
    items = list_library(conn, int(user_id), int(bot_id))["items"]
    return [item for item in items if folded in str(item.get("title") or "").casefold()]


def _tool_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _denied(message: str) -> str:
    return message


def _owner_ids(args: dict) -> tuple[int, int] | str:
    try:
        user_id = int(args.get("_user_id"))
        bot_id = int(args.get("_bot_id"))
    except (TypeError, ValueError):
        return "缺少当前用户或 bot，无法使用资料库"
    if user_id <= 0 or bot_id <= 0:
        return "缺少当前用户或 bot，无法使用资料库"
    return user_id, bot_id


def _require_bot_surface(args: dict) -> str | None:
    surface = str(args.get("_surface") or "").strip()
    if surface != "mybot_local":
        return "这个工具只能在当前 bot 的对话里使用，读写的是这个 bot 管理页上的资料库"
    return None


def _write_refusal(args: dict) -> str | None:
    try:
        refuse_unless_user_turn(turn_from_tool_args(args))
    except SelfTalkDenied:
        return _tool_json(
            {
                "ok": False,
                "code": "self_talk_forbidden",
                "message": "这一轮不是用户发出的消息，不能往资料库写入。",
            }
        )
    return None


def _public_tool_item(item: dict[str, Any]) -> dict[str, Any]:
    out = {
        "id": int(item["id"]),
        "title": item.get("title") or "",
        "kind": item.get("kind") or "",
        "source": item.get("source") or "",
        "ext": item.get("ext") or "",
        "created_at": item.get("created_at") or "",
    }
    if item.get("url"):
        out["url"] = item["url"]
    if item.get("size_bytes"):
        out["size_bytes"] = int(item["size_bytes"])
    if item.get("bot_id"):
        out["bot_id"] = int(item["bot_id"])
    if item.get("source_run_id"):
        out["source_run_id"] = int(item["source_run_id"])
    return out


def _page_preview_bounds(args: dict) -> tuple[int, int]:
    offset = args.get("offset", 0)
    limit = args.get("limit", _PREVIEW_CHARS)
    # bool is an int subclass, but never a meaningful character offset or size.
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是大于等于 0 的整数字符位置")
    if type(limit) is not int or not 1 <= limit <= _PREVIEW_CHARS:
        raise ValueError(f"limit 必须是 1 到 {_PREVIEW_CHARS} 的整数")
    return offset, limit


def _tool_library_preview(conn, user_id: int, bot_id: int, item_id: int, *, offset: int, limit: int) -> dict[str, Any]:
    """Read a bounded Page segment without changing the management UI's preview API."""
    row = _own_item(conn, user_id, bot_id, item_id)
    path = _resolve_item_path(row, user_id)
    is_page = (
        str(row["kind"] or "") == "file"
        and str(row["source"] or "") in _FILE_SOURCES
        and (path.suffix.lower().lstrip(".") if path else _ext_of(row)) in _PAGE_READ_EXTS
    )
    if not is_page:
        return library_preview(conn, user_id, bot_id, item_id)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="资料不存在")
    try:
        with path.open("rb") as stream:
            data = stream.read(_PAGE_READ_MAX_BYTES + 1)
    except OSError as exc:
        raise HTTPException(status_code=404, detail="资料不存在") from exc
    if len(data) > _PAGE_READ_MAX_BYTES:
        raise ValueError("Page 超过 2MiB，不能通过资料库工具读取，请先缩小文档")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Page 不是 UTF-8 文本，无法读取正文") from exc
    if "\x00" in text:
        raise ValueError("Page 不是可读取的文本，无法读取正文")
    start = min(offset, len(text))
    end = min(start + limit, len(text))
    has_more = end < len(text)
    item = _item_dict(row, author=_author_label(conn, user_id), _public=False)
    source_run = re.fullmatch(r"turn:([1-9]\d*)", str(row["source_ref"] or ""))
    if str(row["source"] or "") == SOURCE_BOT and source_run:
        item["source_run_id"] = int(source_run.group(1))
    item["preview"] = {
        "type": "text",
        "text": text[start:end],
        "truncated": has_more,
        "offset": start,
        "end_offset": end,
        "total_chars": len(text),
        "next_offset": end if has_more else None,
        "has_more": has_more,
    }
    return item


async def _h_library_list(args: dict) -> str:
    surface_error = _require_bot_surface(args)
    if surface_error:
        return _denied(surface_error)
    owner = _owner_ids(args)
    if isinstance(owner, str):
        return _denied(owner)
    user_id, bot_id = owner
    try:
        with get_conn() as conn:
            _require_owned_bot(conn, user_id, bot_id)
            items = list_library(conn, user_id, bot_id)["items"]
    except ValueError as exc:
        return _denied(str(exc))
    total = len(items)
    visible = items[:_LIST_TOOL_CAP]
    payload: dict[str, Any] = {
        "ok": True,
        "library": "当前用户、当前 bot 的管理页资料库",
        "total": total,
        "items": [_public_tool_item(item) for item in visible],
    }
    if total > len(visible):
        payload["truncated"] = True
    return _tool_json(payload)


async def _h_library_search(args: dict) -> str:
    surface_error = _require_bot_surface(args)
    if surface_error:
        return _denied(surface_error)
    owner = _owner_ids(args)
    if isinstance(owner, str):
        return _denied(owner)
    user_id, bot_id = owner
    try:
        with get_conn() as conn:
            _require_owned_bot(conn, user_id, bot_id)
            matched = search_library_by_title(
                conn, user_id, bot_id, str(args.get("title") or "")
            )
    except ValueError as exc:
        return _denied(str(exc))
    total = len(matched)
    visible = matched[:_SEARCH_TOOL_CAP]
    payload = {
        "ok": True,
        "library": "当前用户、当前 bot 的管理页资料库",
        "query": str(args.get("title") or "").strip(),
        "total": total,
        "items": [_public_tool_item(item) for item in visible],
    }
    if total > len(visible):
        payload["truncated"] = True
    return _tool_json(payload)


async def _h_library_preview(args: dict) -> str:
    surface_error = _require_bot_surface(args)
    if surface_error:
        return _denied(surface_error)
    owner = _owner_ids(args)
    if isinstance(owner, str):
        return _denied(owner)
    user_id, bot_id = owner
    try:
        item_id = int(args.get("id"))
    except (TypeError, ValueError):
        return _denied("id 必填")
    try:
        offset, limit = _page_preview_bounds(args)
        with get_conn() as conn:
            _require_owned_bot(conn, user_id, bot_id)
            item = _tool_library_preview(conn, user_id, bot_id, item_id, offset=offset, limit=limit)
    except HTTPException:
        return _tool_json({"ok": False, "message": "资料不存在"})
    except ValueError as exc:
        return _denied(str(exc))
    preview = item.get("preview") if isinstance(item.get("preview"), dict) else {}
    text = str(preview.get("text") or "")
    body: dict[str, Any] = {"type": str(preview.get("type") or ""), "text": text}
    if "has_more" in preview:
        for key in ("truncated", "offset", "end_offset", "total_chars", "next_offset", "has_more"):
            body[key] = preview[key]
    elif body["type"] == "text" and len(text) >= _PREVIEW_CHARS:
        body["truncated"] = True
    return _tool_json(
        {
            "ok": True,
            "library": "当前用户、当前 bot 的管理页资料库",
            "item": _public_tool_item(item),
            "preview": body,
        }
    )


async def _h_library_save(args: dict) -> str:
    denied = _require_bot_surface(args) or _write_refusal(args)
    if denied:
        return denied
    owner = _owner_ids(args)
    if isinstance(owner, str):
        return _denied(owner)
    user_id, bot_id = owner
    title = args.get("title")
    body = args.get("body")
    if not isinstance(title, str) or not title.strip():
        return _denied("标题不能为空")
    if not isinstance(body, str):
        return _denied("正文需要是文本")
    ext = args.get("ext")
    summary = args.get("summary") if isinstance(args.get("summary"), str) else ""
    try:
        item = save_bot_text(
            user_id,
            bot_id,
            title=title,
            body=body,
            ext=ext if isinstance(ext, str) else None,
            summary=summary,
        )
    except ValueError as exc:
        return _denied(str(exc))
    _note_saved_output_diagnostics(args, title=title, body=body, summary=summary)
    return _tool_json(
        {
            "ok": True,
            "created": True,
            "visible_in_library": True,
            "source": SOURCE_BOT,
            "item": _public_tool_item(item),
            "message": "已存入当前 bot 的管理页资料库，列表里能看到这条。",
        }
    )


# access 标成 write，使资料库工具留在 Bot 本地对话白名单，不进入 invest 默认目录。
_LIBRARY_DESC = "当前用户、当前 bot 的管理页资料库（library_item）"
_reg(
    "library_list",
    f"列出{_LIBRARY_DESC}里能看到的资料。"
    "包括用户上传的文件、用户消息里的链接，以及 library_save 存入的文档。"
    "按创建时间从新到旧。只读。",
    _schema({}),
    _h_library_list,
    "📚",
    access="write",
    credential_scope="user",
)
_reg(
    "library_search",
    f"按标题在{_LIBRARY_DESC}里查找。匹配标题子串，不搜正文。只读。",
    _schema(
        {
            "title": {
                "type": "string",
                "description": "标题里的一段文字，必填",
            }
        },
        ["title"],
    ),
    _h_library_search,
    "📚",
    access="write",
    credential_scope="user",
)
_reg(
    "library_preview",
    f"预览{_LIBRARY_DESC}里某一条的正文。"
    "id 来自对话中的 library_page 标记、library_list 或 library_search。"
    "Markdown/纯文本 Page 支持按字符 offset 分页，每次最多 8000 字；"
    "has_more 为 true 时继续使用返回的 next_offset，直到读到所需细节。"
    "只读，不访问任意路径或 URL。",
    _schema(
        {
            "id": {"type": "integer", "description": "当前 bot 的资料 id"},
            "offset": {"type": "integer", "minimum": 0, "description": "Unicode 字符位置，默认 0；续页使用 next_offset"},
            "limit": {"type": "integer", "minimum": 1, "maximum": _PREVIEW_CHARS, "description": "本次读取字符数，默认且最多 8000"},
        },
        ["id"],
    ),
    _h_library_preview,
    "📚",
    access="write",
    credential_scope="user",
)
_reg(
    "library_save",
    f"把 Markdown 或纯文本新增进{_LIBRARY_DESC}，source 记为 bot。"
    "保存后这条会出现在资料库列表里。每次调用新增一条，同名标题各存一份。"
    "用户上传仍走原来的上传入口。只在用户刚发来的这一轮调用。"
    "标题和正文必填。不要写入密码、密钥或验证码。",
    _schema(
        {
            "title": {
                "type": "string",
                "description": "资料库列表里显示的标题。可带 .md 或 .txt",
            },
            "body": {
                "type": "string",
                "description": "要保存的 Markdown 或纯文本正文",
            },
            "ext": {
                "type": "string",
                "enum": ["md", "txt"],
                "description": "正文格式。省略时看标题后缀，否则为 md",
            },
            "summary": {
                "type": "string",
                "description": "一句摘要。省略时用正文首行",
            },
        },
        ["title", "body"],
    ),
    _h_library_save,
    "📚",
    access="write",
    credential_scope="user",
)
