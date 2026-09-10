"""管理员维护 myfund harness 的外部 AGENTS 约束文件。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .templates import get_admin_user

router = APIRouter(prefix="/api/admin/agents-files", tags=["agents-files"])

AGENTS_DIR = Path(__file__).resolve().parent.parent
FILES = {
    "invest": "AGENTS.invest.md",
    "creator": "AGENTS.creator.md",
    "executor": "AGENTS.executor.md",
    "automation": "AGENTS.automation.md",
    "summarize": "AGENTS.summarize.md",
}


class AgentsFileUpdate(BaseModel):
    content: str


AdminUser = Annotated[dict, Depends(get_admin_user)]


def _path_for_role(role: str) -> Path:
    filename = FILES.get(role)
    if filename is None:
        raise HTTPException(status_code=404, detail="不支持的 Agent 角色")
    base = AGENTS_DIR.resolve()
    path = (AGENTS_DIR / filename).resolve()
    if path.parent != base or path.name != filename:
        raise HTTPException(status_code=404, detail="Agent 文件路径无效")
    return path


def _read_file(path: Path, filename: str) -> str:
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
def list_agents_files(_admin: AdminUser):
    items = []
    for role, filename in FILES.items():
        path = _path_for_role(role)
        if not path.is_file():
            items.append(
                {"role": role, "file": filename, "exists": False, "content": None}
            )
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            items.append(
                {"role": role, "file": filename, "exists": False, "content": None}
            )
            continue
        except OSError:
            raise HTTPException(
                status_code=500, detail=f"读取文件失败：{filename}"
            ) from None
        items.append(
            {"role": role, "file": filename, "exists": True, "content": content}
        )
    return {"items": items}


@router.get("/{role}")
def get_agents_file(role: str, _admin: AdminUser):
    path = _path_for_role(role)
    filename = FILES[role]
    return {"role": role, "file": filename, "content": _read_file(path, filename)}


@router.put("/{role}")
def update_agents_file(
    role: str,
    body: AgentsFileUpdate,
    _admin: AdminUser,
):
    path = _path_for_role(role)
    filename = FILES[role]
    _write_file_atomically(path, body.content)
    return {"role": role, "file": filename, "content": body.content}
