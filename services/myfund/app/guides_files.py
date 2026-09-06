"""管理员维护五份分析框架指南。"""

from __future__ import annotations

import os
import re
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

_SECOND_LEVEL_HEADING_RE = re.compile(r"^##\s+(?P<title>.+?)\s*$", re.MULTILINE)
_THIRD_LEVEL_HEADING_RE = re.compile(r"^###\s+(?P<title>.+?)\s*$", re.MULTILINE)
_REPORT_SECTION_RE = re.compile(
    r"(?:输出|报告).*(?:结构|模块)|(?:结构|模块).*(?:输出|报告)"
)
_MODULE_HEADING_RE = re.compile(
    r"^(?:模块\s*)?(?P<module>[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*)"
    r"(?:\s*[：:、.]\s*|\s+)(?P<title>.+?)\s*$"
)
GUIDE_CONTRACT_MAX_CHARS = 25_000


def guide_report_contract(name: str) -> dict[str, object]:
    """Read one guide's report checklist without assuming module IDs or counts.

    The first level-two section whose heading describes an output/report
    structure is the contract boundary.  Every level-three heading inside that
    section is a maintained module.  This deliberately avoids encoding facts
    such as ``A-L`` or ``3.1-3.6`` in Python; guide files remain the only source
    of truth and administrators can add, remove, or rename modules at runtime.
    """

    guide_type = str(name or "").strip().lower()
    filename = GUIDES.get(guide_type)
    if filename is None:
        return {
            "guide_type": guide_type,
            "status": "generic_fallback",
            "reason": "guide_type_not_configured",
            "modules": [],
        }
    base = GUIDES_DIR.resolve()
    path = (GUIDES_DIR / filename).resolve()
    if path.parent != base or path.name != filename:
        return {
            "guide_type": guide_type,
            "status": "generic_fallback",
            "reason": "guide_path_invalid",
            "modules": [],
        }
    try:
        content = path.read_text(encoding="utf-8")[:GUIDE_CONTRACT_MAX_CHARS]
    except OSError:
        return {
            "guide_type": guide_type,
            "status": "generic_fallback",
            "reason": "guide_file_unavailable",
            "modules": [],
        }
    sections = list(_SECOND_LEVEL_HEADING_RE.finditer(content))
    report_section = next(
        (
            (index, match)
            for index, match in enumerate(sections)
            if _REPORT_SECTION_RE.search(match.group("title"))
        ),
        None,
    )
    if report_section is None:
        return {
            "guide_type": guide_type,
            "status": "generic_fallback",
            "reason": "report_section_not_found",
            "modules": [],
        }
    section_index, section_match = report_section
    section_end = (
        sections[section_index + 1].start()
        if section_index + 1 < len(sections)
        else len(content)
    )
    section_body = content[section_match.end() : section_end]
    modules: list[dict[str, object]] = []
    for index, heading in enumerate(_THIRD_LEVEL_HEADING_RE.finditer(section_body), 1):
        raw_title = heading.group("title").strip()
        parsed = _MODULE_HEADING_RE.match(raw_title)
        module_id = parsed.group("module").strip() if parsed else str(index)
        title = parsed.group("title").strip() if parsed else raw_title
        modules.append(
            {
                "key": f"{guide_type}:{module_id}",
                "guide_type": guide_type,
                "module_id": module_id,
                "title": title,
                "label": f"{module_id} {title}",
                "required": not bool(
                    re.search(r"按.{0,24}触发|可选|如适用|条件性", title)
                ),
            }
        )
    if not modules:
        return {
            "guide_type": guide_type,
            "status": "generic_fallback",
            "reason": "report_modules_not_found",
            "modules": [],
        }
    return {
        "guide_type": guide_type,
        "status": "guide",
        "reason": "guide_report_section_parsed",
        "modules": modules,
    }


def guide_report_modules(name: str) -> list[dict[str, object]]:
    """Compatibility view of :func:`guide_report_contract` modules."""

    return list(guide_report_contract(name)["modules"])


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
