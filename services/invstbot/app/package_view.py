# -*- coding: utf-8 -*-
"""任务脚本包只读浏览（tree / file）。

- GET /api/automations/{task_id}/package/tree
- GET /api/automations/{task_id}/package/file?path=

安全：任务归属、realpath 越界防护、扩展名白名单、256KB 上限、只读。
building 任务也可查看（不受 409 影响）。
"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query

from . import config
from .auth import get_current_user
from .automation import _get_task_or_404
from .db import get_conn

router = APIRouter(prefix="/api/automations", tags=["automations"])

ALLOWED_EXTS = frozenset({".py", ".json", ".md", ".txt", ".log"})
MAX_FILE_BYTES = 256 * 1024
SKIP_DIRS = frozenset({"__pycache__"})


def package_root(task_id: int) -> Path:
    return (config.tasks_root() / str(int(task_id))).resolve()


def _require_owned_task(task_id: int, user_id: int):
    with get_conn() as conn:
        return _get_task_or_404(conn, task_id, user_id)


def _normalize_rel(rel: str) -> str:
    raw = (rel or "").strip().replace("\\", "/")
    if not raw:
        raise HTTPException(status_code=404, detail="文件不存在")
    candidate = Path(raw)
    if candidate.is_absolute() or raw.startswith(("/", "~")):
        raise HTTPException(status_code=400, detail="非法路径")
    parts = [p for p in raw.split("/") if p and p != "."]
    if not parts:
        raise HTTPException(status_code=404, detail="文件不存在")
    if any(p == ".." or ".." in p for p in parts):
        raise HTTPException(status_code=400, detail="非法路径")
    return "/".join(parts)


def resolve_package_file(task_id: int, rel: str) -> Path:
    """realpath 必须仍在 tasks_root/{task_id}/ 内，否则 400。"""
    rel_n = _normalize_rel(rel)
    root = package_root(task_id)
    dest = (root / rel_n).resolve()
    if not dest.is_relative_to(root):
        raise HTTPException(status_code=400, detail="路径越界")
    return dest


def list_package_files(root: Path) -> list[dict]:
    files: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            name
            for name in sorted(dirnames)
            if name not in SKIP_DIRS and not (Path(dirpath) / name).is_symlink()
        ]
        for name in filenames:
            if name.endswith(".pyc"):
                continue
            full = Path(dirpath) / name
            if full.is_symlink() or not full.is_file():
                continue
            rel = full.relative_to(root).as_posix()
            if any(part in SKIP_DIRS for part in rel.split("/")):
                continue
            try:
                size = full.stat().st_size
            except OSError:
                continue
            files.append({"path": rel, "size": size, "type": "file"})
    files.sort(key=lambda item: item["path"])
    return files


@router.get("/{task_id}/package/tree")
def package_tree(task_id: int, user: dict = Depends(get_current_user)):
    """返回任务包文件清单。目录不存在 → exists=false（200）。"""
    _require_owned_task(task_id, user["id"])
    root = package_root(task_id)
    if not root.is_dir():
        return {"exists": False, "files": []}
    return {"exists": True, "files": list_package_files(root)}


@router.get("/{task_id}/package/file")
def package_file(
    task_id: int,
    path: str = Query(""),
    user: dict = Depends(get_current_user),
):
    """只读返回文本内容。空 path / 无包 / 不存在 → 404。"""
    _require_owned_task(task_id, user["id"])
    dest = resolve_package_file(task_id, path)
    root = package_root(task_id)
    if not root.is_dir() or not dest.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")

    ext = dest.suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise HTTPException(status_code=415, detail="不支持的文件类型")

    size = dest.stat().st_size
    if size > MAX_FILE_BYTES:
        raise HTTPException(status_code=400, detail="文件超过 256KB 上限")

    data = dest.read_bytes()
    if b"\x00" in data:
        raise HTTPException(status_code=415, detail="不支持二进制文件")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=415, detail="不支持二进制文件")

    return {"content": content, "size": size, "binary": False}
