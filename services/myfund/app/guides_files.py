"""管理员维护 registry 声明的分析框架指南。"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .asset_registry import configured_guides, get_asset_registry
from .templates import get_admin_user

router = APIRouter(prefix="/api/admin/guides-files", tags=["guides-files"])

GUIDES_DIR = Path(__file__).resolve().parent.parent
_SECOND_LEVEL_HEADING_RE = re.compile(r"^##\s+(?P<title>.+?)\s*$", re.MULTILINE)
_THIRD_LEVEL_HEADING_RE = re.compile(r"^###\s+(?P<title>.+?)\s*$", re.MULTILINE)
_REPORT_SECTION_RE = re.compile(
    r"(?:输出|报告).*(?:结构|模块)|(?:结构|模块).*(?:输出|报告)"
)
_MODULE_HEADING_RE = re.compile(
    r"^(?:模块\s*)?(?P<module>[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*)"
    r"(?:\s*[：:、.]\s*|\s+)(?P<title>.+?)\s*$"
)
_REQUEST_FOCUS_NOISE_RE = re.compile(
    r"请|帮我|给我|看看|一下|分析|研究|评估|诊断|全面|完整|详细|深度|"
    r"股票|个股|基金|黄金|金银|债券|宏观|报告|最新|当前|"
    r"(?<![A-Za-z0-9])[A-Za-z]{1,5}(?![A-Za-z0-9])|(?<!\d)\d{5,6}(?!\d)",
    re.IGNORECASE,
)
_REQUEST_FOCUS_SPLIT_RE = re.compile(r"[\s,，。；;、/|与和及的]+")
GUIDE_CONTRACT_MAX_CHARS = 40_000


def resolve_guide_path(filename: str) -> Path | None:
    """Resolve a registry ``guide.file`` against ``GUIDES_DIR``.

    Allowed shapes:
    1. A single file directly under ``GUIDES_DIR`` (legacy root guides).
    2. ``skills/<dir>/<file>`` that contains no ``..``, resolves inside
       ``GUIDES_DIR/skills``, and exists as a regular file.
    """

    raw = str(filename or "").strip().replace("\\", "/")
    if not raw:
        return None
    if raw.startswith(("/", "~")) or Path(raw).is_absolute():
        return None
    parts = raw.split("/")
    if any(not part or part in {".", ".."} or ".." in part for part in parts):
        return None
    try:
        base = GUIDES_DIR.resolve()
        path = (GUIDES_DIR / raw).resolve()
    except OSError:
        return None
    if not path.is_relative_to(base):
        return None
    if len(parts) == 1:
        if path.parent != base or path.name != parts[0]:
            return None
        return path
    if len(parts) == 3 and parts[0] == "skills":
        try:
            skills_root = (base / "skills").resolve()
        except OSError:
            return None
        if not path.is_relative_to(skills_root):
            return None
        if not path.is_file():
            return None
        return path
    return None


def guide_report_contract(name: str) -> dict[str, object]:
    """Read one guide's report checklist without assuming module IDs or counts.

    The first level-two section whose heading describes an output/report
    structure is the contract boundary.  Every level-three heading inside that
    section is a maintained module.  This deliberately avoids encoding facts
    such as ``A-L`` or ``3.1-3.6`` in Python; guide files remain the only source
    of truth and administrators can add, remove, or rename modules at runtime.
    """

    guide_type = str(name or "").strip().lower()
    registration = get_asset_registry().guide_registration(guide_type)
    filename = registration.get("file")
    if filename is None:
        return {
            "guide_type": guide_type,
            "status": "generic_fallback",
            "reason": registration.get("reason") or "guide_type_not_configured",
            "modules": [],
        }
    path = resolve_guide_path(filename)
    if path is None:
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
    return guide_report_contract_from_content(guide_type, content)


def guide_report_modules(name: str) -> list[dict[str, object]]:
    """Compatibility view of :func:`guide_report_contract` modules."""

    return list(guide_report_contract(name)["modules"])


def guide_report_contract_from_content(
    name: str, content: str
) -> dict[str, object]:
    """Parse the existing report contract from an already-read guide source.

    GuideBundle observation uses this pure seam so contract, selected modules,
    and full text share one physical source read.  The established public
    resolver functions continue to use their original loading path.
    """

    guide_type = str(name or "").strip().lower()
    registration = get_asset_registry().guide_registration(guide_type)
    if registration.get("file") is None:
        return {
            "guide_type": guide_type,
            "status": "generic_fallback",
            "reason": registration.get("reason") or "guide_type_not_configured",
            "modules": [],
        }
    bounded = str(content or "")[:GUIDE_CONTRACT_MAX_CHARS]
    sections = list(_SECOND_LEVEL_HEADING_RE.finditer(bounded))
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
        else len(bounded)
    )
    section_body = bounded[section_match.end() : section_end]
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


def _output_section_span(content: str) -> tuple[int, int] | None:
    """报告结构二级标题到下一节之前的区间，含标题行。"""

    bounded = str(content or "")[:GUIDE_CONTRACT_MAX_CHARS]
    sections = list(_SECOND_LEVEL_HEADING_RE.finditer(bounded))
    report_section = next(
        (
            (index, match)
            for index, match in enumerate(sections)
            if _REPORT_SECTION_RE.search(match.group("title"))
        ),
        None,
    )
    if report_section is None:
        return None
    section_index, section_match = report_section
    section_end = (
        sections[section_index + 1].start()
        if section_index + 1 < len(sections)
        else len(bounded)
    )
    return section_match.start(), section_end


def guide_output_bundle(name: str) -> dict[str, object]:
    """同一次读文件取出输出章节原文和已解析模块。

    普通对话预注入用章节原文做硬契约，覆盖门禁用同一份模块清单。
    """

    guide_type = str(name or "").strip().lower()
    registration = get_asset_registry().guide_registration(guide_type)
    filename = registration.get("file")
    empty = {
        "guide_type": guide_type,
        "status": "generic_fallback",
        "reason": registration.get("reason") or "guide_type_not_configured",
        "filename": filename or "",
        "modules": [],
        "section_text": "",
    }
    if not filename:
        return empty
    path = resolve_guide_path(str(filename))
    if path is None:
        return {**empty, "reason": "guide_path_invalid"}
    try:
        content = path.read_text(encoding="utf-8")[:GUIDE_CONTRACT_MAX_CHARS]
    except OSError:
        return {**empty, "reason": "guide_file_unavailable"}
    contract = guide_report_contract_from_content(guide_type, content)
    span = _output_section_span(content)
    section_text = content[span[0] : span[1]].strip() if span else ""
    return {
        "guide_type": guide_type,
        "status": contract.get("status") or "generic_fallback",
        "reason": contract.get("reason") or "",
        "filename": str(filename),
        "modules": list(contract.get("modules") or []),
        "section_text": section_text,
    }


def guide_report_modules_for_request_from_content(
    name: str, request_text: str, content: str
) -> list[dict[str, object]]:
    """Select request modules from the same source content used by a bundle."""

    contract = guide_report_contract_from_content(name, content)
    modules = list(contract.get("modules") or [])
    if not modules:
        return []
    focus_text = _REQUEST_FOCUS_NOISE_RE.sub(" ", str(request_text or ""))
    focus_terms = [
        item
        for item in _REQUEST_FOCUS_SPLIT_RE.split(focus_text)
        if len(item.strip()) >= 2
    ]
    if not focus_terms:
        return modules
    bounded = str(content or "")[:GUIDE_CONTRACT_MAX_CHARS]
    sections = list(_SECOND_LEVEL_HEADING_RE.finditer(bounded))
    report_section = next(
        (
            (index, match)
            for index, match in enumerate(sections)
            if _REPORT_SECTION_RE.search(match.group("title"))
        ),
        None,
    )
    if report_section is None:
        return modules
    section_index, section_match = report_section
    section_end = (
        sections[section_index + 1].start()
        if section_index + 1 < len(sections)
        else len(bounded)
    )
    section_body = bounded[section_match.end() : section_end]
    headings = list(_THIRD_LEVEL_HEADING_RE.finditer(section_body))
    selected: list[dict[str, object]] = []
    for index, module in enumerate(modules):
        if index >= len(headings):
            break
        end = (
            headings[index + 1].start()
            if index + 1 < len(headings)
            else len(section_body)
        )
        searchable = section_body[headings[index].start() : end]
        if any(term in searchable for term in focus_terms):
            selected.append(module)
    return selected or modules


def guide_report_modules_for_request(
    name: str, request_text: str
) -> list[dict[str, object]]:
    """Select request-relevant dimensions using only the maintained guide text.

    Empty/generic requests retain the full guide contract.  Specific focus
    phrases are matched against each current module's heading and body, so a
    guide edit immediately changes the evidence checklist without a parallel
    Python vocabulary.
    """

    contract = guide_report_contract(name)
    modules = list(contract.get("modules") or [])
    if not modules:
        return []
    focus_text = _REQUEST_FOCUS_NOISE_RE.sub(" ", str(request_text or ""))
    focus_terms = [
        item
        for item in _REQUEST_FOCUS_SPLIT_RE.split(focus_text)
        if len(item.strip()) >= 2
    ]
    if not focus_terms:
        return modules
    filename = get_asset_registry().guide_registration(name).get("file")
    if not filename:
        return modules
    path = resolve_guide_path(filename)
    if path is None:
        return modules
    try:
        content = path.read_text(encoding="utf-8")[:GUIDE_CONTRACT_MAX_CHARS]
    except OSError:
        return modules
    return guide_report_modules_for_request_from_content(name, request_text, content)


class GuideFileUpdate(BaseModel):
    content: str


AdminUser = Annotated[dict, Depends(get_admin_user)]


def _path_for_name(name: str) -> Path:
    filename = get_asset_registry().guide_registration(name).get("file")
    if filename is None:
        raise HTTPException(status_code=404, detail="不支持的分析框架指南")
    path = resolve_guide_path(filename)
    if path is None:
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
    for name, filename in configured_guides().items():
        path = _path_for_name(name)
        try:
            size = path.stat().st_size if path.is_file() else 0
        except OSError:
            raise HTTPException(
                status_code=500, detail=f"读取文件失败：{filename}"
            ) from None
        items.append({"name": name, "file": filename, "bytes": size})
    return {"items": items}


def _registry_filename(name: str, path: Path) -> str:
    return get_asset_registry().guide_registration(name).get("file") or path.name


@router.get("/{name}")
def get_guides_file(name: str, _admin: AdminUser):
    path = _path_for_name(name)
    filename = _registry_filename(name, path)
    return {"name": name, "file": filename, "content": _read_content(path, filename)}


@router.put("/{name}")
def update_guides_file(name: str, body: GuideFileUpdate, _admin: AdminUser):
    path = _path_for_name(name)
    filename = _registry_filename(name, path)
    _write_file_atomically(path, body.content)
    return {"name": name, "file": filename, "content": body.content}
