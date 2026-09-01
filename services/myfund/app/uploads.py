# -*- coding: utf-8 -*-
"""对话附件：校验 / 落盘 / id→绝对路径映射（防路径穿越）。"""
from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Iterable, List, Optional

from fastapi import HTTPException

from . import config

IMAGE_EXTS = frozenset({"png", "jpg", "jpeg", "webp", "gif"})
# 头像落盘扩展名的查找顺序；只认固定文件名 avatar.<ext>，禁止目录穿越。
AVATAR_LOOKUP_EXTS = ("jpg", "jpeg", "png", "gif", "webp")
PUBLIC_AVATAR_URL = "/api/user/avatar"
AVATAR_MAX_BYTES = 5 * 1024 * 1024
FILE_EXTS = frozenset({"pdf", "txt", "md", "csv", "xlsx", "xls", "doc", "docx", "json", "tsv"})
ALLOWED_EXTS = IMAGE_EXTS | FILE_EXTS
UPLOAD_ID_RE = re.compile(r"^[0-9a-f]{32}$")
IMAGE_MARKER_RE = re.compile(r"\[图片附件[:：]")
CONTENT_TYPE_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "application/pdf": "pdf",
    "text/plain": "txt",
    "text/markdown": "md",
    "text/csv": "csv",
    "application/json": "json",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-excel": "xls",
}


def ensure_upload_dir() -> Path:
    dest = Path(config.UPLOAD_DIR)
    dest.mkdir(parents=True, exist_ok=True)
    return dest.resolve()


def sanitize_filename(name: Optional[str]) -> str:
    base = os.path.basename(str(name or "file")).strip() or "file"
    return re.sub(r"[^\w.\-()\u4e00-\u9fff]+", "_", base)[:200]


def ext_from_name(name: Optional[str]) -> str:
    suffix = Path(str(name or "")).suffix.lower().lstrip(".")
    return suffix


def _sniff_ext(data: bytes) -> Optional[str]:
    """按 magic byte 识别常见图片 / PDF；无法识别返回 None。"""
    if not data:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"%PDF"):
        return "pdf"
    return None


def classify_upload(
    filename: Optional[str],
    content_type: Optional[str],
    data: Optional[bytes] = None,
) -> tuple[str, str]:
    """返回 (kind, ext)。非法类型抛 400。有内容时校验 magic byte。"""
    ext = ext_from_name(filename)
    if ext not in ALLOWED_EXTS:
        guessed = CONTENT_TYPE_EXT.get((content_type or "").split(";")[0].strip().lower(), "")
        ext = guessed
    if ext not in ALLOWED_EXTS:
        raise HTTPException(status_code=400, detail="不支持的文件类型")
    if data and ext in IMAGE_EXTS | {"pdf"}:
        sniffed = _sniff_ext(data)
        if sniffed is None:
            raise HTTPException(status_code=400, detail="文件内容与声明类型不符")
        if sniffed == "jpg" and ext in {"jpg", "jpeg"}:
            pass
        elif sniffed != ext:
            ext = sniffed
    kind = "image" if ext in IMAGE_EXTS else "file"
    return kind, ext


def _user_upload_dir(user_id: int) -> Path:
    """返回用户专属上传目录；用户 ID 统一转为数字目录名，避免目录穿越。"""
    # user_id 来自已通过 JWT 鉴权并从数据库加载的用户记录，不接受客户端路径。
    return ensure_upload_dir() / str(int(user_id))


def save_bytes(
    data: bytes,
    filename: Optional[str],
    content_type: Optional[str],
    user_id: int,
) -> dict:
    """校验并写入 uploads/{user_id}/{uuid}.{ext}，返回上传元数据。"""
    if not data:
        raise HTTPException(status_code=400, detail="文件为空")
    max_bytes = int(config.UPLOAD_MAX_BYTES)
    if len(data) > max_bytes:
        raise HTTPException(status_code=413, detail="文件超过 20MB 上限")
    kind, ext = classify_upload(filename, content_type, data)
    dest_dir = _user_upload_dir(user_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    file_id = uuid.uuid4().hex
    rel = f"{file_id}.{ext}"
    dest = dest_dir / rel
    dest.write_bytes(data)
    return {
        "ok": True,
        "id": file_id,
        "filename": sanitize_filename(filename),
        "ext": ext,
        "size": len(data),
        "path": f"{dest_dir.name}/{rel}",
        "kind": kind,
    }


def _avatar_extension(filename: Optional[str], content_type: Optional[str]) -> str:
    """校验头像类型并返回落盘扩展名；头像只允许常见图片格式。"""
    ext = ext_from_name(filename)
    if ext in IMAGE_EXTS:
        return ext
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if mime.startswith("image/"):
        mapped = CONTENT_TYPE_EXT.get(mime, "")
        if mapped in IMAGE_EXTS:
            return mapped
    raise HTTPException(status_code=415, detail="头像仅支持 jpg、jpeg、png、gif、webp 图片")


def save_avatar_bytes(
    data: bytes,
    filename: Optional[str],
    content_type: Optional[str],
    user_id: int,
) -> str:
    """把头像覆盖保存到 uploads/{user_id}/avatar.{ext}，返回绝对路径。"""
    if not data:
        raise HTTPException(status_code=422, detail="头像文件不能为空")
    if len(data) > AVATAR_MAX_BYTES:
        raise HTTPException(status_code=413, detail="头像文件超过 5MB 上限")
    ext = _avatar_extension(filename, content_type)
    sniffed = _sniff_ext(data)
    if sniffed is None or sniffed not in IMAGE_EXTS:
        raise HTTPException(status_code=400, detail="头像文件内容不是合法图片")
    if sniffed == "jpg" and ext in {"jpg", "jpeg"}:
        pass
    elif sniffed != ext:
        ext = sniffed
    dest_dir = _user_upload_dir(user_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    temporary = dest_dir / f".avatar-{uuid.uuid4().hex}.tmp"
    destination = dest_dir / f"avatar.{ext}"
    try:
        temporary.write_bytes(data)
        for old_ext in IMAGE_EXTS:
            old = dest_dir / f"avatar.{old_ext}"
            if old != destination and old.is_file():
                old.unlink()
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()
    return str(destination.resolve())


def resolve_avatar_path(user_id: int) -> Optional[Path]:
    """只读 uploads/{user_id}/avatar.<ext>；不存在或越界返回 None。"""
    dest_dir = _user_upload_dir(int(user_id)).resolve()
    root_dir = ensure_upload_dir()
    try:
        dest_dir.relative_to(root_dir)
    except ValueError:
        return None
    for ext in AVATAR_LOOKUP_EXTS:
        candidate = dest_dir / f"avatar.{ext}"
        resolved = candidate.resolve()
        try:
            resolved.relative_to(dest_dir)
        except ValueError:
            continue
        if resolved.is_file():
            return resolved
    return None


def media_visible_path(src: Path) -> Path:
    """返回模型可读的本地图片路径（自建 runtime 直接读上传目录，不再拷贝）。"""
    return src


def resolve_upload_path(file_id: str, user_id: int) -> Optional[Path]:
    """仅接受 32 位 hex id，在用户目录内查找 {id}.*。穿越/缺失返回 None。"""
    raw = str(file_id or "").strip().lower()
    if not UPLOAD_ID_RE.match(raw):
        return None
    root_dir = ensure_upload_dir()
    dest_dir = _user_upload_dir(user_id)
    matches = [p for p in dest_dir.glob(f"{raw}.*") if p.is_file()]
    if len(matches) != 1:
        return None
    resolved = matches[0].resolve()
    try:
        resolved.relative_to(dest_dir.resolve())
        dest_dir.resolve().relative_to(root_dir)
    except ValueError:
        return None
    return resolved


def message_has_image_marker(message: str) -> bool:
    return bool(IMAGE_MARKER_RE.search(message or ""))


def attachments_have_image(
    attachments: Optional[Iterable[dict]], user_id: Optional[int] = None
) -> bool:
    for item in attachments or []:
        kind = (item.get("kind") if isinstance(item, dict) else getattr(item, "kind", "")) or ""
        if str(kind).lower() == "image":
            return True
        file_id = (item.get("id") if isinstance(item, dict) else getattr(item, "id", "")) or ""
        if user_id is None:
            continue
        path = resolve_upload_path(str(file_id), user_id)
        if path and path.suffix.lower().lstrip(".") in IMAGE_EXTS:
            return True
    return False


def apply_attachments(
    message: str, attachments: Optional[List[dict]], user_id: int
) -> tuple[str, bool]:
    """把 attachments id 映射成绝对路径标记，拼进 message。

    返回 (prompt, has_image)。id 不存在或非法 → 400。
    路径只由服务端拼接，客户端不能传入任意 path。
    """
    text = message or ""
    has_image = message_has_image_marker(text)
    if not attachments:
        return text, has_image
    lines: List[str] = []
    for raw in attachments:
        item = raw if isinstance(raw, dict) else raw.model_dump()
        file_id = str(item.get("id") or "").strip()
        path = resolve_upload_path(file_id, user_id)
        if path is None:
            raise HTTPException(status_code=400, detail="附件不存在或非法")
        kind = str(item.get("kind") or "").lower()
        if not kind:
            kind = "image" if path.suffix.lower().lstrip(".") in IMAGE_EXTS else "file"
        name = sanitize_filename(item.get("name") or path.name)
        if kind == "image":
            visible = media_visible_path(path)
            lines.append(f"[图片附件：{visible}]")
            has_image = True
        else:
            lines.append(f"[文件附件：{path} 名称:{name}]")
    if not lines:
        return text, has_image
    prefix = text.rstrip()
    joined = "\n".join(lines)
    prompt = f"{prefix}\n\n{joined}" if prefix else joined
    return prompt, has_image
