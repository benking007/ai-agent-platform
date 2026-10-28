"""DB-backed prompt templates for child-agent dispatches and mybot local chat.

Templates are global operational configuration.  They are read for every new
dispatch and every mybot local turn, so an administrator edit applies on the
next conversation without a service restart.  Runtime assignments, persona,
history, schedule-wake notes, and output contracts stay outside the editable
body and therefore cannot be weakened by a template edit.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from .auth import get_current_user
from .db import _is_mysql_conn, get_conn

logger = logging.getLogger(__name__)

GENERAL_ANALYSIS_TEMPLATE_KEY = "general_analysis"
ANALYSIS_TASK_TYPE = "analysis"
MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY = "mybot_local_system"
MYBOT_LOCAL_TASK_TYPE = "mybot_local"
MISSING_VARIABLE_TEXT = "（任务上下文未提供；不得自行假设）"

DEFAULT_ANALYSIS_TEMPLATE = """# 子代理分析任务书

## 1. 任务背景与目标

### 背景

{{background}}

### 目标

{{objective}}

### 非目标

{{non_goals}}

## 2. 数据源与工具

### 数据源清单

| 数据源 | 用途 | 时效或可信要求 |
| --- | --- | --- |
{{data_sources}}

### 工具白名单

{{tool_allowlist}}

### 端点注意事项

{{endpoint_notes}}

## 3. 分析范围与边界

### 允许范围

{{scope}}

### 禁止事项

{{prohibited}}

### 时效要求

{{timeliness}}

### 可信基线

{{trust_baseline}}

## 4. 具体分析步骤与检查点

{{checkpoints}}

## 5. 输出格式

{{report_structure}}

## 6. 完成标准

{{completion_criteria}}

## 7. 异常处理与上报

{{exception_handling}}

## 8. 资源与工具限制

- Token 预算：{{token_budget}}
- 截止时间：{{deadline}}
- 执行优先级：{{priority}}
- API / 工具调用次数：{{api_call_limit}}

## 9. 确认与回执

{{acknowledgement}}
"""

NON_OVERRIDABLE_CHILD_CONTRACT = """- 数据库模板只提供任务结构；本节和下方运行时 assignment / 输出契约优先级更高。
- 只完成本分项，不得创建任务、提问或向其他代理二次派发。
- 最终回答使用中文，并在 FINAL / 最终消息中返回完整可交付正文，不得只返回状态或文件路径。
- 服从下方运行时注入的轮次与产物预算；接近上限时先压缩次要材料，JSON 输出不得截成无效 JSON。
- 只可使用运行时实际挂载的工具；模板中出现的工具名不构成授权。"""

_PLACEHOLDER_RE = re.compile(r"{{\s*([a-z][a-z0-9_]*)\s*}}", re.IGNORECASE)
_KEY_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")

router = APIRouter(
    prefix="/api/admin/agent-prompt-templates",
    tags=["agent-prompt-templates"],
)


CurrentUser = Annotated[dict, Depends(get_current_user)]


def _admin_user(user: CurrentUser) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


AdminUser = Annotated[dict, Depends(_admin_user)]


class AgentPromptTemplateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    applicable_types: list[str] | None = Field(
        default=None, min_length=1, max_length=16
    )
    template_body: str | None = Field(default=None, min_length=1, max_length=50_000)
    enabled: StrictBool | None = None

    @field_validator("applicable_types")
    @classmethod
    def validate_applicable_types(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        normalized = list(dict.fromkeys(str(item).strip().lower() for item in value))
        if any(not _KEY_RE.fullmatch(item) for item in normalized):
            raise ValueError("applicable_types 只能包含小写标识符")
        return normalized


def ensure_agent_prompt_templates_table(conn) -> None:
    """Create the additive template table for SQLite or MySQL."""
    if _is_mysql_conn(conn):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS agent_prompt_templates ("
            "id BIGINT NOT NULL AUTO_INCREMENT, `key` VARCHAR(64) NOT NULL, "
            "name VARCHAR(200) NOT NULL, applicable_types TEXT NOT NULL, "
            "template_body MEDIUMTEXT NOT NULL, "
            "enabled TINYINT(1) NOT NULL DEFAULT 1, "
            "version INT NOT NULL DEFAULT 1, updated_by BIGINT NULL, "
            "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
            "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
            "PRIMARY KEY (id), UNIQUE KEY uq_agent_prompt_templates_key (`key`), "
            "KEY idx_agent_prompt_templates_enabled (enabled, `key`)"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
        )
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS agent_prompt_templates ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, "
        "name TEXT NOT NULL, applicable_types TEXT NOT NULL, "
        "template_body TEXT NOT NULL, "
        "enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)), "
        "version INTEGER NOT NULL DEFAULT 1, updated_by INTEGER NULL, "
        "created_at TEXT NOT NULL DEFAULT (datetime('now')), "
        "updated_at TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_prompt_templates_enabled "
        "ON agent_prompt_templates(enabled, key)"
    )


def seed_default_agent_prompt_templates(conn) -> None:
    """Insert defaults once without overwriting administrator changes."""
    from .mybot_local import _DEFAULT_MYBOT_LOCAL_SYSTEM

    ensure_agent_prompt_templates_table(conn)
    defaults = (
        (
            GENERAL_ANALYSIS_TEMPLATE_KEY,
            "通用分析任务",
            json.dumps([ANALYSIS_TASK_TYPE], ensure_ascii=False),
            DEFAULT_ANALYSIS_TEMPLATE,
        ),
        (
            MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY,
            "mybot 本地对话系统提示",
            json.dumps([MYBOT_LOCAL_TASK_TYPE], ensure_ascii=False),
            _DEFAULT_MYBOT_LOCAL_SYSTEM,
        ),
    )
    for key, name, applicable_types, template_body in defaults:
        conn.execute(
            "INSERT OR IGNORE INTO agent_prompt_templates "
            "(`key`, name, applicable_types, template_body, enabled, version) "
            "VALUES (?, ?, ?, ?, 1, 1)",
            (key, name, applicable_types, template_body),
        )


def _decode_applicable_types(raw: Any) -> list[str]:
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)):
        values = raw
    else:
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", errors="replace")
        values = json.loads(str(raw or "[]"))
    if not isinstance(values, list):
        raise TypeError("applicable_types 必须是 JSON 数组")
    return list(
        dict.fromkeys(str(item).strip().lower() for item in values if str(item).strip())
    )


def _row_to_template(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "key": str(row["key"]),
        "name": str(row["name"]),
        "applicable_types": _decode_applicable_types(row["applicable_types"]),
        "template_body": str(row["template_body"]),
        "enabled": bool(row["enabled"]),
        "version": int(row["version"]),
        "updated_by": int(row["updated_by"]) if row["updated_by"] is not None else None,
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
        "placeholders": sorted(set(_PLACEHOLDER_RE.findall(str(row["template_body"])))),
    }


_TEMPLATE_COLUMNS = (
    "id, `key`, name, applicable_types, template_body, enabled, version, "
    "updated_by, created_at, updated_at"
)


def get_agent_prompt_template(
    key: str = GENERAL_ANALYSIS_TEMPLATE_KEY,
    *,
    task_type: str = ANALYSIS_TASK_TYPE,
) -> dict[str, Any] | None:
    """Load one active template at dispatch time; never cache the result."""
    try:
        with get_conn() as conn:
            row = conn.execute(
                f"SELECT {_TEMPLATE_COLUMNS} FROM agent_prompt_templates "
                "WHERE `key` = ? AND enabled = 1",
                (str(key),),
            ).fetchone()
        if row is None:
            return None
        template = _row_to_template(row)
        if str(task_type).strip().lower() not in template["applicable_types"]:
            return None
        return template
    except Exception:
        logger.warning(
            "agent prompt template unavailable; using legacy prompt", exc_info=True
        )
        return None


def _render_value(value: Any) -> str:
    if value is None:
        return MISSING_VARIABLE_TEXT
    if isinstance(value, Mapping):
        text = json.dumps(dict(value), ensure_ascii=False, default=str)
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        items = [str(item).strip() for item in value if str(item).strip()]
        text = "\n".join(f"- {item}" for item in items)
    else:
        text = str(value).strip()
    return text or MISSING_VARIABLE_TEXT


def render_template_body(template_body: str, variables: Mapping[str, Any]) -> str:
    """Render known ``{{name}}`` placeholders and tolerate missing values."""
    body = str(template_body or "").strip()
    if not body:
        raise ValueError("template_body 不能为空")
    values = {
        str(key).lower(): _render_value(value) for key, value in variables.items()
    }
    return _PLACEHOLDER_RE.sub(
        lambda match: values.get(match.group(1).lower(), MISSING_VARIABLE_TEXT),
        body,
    ).strip()


def build_analysis_subagent_prompt(
    *,
    variables: Mapping[str, Any],
    legacy_prompt: str,
    fixed_contract: str = "",
    template_key: str = GENERAL_ANALYSIS_TEMPLATE_KEY,
    task_type: str = ANALYSIS_TASK_TYPE,
) -> str:
    """Render a DB template and append the non-editable runtime contract.

    Missing/disabled templates and render failures keep the former task body.
    When the caller supplies runtime limits, the non-editable budget contract
    is still appended during rolling migrations.
    """
    has_runtime_budget = any(
        key in variables for key in ("max_rounds", "artifact_budget", "token_budget")
    )
    runtime_budget_lines: list[str] = []
    if "max_rounds" in variables:
        runtime_budget_lines.append(
            f"- 本次实际轮次预算：{_render_value(variables.get('max_rounds'))}"
        )
    if "artifact_budget" in variables or "token_budget" in variables:
        runtime_budget_lines.append(
            "- 本次实际产物预算："
            + _render_value(
                variables.get("artifact_budget", variables.get("token_budget"))
            )
        )
    runtime_budget_contract = "\n".join(runtime_budget_lines)
    suffix = "\n\n".join(
        item.strip()
        for item in (
            NON_OVERRIDABLE_CHILD_CONTRACT,
            runtime_budget_contract,
            fixed_contract,
        )
        if str(item or "").strip()
    )
    legacy_with_contract = (
        f"{str(legacy_prompt).strip()}\n\n"
        f"## 不可覆盖的运行契约\n\n{suffix}"
    ).strip()
    template = get_agent_prompt_template(template_key, task_type=task_type)
    if template is None:
        if not has_runtime_budget:
            return str(legacy_prompt)
        return legacy_with_contract
    try:
        rendered = render_template_body(template["template_body"], variables)
    except Exception:
        logger.warning(
            "agent prompt template render failed; using legacy prompt", exc_info=True
        )
        return legacy_with_contract if has_runtime_budget else str(legacy_prompt)
    return f"{rendered}\n\n## 不可覆盖的运行契约\n\n{suffix}".strip()


def _template_by_key(conn, key: str):
    return conn.execute(
        f"SELECT {_TEMPLATE_COLUMNS} FROM agent_prompt_templates WHERE `key` = ?",
        (key,),
    ).fetchone()


@router.get("")
def list_agent_prompt_templates(_admin: AdminUser):
    try:
        with get_conn() as conn:
            rows = conn.execute(
                f"SELECT {_TEMPLATE_COLUMNS} FROM agent_prompt_templates ORDER BY `key`"
            ).fetchall()
    except Exception as exc:
        logger.warning("list agent prompt templates failed", exc_info=True)
        raise HTTPException(status_code=503, detail="子代理模板表不可读") from exc
    return {"items": [_row_to_template(row) for row in rows]}


@router.get("/{template_key}")
def get_agent_prompt_template_api(template_key: str, _admin: AdminUser):
    if not _KEY_RE.fullmatch(template_key):
        raise HTTPException(status_code=404, detail="模板不存在")
    try:
        with get_conn() as conn:
            row = _template_by_key(conn, template_key)
    except Exception as exc:
        logger.warning("get agent prompt template failed", exc_info=True)
        raise HTTPException(status_code=503, detail="子代理模板表不可读") from exc
    if row is None:
        raise HTTPException(status_code=404, detail="模板不存在")
    return _row_to_template(row)


@router.put("/{template_key}")
def update_agent_prompt_template(
    template_key: str,
    body: AgentPromptTemplateUpdate,
    admin: AdminUser,
):
    if not _KEY_RE.fullmatch(template_key):
        raise HTTPException(status_code=404, detail="模板不存在")
    updates = body.model_dump(exclude_unset=True)
    if any(value is None for value in updates.values()):
        raise HTTPException(status_code=422, detail="模板字段不能为 null")
    try:
        with get_conn() as conn:
            current = _template_by_key(conn, template_key)
            if current is None:
                raise HTTPException(status_code=404, detail="模板不存在")
            if not updates:
                return _row_to_template(current)
            assignments: list[str] = []
            params: list[Any] = []
            for field, value in updates.items():
                if field in {"name", "template_body"}:
                    value = str(value).strip()
                    if not value:
                        raise HTTPException(status_code=422, detail=f"{field} 不能为空")
                elif field == "applicable_types":
                    value = json.dumps(value, ensure_ascii=False)
                elif field == "enabled":
                    value = int(value)
                assignments.append(f"{field} = ?")
                params.append(value)
            assignments.extend(
                [
                    "version = version + 1",
                    "updated_by = ?",
                    "updated_at = datetime('now')",
                ]
            )
            params.extend([int(admin["id"]), template_key])
            conn.execute(
                f"UPDATE agent_prompt_templates SET {', '.join(assignments)} "
                "WHERE `key` = ?",
                params,
            )
            updated = _template_by_key(conn, template_key)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("update agent prompt template failed", exc_info=True)
        raise HTTPException(status_code=503, detail="子代理模板表不可写") from exc
    return _row_to_template(updated)
