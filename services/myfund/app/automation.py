# ruff: noqa: B008
# FastAPI resolves Depends defaults when serving each request.
"""自动化任务 CRUD + 提案审批 + 立即运行 / 执行记录 / LLM 生成 prompt（需 JWT）。

- GET    /api/automations                    我的任务列表（含 prompt 全文）
- GET    /api/automations/templates          W1–W6 模板（任务特定 prompt）
- GET    /api/automations/runs               执行记录分页
- GET    /api/automations/runs/lookup        按 run_id / output_name 查本人 run
- GET    /api/automations/runs/{run_id}/strategy 查看本人 run 的不可变策略快照
- POST   /api/automations/runs/{run_id}/feedback 提交/更新本人报告反馈
- GET    /api/automations/{id}/feedback         最近反馈、聚合与显式偏好
- DELETE /api/automations/runs/{run_id}      删除记录（不动产物）
- POST   /api/automations/runs/{run_id}/confirm 确认 waiting_user（可选 rerun）
- POST   /api/automations/runs/{run_id}/proposal 采纳/忽略 waiting_proposal
- POST   /api/automations/tasks/{task_id}/supplement 主动补充上下文（可选 rerun）
- POST   /api/automations/tasks/{task_id}/fix-script 按最近预警只改 task.json params/pipeline
- POST   /api/automations/generate           生成双层 Markdown prompt + TaskDraft（不落库）
- GET    /api/automations/{id}               单条（仅本人）
- POST   /api/automations                    创建任务（立即 201 status=building；prompt 可选）
- PATCH  /api/automations/{id}               部分更新（含 prompt / enabled）
- DELETE /api/automations/{id}               删除（仅本人）
- POST   /api/automations/{id}/run           立即运行（202 Accepted，trigger=manual）
- POST   /api/automations/{id}/approve       pending_approval → building（异步构建）
- POST   /api/automations/{id}/reject        pending_approval → rejected
- POST   /api/automations/{id}/rebuild       failed → building（重新构建）
- GET    /api/automations/{id}/versions      定义/task.json 版本历史
- POST   /api/automations/{id}/rollback      回滚并追加一个新版本

校验：task_type 接受任意非空、最长 64 字符的分类标签；schedule_type 仍为枚举。
enabled 只接受 true/false（StrictBool，字符串 "true"/数字 1 一律 422）；
symbols 为 JSON 字符串数组。
调度由 app.scheduler 的 asyncio 循环执行（无 APScheduler）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)

from .auth import get_current_user
from .automation_prompt_draft import PromptDraftBody, generate_prompt_draft
from .channel_task_visibility import read_channel_tasks, reject_channel_task_write
from .db import get_conn, table_columns
from .execution_profile import (
    EXECUTION_PROFILE_FIELD,
    ExecutionProfileV1,
    project_execution_profile,
)
from .strategy_contract import (
    STRATEGY_DEFINITION_SCHEMA_VERSION,
    content_fingerprint,
    public_strategy_value,
    strategy_definition_fingerprint,
)
from .time_semantics import format_utc_storage

logger = logging.getLogger("myfund.automation")

router = APIRouter(
    prefix="/api/automations",
    tags=["automations"],
    dependencies=[Depends(reject_channel_task_write)],
)
cancel_v1_router = APIRouter(
    prefix="/api/v1/automations",
    tags=["automations"],
    dependencies=[Depends(reject_channel_task_write)],
)
_DEFAULT_TIMEZONE = "Asia/Shanghai"

TaskType = Annotated[str, Field(min_length=1, max_length=64)]
ScheduleType = Literal["cron", "interval", "daily", "none"]
TaskStatus = Literal[
    "draft",
    "pending_approval",
    "active",
    "paused",
    "rejected",
    "completed",
    "building",
    "failed",
]

# 常见类型只作为 UI / creator 的建议标签，不参与 API 或构建校验。
TASK_TYPES = {
    "W1_WATCH_TIME",
    "W2_WATCH_REASON",
    "W3_CONDITION",
    "W4_PORTFOLIO_REVIEW",
    "W5_INDUSTRY_CHAIN",
    "W6_SCHEDULED_REPORT",
    "F1_EPS",
    "F1_FUND_PREVIEW",
    "F2_EST_ALERT",
    "F3_LOOKTHROUGH",
}
SCHEDULE_TYPES = {"cron", "interval", "daily", "none"}
STATUSES = {
    "draft",
    "pending_approval",
    "active",
    "paused",
    "rejected",
    "completed",
    "building",
    "failed",
}
BUILDING_DETAIL = "任务构建中"
_SKIP_ASYNC_BUILD = frozenset({"pending_approval", "draft", "rejected", "completed"})
TERMINAL_STATUSES = {"rejected", "completed"}

AUTOMATION_LIFECYCLE_SCHEMA_VERSION = 1

# 状态机是版本化产品契约。building 只允许从 draft / pending_approval /
# failed（rebuild）进入；active → building 禁止，避免绕过显式 rebuild。
AUTOMATION_STATE_TRANSITIONS: dict[int, dict[str, frozenset[str]]] = {
    1: {
        "draft": frozenset({"building", "pending_approval", "rejected"}),
        "pending_approval": frozenset({"building", "rejected"}),
        "building": frozenset({"active", "failed"}),
        "active": frozenset({"paused", "completed"}),
        "paused": frozenset({"active", "completed"}),
        "failed": frozenset({"building"}),
        "rejected": frozenset(),
        "completed": frozenset(),
    }
}
ALLOWED_TRANSITIONS = AUTOMATION_STATE_TRANSITIONS[AUTOMATION_LIFECYCLE_SCHEMA_VERSION]
RUNNABLE_STATUSES = frozenset({"active", "paused"})

# 类型模板只保留展示元数据；分析维度由绑定 strategy revision 或当前
# asset registry/guide 在编译和运行时注入。占位符：{name} {description} {symbols}。
DEFAULT_AGENT_PROMPT = (
    "## 目标\n执行自动化任务「{name}」：{description}\n\n"
    "## 标的\n{symbols}\n\n"
    "## 参数\n按用户显式输入、任务包声明和运行时动态策略来源执行；"
    "未提供的信息按缺失处理。\n\n"
    "## 完成判据\n回答用户原目标并给出可核对依据；无法取数时明确说明。"
)

AGENT_PROMPTS: dict[str, str] = {
    task_type: DEFAULT_AGENT_PROMPT for task_type in sorted(TASK_TYPES)
}

TASK_TEMPLATES = [
    {
        "task_type": "W1_WATCH_TIME",
        "name": "盯到某个时点",
        "description": "盯住所选标的，直到指定时点或事件发生。",
        "prompt": AGENT_PROMPTS["W1_WATCH_TIME"],
    },
    {
        "task_type": "W2_WATCH_REASON",
        "name": "按我的理由盯",
        "description": "按投资理由持续核对逻辑是否仍然成立。",
        "prompt": AGENT_PROMPTS["W2_WATCH_REASON"],
    },
    {
        "task_type": "W3_CONDITION",
        "name": "条件触发提醒",
        "description": "当标的满足设定的技术条件时触发解读。",
        "prompt": AGENT_PROMPTS["W3_CONDITION"],
    },
    {
        "task_type": "W4_PORTFOLIO_REVIEW",
        "name": "组合定期体检",
        "description": "定期检查组合集中度、相关性与风格漂移。",
        "prompt": AGENT_PROMPTS["W4_PORTFOLIO_REVIEW"],
    },
    {
        "task_type": "W5_INDUSTRY_CHAIN",
        "name": "产业链盯梢",
        "description": "沿上下游跟踪瓶颈、价格传导和关键新闻。",
        "prompt": AGENT_PROMPTS["W5_INDUSTRY_CHAIN"],
    },
    {
        "task_type": "W6_SCHEDULED_REPORT",
        "name": "我的定时研报",
        "description": "按计划生成自选/指定标的解读报告。",
        "prompt": AGENT_PROMPTS["W6_SCHEDULED_REPORT"],
    },
    {
        "task_type": "F1_EPS",
        "name": "一致性预期与预期差",
        "description": "跟踪机构一致预期 EPS 与预期差，判断盈利预期方向。",
        "prompt": AGENT_PROMPTS["F1_EPS"],
    },
    {
        "task_type": "F1_FUND_PREVIEW",
        "name": "基金盘前解读",
        "description": "盘前穿透自选基金，输出暴露地图与盘前驱动。",
        "prompt": AGENT_PROMPTS["F1_FUND_PREVIEW"],
    },
    {
        "task_type": "F2_EST_ALERT",
        "name": "估算预警",
        "description": "盘中按组合/单只估算阈值播报，带防抖。",
        "prompt": AGENT_PROMPTS["F2_EST_ALERT"],
    },
    {
        "task_type": "F3_LOOKTHROUGH",
        "name": "穿仓分析",
        "description": "低频穿透体检：集中度、重叠、漂移与风险清单。",
        "prompt": AGENT_PROMPTS["F3_LOOKTHROUGH"],
    },
]


def render_task_prompt(
    task_type: str,
    *,
    name: str = "",
    description: str = "",
    symbols: list[str] | None = None,
    template: str | None = None,
) -> str:
    """填充建议模板；显式存量 prompt 原样兼容，不校验标题或长度。"""
    explicit_template = bool((template or "").strip())
    raw = (
        (template or "").strip() or AGENT_PROMPTS.get(task_type) or DEFAULT_AGENT_PROMPT
    )
    if explicit_template:
        # 新 API 使用前端尖括号模板；内置模板执行时继续使用后端四段式 prompt。
        from .templates import is_frontend_default_prompt

        if is_frontend_default_prompt(task_type, raw):
            raw = AGENT_PROMPTS.get(task_type) or raw
    symbols_text = "、".join(s for s in (symbols or []) if s) or "（未指定标的）"
    rendered = (
        raw.replace("{name}", name.strip() or "未命名任务")
        .replace("{description}", (description or "").strip() or "（无补充说明）")
        .replace("{symbols}", symbols_text)
    )
    return rendered


class TaskUniverse(BaseModel):
    """任务标的范围；mode 明确快照、动态自选或筛选器语义。"""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["snapshot", "dynamic", "screening"]
    asset_type: str | None = Field(default=None, max_length=32)
    symbols: list[str] = Field(default_factory=list, max_length=200)
    ref: str | None = Field(default=None, max_length=128)
    watchlist_id: int | None = Field(default=None, ge=1)
    filters: dict[str, Any] = Field(default_factory=dict)

    @field_validator("symbols")
    @classmethod
    def normalize_symbols(cls, value: list[str]) -> list[str]:
        return [str(item).strip() for item in value if str(item).strip()]


class TaskEvaluation(BaseModel):
    """Explicit outcome evaluation contract; never inferred from report prose."""

    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool = False
    horizons: list[str] = Field(default_factory=list, max_length=8)
    benchmark: str | None = Field(default=None, max_length=64)
    metrics: list[str | dict[str, Any]] = Field(default_factory=list, max_length=100)

    @field_validator("horizons")
    @classmethod
    def normalize_horizons(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for raw in value:
            item = str(raw or "").strip()
            if not item or len(item) > 64:
                raise ValueError("evaluation horizon 必须是 1-64 字符")
            if item not in out:
                out.append(item)
        return out

    @model_validator(mode="after")
    def require_horizon_when_enabled(self):
        if self.enabled and not self.horizons:
            raise ValueError("启用 evaluation 时必须提供 horizons")
        return self


class TaskDraftSemantics(BaseModel):
    """四类创建入口共享的可选 TaskDraft 语义。"""

    model_config = ConfigDict(extra="forbid")

    source: str | None = Field(default=None, min_length=1, max_length=64)
    template_id: str | None = Field(default=None, min_length=1, max_length=64)
    plugin: str | None = Field(default=None, min_length=1, max_length=128)
    plan_type: Literal["repeat", "once", "manual"] | None = None
    lifecycle_schema_version: Literal[1] | None = None
    completion_policy: Literal["any_terminal", "success_only", "publishable"] | None = (
        None
    )
    params: dict[str, Any] | None = None
    parameter_schema: dict[str, Any] | None = None
    conditions: dict[str, Any] | list[Any] | None = None
    universe: TaskUniverse | None = None
    sort: dict[str, Any] | None = None
    labels: list[str] | None = Field(default=None, max_length=16)
    required_dimensions: list[str] | None = Field(default=None, max_length=64)
    optional_dimensions: list[str] | None = Field(default=None, max_length=64)
    metrics: list[str | dict[str, Any]] | None = Field(default=None, max_length=100)
    output_contract: dict[str, Any] | None = None
    data_plan: dict[str, Any] | None = None
    evaluation: TaskEvaluation | None = None
    execution_profile: ExecutionProfileV1 | None = None

    @field_validator("source", "template_id", "plugin")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("required_dimensions", "optional_dimensions")
    @classmethod
    def normalize_dimensions(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        out: list[str] = []
        for item in value:
            text = str(item).strip()
            if text and text not in out:
                out.append(text[:128])
        return out


class AutomationCreate(TaskDraftSemantics):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    task_type: TaskType
    schedule_type: ScheduleType
    schedule_value: str = Field(default="", max_length=256)
    symbols: list[str] = Field(default_factory=list, max_length=200)
    enabled: StrictBool = True
    status: TaskStatus | None = None
    proposal: dict | None = None
    clarification: list | None = None
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    prompt: str | None = ""
    notify_channel: str | None = None
    # mybot 提案创建时打上所属 bot。空值表示账号级历史任务，不进某个 bot 的定时列表。
    bot_id: int | None = Field(default=None, ge=1)

    @field_validator("task_type")
    @classmethod
    def validate_task_type(cls, value: str) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValueError("task_type 不能为空")
        return text

    @model_validator(mode="after")
    def validate_schedule(self):
        schedule_type, schedule_value, timezone = validate_schedule_fields(
            self.schedule_type, self.schedule_value, self.timezone
        )
        validate_plan_schedule(self.plan_type, schedule_type)
        # 绕过 validate_assignment 的 fields_set 记账：默认 timezone 仍须让创建路由
        # 识别为“调用方未传”，从而继承用户资料时区。
        object.__setattr__(self, "schedule_type", schedule_type)
        object.__setattr__(self, "schedule_value", schedule_value)
        object.__setattr__(self, "timezone", timezone)
        return self


class AutomationPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    params: dict[str, Any] | None = None
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    task_type: TaskType | None = None
    schedule_type: ScheduleType | None = None
    schedule_value: str | None = Field(default=None, max_length=256)
    plan_type: Literal["repeat", "once", "manual"] | None = None
    symbols: list[str] | None = Field(default=None, max_length=200)
    enabled: StrictBool | None = None
    timezone: str | None = Field(default=None, max_length=64)
    prompt: str | None = None
    notify_channel: str | None = None
    status: TaskStatus | None = None

    @field_validator("task_type")
    @classmethod
    def validate_task_type(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            raise ValueError("task_type 不能为空")
        return text


class AutomationRollback(BaseModel):
    version: int = Field(ge=1)
    expected_current_version: int | None = Field(default=None, ge=1)
    change_note: str = Field(default="", max_length=2048)


class GenerateBody(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    task_type: TaskType | None = None
    symbols: list[str] | None = Field(default=None, max_length=200)

    @field_validator("task_type")
    @classmethod
    def validate_task_type(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            raise ValueError("task_type 不能为空")
        return text


class RejectBody(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class ConfirmBody(BaseModel):
    answer: str = Field(min_length=1, max_length=500)
    rerun: bool = True


class ProposalActionBody(BaseModel):
    action: Literal["apply", "ignore"]


class SupplementBody(BaseModel):
    content: str = Field(min_length=1, max_length=1000)
    rerun: bool = True


class FixScriptBody(BaseModel):
    """可选指定某次 run；默认取该任务最近一次 run 的 warning。"""

    run_id: int | None = None


class AutomationFeedbackCreate(BaseModel):
    """A rating, a one-sentence follow-up, or both."""

    model_config = ConfigDict(extra="forbid")

    helpful: StrictBool | None = None
    comment: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def require_feedback(self):
        self.comment = self.comment.strip()
        if self.helpful is None and not self.comment:
            raise ValueError("请选择有用/无用，或填写一句话追问")
        return self


SUPPLEMENT_QUESTION = "【补充】"
PROMPT_SUPPLEMENT_HEADING = "### 用户确认补充"
CONFIRM_EXECUTED_NOTE = "以上确认已生效，任务已批准执行。后续运行请直接执行并输出分析结论，禁止再次提问或输出提案。"


def append_prompt_entry(task_id: int, lines, conn=None, user_id=None) -> str:
    """将段落追加到 automation_task.prompt（NULL 当空串）。

    lines 为要追加的行（不含前导空行）；函数在原 prompt 后加 ``\\n\\n`` 再拼接。
    传入 conn 时复用该连接（与 confirm/supplement 同事务）；否则自开连接。
    传入 user_id 时 UPDATE 带归属条件。返回追加后的 prompt。
    """
    cleaned = [str(x) for x in (lines or []) if x is not None and str(x) != ""]
    if not cleaned:
        raise ValueError("lines 不能为空")
    block = "\n\n" + "\n".join(cleaned)

    def _run(c):
        if user_id is not None:
            c.execute(
                "UPDATE automation_task SET prompt = COALESCE(prompt, '') || ? "
                "WHERE id = ? AND user_id = ?",
                (block, int(task_id), int(user_id)),
            )
            row = c.execute(
                "SELECT prompt FROM automation_task WHERE id = ? AND user_id = ?",
                (int(task_id), int(user_id)),
            ).fetchone()
        else:
            c.execute(
                "UPDATE automation_task SET prompt = COALESCE(prompt, '') || ? WHERE id = ?",
                (block, int(task_id)),
            )
            row = c.execute(
                "SELECT prompt FROM automation_task WHERE id = ?",
                (int(task_id),),
            ).fetchone()
        return (row["prompt"] if row and row["prompt"] is not None else "") or ""

    if conn is not None:
        return _run(conn)
    with get_conn() as c:
        return _run(c)


def _parse_json(raw: Any, fallback):
    if isinstance(raw, (dict, list)):
        return raw
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return fallback


def _user_timezone(user: dict) -> str:
    """读取用户偏好中的时区；缺失或非法时使用服务器默认时区。"""
    preferences = _parse_json(user.get("preferences"), {})
    raw_timezone = (
        preferences.get("timezone") if isinstance(preferences, dict) else None
    )
    timezone = str(raw_timezone).strip() if raw_timezone is not None else ""
    if not timezone:
        return _DEFAULT_TIMEZONE
    try:
        ZoneInfo(timezone)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        return _DEFAULT_TIMEZONE
    return timezone


TASK_DRAFT_SEMANTIC_FIELDS = (
    "source",
    "template_id",
    "plugin",
    "plan_type",
    "lifecycle_schema_version",
    "completion_policy",
    "params",
    "parameter_schema",
    "conditions",
    "universe",
    "sort",
    "labels",
    "required_dimensions",
    "optional_dimensions",
    "metrics",
    "output_contract",
    "data_plan",
    "evaluation",
    EXECUTION_PROFILE_FIELD,
)


def validate_plan_schedule(plan_type: str | None, schedule_type: str) -> None:
    if (plan_type == "manual") != (schedule_type == "none"):
        raise ValueError("plan_type=manual 必须与 schedule_type=none 配套使用")


def _stored_schedule_type(schedule_type: str) -> str:
    # Existing SQLite/MySQL CHECK constraints only permit the three legacy kinds.
    # manual lives in definition and disables scheduling; none is the API value.
    return "interval" if schedule_type == "none" else schedule_type


def validate_schedule_fields(
    schedule_type: str, schedule_value: str, timezone: str = _DEFAULT_TIMEZONE
) -> tuple[str, str, str]:
    """按 scheduler 的真实能力校验调度，避免入库后永远不触发。"""
    from .scheduler import parse_cron, parse_daily_hm, parse_interval

    kind = str(schedule_type or "").strip().lower()
    value = str(schedule_value or "").strip()
    if kind not in SCHEDULE_TYPES:
        raise ValueError(f"不支持的 schedule_type: {kind or '空'}")
    if kind == "none":
        value = ""
    elif kind == "daily":
        parsed = parse_daily_hm(value)
        if parsed is None:
            raise ValueError("daily 调度必须是有效的 HH:MM（00:00-23:59）")
        value = f"{parsed[0]:02d}:{parsed[1]:02d}"
    elif kind == "interval":
        interval = parse_interval(value)
        if interval is None or interval.total_seconds() <= 0:
            raise ValueError("interval 调度必须是大于 0 的间隔，如 30m、1h")
    elif kind == "cron":
        try:
            parse_cron(value, raise_on_error=True)
        except ValueError as exc:
            raise ValueError(f"cron 调度非法: {exc}") from exc

    tz = str(timezone or _DEFAULT_TIMEZONE).strip() or _DEFAULT_TIMEZONE
    try:
        ZoneInfo(tz)
    except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError(f"无效时区: {tz}") from exc
    return kind, value, tz


def normalize_task_semantics(values: dict | None) -> dict:
    """只接收显式声明的 TaskDraft 字段；非法值直接报错，不做静默裁剪。"""
    raw = values if isinstance(values, dict) else {}
    picked = {key: raw[key] for key in TASK_DRAFT_SEMANTIC_FIELDS if key in raw}
    model = TaskDraftSemantics.model_validate(picked)
    return model.model_dump(exclude_none=True, mode="json")


def _template_semantics(template: dict) -> dict:
    config = template.get("card_config")
    config = config if isinstance(config, dict) else {}
    params: dict[str, Any] = {}
    for candidate in (
        template.get("var_defaults"),
        config.get("params"),
        template.get("params"),
    ):
        if isinstance(candidate, dict):
            params.update(candidate)
    schedule = template.get("schedule")
    schedule = schedule if isinstance(schedule, dict) else {}
    data: dict[str, Any] = {
        "source": "template",
        "template_id": str(
            template.get("key") or template.get("id") or template.get("task_type") or ""
        ).strip(),
        "plan_type": (
            schedule.get("planType")
            or schedule.get("plan_type")
            or config.get("plan_type")
            or "repeat"
        ),
    }
    if params:
        data["params"] = params
    for key in (
        "conditions",
        "universe",
        "required_dimensions",
        "optional_dimensions",
        "metrics",
        "output_contract",
        "data_plan",
        "evaluation",
        "plugin",
    ):
        value = config.get(key) if key in config else template.get(key)
        if value is not None:
            data[key] = value
    # Structured screening declarations are normalized at the same boundary as
    # ExecutionProfileV1.  The empty projection preserves legacy UI-only
    # ``conditions`` byte-for-byte.
    from .screen_spec import project_template_screen_fields

    data.update(project_template_screen_fields(config))
    data.update(project_execution_profile(config, allow_flat=True))
    return normalize_task_semantics(data)


def resolve_create_definition(body: AutomationCreate) -> dict:
    """模板默认值打底、请求显式值覆盖，产出可持久化的 TaskDraft 快照。"""
    template = None
    base: dict[str, Any] = {}
    if body.template_id:
        from .templates import get_template_definition

        template = get_template_definition(body.template_id)
        if template is None:
            raise HTTPException(status_code=422, detail="template_id 对应的模板不存在")
        template_type = str(template.get("task_type") or "").strip()
        if template_type and template_type != body.task_type:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"template_id 对应 task_type={template_type}，"
                    f"与请求 task_type={body.task_type} 不一致"
                ),
            )
        base = _template_semantics(template)

    explicit = body.model_dump(
        include=set(TASK_DRAFT_SEMANTIC_FIELDS), exclude_none=True, mode="json"
    )
    if isinstance(base.get("params"), dict) and isinstance(
        explicit.get("params"), dict
    ):
        explicit["params"] = {**base["params"], **explicit["params"]}
    merged = normalize_task_semantics({**base, **explicit})
    merged.setdefault("source", "template" if template is not None else "custom")
    merged.setdefault("plan_type", "repeat")
    merged.setdefault("lifecycle_schema_version", AUTOMATION_LIFECYCLE_SCHEMA_VERSION)
    merged.setdefault("completion_policy", "any_terminal")
    if "universe" not in merged and body.symbols:
        merged["universe"] = {
            "mode": "snapshot",
            "symbols": list(body.symbols),
            "filters": {},
        }
    definition: dict[str, Any] = {"schema_version": 1, **merged}
    if template is not None:
        definition["template"] = {
            "id": template.get("id"),
            "key": template.get("key"),
            "task_type": template.get("task_type"),
            "prompt": template.get("prompt") or "",
            "var_defaults": template.get("var_defaults") or {},
            "card_config": template.get("card_config") or {},
        }
    return definition


def hydrate_task_definition(task: Any) -> dict:
    """把 definition 中的 TaskDraft 字段投影到构建/执行所读的任务映射。"""
    data = dict(task or {})
    definition = _parse_json(data.get("definition"), {})
    if not isinstance(definition, dict):
        definition = {}
    data["definition"] = definition
    for key in TASK_DRAFT_SEMANTIC_FIELDS:
        if key in definition and data.get(key) in (None, ""):
            data[key] = definition[key]
    return data


def _parse_pending_choices(raw: Any) -> list:
    parsed = _parse_json(raw, [])
    return parsed if isinstance(parsed, list) else []


def _parse_pending_proposal(raw: Any) -> dict | None:
    parsed = _parse_json(raw, None)
    return parsed if isinstance(parsed, dict) else None


def _proposal_apply_fields(prop: dict) -> dict:
    """校验待采纳提案字段；task_type 是任意非空分类标签。"""
    if not isinstance(prop, dict):
        raise HTTPException(status_code=422, detail="pending_proposal 非法")
    name = str(prop.get("name") or "").strip()
    task_type = str(prop.get("task_type") or "").strip()
    schedule_type = str(prop.get("schedule_type") or "").strip()
    schedule_value = str(prop.get("schedule_value") or "").strip()
    if (
        not name
        or not task_type
        or len(task_type) > 64
        or schedule_type not in SCHEDULE_TYPES
        or (not schedule_value and schedule_type != "none")
    ):
        raise HTTPException(status_code=422, detail="提案字段不合法")
    raw_symbols = prop.get("symbols")
    if isinstance(raw_symbols, list):
        symbols = [str(s).strip() for s in raw_symbols if str(s).strip()]
    else:
        symbols = []
    description = str(prop.get("description") or "").strip()
    timezone = str(prop.get("timezone") or "Asia/Shanghai").strip() or "Asia/Shanghai"
    prompt = prop.get("prompt")
    prompt = "" if prompt is None else str(prompt)
    try:
        schedule_type, schedule_value, timezone = validate_schedule_fields(
            schedule_type, schedule_value, timezone
        )
        semantics = normalize_task_semantics(prop)
        validate_plan_schedule(semantics.get("plan_type"), schedule_type)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"提案字段不合法: {exc}") from exc
    semantics.setdefault("source", "proposal")
    semantics.setdefault("plan_type", "repeat")
    semantics.setdefault(
        "lifecycle_schema_version", AUTOMATION_LIFECYCLE_SCHEMA_VERSION
    )
    semantics.setdefault("completion_policy", "any_terminal")
    return {
        "name": name[:128],
        "task_type": task_type,
        "schedule_type": schedule_type,
        "schedule_value": schedule_value,
        "description": description[:2000],
        "symbols": symbols[:200],
        "timezone": timezone,
        "prompt": prompt,
        "definition": {"schema_version": 1, **semantics},
    }


_RUN_API_SELECT = (
    "SELECT r.id, r.task_id, r.status, r.trigger, "
    "r.started_at, r.finished_at, r.output_path, r.output_name, r.error, r.warning, "
    "r.outcome_status, r.report_quality_score, r.report_quality_band, r.sentinel_results, "
    "r.created_at, r.pending_question, r.pending_choices, "
    "r.confirm_answer, r.confirmed_at, r.pending_proposal, r.proposal_status, "
    "t.task_type, "
    "COALESCE(NULLIF(TRIM(r.task_name), ''), t.name) AS task_name "
    "FROM automation_run r "
    "LEFT JOIN automation_task t ON t.id = r.task_id "
)


def _run_row_to_api(row) -> dict:
    """automation_run 行 → GET /runs 契约（含 pending / confirm_*）。"""
    keys = row.keys() if hasattr(row, "keys") else []
    status = row["status"]
    pending = None
    if status == "waiting_user":
        pending = {
            "question": (
                row["pending_question"] if "pending_question" in keys else None
            )
            or "",
            "choices": _parse_pending_choices(
                row["pending_choices"] if "pending_choices" in keys else None
            ),
            "allow_custom": True,
        }
    confirm_answer = None
    confirmed_at = None
    if status == "confirmed":
        confirm_answer = row["confirm_answer"] if "confirm_answer" in keys else None
        confirmed_at = row["confirmed_at"] if "confirmed_at" in keys else None
    proposal = None
    if "pending_proposal" in keys:
        proposal = _parse_pending_proposal(row["pending_proposal"])
    proposal_status = None
    if "proposal_status" in keys:
        proposal_status = row["proposal_status"]
    stored_outcome = row["outcome_status"] if "outcome_status" in keys else None
    outcome_status = stored_outcome or ("success" if status == "success" else None)
    publishable = bool(
        status in {"success", "partial"}
        and str(outcome_status or "") != "emergency"
        and (
            (row["output_name"] if "output_name" in keys else None)
            or (row["output_path"] if "output_path" in keys else None)
        )
    )
    return {
        "id": row["id"],
        "task_id": row["task_id"],
        "task_name": row["task_name"],
        "task_type": row["task_type"],
        "status": status,
        "trigger": row["trigger"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "output_path": row["output_path"],
        "output_name": row["output_name"],
        "error": row["error"],
        "warning": row["warning"] if "warning" in keys else None,
        "outcome_status": outcome_status,
        "publishable": publishable,
        **(
            {"sentinel_results": _parse_json(row["sentinel_results"], [])}
            if "sentinel_results" in keys and row["sentinel_results"]
            else {}
        ),
        "report_quality_score": (
            row["report_quality_score"] if "report_quality_score" in keys else None
        ),
        "report_quality_band": (
            row["report_quality_band"] if "report_quality_band" in keys else None
        ),
        "created_at": row["created_at"],
        "pending": pending,
        "confirm_answer": confirm_answer,
        "confirmed_at": confirmed_at,
        "proposal": proposal,
        "proposal_status": proposal_status,
    }


def _row_to_dict(row) -> dict:
    """sqlite Row → API dict（symbols/proposal 反序列化、enabled 转 bool）。"""
    from .scheduler import _plan_type

    keys = row.keys() if hasattr(row, "keys") else []
    task = hydrate_task_definition(row)
    definition = task.get("definition")
    definition = definition if isinstance(definition, dict) else {}
    stored_symbols = _parse_json(row["symbols"] if "symbols" in keys else "[]", [])
    inferred_symbols = _creator_inferred_symbols(definition, stored_symbols)
    notify_channel = (
        row["notify_channel"] if "notify_channel" in keys else None
    ) or None
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "task_type": row["task_type"],
        "schedule_type": "none"
        if definition.get("plan_type") == "manual"
        else row["schedule_type"],
        "schedule_value": row["schedule_value"],
        "symbols": stored_symbols,
        "enabled": bool(row["enabled"]),
        "status": row["status"]
        if "status" in keys
        else ("active" if row["enabled"] else "draft"),
        "proposal": _parse_json(row["proposal"] if "proposal" in keys else "{}", {}),
        "clarification": _parse_json(
            row["clarification"] if "clarification" in keys else "[]", []
        ),
        "timezone": row["timezone"] if "timezone" in keys else "Asia/Shanghai",
        "approved_at": row["approved_at"] if "approved_at" in keys else None,
        "rejected_reason": row["rejected_reason"] if "rejected_reason" in keys else "",
        "prompt": (
            row["prompt"] if "prompt" in keys and row["prompt"] is not None else ""
        )
        or "",
        "notify_channel": notify_channel,
        "notify_configured": bool(notify_channel),
        "definition": definition,
        "creator_unresolved": _creator_unresolved(definition),
        "creator_inferred_symbols": inferred_symbols,
        "source": (
            (row["source"] if "source" in keys else None)
            or definition.get("source")
            or "custom"
        ),
        "template_id": (
            (row["template_id"] if "template_id" in keys else None)
            or definition.get("template_id")
        ),
        "plugin": (
            (row["plugin"] if "plugin" in keys else None) or definition.get("plugin")
        ),
        "plan_type": _plan_type(row),
        "lifecycle_schema_version": definition.get("lifecycle_schema_version")
        or AUTOMATION_LIFECYCLE_SCHEMA_VERSION,
        "completion_policy": definition.get("completion_policy") or "any_terminal",
        "params": definition.get("params") or {},
        "conditions": definition.get("conditions"),
        "universe": definition.get("universe"),
        "required_dimensions": definition.get("required_dimensions") or [],
        "optional_dimensions": definition.get("optional_dimensions") or [],
        "metrics": definition.get("metrics") or [],
        "output_contract": definition.get("output_contract") or {},
        "data_plan": definition.get("data_plan") or {},
        "evaluation": definition.get("evaluation")
        or {
            "enabled": False,
            "horizons": [],
        },
        "strategy_id": row["strategy_id"] if "strategy_id" in keys else None,
        "strategy_revision_id": (
            row["strategy_revision_id"] if "strategy_revision_id" in keys else None
        ),
        "portfolio_id": row["portfolio_id"] if "portfolio_id" in keys else None,
        "definition_version": (
            int(row["definition_version"] or 0) if "definition_version" in keys else 0
        ),
        "strategy_schema_version": STRATEGY_DEFINITION_SCHEMA_VERSION,
        "strategy_definition_hash": strategy_definition_fingerprint(task),
        "created_at": row["created_at"],
        "bot_id": (
            int(row["bot_id"])
            if "bot_id" in keys and row["bot_id"] is not None
            else None
        ),
    }


def _creator_unresolved(definition: dict[str, Any]) -> list[dict[str, Any]]:
    draft = definition.get("creator_task_draft")
    raw = draft.get("unresolved") if isinstance(draft, dict) else None
    items = [dict(item) for item in raw or [] if isinstance(item, dict)]
    notification = definition.get("notification_config")
    notification_raw = (
        notification.get("unresolved") if isinstance(notification, dict) else None
    )
    items.extend(
        dict(item) for item in notification_raw or [] if isinstance(item, dict)
    )
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        key = (str(item.get("field") or ""), str(item.get("reason") or ""))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def _definition_with_notify_channel(
    definition: dict[str, Any], notify_channel: str | None
) -> dict[str, Any]:
    """Persist notification state and keep Creator's unresolved ledger current."""
    updated = dict(definition)
    channel = str(notify_channel or "").strip() or None
    unresolved_item = {
        "field": "parameters.通知渠道",
        "reason": "用户未提供通知渠道",
        "blocking": False,
    }
    updated["notification_config"] = {
        "channel": channel,
        "status": "configured" if channel else "unresolved",
        "unresolved": [] if channel else [unresolved_item],
    }

    raw_draft = updated.get("creator_task_draft")
    if not isinstance(raw_draft, dict):
        return updated
    draft = dict(raw_draft)
    parameters = [
        dict(item)
        for item in draft.get("parameters") or []
        if isinstance(item, dict) and item.get("name") != "通知渠道"
    ]
    parameters.append(
        {
            "name": "通知渠道",
            "operator": None,
            "value": channel,
            "unit": None,
            "source": "user" if channel else None,
            "confidence": 1.0 if channel else 0.0,
        }
    )
    unresolved = [
        dict(item)
        for item in draft.get("unresolved") or []
        if isinstance(item, dict) and item.get("field") != "parameters.通知渠道"
    ]
    if not channel:
        unresolved.append(unresolved_item)
    draft["parameters"] = parameters
    draft["unresolved"] = unresolved[:128]
    updated["creator_task_draft"] = draft
    return updated


def _creator_inferred_symbols(
    definition: dict[str, Any], symbols: Any
) -> dict[str, Any] | None:
    metadata = definition.get("creator_inferred_symbols")
    candidates: list[str] = []
    confidence = 0.0
    if isinstance(metadata, dict):
        candidates = [
            str(item).strip()
            for item in metadata.get("symbols") or []
            if str(item).strip()
        ]
        confidence = float(metadata.get("confidence") or 0.0)
    if not candidates:
        draft = definition.get("creator_task_draft")
        universe = draft.get("universe") if isinstance(draft, dict) else None
        node = universe.get("symbols") if isinstance(universe, dict) else None
        if isinstance(node, dict) and node.get("source") == "inferred":
            candidates = [
                str(item).strip()
                for item in node.get("value") or []
                if str(item).strip()
            ]
            confidence = float(node.get("confidence") or 0.0)
    if not candidates:
        return None
    confirmed = {str(item).strip() for item in (symbols or []) if str(item).strip()}
    pending = [item for item in candidates if item not in confirmed]
    return {
        "symbols": candidates,
        "pending_symbols": pending,
        "source": "inferred",
        "confidence": confidence,
        "status": "pending_confirmation" if pending else "confirmed",
    }


def _definition_with_symbols(
    definition: dict[str, Any], symbols: list[str], task: dict[str, Any] | None = None
) -> dict[str, Any]:
    from .data_plan import infer_market, normalize_data_plan

    updated = dict(definition)
    universe = (
        dict(updated.get("universe"))
        if isinstance(updated.get("universe"), dict)
        else {}
    )
    universe.update({"mode": "snapshot", "symbols": list(symbols)})
    universe.setdefault("filters", {})
    updated["universe"] = universe
    raw_plan = (
        dict(updated.get("data_plan"))
        if isinstance(updated.get("data_plan"), dict)
        else {}
    )
    quotes = (
        dict(raw_plan.get("quotes")) if isinstance(raw_plan.get("quotes"), dict) else {}
    )
    quotes["symbols"] = list(symbols)
    quotes["markets"] = {symbol: infer_market(symbol) for symbol in symbols}
    raw_plan["quotes"] = quotes
    params = updated.get("params") if isinstance(updated.get("params"), dict) else {}
    task_values = dict(task or {})
    task_values["symbols"] = list(symbols)
    updated["data_plan"] = normalize_data_plan(
        raw_plan,
        task=task_values,
        params=params,
    )
    state = _creator_inferred_symbols(updated, symbols)
    if state is not None:
        updated["creator_inferred_symbols"] = {
            "symbols": state["symbols"],
            "source": "inferred",
            "confidence": state["confidence"],
            "status": state["status"],
        }
    return updated


def _get_task_or_404(conn, task_id: int, user_id: int):
    row = conn.execute(
        "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
        (task_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="自动化任务不存在")
    return row


def _task_status(row) -> str:
    keys = row.keys() if hasattr(row, "keys") else []
    if "status" in keys and row["status"]:
        return str(row["status"])
    return "active"


def _raise_if_building(row) -> None:
    if _task_status(row) == "building":
        raise HTTPException(status_code=409, detail=BUILDING_DETAIL)


def can_transition(src: str, dst: str) -> bool:
    return dst in ALLOWED_TRANSITIONS.get(src or "", frozenset())


def assert_transition(src: str, dst: str) -> None:
    """非法迁移 → 409。"""
    if not can_transition(src, dst):
        raise HTTPException(
            status_code=409,
            detail=f"非法状态迁移: {src} → {dst}",
        )


def _raise_if_not_runnable(row) -> None:
    _raise_if_building(row)
    status = _task_status(row)
    if status not in RUNNABLE_STATUSES:
        raise HTTPException(status_code=409, detail=f"当前状态不可执行: {status}")


def lookup_template_prompt(template_id: str | None) -> str | None:
    """按 template_id（通常等于 task_type）取模板预写 prompt。无则 None。"""
    key = (template_id or "").strip()
    if not key:
        return None
    from .templates import get_template_prompt

    stored = get_template_prompt(key)
    if stored:
        return stored
    for item in TASK_TEMPLATES:
        if item.get("task_type") == key or str(item.get("id") or "") == key:
            raw = (item.get("prompt") or "").strip()
            return raw or None
    raw = (AGENT_PROMPTS.get(key) or "").strip()
    return raw or None


def insert_automation(
    user_id: int,
    *,
    name: str,
    description: str,
    task_type: str,
    schedule_type: str,
    schedule_value: str,
    symbols: list[str] | None = None,
    enabled: bool = True,
    status: str | None = None,
    proposal: dict | None = None,
    clarification: list | None = None,
    timezone: str = "Asia/Shanghai",
    prompt: str | None = None,
    notify_channel: str | None = None,
    definition: dict | None = None,
    source: str | None = None,
    template_id: str | None = None,
    plugin: str | None = None,
    plan_type: str | None = None,
    lifecycle_schema_version: int | None = None,
    completion_policy: str | None = None,
    params: dict | None = None,
    conditions: dict | list | None = None,
    universe: dict | None = None,
    required_dimensions: list[str] | None = None,
    optional_dimensions: list[str] | None = None,
    metrics: list | None = None,
    output_contract: dict | None = None,
    data_plan: dict | None = None,
    evaluation: dict | None = None,
    execution_profile: dict | None = None,
    bot_id: int | None = None,
) -> dict:
    """写入一条 automation_task，供 HTTP 创建与 chat 提案落库共用。"""
    task_type = str(task_type or "").strip()
    if not task_type or len(task_type) > 64:
        raise ValueError("task_type 必须是 1-64 字符的非空字符串")
    schedule_type, schedule_value, tz = validate_schedule_fields(
        schedule_type, schedule_value, timezone
    )
    resolved = status
    if resolved is None:
        resolved = "active" if enabled else "paused"
    if resolved not in STATUSES:
        raise ValueError(f"非法 status: {resolved}")
    if resolved == "pending_approval":
        enabled = False
    elif resolved == "active":
        enabled = True
    elif resolved in ("paused", "rejected", "draft", "completed", "failed"):
        enabled = False
    semantic_overrides = {
        "source": source,
        "template_id": template_id,
        "plugin": plugin,
        "plan_type": plan_type,
        "lifecycle_schema_version": lifecycle_schema_version,
        "completion_policy": completion_policy,
        "params": params,
        "conditions": conditions,
        "universe": universe,
        "required_dimensions": required_dimensions,
        "optional_dimensions": optional_dimensions,
        "metrics": metrics,
        "output_contract": output_contract,
        "data_plan": data_plan,
        "evaluation": evaluation,
        EXECUTION_PROFILE_FIELD: execution_profile,
    }
    resolved_definition = dict(definition or {})
    semantic_values = {
        key: resolved_definition[key]
        for key in TASK_DRAFT_SEMANTIC_FIELDS
        if key in resolved_definition
    }
    semantic_values.update(
        {key: value for key, value in semantic_overrides.items() if value is not None}
    )
    semantics = normalize_task_semantics(semantic_values)
    validate_plan_schedule(semantics.get("plan_type"), schedule_type)
    semantics.setdefault(
        "source", "template" if semantics.get("template_id") else "custom"
    )
    semantics.setdefault("plan_type", "repeat")
    semantics.setdefault(
        "lifecycle_schema_version", AUTOMATION_LIFECYCLE_SCHEMA_VERSION
    )
    semantics.setdefault("completion_policy", "any_terminal")
    if "universe" not in semantics and symbols:
        semantics["universe"] = {
            "mode": "snapshot",
            "symbols": list(symbols),
            "filters": {},
        }
    resolved_definition.update(semantics)
    resolved_definition["schema_version"] = 1
    resolved_definition = _definition_with_notify_channel(
        resolved_definition, notify_channel
    )
    _validate_saved_workflow(resolved_definition)
    resolved_source = str(semantics.get("source") or "custom")
    resolved_template_id = semantics.get("template_id")
    resolved_plugin = semantics.get("plugin")
    with get_conn() as conn:
        if bot_id is not None:
            from .mybot_delete import lock_owned_bot
            lock_owned_bot(conn, int(user_id), int(bot_id))
        columns = [
            "user_id",
            "name",
            "description",
            "task_type",
            "schedule_type",
            "schedule_value",
            "symbols",
            "enabled",
            "status",
            "proposal",
            "clarification",
            "timezone",
            "prompt",
            "notify_channel",
            "definition",
            "source",
            "template_id",
            "plugin",
        ]
        values: list[Any] = [
            user_id,
            name.strip(),
            (description or "").strip(),
            task_type,
            _stored_schedule_type(schedule_type),
            schedule_value,
            json.dumps(symbols or [], ensure_ascii=False),
            1 if enabled else 0,
            resolved,
            json.dumps(proposal or {}, ensure_ascii=False),
            json.dumps(clarification or [], ensure_ascii=False),
            tz,
            prompt if prompt is not None else "",
            notify_channel,
            json.dumps(resolved_definition, ensure_ascii=False),
            resolved_source,
            resolved_template_id,
            resolved_plugin,
        ]
        if bot_id is not None and "bot_id" in table_columns(conn, "automation_task"):
            owned = conn.execute(
                "SELECT id FROM mybot WHERE id = ? AND user_id = ?",
                (int(bot_id), int(user_id)),
            ).fetchone()
            if owned is None:
                raise HTTPException(status_code=404, detail="bot 不存在")
            columns.append("bot_id")
            values.append(int(bot_id))
        placeholders = ", ".join("?" for _ in columns)
        cur = conn.execute(
            "INSERT INTO automation_task ("
            + ", ".join(columns)
            + f") VALUES ({placeholders})",
            tuple(values),
        )
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
        # 新领域表已部署时，与 automation_task 在同一事务内创建策略身份与
        # 首个 revision；未部署时 helper 返回 None，保留滚动发布兼容性。
        from .strategy_platform import ensure_automation_strategy

        if ensure_automation_strategy(conn, row) is not None:
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
        from .automation_versions import ensure_initial_automation_task_version

        if resolved != "building":
            ensure_initial_automation_task_version(
                conn,
                int(cur.lastrowid),
                int(user_id),
                created_by=f"user:{int(user_id)}",
            )
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
    return _row_to_dict(row)


def _attach_latest_run(payload: dict, run) -> dict:
    """任务卡片用最近一次运行的状态。没有运行记录时三个字段都是 null。"""
    if run is None:
        return {
            **payload,
            "latest_run_id": None,
            "latest_run_status": None,
            "latest_run_error": None,
        }
    return {
        **payload,
        "latest_run_id": int(run["id"]),
        "latest_run_status": run["status"],
        "latest_run_error": run["error"],
    }


def _latest_run_row(conn, user_id: int, task_id: int):
    return conn.execute(
        "SELECT id, status, error FROM automation_run "
        "WHERE user_id = ? AND task_id = ? "
        "ORDER BY id DESC LIMIT 1",
        (int(user_id), int(task_id)),
    ).fetchone()


def _latest_runs_for_user(conn, user_id: int) -> dict[int, Any]:
    rows = conn.execute(
        "SELECT r.task_id, r.id, r.status, r.error "
        "FROM automation_run r "
        "JOIN ("
        "  SELECT task_id, MAX(id) AS max_id "
        "  FROM automation_run "
        "  WHERE user_id = ? AND task_id IS NOT NULL "
        "  GROUP BY task_id"
        ") latest ON r.id = latest.max_id",
        (int(user_id),),
    ).fetchall()
    return {int(row["task_id"]): row for row in rows}


def list_automations_summary(user_id: int, limit: int = 20) -> list[dict]:
    """给 chat 注入的轻量摘要（避免把完整 proposal 打进 prompt）。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, name, status, task_type, schedule_type, schedule_value, symbols "
            "FROM automation_task WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    out = []
    for r in rows:
        out.append(
            {
                "id": r["id"],
                "name": r["name"],
                "status": r["status"],
                "task_type": r["task_type"],
                "schedule_type": r["schedule_type"],
                "schedule_value": r["schedule_value"],
                "symbols": _parse_json(r["symbols"], []),
            }
        )
    return out


# Channel timestamps are already normalized local strings; skip the app's UTC
# timestamp response conversion for these two projection endpoints only.
@router.get("/channel", response_class=JSONResponse)
def list_channel_automations(
    user: dict = Depends(get_current_user), install: str | None = None
):
    """当前 owner 的渠道任务只读投影；install 仅接受展示掩码。"""
    return read_channel_tasks(int(user["id"]), install=install)


@router.get("/channel/{watch_id}", response_class=JSONResponse)
def get_channel_automation(watch_id: str, user: dict = Depends(get_current_user)):
    """渠道任务详情；不存在、未认领或非本人统一返回 404。"""
    return read_channel_tasks(int(user["id"]), watch_id=watch_id)


@router.get("")
def list_automations(user: dict = Depends(get_current_user)):
    """我的自动化任务列表（新→旧）。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM automation_task WHERE user_id = ? ORDER BY id DESC",
            (user["id"],),
        ).fetchall()
        # 仅 6 小时内的 running 视为"执行中"：崩溃/超时残留（陈旧 running）不算，
        # 避免前端永久显示执行中、执行按钮被长期禁用。
        from datetime import timedelta

        from .automation_runner import _now_local

        cutoff = (_now_local() - timedelta(hours=6)).strftime("%Y-%m-%d %H:%M:%S")
        executing_task_ids = {
            r["task_id"]
            for r in conn.execute(
                "SELECT DISTINCT task_id FROM automation_run "
                "WHERE user_id = ? AND status = 'running' "
                "AND task_id IS NOT NULL AND started_at >= ?",
                (user["id"], cutoff),
            ).fetchall()
        }
        latest_runs = _latest_runs_for_user(conn, int(user["id"]))
    return [
        _attach_latest_run(
            {**_row_to_dict(r), "executing": r["id"] in executing_task_ids},
            latest_runs.get(int(r["id"])),
        )
        for r in rows
    ]


@router.post("", status_code=201)
def create_automation(body: AutomationCreate, user: dict = Depends(get_current_user)):
    """创建自动化任务。立即 201（status=building），prompt 在后台构建。
    body.prompt 仍接受但不必须；不再同步调用 generate。
    pending_approval / draft / rejected / completed 走原同步落库（兼容提案流）。"""
    prompt = body.prompt.strip() if body.prompt else ""
    from .notify import coerce_notify_channel, pick_notify_channel

    picked = pick_notify_channel(body.notify_channel, prompt)
    notify_channel = coerce_notify_channel(picked) if picked else None
    from .workflow_sentinels import workflow_graph

    definition = resolve_create_definition(body)
    skip_build = (
        body.status in _SKIP_ASYNC_BUILD
        or body.task_type == "workflow"
        or workflow_graph(definition) is not None
    )
    status = body.status if skip_build else "building"
    timezone = (
        body.timezone
        if "timezone" in getattr(body, "model_fields_set", set())
        else _user_timezone(user)
    )
    created = insert_automation(
        user["id"],
        name=body.name,
        description=body.description,
        task_type=body.task_type,
        schedule_type=body.schedule_type,
        schedule_value=body.schedule_value,
        symbols=body.symbols,
        enabled=body.enabled,
        status=status,
        proposal=body.proposal,
        clarification=body.clarification,
        timezone=timezone,
        prompt=prompt,
        notify_channel=notify_channel,
        definition=definition,
        bot_id=body.bot_id,
    )
    if not skip_build:
        from .build_service import submit_build

        submit_build(created["id"])
    return created


def _validate_saved_workflow(definition):
    from .workflow.migrate import persist_migrated_graph
    from .workflow_sentinels import workflow_graph

    if workflow_graph(definition) is not None:
        from .workflow_runner import parse_workflow

        try:
            parse_workflow(definition)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        persist_migrated_graph(definition)


@router.get("/script-library")
def get_script_library(_user: dict = Depends(get_current_user)):
    from .workflow_sentinels import script_library

    return {"scripts": script_library()}


@router.get("/workflow/node-catalog")
def get_workflow_node_catalog(_user: dict = Depends(get_current_user)):
    from .workflow.contract import load_contract

    raw = load_contract()
    return {
        "schema_version": raw["schema_version"],
        "graph": raw["graph"],
        "node_types": raw["node_types"],
    }


@router.get("/workflow/capability-catalog")
def get_workflow_capability_catalog(
    kind: str | None = Query(default=None),
    _user: dict = Depends(get_current_user),
):
    from .workflow.capabilities import list_capabilities

    try:
        items = list_capabilities(kind=kind)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"kind": kind or "all", "items": [item.as_dict() for item in items]}


@router.get("/{task_id}/signals")
def get_workflow_signals(
    task_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(get_current_user),
):
    from .workflow_signals import list_signals

    with get_conn() as conn:
        _get_task_or_404(conn, task_id, user["id"])
    return list_signals(task_id, limit, offset)


@router.post("/{task_id}/watch/test")
def test_workflow_watch(task_id: int, user: dict = Depends(get_current_user)):
    from .workflow_sentinels import evaluate_sentinels, workflow_graph

    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        definition = _row_to_dict(row)["definition"]
    if workflow_graph(definition) is None:
        raise HTTPException(status_code=422, detail="任务没有 workflow 图")
    _validate_saved_workflow(definition)
    return evaluate_sentinels(
        definition,
        task_id,
        bypass_watch_hours=True,
        task_name=row["name"],
        user_id=user["id"],
    )


@router.get("/templates")
def list_templates(_user: dict = Depends(get_current_user)):
    """兼容旧自动化模板接口；新模板管理接口见 GET /api/templates。"""
    from .templates import legacy_templates
    from .templates import list_templates as list_persistent_templates

    return {"items": legacy_templates(list_persistent_templates()["items"])}


@router.get("/runs")
def list_runs(
    task_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(get_current_user),
):
    """执行记录分页，倒序；任务名优先快照列，回退 join。"""
    where = "r.user_id = ?"
    args: list = [user["id"]]
    if task_id is not None:
        where += " AND r.task_id = ?"
        args.append(task_id)
    with get_conn() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS n FROM automation_run r WHERE {where}",
            args,
        ).fetchone()["n"]
        rows = conn.execute(
            _RUN_API_SELECT + f"WHERE {where} ORDER BY r.id DESC LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
    runs = [_run_row_to_api(row) for row in rows]
    return {"runs": runs, "total": int(total)}


@router.get("/runs/lookup")
def lookup_run(
    run_id: int | None = Query(default=None),
    output_name: str | None = Query(default=None),
    user: dict = Depends(get_current_user),
):
    """按 run_id 或产物名精确匹配本人最新一条 run（供产物预览待确认卡片）。"""
    name = (output_name or "").strip()
    if run_id is None and not name:
        raise HTTPException(status_code=400, detail="run_id 或 output_name 必填")
    with get_conn() as conn:
        if run_id is not None:
            row = conn.execute(
                _RUN_API_SELECT + "WHERE r.id = ? AND r.user_id = ?",
                (run_id, user["id"]),
            ).fetchone()
        else:
            row = conn.execute(
                _RUN_API_SELECT + "WHERE r.user_id = ? AND r.output_name = ? "
                "ORDER BY r.id DESC LIMIT 1",
                (user["id"], name),
            ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="run 不存在")
    # 惰性回填：捕获上线前执行的 success 记录。ask_user 优先，否则 proposal。
    if row["status"] == "success" and not (row["pending_question"] or "").strip():
        from .automation_runner import (
            _read_output_content,
            extract_ask_user,
            extract_proposal,
        )

        try:
            content = _read_output_content(
                user["id"], row["output_path"], row["output_name"]
            )
            ask = extract_ask_user(content) if content else None
            if ask and (ask.get("question") or "").strip():
                with get_conn() as conn:
                    conn.execute(
                        "UPDATE automation_run SET status='waiting_user', pending_question=?, pending_choices=? WHERE id=?",
                        (
                            ask["question"],
                            json.dumps(ask.get("choices") or [], ensure_ascii=False),
                            row["id"],
                        ),
                    )
                    row = conn.execute(
                        _RUN_API_SELECT + "WHERE r.id = ? AND r.user_id = ?",
                        (row["id"], user["id"]),
                    ).fetchone()
            elif not ask:
                prop = extract_proposal(content) if content else None
                if prop:
                    with get_conn() as conn:
                        conn.execute(
                            "UPDATE automation_run SET status='waiting_proposal', "
                            "pending_proposal=? WHERE id=?",
                            (
                                json.dumps(prop, ensure_ascii=False),
                                row["id"],
                            ),
                        )
                        row = conn.execute(
                            _RUN_API_SELECT + "WHERE r.id = ? AND r.user_id = ?",
                            (row["id"], user["id"]),
                        ).fetchone()
        except Exception as e:  # noqa: BLE001
            import sys
            import traceback

            print(f"[lookup backfill] run={row['id']} FAIL: {e}", file=sys.stderr)
            traceback.print_exc()
    return {"run": _run_row_to_api(row)}


@router.post("/runs/{run_id}/feedback")
def submit_run_feedback(
    run_id: int,
    body: AutomationFeedbackCreate,
    user: dict = Depends(get_current_user),
):
    """Create/update feedback for one report run owned by the current user."""
    from .automation_feedback import list_task_feedback, save_task_feedback

    user_id = int(user["id"])
    with get_conn() as conn:
        run = conn.execute(
            "SELECT r.task_id FROM automation_run r "
            "JOIN automation_task t ON t.id = r.task_id "
            "WHERE r.id = ? AND r.user_id = ? AND t.user_id = ?",
            (run_id, user_id, user_id),
        ).fetchone()
        if run is None or run["task_id"] is None:
            raise HTTPException(status_code=404, detail="执行记录不存在")
        task_id = int(run["task_id"])
        feedback, created = save_task_feedback(
            conn,
            task_id=task_id,
            run_id=run_id,
            user_id=user_id,
            helpful=body.helpful,
            comment=body.comment,
        )
        summary = list_task_feedback(conn, task_id=task_id, user_id=user_id, limit=20)
    return {"feedback": feedback, "created": created, **summary}


@router.get("/{task_id}/feedback")
def get_task_feedback(
    task_id: int,
    limit: int = Query(default=20, ge=1, le=100),
    user: dict = Depends(get_current_user),
):
    """Return current user's recent feedback and aggregate for one owned task."""
    from .automation_feedback import list_task_feedback

    with get_conn() as conn:
        _get_task_or_404(conn, task_id, int(user["id"]))
        return list_task_feedback(
            conn,
            task_id=task_id,
            user_id=int(user["id"]),
            limit=limit,
        )


@router.get("/runs/{run_id}/strategy")
def get_run_strategy(run_id: int, user: dict = Depends(get_current_user)):
    """返回本次执行冻结的策略与执行计划，用于审计、比较和未来重放。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, task_id, user_id FROM automation_run "
            "WHERE id = ? AND user_id = ?",
            (run_id, user["id"]),
        ).fetchone()
    if row is None or row["task_id"] is None:
        raise HTTPException(status_code=404, detail="执行记录不存在")

    from .run_workspace import (
        read_manifest,
        run_workspace_path,
        validate_run_workspace_root,
    )

    root = run_workspace_path(user["id"], row["task_id"], row["id"])
    try:
        validate_run_workspace_root(
            root,
            user_id=user["id"],
            task_id=row["task_id"],
            run_id=row["id"],
            allow_child=False,
        )
        manifest = read_manifest(root)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404, detail="该执行记录没有可用的策略快照"
        ) from exc
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("run strategy manifest invalid run_id=%s: %s", run_id, exc)
        raise HTTPException(status_code=409, detail="执行策略快照无法校验") from exc

    snapshot = manifest.get("strategy_snapshot")
    stored_hash = str(manifest.get("strategy_hash") or "").strip()
    if not isinstance(snapshot, dict) or not snapshot or not stored_hash:
        raise HTTPException(status_code=404, detail="该执行记录没有可用的策略快照")
    if content_fingerprint(snapshot) != stored_hash:
        raise HTTPException(status_code=409, detail="执行策略快照完整性校验失败")
    return {
        "run_id": row["id"],
        "task_id": row["task_id"],
        "strategy_hash": stored_hash,
        "strategy_definition_hash": snapshot.get("definition_hash"),
        "task_definition_hash": manifest.get("task_definition_hash"),
        "strategy_snapshot": public_strategy_value(snapshot),
    }


@router.delete("/runs/{run_id}", status_code=204)
def delete_run(run_id: int, user: dict = Depends(get_current_user)):
    """删除执行记录，不动产物文件。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM automation_run WHERE id = ? AND user_id = ?",
            (run_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="执行记录不存在")
        conn.execute(
            "DELETE FROM automation_run WHERE id = ? AND user_id = ?",
            (run_id, user["id"]),
        )


@router.post("/runs/{run_id}/confirm")
async def confirm_run(
    run_id: int,
    body: ConfirmBody,
    user: dict = Depends(get_current_user),
):
    """确认 waiting_user 记录；可选异步 rerun（trigger=confirm_rerun）。"""
    from .automation_runner import (
        build_confirm_extra_prompt,
        is_task_running,
        schedule_execute_task,
    )

    answer = (body.answer or "").strip()
    if not answer:
        raise HTTPException(status_code=422, detail="answer 不能为空")
    now = format_utc_storage()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM automation_run WHERE id = ? AND user_id = ?",
            (run_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="执行记录不存在")
        if row["status"] != "waiting_user":
            raise HTTPException(status_code=409, detail="当前记录不待确认")
        question = row["pending_question"] or ""
        task_id = row["task_id"]
        if task_id is not None:
            task_row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
                (int(task_id), user["id"]),
            ).fetchone()
            if task_row is not None:
                _raise_if_building(task_row)
        conn.execute(
            "UPDATE automation_run SET status = 'confirmed', confirm_answer = ?, "
            "confirmed_at = ? WHERE id = ? AND user_id = ?",
            (answer, now, run_id, user["id"]),
        )
        conn.execute(
            "INSERT INTO automation_confirm "
            "(task_id, run_id, question, answer, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (task_id, run_id, question, answer, now),
        )
        if task_id is not None:
            append_prompt_entry(
                int(task_id),
                [
                    PROMPT_SUPPLEMENT_HEADING,
                    f"- 问题：{question}",
                    f"- 答案：{answer}",
                    CONFIRM_EXECUTED_NOTE,
                ],
                conn,
                user_id=user["id"],
            )

    rerun_started = False
    skip_reason = None
    if body.rerun:
        if task_id is None or is_task_running(int(task_id)):
            skip_reason = "busy"
        else:
            extra = build_confirm_extra_prompt(int(task_id))
            schedule_execute_task(int(task_id), "confirm_rerun", user["id"], extra)
            rerun_started = True
    payload = {"ok": True, "rerun_started": rerun_started}
    if skip_reason:
        payload["skip_reason"] = skip_reason
    if body.rerun:
        return JSONResponse(status_code=202, content=payload)
    return payload


@router.post("/runs/{run_id}/proposal")
def decide_run_proposal(
    run_id: int,
    body: ProposalActionBody,
    user: dict = Depends(get_current_user),
):
    """采纳或忽略 waiting_proposal；不写 automation_confirm。"""
    now = format_utc_storage()
    create_fields = None
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM automation_run WHERE id = ? AND user_id = ?",
            (run_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="执行记录不存在")
        if row["status"] != "waiting_proposal":
            raise HTTPException(status_code=409, detail="当前记录不待批准提案")
        raw = row["pending_proposal"] if "pending_proposal" in row.keys() else None  # noqa: SIM118 - sqlite Row membership requires keys()
        if body.action == "ignore":
            conn.execute(
                "UPDATE automation_run SET status = 'confirmed', "
                "proposal_status = 'ignored', confirmed_at = ? "
                "WHERE id = ? AND user_id = ?",
                (now, run_id, user["id"]),
            )
            return {"ok": True}

        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
        except (ValueError, TypeError):
            raise HTTPException(status_code=422, detail="pending_proposal 非法")
        fields = _proposal_apply_fields(parsed)
        task_id = row["task_id"]
        task = None
        if task_id is not None:
            task = conn.execute(
                "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
                (int(task_id), user["id"]),
            ).fetchone()

        if task is not None:
            _raise_if_building(task)
            from .automation_versions import (
                ensure_initial_automation_task_version,
                record_automation_task_version,
            )

            ensure_initial_automation_task_version(
                conn, int(task["id"]), int(user["id"])
            )
            current_definition = hydrate_task_definition(task).get("definition") or {}
            next_definition = {**current_definition, **fields["definition"]}
            next_semantics = normalize_task_semantics(next_definition)
            conn.execute(
                "UPDATE automation_task SET name = ?, description = ?, task_type = ?, "
                "schedule_type = ?, schedule_value = ?, symbols = ?, timezone = ?, "
                "definition = ?, source = ?, template_id = ?, plugin = ? "
                "WHERE id = ? AND user_id = ?",
                (
                    fields["name"],
                    fields["description"],
                    fields["task_type"],
                    _stored_schedule_type(fields["schedule_type"]),
                    fields["schedule_value"],
                    json.dumps(fields["symbols"], ensure_ascii=False),
                    fields["timezone"],
                    json.dumps(next_definition, ensure_ascii=False),
                    next_semantics.get("source") or "proposal",
                    next_semantics.get("template_id"),
                    next_semantics.get("plugin"),
                    int(task["id"]),
                    user["id"],
                ),
            )
            refreshed = conn.execute(
                "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
                (int(task["id"]), user["id"]),
            ).fetchone()
            from .strategy_platform import sync_automation_strategy_from_task

            definition_fields = set(next_definition)
            sync_automation_strategy_from_task(
                conn,
                refreshed,
                changed_fields={
                    "name",
                    "description",
                    "task_type",
                    "schedule_type",
                    "schedule_value",
                    "symbols",
                    "timezone",
                    "source",
                    "template_id",
                    "plugin",
                },
                definition_fields=definition_fields,
            )
            record_automation_task_version(
                conn,
                int(task["id"]),
                int(user["id"]),
                created_by=f"user:{int(user['id'])}",
                change_note="采纳运行提案",
            )
            conn.execute(
                "UPDATE automation_run SET status = 'confirmed', "
                "proposal_status = 'applied', confirmed_at = ? "
                "WHERE id = ? AND user_id = ?",
                (now, run_id, user["id"]),
            )
            return {"ok": True, "applied": "updated", "task_id": int(task["id"])}
        create_fields = fields

    from .build_service import submit_build

    created = insert_automation(
        user["id"],
        name=create_fields["name"],
        description=create_fields["description"],
        task_type=create_fields["task_type"],
        schedule_type=create_fields["schedule_type"],
        schedule_value=create_fields["schedule_value"],
        symbols=create_fields["symbols"],
        timezone=create_fields["timezone"],
        prompt=(create_fields["prompt"] or "").strip(),
        status="building",
        enabled=True,
        definition=create_fields["definition"],
    )
    submit_build(int(created["id"]))
    with get_conn() as conn:
        conn.execute(
            "UPDATE automation_run SET status = 'confirmed', "
            "proposal_status = 'applied', confirmed_at = ? "
            "WHERE id = ? AND user_id = ?",
            (now, run_id, user["id"]),
        )
    return {"ok": True, "applied": "created", "task_id": int(created["id"])}


def _rerun_payload(rerun: bool, rerun_started: bool, skip_reason: str | None):
    """confirm / supplement 共用响应形状。"""
    payload = {"ok": True, "rerun_started": rerun_started}
    if skip_reason:
        payload["skip_reason"] = skip_reason
    if rerun:
        return JSONResponse(status_code=202, content=payload)
    return payload


@router.post("/tasks/{task_id}/supplement")
async def supplement_task(
    task_id: int,
    body: SupplementBody,
    user: dict = Depends(get_current_user),
):
    """主动补充任务上下文；写入 automation_confirm（run_id 空），可选异步重跑。"""
    from .automation_runner import (
        build_confirm_extra_prompt,
        is_task_running,
        schedule_execute_task,
    )

    content = (body.content or "").strip()
    if not content:
        raise HTTPException(status_code=422, detail="content 不能为空")
    now = format_utc_storage()
    with get_conn() as conn:
        _get_task_or_404(conn, task_id, user["id"])
        conn.execute(
            "INSERT INTO automation_confirm "
            "(task_id, run_id, question, answer, created_at) "
            "VALUES (?, NULL, ?, ?, ?)",
            (task_id, SUPPLEMENT_QUESTION, content, now),
        )
        append_prompt_entry(
            int(task_id),
            [
                PROMPT_SUPPLEMENT_HEADING,
                f"- 说明：{content}",
            ],
            conn,
            user_id=user["id"],
        )

    rerun_started = False
    skip_reason = None
    if body.rerun:
        if is_task_running(int(task_id)):
            skip_reason = "busy"
        else:
            extra = build_confirm_extra_prompt(int(task_id))
            schedule_execute_task(int(task_id), "supplement", user["id"], extra)
            rerun_started = True
    return _rerun_payload(body.rerun, rerun_started, skip_reason)


@router.post("/tasks/{task_id}/fix-script")
def fix_task_script_api(  # pylint: disable=import-outside-toplevel,too-many-return-statements
    task_id: int,
    body: FixScriptBody | None = None,
    user: dict = Depends(get_current_user),
):
    """按最近一次（或指定 run）预警，用 LLM 只改 task.json 参数/pipeline 引用。"""
    try:
        with get_conn() as conn:
            _get_task_or_404(conn, task_id, user["id"])
            from .automation_versions import ensure_initial_automation_task_version

            ensure_initial_automation_task_version(conn, task_id, int(user["id"]))
            run_id = body.run_id if body is not None else None
            if run_id is not None:
                row = conn.execute(
                    "SELECT warning FROM automation_run "
                    "WHERE id = ? AND task_id = ? AND user_id = ?",
                    (run_id, task_id, user["id"]),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT warning FROM automation_run "
                    "WHERE task_id = ? AND user_id = ? "
                    "ORDER BY id DESC LIMIT 1",
                    (task_id, user["id"]),
                ).fetchone()
        warning = None
        if row is not None:
            keys = row.keys() if hasattr(row, "keys") else []
            warning = row["warning"] if "warning" in keys else None
        if not (warning or "").strip():
            raise HTTPException(status_code=404, detail="无预警可修复")
        from .scripts_runner import fix_task_script

        result = fix_task_script(int(task_id), str(warning))
        if not result.get("fixed"):
            raise HTTPException(
                status_code=500,
                detail=str(result.get("error") or "修复失败"),
            )
        with get_conn() as conn:
            from .automation_versions import record_automation_task_version

            version = record_automation_task_version(
                conn,
                task_id,
                int(user["id"]),
                created_by=f"user:{int(user['id'])}",
                change_note="修复 task.json 参数/管线",
            )
        if version is not None:
            result["definition_version"] = version["version"]
        return result
    except HTTPException:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.exception("fix-script failed task_id=%s", task_id)
        raise HTTPException(status_code=500, detail=str(exc)[:300]) from exc


@router.post("/prompt-draft")
async def prompt_draft(body: PromptDraftBody, user: dict = Depends(get_current_user)):
    """Generate an editable instruction without saving or executing a workflow."""
    return await generate_prompt_draft(body, int(user["id"]))


@router.post("/generate")
def generate_prompt(body: GenerateBody, user: dict = Depends(get_current_user)):
    """生成双层 Markdown prompt，并并列返回机读 TaskDraft；不落库。"""
    from .automation_creator import generate_task_prompt_bundle
    from .points import (
        InsufficientPointsError,
        ensure_points_for_run,
        http_insufficient_points_body,
    )

    try:
        ensure_points_for_run(int(user["id"]), "aux", "flash", reserve=False)
    except InsufficientPointsError as exc:
        return JSONResponse(
            status_code=402,
            content=http_insufficient_points_body(exc, surface="aux"),
        )

    generated = generate_task_prompt_bundle(
        {
            "name": body.name,
            "description": body.description,
            "task_type": body.task_type,
            "symbols": body.symbols or [],
        },
        user_id=int(user["id"]),
    )
    return generated


@router.post("/{task_id}/run")
async def run_automation_now(task_id: int, user: dict = Depends(get_current_user)):
    """立即运行（trigger=manual）。已受理返回 202；任务正在运行中返回 409。"""
    from .automation_runner import (
        _finalize_running_task_run_safely,
        is_task_running,
        run_automation_task_async,
    )

    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        _raise_if_not_runnable(row)
    if is_task_running(task_id):
        raise HTTPException(status_code=409, detail="任务正在运行中")
    from .points import InsufficientPointsError, ensure_points_for_run, http_insufficient_points_body

    try:
        from .automation_runner import resolve_automation_backend

        ensure_points_for_run(
            int(user["id"]),
            "automation",
            resolve_automation_backend(),
            hint={"task_id": int(task_id)},
            reserve=False,
        )
    except InsufficientPointsError as exc:
        return JSONResponse(
            status_code=402,
            content=http_insufficient_points_body(exc, surface="automation"),
        )

    async def _run_manual() -> None:
        run_result = None
        cleanup_needed = False
        finalization_error = "执行中断：手动后台入口退出时 run 未收口"
        try:
            run_result = await run_automation_task_async(task_id, "manual")
        except asyncio.CancelledError:
            cleanup_needed = True
            finalization_error = "执行取消：手动后台任务被中止"
            logger.warning("manual automation run cancelled task_id=%s", task_id)
            raise
        except Exception as exc:
            cleanup_needed = True
            finalization_error = f"执行异常: {exc}"
            logger.exception("manual automation run failed task_id=%s", task_id)
        finally:
            run_id = run_result.get("run_id") if isinstance(run_result, dict) else None
            if cleanup_needed or run_id is not None:
                _finalize_running_task_run_safely(
                    task_id,
                    error=finalization_error,
                    trigger="manual",
                    run_id=run_id,
                    fallback_user_id=int(user["id"]),
                    stage_failed="manual_background",
                )

    from .background_tasks import BackgroundTaskRejected, spawn_background_task

    try:
        from .service_role import command_actor
        if command_actor() is not None:
            await _run_manual()  # Durable command owns the whole invocation.
        else:
            spawn_background_task(_run_manual(), name=f"automation-manual-{task_id}")
    except BackgroundTaskRejected as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    return JSONResponse(
        status_code=202,
        content={
            "status": "running",
            "message": "任务已开始执行，请稍后查看执行结果",
        },
    )


@cancel_v1_router.post("/{task_id}/cancel", status_code=202)
@router.post("/{task_id}/cancel", status_code=202)
def cancel_automation(task_id: int, user: Annotated[dict, Depends(get_current_user)]):
    """Request cancellation; the worker owns terminal persistence and lease release."""
    from .automation_runner import is_task_running, request_task_cancel

    with get_conn() as conn:
        _get_task_or_404(conn, task_id, user["id"])
    if not is_task_running(task_id):
        raise HTTPException(status_code=409, detail="任务未在运行")
    try:
        accepted = request_task_cancel(task_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    if not accepted:
        raise HTTPException(status_code=409, detail="任务未在运行或已开始收口")
    return {"status": "cancelling", "message": "已请求终止任务"}


@router.post("/{task_id}/approve")
def approve_automation(task_id: int, user: dict = Depends(get_current_user)):
    """pending_approval → building + submit_build。响应不等待构建。其它状态 409。"""
    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        current = _task_status(row)
        if current != "pending_approval":
            raise HTTPException(status_code=409, detail="仅待批准任务可以批准")
        from .automation_versions import ensure_initial_automation_task_version

        ensure_initial_automation_task_version(conn, task_id, int(user["id"]))
        assert_transition(current, "building")
        conn.execute(
            "UPDATE automation_task SET status = 'building', enabled = 0, "
            "approved_at = datetime('now'), rejected_reason = '' "
            "WHERE id = ? AND user_id = ?",
            (task_id, user["id"]),
        )
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (task_id,)
        ).fetchone()
    from .build_service import submit_build

    submit_build(int(task_id))
    return _row_to_dict(row)


@router.post("/{task_id}/rebuild")
def rebuild_automation(task_id: int, user: dict = Depends(get_current_user)):
    """failed → building + submit_build。仅构建失败任务可重试。"""
    from .build_service import reset_started, submit_build

    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        current = _task_status(row)
        if current != "failed":
            raise HTTPException(status_code=409, detail="仅构建失败任务可以重新构建")
        from .automation_versions import ensure_initial_automation_task_version

        ensure_initial_automation_task_version(conn, task_id, int(user["id"]))
        assert_transition(current, "building")
        conn.execute(
            "UPDATE automation_task SET status = 'building', enabled = 0, "
            "rejected_reason = '' WHERE id = ? AND user_id = ?",
            (task_id, user["id"]),
        )
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (task_id,)
        ).fetchone()
    reset_started(int(task_id))
    submit_build(int(task_id))
    return _row_to_dict(row)


@router.post("/{task_id}/reject")
def reject_automation(
    task_id: int,
    body: RejectBody | None = None,
    user: dict = Depends(get_current_user),
):
    """pending_approval → rejected；reason 可选。其它状态 409。"""
    reason = (body.reason if body else None) or ""
    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        current = _task_status(row)
        if current != "pending_approval":
            raise HTTPException(status_code=409, detail="仅待批准任务可以拒绝")
        from .automation_versions import ensure_initial_automation_task_version

        ensure_initial_automation_task_version(conn, task_id, int(user["id"]))
        assert_transition(current, "rejected")
        conn.execute(
            "UPDATE automation_task SET status = 'rejected', enabled = 0, "
            "rejected_reason = ? WHERE id = ? AND user_id = ?",
            (reason.strip(), task_id, user["id"]),
        )
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (task_id,)
        ).fetchone()
        from .strategy_platform import sync_automation_strategy_from_task

        if (
            sync_automation_strategy_from_task(
                conn, row, changed_fields={"status", "enabled"}
            )
            is not None
        ):
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?", (task_id,)
            ).fetchone()
    return _row_to_dict(row)


@router.get("/{task_id}")
def get_automation(task_id: int, user: dict = Depends(get_current_user)):
    """单条任务（仅本人）。building 时 409，请走列表轮询。"""
    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        _raise_if_building(row)
        from .automation_feedback import list_task_feedback

        feedback = list_task_feedback(
            conn, task_id=task_id, user_id=int(user["id"]), limit=20
        )
        latest = _latest_run_row(conn, int(user["id"]), task_id)
    return {
        **_attach_latest_run(_row_to_dict(row), latest),
        "feedback_preferences": feedback["feedback_preferences"],
        "feedback_aggregate": feedback["aggregate"],
    }


@router.get("/{task_id}/versions")
def list_automation_versions(task_id: int, user: dict = Depends(get_current_user)):
    """List immutable definition/task.json snapshots owned by the current user."""
    from .automation_versions import (
        ensure_initial_automation_task_version,
        list_automation_task_versions,
    )

    with get_conn() as conn:
        _get_task_or_404(conn, task_id, user["id"])
        ensure_initial_automation_task_version(
            conn,
            task_id,
            int(user["id"]),
            created_by="system:a6-migration",
            change_note="A6 基线快照",
        )
        return list_automation_task_versions(conn, task_id, int(user["id"]))


@router.post("/{task_id}/rollback")
def rollback_automation(
    task_id: int,
    body: AutomationRollback,
    user: dict = Depends(get_current_user),
):
    """Restore one historical contract and append a new immutable snapshot."""
    from .automation_versions import (
        RESTORABLE_TASK_FIELDS,
        capture_task_package_bytes,
        encode_task_value,
        ensure_initial_automation_task_version,
        get_automation_task_version,
        record_automation_task_version,
        require_automation_version_schema,
        restore_task_package,
        restore_task_package_bytes,
        snapshot_task_values,
    )
    from .strategy_platform import sync_automation_strategy_from_task

    user_id = int(user["id"])
    previous_package = None
    package_changed = False
    try:
        with get_conn() as conn:
            require_automation_version_schema(conn)
            if not hasattr(conn, "executescript_native"):
                # SQLite SELECT has no FOR UPDATE; a no-op write serializes
                # concurrent rollback/edit version allocation for this task.
                conn.execute(
                    "UPDATE automation_task SET definition_version = definition_version "
                    "WHERE id = ? AND user_id = ?",
                    (task_id, user_id),
                )
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ? AND user_id = ?"
                + (" FOR UPDATE" if hasattr(conn, "executescript_native") else ""),
                (task_id, user_id),
            ).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="自动化任务不存在")
            _raise_if_building(row)
            if _task_status(row) in TERMINAL_STATUSES:
                raise HTTPException(status_code=409, detail="已结束任务不可回滚")
            ensure_initial_automation_task_version(conn, task_id, user_id)
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
                (task_id, user_id),
            ).fetchone()
            current_version = int(row["definition_version"] or 0)
            if (
                body.expected_current_version is not None
                and body.expected_current_version != current_version
            ):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": "任务定义已被更新，请刷新版本列表后重试",
                        "current_version": current_version,
                    },
                )
            if body.version == current_version:
                raise HTTPException(status_code=409, detail="目标已经是当前版本")
            target = get_automation_task_version(conn, task_id, user_id, body.version)
            content = target.get("content")
            if not isinstance(content, dict):
                raise HTTPException(status_code=409, detail="历史版本内容损坏")
            try:
                task_values = snapshot_task_values(content)
                previous_package = capture_task_package_bytes(task_id)
                package_changed = True
                restore_task_package(task_id, content.get("task_json"))
            except (OSError, TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=409, detail=f"历史版本无法恢复：{exc}"
                ) from exc

            assignments = [f"{field} = ?" for field in RESTORABLE_TASK_FIELDS]
            values = [
                encode_task_value(field, task_values[field])
                for field in RESTORABLE_TASK_FIELDS
            ]
            conn.execute(
                f"UPDATE automation_task SET {', '.join(assignments)} "
                "WHERE id = ? AND user_id = ?",
                (*values, task_id, user_id),
            )
            refreshed = conn.execute(
                "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
                (task_id, user_id),
            ).fetchone()
            definition = task_values["definition"]
            synced = sync_automation_strategy_from_task(
                conn,
                refreshed,
                changed_fields=set(RESTORABLE_TASK_FIELDS) - {"definition"},
                definition_fields=set(definition),
            )
            version = record_automation_task_version(
                conn,
                task_id,
                user_id,
                created_by=f"user:{user_id}",
                change_note=(body.change_note.strip() or f"回滚到 v{body.version}"),
            )
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
                (task_id, user_id),
            ).fetchone()
        package_changed = False
    except Exception:
        if package_changed:
            restore_task_package_bytes(task_id, previous_package)
        raise

    return {
        "task": _row_to_dict(row),
        "version": version,
        "rolled_back_from_version": current_version,
        "rolled_back_to_version": body.version,
        "strategy_revision_id": (
            synced.get("strategy_revision_id") if synced is not None else None
        ),
    }


@router.post("/{task_id}/confirm-inferred-symbols")
def confirm_inferred_symbols(task_id: int, user: dict = Depends(get_current_user)):
    """Confirm Creator-inferred symbols and activate quote prefetch for the task."""
    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        _raise_if_building(row)
        if _task_status(row) in TERMINAL_STATUSES:
            raise HTTPException(status_code=409, detail="已结束任务不可修改")
        from .automation_versions import (
            capture_task_package_bytes,
            ensure_initial_automation_task_version,
            record_automation_task_version,
            restore_task_package_bytes,
        )

        ensure_initial_automation_task_version(conn, task_id, int(user["id"]))
        current = _row_to_dict(row)
        inferred = current.get("creator_inferred_symbols")
        pending = (
            inferred.get("pending_symbols") if isinstance(inferred, dict) else None
        )
        if not pending:
            raise HTTPException(status_code=409, detail="没有待确认的 Creator 推断标的")
        symbols = list(current.get("symbols") or [])
        for symbol in pending:
            if symbol not in symbols:
                symbols.append(symbol)
        definition = _definition_with_symbols(
            current["definition"], symbols, task=current
        )
        conn.execute(
            "UPDATE automation_task SET symbols = ?, definition = ? "
            "WHERE id = ? AND user_id = ?",
            (
                json.dumps(symbols, ensure_ascii=False),
                json.dumps(definition, ensure_ascii=False),
                task_id,
                user["id"],
            ),
        )
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (task_id,)
        ).fetchone()
        from .strategy_platform import sync_automation_strategy_from_task

        if (
            sync_automation_strategy_from_task(
                conn,
                row,
                changed_fields={"symbols"},
                definition_fields=set(definition),
            )
            is not None
        ):
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?", (task_id,)
            ).fetchone()
        previous_package = capture_task_package_bytes(task_id)
        package_changed = False
        try:
            from .build_planner import sync_task_package_symbols

            package_changed = sync_task_package_symbols(task_id, symbols)
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            logger.warning(
                "sync confirmed symbols to task package failed task_id=%s: %s",
                task_id,
                exc,
            )
            current = _row_to_dict(row)
            failed_definition = dict(current["definition"])
            draft = failed_definition.get("creator_task_draft")
            if isinstance(draft, dict):
                unresolved = [
                    dict(item)
                    for item in draft.get("unresolved") or []
                    if isinstance(item, dict)
                    and item.get("field") != "universe.symbols.backfill"
                ]
                unresolved.append(
                    {
                        "field": "universe.symbols.backfill",
                        "reason": f"推断标的已确认，但任务包回填失败：{exc}",
                        "blocking": False,
                    }
                )
                draft = dict(draft)
                draft["unresolved"] = unresolved[:128]
                failed_definition["creator_task_draft"] = draft
                conn.execute(
                    "UPDATE automation_task SET definition = ? "
                    "WHERE id = ? AND user_id = ?",
                    (
                        json.dumps(failed_definition, ensure_ascii=False),
                        task_id,
                        user["id"],
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM automation_task WHERE id = ?", (task_id,)
                ).fetchone()
        try:
            record_automation_task_version(
                conn,
                task_id,
                int(user["id"]),
                created_by=f"user:{int(user['id'])}",
                change_note="确认 Creator 推断标的",
            )
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?", (task_id,)
            ).fetchone()
        except Exception:
            if package_changed:
                restore_task_package_bytes(task_id, previous_package)
            raise
    return _row_to_dict(row)


@router.patch("/{task_id}")
def patch_automation(
    task_id: int, body: AutomationPatch, user: dict = Depends(get_current_user)
):
    """部分更新（仅本人）。只更新请求里显式给出的字段。"""
    updates = body.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="未提供任何更新字段")

    from .notify import coerce_notify_channel, extract_notify_channel

    if "notify_channel" in updates:
        raw = updates["notify_channel"]
        if raw is None or (isinstance(raw, str) and not str(raw).strip()):
            updates["notify_channel"] = None
        else:
            updates["notify_channel"] = coerce_notify_channel(raw)
    elif "prompt" in updates:
        extracted = extract_notify_channel(updates.get("prompt"))
        if extracted:
            updates["notify_channel"] = extracted

    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        _raise_if_building(row)
        current_status = _task_status(row)
        if current_status in TERMINAL_STATUSES:
            raise HTTPException(status_code=409, detail="已结束任务不可修改")
        if current_status == "pending_approval" and "enabled" in updates:
            raise HTTPException(status_code=409, detail="待批准任务请先批准或拒绝")

        from .automation_versions import (
            RESTORABLE_TASK_FIELDS,
            capture_task_package_bytes,
            ensure_initial_automation_task_version,
            record_automation_task_version,
            restore_task_package_bytes,
        )

        ensure_initial_automation_task_version(conn, task_id, int(user["id"]))

        if "status" in updates and updates["status"] is not None:
            next_status = str(updates["status"])
            assert_transition(current_status, next_status)
            if next_status in ("active", "paused"):
                updates["enabled"] = next_status == "active"
        elif "enabled" in updates and current_status in ("active", "paused"):
            next_status = "active" if updates["enabled"] else "paused"
            if current_status != next_status:
                assert_transition(current_status, next_status)
            updates["status"] = next_status

        current = _row_to_dict(row)
        updated_definition = current["definition"]
        definition_fields: set[str] = set()
        if "plan_type" in updates:
            updated_definition = {
                **updated_definition,
                "plan_type": updates.pop("plan_type") or "repeat",
            }
            definition_fields.add("plan_type")
        if (
            definition_fields
            or {"schedule_type", "schedule_value", "timezone"} & updates.keys()
        ):
            try:
                kind, value, timezone = validate_schedule_fields(
                    updates.get("schedule_type", current["schedule_type"]),
                    updates.get("schedule_value", current["schedule_value"]),
                    updates.get("timezone", current["timezone"]),
                )
                validate_plan_schedule(updated_definition.get("plan_type"), kind)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            updates.update(schedule_type=kind, schedule_value=value, timezone=timezone)
        if "params" in updates:
            semantics = normalize_task_semantics(
                {"params": updates.pop("params") or {}}
            )
            updated_definition = {**updated_definition, "params": semantics["params"]}
            definition_fields.add("params")
        if "symbols" in updates:
            normalized_symbols = [
                str(item).strip()
                for item in updates.get("symbols") or []
                if str(item).strip()
            ]
            updates["symbols"] = normalized_symbols
            updated_definition = _definition_with_symbols(
                updated_definition, normalized_symbols, task=current
            )
            definition_fields.update(
                {"universe", "data_plan", "creator_inferred_symbols"}
            )
        if "notify_channel" in updates:
            updated_definition = _definition_with_notify_channel(
                updated_definition, updates["notify_channel"]
            )
            definition_fields.update({"notification_config", "creator_task_draft"})
        _validate_saved_workflow(updated_definition)
        if definition_fields:
            updates["definition"] = updated_definition

        set_sql, values = [], []
        for key, val in updates.items():
            set_sql.append(f"{key} = ?")
            if key == "schedule_type":
                val = _stored_schedule_type(val)
            elif key in ("symbols", "proposal", "clarification", "definition"):
                val = json.dumps(val, ensure_ascii=False)
            elif key == "enabled":
                val = 1 if val else 0
            elif isinstance(val, str):
                val = val.strip()
            values.append(val)

        conn.execute(
            f"UPDATE automation_task SET {', '.join(set_sql)} WHERE id = ? AND user_id = ?",
            (*values, task_id, user["id"]),
        )
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (task_id,)
        ).fetchone()
        from .strategy_platform import sync_automation_strategy_from_task

        if (
            sync_automation_strategy_from_task(
                conn,
                row,
                changed_fields=set(updates) - {"definition"},
                definition_fields=definition_fields,
            )
            is not None
        ):
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?", (task_id,)
            ).fetchone()
        if "symbols" in updates:
            previous_package = capture_task_package_bytes(task_id)
            package_changed = False
            try:
                from .build_planner import sync_task_package_symbols

                package_changed = sync_task_package_symbols(task_id, updates["symbols"])
            except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
                logger.warning(
                    "sync edited symbols to task package failed task_id=%s: %s",
                    task_id,
                    exc,
                )
        versioned_fields = set(updates) & set(RESTORABLE_TASK_FIELDS)
        try:
            if versioned_fields:
                record_automation_task_version(
                    conn,
                    task_id,
                    int(user["id"]),
                    created_by=f"user:{int(user['id'])}",
                    change_note=f"编辑任务：{', '.join(sorted(versioned_fields))}",
                )
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?", (task_id,)
            ).fetchone()
        except Exception:
            if "symbols" in updates and package_changed:
                restore_task_package_bytes(task_id, previous_package)
            raise
    return _row_to_dict(row)


@router.delete("/{task_id}", status_code=204)
def delete_automation(task_id: int, user: dict = Depends(get_current_user)):
    """删除（仅本人）。不存在/非本人返回 404；building 返回 409。"""
    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        _raise_if_building(row)
        from .routine_webhooks import delete_task_hooks

        delete_task_hooks(conn, task_id, int(user["id"]))
        conn.execute("DELETE FROM automation_task WHERE id = ?", (task_id,))
