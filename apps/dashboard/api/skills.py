"""
技能清单 API
"""

import logging
import os
from pathlib import Path
from datetime import datetime

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from api.common import error_response, internal_error, is_safe_name, read_text_prefix, safe_child_path

router = APIRouter(prefix="/api/skills", tags=["skills"])
logger = logging.getLogger("dashboard.skills")

SKILLS_DIR = Path(os.getenv("SKILLS_PATH", "/root/.config/opencode/skills")).resolve()


def _parse_skill_name(dirname):
    """从目录名推导技能名"""
    name = dirname.replace("-", " ").replace("_", " ")
    # capitalize each word
    return " ".join(w.capitalize() for w in name.split())


def _get_category(dirname):
    """从目录名推测分类。

    `fin-data-aspd-*` 是 A 股直连数据源（非 Tushare），独立子分类便于在 UI 里
    跟 64 个其它 fin-data-* 区分。必须优先于通用 'fin' 关键字匹配。
    """
    lower = dirname.lower()
    if lower.startswith("fin-data-aspd"):
        return "金融数据·直连"
    cat_map = {
        "fin": "金融数据", "tushare": "金融数据", "gold": "金融数据", "stock": "金融数据",
        "low-position": "选股策略", "mx": "选股策略", "garp": "选股策略", "overnight": "选股策略",
        "leader": "选股策略", "volume-price": "选股策略",
        "white-pig": "白猪系统", "query-": "白猪系统", "add-": "白猪系统", "deduct-": "白猪系统", "renew-": "白猪系统",
        "search": "搜索", "metaso": "搜索", "tavily": "搜索",
        "weather": "工具", "sendmail": "工具", "github": "工具", "notion": "工具", "obsidian": "工具",
        "ash": "分析", "first-principles": "分析", "diagram": "分析", "validate": "分析",
        "personal": "个人助手", "humanizer": "个人助手", "session": "个人助手",
        "news": "报告", "report": "报告", "brief": "报告",
        "ai": "AI", "deepseek": "AI", "chatgpt": "AI", "claude": "AI",
        "tts": "多媒体", "transcribe": "多媒体", "flux": "多媒体", "suno": "多媒体",
        "tg": "通信", "telegram": "通信", "wechat": "通信", "wecom": "通信",
    }
    for key, cat in cat_map.items():
        if key in lower:
            return cat
    return "其他"


@router.get("/list")
async def list_skills():
    """列出所有技能"""
    if not SKILLS_DIR.exists():
        return {"skills": [], "total": 0, "categories": {}}

    skills = []
    for d in sorted(SKILLS_DIR.iterdir()):
        # `.` 跳过 .git / .venv / .DS_Store 之类目录管理类条目；`_` 跳过
        # _template 这类内部模板。两者都不是真正的"技能"。
        if not d.is_dir() or d.name.startswith((".", "_")):
            continue

        skill_file = d / "SKILL.md"
        desc = ""
        if skill_file.exists():
            try:
                content, _ = read_text_prefix(skill_file, 5000)
            except OSError:
                content = ""
            # Extract description from SKILL.md
            for line in content.split("\n")[:20]:
                if "description" in line.lower() or "summary" in line.lower() or "name" in line.lower():
                    if ":" in line:
                        desc = line.split(":", 1)[1].strip().strip('"').strip("'")
                        break
            if not desc:
                desc = content[:150].replace("\n", " ").strip()

        category = _get_category(d.name)
        display_name = _parse_skill_name(d.name)

        # Count files
        py_files = len(list(d.glob("*.py")))
        js_files = len(list(d.glob("*.js")))

        skills.append({
            "id": d.name,
            "name": display_name,
            "category": category,
            "description": desc[:200] if desc else "",
            "files": py_files + js_files,
            "hasSkillMd": skill_file.exists(),
        })

    # Group by category
    categories = {}
    for s in skills:
        cat = s["category"]
        if cat not in categories:
            categories[cat] = {"name": cat, "count": 0}
        categories[cat]["count"] += 1

    return {
        "skills": skills,
        "total": len(skills),
        "categories": dict(sorted(categories.items(), key=lambda x: -x[1]["count"])),
    }


@router.get("/{skill_id}")
async def skill_detail(skill_id: str):
    """单个技能详情"""
    if not is_safe_name(skill_id):
        return error_response("invalid skill id", 400)
    d = safe_child_path(SKILLS_DIR, skill_id)
    if d is None:
        return error_response("invalid skill id", 400)
    if not d.exists() or not d.is_dir():
        return JSONResponse({"error": "技能不存在"}, 404)

    # 优先 SKILL.md，其次 README.md
    skill_file = d / "SKILL.md"
    if not skill_file.exists():
        skill_file = d / "README.md"
    if not skill_file.exists():
        skill_file = None

    try:
        content = read_text_prefix(skill_file, 5000)[0] if skill_file else ""
    except OSError as e:
        return internal_error(logger, "failed to read skill id=%s", skill_id, error=e)
    content_preview = content[:5000] if content else ""

    files = []
    for f in sorted(d.iterdir()):
        if f.is_file() and not f.name.startswith("."):
            try:
                st = f.stat()
            except OSError:
                continue
            files.append({
                "name": f.name,
                "size": st.st_size,
                "modified": datetime.fromtimestamp(st.st_mtime).isoformat(),
            })

    return {
        "id": skill_id,
        "name": _parse_skill_name(skill_id),
        "category": _get_category(skill_id),
        "skillMd": content_preview,
        "skillMdFile": skill_file.name if skill_file else None,
        "files": files,
        "fileCount": len(files),
    }
