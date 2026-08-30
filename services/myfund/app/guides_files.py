"""管理员维护五份分析框架指南。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .templates import get_admin_user

router = APIRouter(prefix="/api/admin/guides-files", tags=["guides-files"])

GUIDES_DIR = Path(__file__).resolve().parent.parent
GUIDES = {
    "fund": "FUND_ANALYSIS_GUIDE.md",
    "stock": "STOCK_ANALYSIS_GUIDE.md",
    "gold": "GOLD_ANALYSIS_GUIDE.md",
    "bond": "BOND_ANALYSIS_GUIDE.md",
    "macro": "MACRO_ANALYSIS_GUIDE.md",
}


class GuideFileUpdate(BaseModel):
    content: str


AdminUser = Annotated[dict, Depends(get_admin_user)]


def _path_for_name(name: str) -> Path:
    filename = GUIDES.get(name)
    if filename is None:
        raise HTTPException(status_code=404, detail="不支持的分析框架指南")
    base = GUIDES_DIR.resolve()
    path = (GUIDES_DIR / filename).resolve()
    if path.parent != base or path.name != filename:
        raise HTTPException(status_code=404, detail="分析框架指南路径无效")
    return path


def _read_content(path: Path, filename: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"文件不存在：{filename}") from None
    except OSError:
        raise HTTPException(
            status_code=500, detail=f"读取文件失败：{filename}"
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


@router.get("")
def list_guides_files(_admin: AdminUser):
    items = []
    for name, filename in GUIDES.items():
        path = _path_for_name(name)
        try:
            size = path.stat().st_size if path.is_file() else 0
        except OSError:
            raise HTTPException(
                status_code=500, detail=f"读取文件失败：{filename}"
            ) from None
        items.append({"name": name, "file": filename, "bytes": size})
    return {"items": items}


@router.get("/{name}")
def get_guides_file(name: str, _admin: AdminUser):
    path = _path_for_name(name)
    filename = GUIDES[name]
    return {"name": name, "file": filename, "content": _read_content(path, filename)}


@router.put("/{name}")
def update_guides_file(name: str, body: GuideFileUpdate, _admin: AdminUser):
    path = _path_for_name(name)
    filename = GUIDES[name]
    _write_file_atomically(path, body.content)
    return {"name": name, "file": filename, "content": body.content}
