"""管理员维护 myfund harness 的全局 HARD_RULES.md。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .templates import get_admin_user

router = APIRouter(prefix="/api/admin/hard-rules", tags=["hard-rules"])

HARD_RULES_DIR = Path(__file__).resolve().parent.parent
HARD_RULES_FILENAME = "HARD_RULES.md"
ALLOWED_FILES = frozenset({HARD_RULES_FILENAME})


class HardRulesUpdate(BaseModel):
    content: str


AdminUser = Annotated[dict, Depends(get_admin_user)]


def _path_for_file(filename: str = HARD_RULES_FILENAME) -> Path:
    """只允许访问固定文件名，并确保解析后的路径仍在服务目录内。"""
    if filename not in ALLOWED_FILES:
        raise HTTPException(status_code=404, detail="不支持的硬约束文件")
    base = HARD_RULES_DIR.resolve()
    path = (HARD_RULES_DIR / filename).resolve()
    if path.parent != base or path.name != HARD_RULES_FILENAME:
        raise HTTPException(status_code=404, detail="硬约束文件路径无效")
    return path


def _read_file(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8") if path.is_file() else None
    except FileNotFoundError:
        return None
    except OSError:
        raise HTTPException(
            status_code=500, detail=f"读取文件失败：{HARD_RULES_FILENAME}"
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
            status_code=500, detail=f"写入文件失败：{HARD_RULES_FILENAME}"
        ) from None
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass


@router.get("")
def get_hard_rules(_admin: AdminUser):
    path = _path_for_file()
    content = _read_file(path)
    return {
        "role": "hard",
        "file": HARD_RULES_FILENAME,
        "exists": content is not None,
        "content": content,
    }


@router.put("")
def update_hard_rules(body: HardRulesUpdate, _admin: AdminUser):
    path = _path_for_file()
    _write_file_atomically(path, body.content)
    return {
        "role": "hard",
        "file": HARD_RULES_FILENAME,
        "exists": True,
        "content": body.content,
    }
