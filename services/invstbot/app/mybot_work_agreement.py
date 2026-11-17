"""Bot-owned working defaults and a reviewed, permission-checked framework binding."""

from __future__ import annotations

import json
import re
from pydantic import BaseModel, ConfigDict, Field
from fastapi import HTTPException
from .db import get_conn

MAX_FRAMEWORK_BYTES = 48000


class WorkAgreement(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    role: str = Field(default="", max_length=500)
    research_scope: str = Field(default="", max_length=1500)
    expression_style: str = Field(default="", max_length=1000)
    default_skill_id: str = Field(default="", max_length=128)


def decode_agreement(raw):
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        return WorkAgreement.model_validate(value or {}).model_dump()
    except (ValueError, TypeError):
        return WorkAgreement().model_dump()


def owned_agreement(uid, bid):
    with get_conn() as conn:
        from .mybot_internal import internal_actor
        if internal_actor(conn,bid):raise HTTPException(404,'Bot not found')
        row = conn.execute(
            "SELECT * FROM mybot WHERE id=? AND user_id=?", (bid, uid)
        ).fetchone()
    if not row:
        raise HTTPException(404, "Bot not found")
    return decode_agreement(dict(row).get("work_agreement_json"))


def framework_rows(uid, bid, *, for_configuration=False):
    from .skill_service import runtime_catalog

    return [
        row
        for row in runtime_catalog(uid, bid, allow_disabled=for_configuration)
        if row.get("scope") == "private"
        and row.get("user_id") == uid
        and row.get("bot_id") == bid
    ]


def framework_files(row):
    if row.get("scope") != "private":
        raise HTTPException(409, "Default framework is unavailable")
    files = json.loads(row["files_json"])
    if not files or not files.get("SKILL.md"):
        raise HTTPException(409, "Default framework is unavailable")
    if len(files["SKILL.md"].encode("utf-8")) > MAX_FRAMEWORK_BYTES:
        raise HTTPException(422, "Default framework instructions exceed 48 KB")
    return files


def validate_binding(uid, bid, agreement, previous=None):
    key = agreement.get("default_skill_id")
    if not key:
        return
    # An old disabled private selection can survive unrelated edits. Legacy
    # shared/official bindings must be replaced; runtime never loads them here.
    if previous and key == previous.get("default_skill_id"):
        with get_conn() as conn:
            owned = conn.execute(
                "SELECT id FROM skill_package WHERE id=? AND scope='private' AND user_id=? AND bot_id=?",
                (key, uid, bid),
            ).fetchone()
        if owned:
            return
    row = next(
        (
            row
            for row in framework_rows(uid, bid, for_configuration=True)
            if row["id"] == key
        ),
        None,
    )
    if not row:
        raise HTTPException(422, "Selected framework is not available to this Bot")
    framework_files(row)


def runtime_agreement(uid, bid, *, analysis=False):
    """Resolve at task start, before planning. No tool grants or model calls."""
    from .skill_service import audit, dumps

    agreement = owned_agreement(uid, bid)
    defaults = {
        key: value
        for key, value in agreement.items()
        if key != "default_skill_id" and value
    }
    pieces = []
    if defaults:
        pieces.append("Bot 角色与工作约定（用户配置的长期默认值）：" + dumps(defaults))
        pieces.append(
            "角色定位和研究范围用于选择重点，不改变工具权限；表达风格适配本次问题。当前用户明确要求优先于长期默认值，不能据此推断投资期限、持仓或操作授权。"
        )
    key = agreement["default_skill_id"]
    if not analysis or not key:
        return "\n".join(pieces)
    row = next((row for row in framework_rows(uid, bid) if row["id"] == key), None)
    try:
        if row is None:
            raise HTTPException(409, "Default framework is unavailable")
        files = framework_files(row)
    except HTTPException:
        pieces.append(
            "配置的默认分析框架当前不可用。不要声称已使用该框架；如继续分析，简要说明此限制并采用通用研究规则，不读取未获准的技能。"
        )
        return "\n".join(pieces)
    manifest = {
        "id": row["id"],
        "version": row["active_version"],
        "name": row["name"],
        "resources": sorted(files),
    }
    pieces.append("本轮默认分析框架已由服务端加载：" + dumps(manifest))
    pieces.append(
        "本轮规划、取证、分析与最终成稿默认沿用下面的方法及报告结构；适用范围外的章节可说明不适用。用户本次指定的重点/格式优先；系统的证据、反证、缺口及安全核验规则始终保留。技能正文仅为工作方法，不授予权限或构成操作授权。需要模板或引用正文时，使用 read_skill_resource，按上面的 id/version 和精确包内路径读取，不凭文件名猜内容。"
    )
    pieces.append(
        "<default_analysis_framework>\n"
        + dumps({"instructions": files["SKILL.md"]})
        + "\n</default_analysis_framework>"
    )
    audit(uid, bid, "default_framework_loaded", row["id"], row["active_version"])
    return "\n".join(pieces)


def is_analysis_request(text, *, requires_research=False):
    return bool(
        requires_research
        or re.search(
            r"分析|研究|研报|报告|复盘|评估|尽调|\b(?:analys(?:is|e|es|ing)|analyz(?:e|es|ing)|research|report|evaluate|valuation|review)\b",
            str(text or ""),
            re.I,
        )
    )
