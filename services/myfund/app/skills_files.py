"""管理员维护官方技能包（skills/ 下已有文件；不提供新增或删除）。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .skillpay_registry import is_product_skill
from .templates import get_admin_user

router = APIRouter(prefix="/api/admin/skills-files", tags=["skills-files"])

SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"
ALLOWED_EXTS = frozenset({".md", ".markdown", ".yml", ".yaml", ".py", ".txt", ".json"})
MAX_CONTENT_BYTES = 512 * 1024
SKIP_DIRS = frozenset({"__pycache__"})


class SkillFileUpdate(BaseModel):
    content: str


AdminUser = Annotated[dict, Depends(get_admin_user)]


def _skills_root() -> Path:
    try:
        root = SKILLS_DIR.resolve()
    except OSError:
        raise HTTPException(status_code=500, detail="技能目录不可用") from None
    if not root.is_dir():
        raise HTTPException(status_code=404, detail="技能目录不存在")
    return root


def _normalize_rel(rel: str, *, kind: str) -> str:
    raw = (rel or "").strip().replace("\\", "/")
    if not raw:
        raise HTTPException(status_code=404, detail=f"{kind}不存在")
    if raw.startswith(("/", "~")) or Path(raw).is_absolute():
        raise HTTPException(status_code=404, detail=f"非法{kind}路径")
    parts = [part for part in raw.split("/") if part and part != "."]
    if not parts:
        raise HTTPException(status_code=404, detail=f"{kind}不存在")
    if any(part == ".." or ".." in part for part in parts):
        raise HTTPException(status_code=404, detail=f"非法{kind}路径")
    if any(part in SKIP_DIRS for part in parts):
        raise HTTPException(status_code=404, detail=f"{kind}不存在")
    return "/".join(parts)


def _skill_dir(skill: str) -> Path:
    name = _normalize_rel(skill, kind="技能")
    if "/" in name:
        raise HTTPException(status_code=404, detail="非法技能路径")
    if is_product_skill(name):
        raise HTTPException(status_code=404, detail="技能不存在")
    root = _skills_root()
    path = (root / name).resolve()
    if path.parent != root or not path.is_dir() or path.is_symlink():
        raise HTTPException(status_code=404, detail="技能不存在")
    return path


def _path_for_skill_file(skill: str, file: str) -> Path:
    rel = _normalize_rel(file, kind="文件")
    suffix = Path(rel).suffix.lower()
    if suffix not in ALLOWED_EXTS:
        raise HTTPException(status_code=400, detail="不支持的文件扩展名")
    skill_dir = _skill_dir(skill)
    path = (skill_dir / rel).resolve()
    if not path.is_relative_to(skill_dir):
        raise HTTPException(status_code=404, detail="非法文件路径")
    if path.is_symlink() or not path.is_file():
        raise HTTPException(status_code=404, detail=f"文件不存在：{rel}")
    return path


def _list_skill_files(skill_dir: Path) -> list[dict[str, object]]:
    files: list[dict[str, object]] = []
    for dirpath, dirnames, filenames in os.walk(skill_dir, followlinks=False):
        dirnames[:] = [
            name
            for name in sorted(dirnames)
            if name not in SKIP_DIRS and not (Path(dirpath) / name).is_symlink()
        ]
        for name in sorted(filenames):
            full = Path(dirpath) / name
            if full.is_symlink() or not full.is_file():
                continue
            rel = full.relative_to(skill_dir).as_posix()
            if any(part in SKIP_DIRS for part in rel.split("/")):
                continue
            if Path(rel).suffix.lower() not in ALLOWED_EXTS:
                continue
            try:
                size = full.stat().st_size
            except OSError:
                continue
            files.append({"file": rel, "bytes": size})
    files.sort(key=lambda item: str(item["file"]))
    return files


def _read_content(path: Path, filename: str) -> str:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"文件不存在：{filename}") from None
    except OSError:
        raise HTTPException(
            status_code=500, detail=f"读取文件失败：{filename}"
        ) from None
    if len(data) > MAX_CONTENT_BYTES:
        raise HTTPException(status_code=400, detail="内容超过 512KB 上限")
    if b"\x00" in data:
        raise HTTPException(status_code=400, detail="文件不是有效的 UTF-8 文本")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(
            status_code=400, detail="文件不是有效的 UTF-8 文本"
        ) from None


def _write_file_atomically(path: Path, content: str) -> None:
    temp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
        temp_name = None
    except OSError:
        raise HTTPException(
            status_code=500, detail=f"写入文件失败：{path.name}"
        ) from None
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass


def _invalidate_agent_skill_cache() -> None:
    """目录清单有 300s 缓存；保存后立刻失效，避免 list_skills 读到旧 description。"""
    try:
        from .agent_tools import invalidate_skill_cache
    except Exception:  # noqa: BLE001 - 缓存失效失败不得阻断管理员保存
        return
    invalidate_skill_cache()


@router.get("")
def list_skills_files(_admin: AdminUser):
    root = _skills_root()
    items = []
    for child in sorted(root.iterdir(), key=lambda path: path.name.lower()):
        if not child.is_dir() or child.is_symlink() or child.name in SKIP_DIRS:
            continue
        if child.name.startswith("."):
            continue
        if is_product_skill(child.name):
            continue
        try:
            skill_dir = child.resolve()
        except OSError:
            continue
        if skill_dir.parent != root:
            continue
        files = _list_skill_files(skill_dir)
        items.append(
            {
                "name": child.name,
                "bytes_total": sum(int(item["bytes"]) for item in files),
                "files": files,
            }
        )
    return {"items": items}


@router.get("/{skill}/{file:path}")
def get_skills_file(skill: str, file: str, _admin: AdminUser):
    path = _path_for_skill_file(skill, file)
    return {
        "skill": skill,
        "file": _normalize_rel(file, kind="文件"),
        "content": _read_content(path, file),
    }


@router.put("/{skill}/{file:path}")
def update_skills_file(skill: str, file: str, body: SkillFileUpdate, _admin: AdminUser):
    path = _path_for_skill_file(skill, file)
    encoded = body.content.encode("utf-8")
    if len(encoded) > MAX_CONTENT_BYTES:
        raise HTTPException(status_code=400, detail="内容超过 512KB 上限")
    _write_file_atomically(path, body.content)
    _invalidate_agent_skill_cache()
    rel = _normalize_rel(file, kind="文件")
    return {
        "skill": skill,
        "file": rel,
        "content": body.content,
        "bytes": len(encoded),
    }
