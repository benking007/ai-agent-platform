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


def classify_upload(filename: Optional[str], content_type: Optional[str]) -> tuple[str, str]:
    """返回 (kind, ext)。非法类型抛 400。"""
    ext = ext_from_name(filename)
    if ext not in ALLOWED_EXTS:
        guessed = CONTENT_TYPE_EXT.get((content_type or "").split(";")[0].strip().lower(), "")
        ext = guessed
    if ext not in ALLOWED_EXTS:
        raise HTTPException(status_code=400, detail="不支持的文件类型")
    kind = "image" if ext in IMAGE_EXTS else "file"
    return kind, ext


def save_bytes(data: bytes, filename: Optional[str], content_type: Optional[str] = None) -> dict:
    """校验并写入 uploads/{uuid}.{ext}，返回上传元数据。"""
    if not data:
        raise HTTPException(status_code=400, detail="文件为空")
    max_bytes = int(config.UPLOAD_MAX_BYTES)
    if len(data) > max_bytes:
        raise HTTPException(status_code=413, detail="文件超过 20MB 上限")
    kind, ext = classify_upload(filename, content_type)
    dest_dir = ensure_upload_dir()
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
        "path": rel,
        "kind": kind,
    }


def media_visible_path(src: Path) -> Path:
    """agim encodePromptImages 只读 AGIM_MEDIA_ROOT（默认 ~/.agim/media）。

    上传仍落 data/uploads；拼 vision 标记时硬链/复制到 media 根下，保证模型真能读图。
    """
    home = Path(os.path.expanduser("~"))
    media_root = Path(os.getenv("AGIM_MEDIA_ROOT", str(home / ".agim" / "media"))).resolve()
    dest_dir = media_root / "myfund-uploads"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if dest.resolve() != src.resolve():
        if dest.exists():
            return dest
        try:
            os.link(src, dest)
        except OSError:
            dest.write_bytes(src.read_bytes())
    return dest


def resolve_upload_path(file_id: str) -> Optional[Path]:
    """仅接受 32 位 hex id，在 uploads 目录内查找 {id}.*。穿越/缺失返回 None。"""
    raw = str(file_id or "").strip().lower()
    if not UPLOAD_ID_RE.match(raw):
        return None
    dest_dir = ensure_upload_dir()
    matches = [p for p in dest_dir.glob(f"{raw}.*") if p.is_file()]
    if len(matches) != 1:
        return None
    resolved = matches[0].resolve()
    try:
        resolved.relative_to(dest_dir)
    except ValueError:
        return None
    return resolved


def message_has_image_marker(message: str) -> bool:
    return bool(IMAGE_MARKER_RE.search(message or ""))


def attachments_have_image(attachments: Optional[Iterable[dict]]) -> bool:
    for item in attachments or []:
        kind = (item.get("kind") if isinstance(item, dict) else getattr(item, "kind", "")) or ""
        if str(kind).lower() == "image":
            return True
        file_id = (item.get("id") if isinstance(item, dict) else getattr(item, "id", "")) or ""
        path = resolve_upload_path(str(file_id))
        if path and path.suffix.lower().lstrip(".") in IMAGE_EXTS:
            return True
    return False


def apply_attachments(message: str, attachments: Optional[List[dict]]) -> tuple[str, bool]:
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
        path = resolve_upload_path(file_id)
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
