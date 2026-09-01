# -*- coding: utf-8 -*-
"""自动化任务 CRUD + 提案审批 + 立即运行 / 执行记录 / LLM 生成 prompt（需 JWT）。

- GET    /api/automations                    我的任务列表（含 prompt 全文）
- GET    /api/automations/templates          W1–W6 模板（含四段式 prompt）
- GET    /api/automations/runs               执行记录分页
- GET    /api/automations/runs/lookup        按 run_id / output_name 查本人 run
- DELETE /api/automations/runs/{run_id}      删除记录（不动产物）
- POST   /api/automations/runs/{run_id}/confirm 确认 waiting_user（可选 rerun）
- POST   /api/automations/runs/{run_id}/proposal 采纳/忽略 waiting_proposal
- POST   /api/automations/tasks/{task_id}/supplement 主动补充上下文（可选 rerun）
- POST   /api/automations/tasks/{task_id}/fix-script 按最近预警只改 task.json params/pipeline
- POST   /api/automations/generate           生成详细任务 prompt（不落库）
- GET    /api/automations/{id}               单条（仅本人）
- POST   /api/automations                    创建任务（立即 201 status=building；prompt 可选）
- PATCH  /api/automations/{id}               部分更新（含 prompt / enabled）
- DELETE /api/automations/{id}               删除（仅本人）
- POST   /api/automations/{id}/run           立即运行（202 Accepted，trigger=manual）
- POST   /api/automations/{id}/approve       pending_approval → building（异步构建）
- POST   /api/automations/{id}/reject        pending_approval → rejected
- POST   /api/automations/{id}/rebuild       failed → building（重新构建）

校验：task_type / schedule_type 为枚举（非法值 422）；enabled 只接受 true/false
（StrictBool，字符串 "true"/数字 1 一律 422）；symbols 为 JSON 字符串数组。
调度由 app.scheduler 的 asyncio 循环执行（无 APScheduler）。
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any, List, Literal, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool

from .auth import get_current_user
from .db import get_conn

logger = logging.getLogger("myfund.automation")

router = APIRouter(prefix="/api/automations", tags=["automations"])
_DEFAULT_TIMEZONE = "Asia/Shanghai"

TaskType = Literal[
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
]
ScheduleType = Literal["cron", "interval", "daily"]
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
SCHEDULE_TYPES = {"cron", "interval", "daily"}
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
_SKIP_ASYNC_BUILD = frozenset(
    {"pending_approval", "draft", "rejected", "completed"}
)
TERMINAL_STATUSES = {"rejected", "completed"}

# 合法状态迁移。building 只允许从 draft / pending_approval / failed（rebuild）进入。
# active → building 不做（禁止「重启构建」）。
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "draft": frozenset({"building", "pending_approval", "rejected"}),
    "pending_approval": frozenset({"building", "rejected"}),
    "building": frozenset({"active", "failed"}),
    "active": frozenset({"paused", "completed"}),
    "paused": frozenset({"active", "completed"}),
    "failed": frozenset({"building"}),
    "rejected": frozenset(),
    "completed": frozenset(),
}
RUNNABLE_STATUSES = frozenset({"active", "paused"})

# 四段式 AGENT_PROMPT：目标 / 任务内容 / 自检方式 / 输出约束
# 占位符 {name} {description} {symbols}
_SECTION_TAIL = (
    "## 自检方式\n"
    "- 核对是否覆盖了 {symbols} 的关键事实（行情、新闻、公告、资金或财务，按任务需要取用）。\n"
    "- 检查结论是否有数据或来源支撑；缺数据要写明「未取到」而不是编造。\n"
    "- 信任 fin-data / 调度器已提供的行情与指标，只核对规则与信号；禁止手工验算行情、逐日加总或重算技术指标。\n"
    "- 复读全文：有无买卖建议、无来源数字、与任务目标无关的扩写。\n\n"
    "## 输出约束\n"
    "- 使用 Markdown。开头标注数据截止时间与来源。\n"
    "- 结构：发生了什么 / 为何重要 / 今天观察什么。\n"
    "- 不做买卖建议，不给目标价，不写「建议买入/卖出」。\n"
    "- 无变化时写明「本期无实质变化」并给一条运行回执，不要灌水。\n"
    "- 禁止要求或自行手工验算行情数据、逐日加总。\n"
)

AGENT_PROMPTS: dict[str, str] = {
    "W1_WATCH_TIME": (
        "## 目标\n"
        "执行任务「{name}」：盯住所选标的直到指定时点或事件，说明发生了什么、为何重要、"
        "今天观察什么。标的：{symbols}。\n"
        "补充说明：{description}\n\n"
        "## 任务内容\n"
        "- 所需数据：实时/日行情、7×24 资讯、公告、研报评级、资金流向；事件临近时补财务与一致预期。\n"
        "- 工具/技能：fin-data 行情与资金流、公告/研报、全球财经资讯；必要时 mx_search 补时效新闻。\n"
        "- 执行步骤：\n"
        "  1. 确认盯守标的与目标时点/事件（来自任务说明）。\n"
        "  2. 拉取标的最新价格、涨跌、成交与关键估值。\n"
        "  3. 扫描自上次以来的新闻/公告/研报，只保留会影响该事件结果或市场预期的条目。\n"
        "  4. 判断预期是否变化、与持有理由是否相关。\n"
        "  5. 输出变了什么、对目标事件意味着什么、哪些尚未确认。\n\n"
        + _SECTION_TAIL
    ),
    "W2_WATCH_REASON": (
        "## 目标\n"
        "执行任务「{name}」：按用户写下的投资理由持续核对 {symbols} 的逻辑是否仍成立，"
        "盯理由不盯股价。\n"
        "补充说明：{description}\n\n"
        "## 任务内容\n"
        "- 所需数据：财务指标、主营构成、行业对比、新闻与公告、一致预期变化。\n"
        "- 工具/技能：fin-data 财务/F10/公告、研报 EPS、行业估值；新闻检索核对前提是否被证伪。\n"
        "- 执行步骤：\n"
        "  1. 从任务说明拆出 3–5 个可验证前提。\n"
        "  2. 为每条前提标明验证数据与来源。\n"
        "  3. 逐条核对此前假设是否被新数据打破。\n"
        "  4. 只在前提被削弱/加强时详述；否则给运行回执。\n\n"
        + _SECTION_TAIL
    ),
    "W3_CONDITION": (
        "## 目标\n"
        "执行任务「{name}」：当 {symbols} 满足设定技术/量价条件时解读触发背景，"
        "并对照历史类似触发。\n"
        "补充说明：{description}\n\n"
        "## 任务内容\n"
        "- 所需数据：复权行情、技术因子（EMA/RSI/成交量等）、资金流、近期新闻。\n"
        "- 工具/技能：fin-data K 线/技术因子/实时行情/资金流；条件未写明时按说明中的规则判断。\n"
        "- 执行步骤：\n"
        "  1. 解析触发条件（如跌破 EMA21、RSI<30、量超 20 日均量 2 倍）。\n"
        "  2. 读取 fin-data / 调度器提供的行情与技术指标，按规则判断是否触发；禁止手工逐日验算或加总。\n"
        "  3. 若触发：说明本次背景、与历史触发后走势的差异、何种情况下更像假信号。\n"
        "  4. 未触发：一句回执 + 当前指标快照即可。\n\n"
        + _SECTION_TAIL
    ),
    "W4_PORTFOLIO_REVIEW": (
        "## 目标\n"
        "执行任务「{name}」：对自选/给定组合做定期体检，关注集中度、相关性、风格漂移。"
        "标的：{symbols}。\n"
        "补充说明：{description}\n\n"
        "## 任务内容\n"
        "- 所需数据：组合成分行情与市值、行业分类、阶段涨跌、相关性/风格暴露。\n"
        "- 工具/技能：fin-data 行情、行业成分、估值；标的为空时提示需指定组合。\n"
        "- 执行步骤：\n"
        "  1. 列出当前观察池及权重/市值结构（能取到的字段）。\n"
        "  2. 检查行业与个股集中度是否升高。\n"
        "  3. 识别隐性重复暴露（同主线、同因子）。\n"
        "  4. 指出结构变化与今日观察点，不给调仓指令。\n\n"
        + _SECTION_TAIL
    ),
    "W5_INDUSTRY_CHAIN": (
        "## 目标\n"
        "执行任务「{name}」：沿 {symbols} 或任务说明中的产业链跟踪瓶颈、价格传导与关键新闻。\n"
        "补充说明：{description}\n\n"
        "## 任务内容\n"
        "- 所需数据：产业相关个股/商品价格、库存或开工（若可得）、上下游新闻与公告。\n"
        "- 工具/技能：fin-data 行业/题材/新闻/公告；必要时宏观与商品行情。\n"
        "- 执行步骤：\n"
        "  1. 画出/复述链条：上游原料 → 中游制造 → 下游需求。\n"
        "  2. 定位供给最紧、交期最长、最难替代的瓶颈。\n"
        "  3. 扫描瓶颈环节的价格、库存、政策与订单变化。\n"
        "  4. 只在瓶颈或传导路径变化时详述。\n\n"
        + _SECTION_TAIL
    ),
    "W6_SCHEDULED_REPORT": (
        "## 目标\n"
        "执行任务「{name}」：按计划生成解读报告，覆盖 {symbols}（可结合用户自选）。"
        "只说明发生了什么、为何重要、今天观察什么。\n"
        "补充说明：{description}\n\n"
        "## 任务内容\n"
        "- 所需数据：隔夜/盘前或当日行情、新闻、公告、财报/业绩预告、评级与资金流向。\n"
        "- 工具/技能：fin-data 行情、资讯、公告、研报、资金流、财务；按标的市场选 A/港/美接口。\n"
        "- 执行步骤：\n"
        "  1. 列出标的最新价与涨跌。\n"
        "  2. 归纳自上次以来的关键新闻与公告。\n"
        "  3. 点出估值/资金/预期的显著变化。\n"
        "  4. 给出今日观察清单（不是操作清单）。\n\n"
        + _SECTION_TAIL
    ),
    "F1_EPS": (
        "## 目标\n"
        "执行任务「{name}」：跟踪 {symbols} 的机构一致预期 EPS 与预期差变化，"
        "判断盈利预期在往哪个方向走。\n"
        "补充说明：{description}\n\n"
        "## 任务内容\n"
        "- 所需数据：一致预期 EPS（未来 1-3 年年度、预测机构数、最小/均值/最大）、"
        "行业平均、实际业绩 vs 一致预期的预期差。\n"
        "- 工具/技能：fin-data ASPD 一致预期 EPS（同花顺机构一致预期）、财务指标与业绩快报；"
        "缺预期数据的标的写明「未取到」并说明已用哪类数据替代。\n"
        "- 执行步骤：\n"
        "  1. 列出每只标的一致预期 EPS 均值与预测机构数，标注数据日期与来源。\n"
        "  2. 对比最新预期与上次记录/三个月前：上调还是下调、幅度、机构数增减。\n"
        "  3. 若近期有实际业绩披露，用已提供的实际与一致预期数字对照预期差，说明对后续预期的影响。\n"
        "  4. 结合行业平均判断预期处于什么水平；显著偏离的单独标出。\n"
        "  5. 输出每只标的的「预期方向 + 关键数字 + 观察点」。\n\n"
        + _SECTION_TAIL
    ),
    "F1_FUND_PREVIEW": (
        "## 目标\n"
        "执行任务「{name}」：盘前把用户自选场外基金穿透到底层，输出「组合暴露地图 +"
        "隔夜/盘前驱动 + 今日观察点」早报。标的运行时按 user_id 查自选基金，不静态写死。\n"
        "补充说明：{description}\n\n"
        "## 任务内容\n"
        "- 所需数据：快照中的 industry_exposure / stock_exposure / port_est_pct / risks /"
        " funds 档案（昨日披露净值 + 今日预估）。\n"
        "- 工具/技能：以已注入快照为主；快照缺少的字段再用只读工具补取。禁止编造持仓/涨跌。\n"
        "- 执行步骤：\n"
        "  1. 用一句话概括组合今日暴露与预估方向。\n"
        "  2. 按行业维度写「驱动 + 涉及基金」；按穿透权重大小排个股。\n"
        "  3. 风险点只列有据可查的（高集中度、QDII 时差、持仓披露滞后），不得臆造事件。\n"
        "  4. 给出今日观察清单（非操作清单）；标注场外 T+1：昨日净值 + 今日预估。\n\n"
        + _SECTION_TAIL
    ),
    "F2_EST_ALERT": (
        "## 目标\n"
        "执行任务「{name}」：当自选基金组合或单只估算触及阈值时，生成短播报。"
        "命中判定已由脚本完成，这里只把数字说成人话。\n"
        "补充说明：{description}\n\n"
        "## 任务内容\n"
        "- 所需数据：快照 triggers / port_est_pct / port_threshold / fund_threshold /"
        " weight_mode / disclaimer。\n"
        "- 工具/技能：只基于快照，禁止改写阈值或补造未触发基金。\n"
        "- 执行步骤：\n"
        "  1. 开头写【自选基金估算预警】时刻 + 组合估算涨跌（等权 N 只）。\n"
        "  2. 只列触发项：基金名、代码、估算%、所超阈值；区分涨幅/跌幅。\n"
        "  3. 关键数字前置，避免摘要截断；不列未触发基金。\n"
        "  4. 结尾必须保留免责声明：净值估算仅供参考，不构成投资建议。\n\n"
        + _SECTION_TAIL
    ),
    "F3_LOOKTHROUGH": (
        "## 目标\n"
        "执行任务「{name}」：对自选基金做穿透体检——集中度、个股重叠/共持、行业暴露、"
        "风格漂移、风险清单。低频深度报告，不是盘前早报。\n"
        "补充说明：{description}\n\n"
        "## 任务内容\n"
        "- 所需数据：concentration / port_hhi / cr5 / overlap_matrix / shared_stocks /"
        " style_drift / funds 档案。\n"
        "- 工具/技能：只基于快照；无 portfolio 时按前十大并提示覆盖率。\n"
        "- 执行步骤：\n"
        "  1. 先给结论：组合是否变相重仓同一批股票。\n"
        "  2. 集中度（top10 / HHI / CR5）与重叠矩阵用表格，数字可追溯。\n"
        "  3. 风格漂移只在可判定时下结论，否则写「无法判定」。\n"
        "  4. 风险清单按等级排序，每条给出涉及基金/标的/数值，禁止泛泛而谈。\n\n"
        + _SECTION_TAIL
    ),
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
    symbols: Optional[List[str]] = None,
    template: Optional[str] = None,
) -> str:
    """填充四段式模板。template 若给则用之，否则按 task_type 取 AGENT_PROMPTS。"""
    explicit_template = bool((template or "").strip())
    raw = (template or "").strip() or AGENT_PROMPTS.get(task_type) or AGENT_PROMPTS["W6_SCHEDULED_REPORT"]
    if explicit_template:
        # 新 API 使用前端尖括号模板；内置模板执行时继续使用后端四段式 prompt。
        from .templates import is_frontend_default_prompt

        if is_frontend_default_prompt(task_type, raw):
            raw = AGENT_PROMPTS.get(task_type) or raw
    symbols_text = "、".join(s for s in (symbols or []) if s) or "（未指定标的）"
    return (
        raw.replace("{name}", name.strip() or "未命名任务")
        .replace("{description}", (description or "").strip() or "（无补充说明）")
        .replace("{symbols}", symbols_text)
    )


class AutomationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    task_type: TaskType
    schedule_type: ScheduleType
    schedule_value: str = Field(min_length=1, max_length=256)
    symbols: List[str] = Field(default_factory=list, max_length=200)
    enabled: StrictBool = True
    status: Optional[TaskStatus] = None
    proposal: Optional[dict] = None
    clarification: Optional[list] = None
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    prompt: Optional[str] = ""
    notify_channel: Optional[str] = None
    template_id: Optional[str] = Field(default=None, max_length=64)


class AutomationPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    description: Optional[str] = Field(default=None, max_length=2000)
    task_type: Optional[TaskType] = None
    schedule_type: Optional[ScheduleType] = None
    schedule_value: Optional[str] = Field(default=None, min_length=1, max_length=256)
    symbols: Optional[List[str]] = Field(default=None, max_length=200)
    enabled: Optional[StrictBool] = None
    timezone: Optional[str] = Field(default=None, max_length=64)
    prompt: Optional[str] = None
    notify_channel: Optional[str] = None
    status: Optional[TaskStatus] = None


class GenerateBody(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    task_type: Optional[TaskType] = None
    symbols: Optional[List[str]] = Field(default=None, max_length=200)


class RejectBody(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)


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

    run_id: Optional[int] = None


SUPPLEMENT_QUESTION = "【补充】"
PROMPT_SUPPLEMENT_HEADING = "### 用户确认补充"
CONFIRM_EXECUTED_NOTE = (
    "以上确认已生效，任务已批准执行。后续运行请直接执行并输出分析结论，禁止再次提问或输出提案。"
)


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
    raw_timezone = preferences.get("timezone") if isinstance(preferences, dict) else None
    timezone = str(raw_timezone).strip() if raw_timezone is not None else ""
    if not timezone:
        return _DEFAULT_TIMEZONE
    try:
        ZoneInfo(timezone)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        return _DEFAULT_TIMEZONE
    return timezone


def _parse_pending_choices(raw: Any) -> list:
    parsed = _parse_json(raw, [])
    return parsed if isinstance(parsed, list) else []


def _parse_pending_proposal(raw: Any) -> Optional[dict]:
    parsed = _parse_json(raw, None)
    return parsed if isinstance(parsed, dict) else None


def _proposal_apply_fields(prop: dict) -> dict:
    """校验待采纳提案字段（与 POST /api/automations 同款枚举）。非法抛 422。"""
    if not isinstance(prop, dict):
        raise HTTPException(status_code=422, detail="pending_proposal 非法")
    name = str(prop.get("name") or "").strip()
    task_type = str(prop.get("task_type") or "").strip()
    schedule_type = str(prop.get("schedule_type") or "").strip()
    schedule_value = str(prop.get("schedule_value") or "").strip()
    if (
        not name
        or task_type not in TASK_TYPES
        or schedule_type not in SCHEDULE_TYPES
        or not schedule_value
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
    return {
        "name": name[:128],
        "task_type": task_type,
        "schedule_type": schedule_type,
        "schedule_value": schedule_value[:256],
        "description": description[:2000],
        "symbols": symbols[:200],
        "timezone": timezone[:64],
        "prompt": prompt,
    }


_RUN_API_SELECT = (
    "SELECT r.id, r.task_id, r.status, r.trigger, "
    "r.started_at, r.finished_at, r.output_path, r.output_name, r.error, "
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
            "question": (row["pending_question"] if "pending_question" in keys else None)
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
        "created_at": row["created_at"],
        "pending": pending,
        "confirm_answer": confirm_answer,
        "confirmed_at": confirmed_at,
        "proposal": proposal,
        "proposal_status": proposal_status,
    }


def _row_to_dict(row) -> dict:
    """sqlite Row → API dict（symbols/proposal 反序列化、enabled 转 bool）。"""
    keys = row.keys() if hasattr(row, "keys") else []
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "task_type": row["task_type"],
        "schedule_type": row["schedule_type"],
        "schedule_value": row["schedule_value"],
        "symbols": _parse_json(row["symbols"] if "symbols" in keys else "[]", []),
        "enabled": bool(row["enabled"]),
        "status": row["status"] if "status" in keys else ("active" if row["enabled"] else "draft"),
        "proposal": _parse_json(row["proposal"] if "proposal" in keys else "{}", {}),
        "clarification": _parse_json(row["clarification"] if "clarification" in keys else "[]", []),
        "timezone": row["timezone"] if "timezone" in keys else "Asia/Shanghai",
        "approved_at": row["approved_at"] if "approved_at" in keys else None,
        "rejected_reason": row["rejected_reason"] if "rejected_reason" in keys else "",
        "prompt": (row["prompt"] if "prompt" in keys and row["prompt"] is not None else "") or "",
        "notify_channel": (
            (row["notify_channel"] if "notify_channel" in keys else None) or None
        ),
        "created_at": row["created_at"],
    }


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


def lookup_template_prompt(template_id: Optional[str]) -> Optional[str]:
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


def merge_template_id(proposal: Optional[dict], template_id: Optional[str]) -> dict:
    """把 template_id 写入 proposal JSON，避免加列。"""
    data = dict(proposal or {})
    tid = (template_id or "").strip()
    if tid:
        data["_template_id"] = tid
    return data


def insert_automation(
    user_id: int,
    *,
    name: str,
    description: str,
    task_type: str,
    schedule_type: str,
    schedule_value: str,
    symbols: Optional[List[str]] = None,
    enabled: bool = True,
    status: Optional[str] = None,
    proposal: Optional[dict] = None,
    clarification: Optional[list] = None,
    timezone: str = "Asia/Shanghai",
    prompt: Optional[str] = None,
    notify_channel: Optional[str] = None,
) -> dict:
    """写入一条 automation_task，供 HTTP 创建与 chat 提案落库共用。"""
    if task_type not in TASK_TYPES:
        raise ValueError(f"非法 task_type: {task_type}")
    if schedule_type not in SCHEDULE_TYPES:
        raise ValueError(f"非法 schedule_type: {schedule_type}")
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
    tz = (timezone or "Asia/Shanghai").strip() or "Asia/Shanghai"
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO automation_task "
            "(user_id, name, description, task_type, schedule_type, schedule_value, "
            "symbols, enabled, status, proposal, clarification, timezone, prompt, "
            "notify_channel) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                user_id,
                name.strip(),
                (description or "").strip(),
                task_type,
                schedule_type,
                schedule_value.strip(),
                json.dumps(symbols or [], ensure_ascii=False),
                1 if enabled else 0,
                resolved,
                json.dumps(proposal or {}, ensure_ascii=False),
                json.dumps(clarification or [], ensure_ascii=False),
                tz,
                prompt if prompt is not None else "",
                notify_channel,
            ),
        )
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
    return _row_to_dict(row)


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
        from .automation_runner import _now_local
        from datetime import timedelta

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
    return [{**_row_to_dict(r), "executing": r["id"] in executing_task_ids} for r in rows]


@router.post("", status_code=201)
def create_automation(body: AutomationCreate, user: dict = Depends(get_current_user)):
    """创建自动化任务。立即 201（status=building），prompt 在后台构建。
    body.prompt 仍接受但不必须；不再同步调用 generate。
    pending_approval / draft / rejected / completed 走原同步落库（兼容提案流）。"""
    prompt = body.prompt.strip() if body.prompt else ""
    from .notify import coerce_notify_channel, pick_notify_channel

    picked = pick_notify_channel(body.notify_channel, prompt)
    notify_channel = coerce_notify_channel(picked) if picked else None
    skip_build = body.status in _SKIP_ASYNC_BUILD
    status = body.status if skip_build else "building"
    proposal = merge_template_id(body.proposal, body.template_id)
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
        proposal=proposal,
        clarification=body.clarification,
        timezone=timezone,
        prompt=prompt,
        notify_channel=notify_channel,
    )
    if not skip_build:
        from .build_service import submit_build

        submit_build(created["id"])
    return created


@router.get("/templates")
def list_templates(_user: dict = Depends(get_current_user)):
    """兼容旧自动化模板接口；新模板管理接口见 GET /api/templates。"""
    from .templates import legacy_templates
    from .templates import list_templates as list_persistent_templates

    return {"items": legacy_templates(list_persistent_templates()["items"])}


@router.get("/runs")
def list_runs(
    task_id: Optional[int] = None,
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
    run_id: Optional[int] = Query(default=None),
    output_name: Optional[str] = Query(default=None),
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
                _RUN_API_SELECT
                + "WHERE r.user_id = ? AND r.output_name = ? "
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
            content = _read_output_content(user["id"], row["output_path"], row["output_name"])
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
    return None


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
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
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
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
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
        raw = row["pending_proposal"] if "pending_proposal" in row.keys() else None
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
            conn.execute(
                "UPDATE automation_task SET name = ?, description = ?, task_type = ?, "
                "schedule_type = ?, schedule_value = ?, symbols = ?, timezone = ? "
                "WHERE id = ? AND user_id = ?",
                (
                    fields["name"],
                    fields["description"],
                    fields["task_type"],
                    fields["schedule_type"],
                    fields["schedule_value"],
                    json.dumps(fields["symbols"], ensure_ascii=False),
                    fields["timezone"],
                    int(task["id"]),
                    user["id"],
                ),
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


def _rerun_payload(rerun: bool, rerun_started: bool, skip_reason: Optional[str]):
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
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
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
    body: Optional[FixScriptBody] = None,
    user: dict = Depends(get_current_user),
):
    """按最近一次（或指定 run）预警，用 LLM 只改 task.json 参数/pipeline 引用。"""
    try:
        with get_conn() as conn:
            _get_task_or_404(conn, task_id, user["id"])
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
        return result
    except HTTPException:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.exception("fix-script failed task_id=%s", task_id)
        raise HTTPException(status_code=500, detail=str(exc)[:300]) from exc


@router.post("/generate")
def generate_prompt(body: GenerateBody, user: dict = Depends(get_current_user)):
    """Creator 角色生成详细任务 prompt（四段式）。失败降级本地模板。不落库。"""
    from .automation_creator import generate_task_prompt

    prompt = generate_task_prompt(
        {
            "name": body.name,
            "description": body.description,
            "task_type": body.task_type,
            "symbols": body.symbols or [],
        },
        user_id=int(user["id"]),
    )
    return {"prompt": prompt}


@router.post("/{task_id}/run")
async def run_automation_now(task_id: int, user: dict = Depends(get_current_user)):
    """立即运行（trigger=manual）。已受理返回 202；任务正在运行中返回 409。"""
    from .automation_runner import is_task_running, run_automation_task

    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        _raise_if_not_runnable(row)
    if is_task_running(task_id):
        raise HTTPException(status_code=409, detail="任务正在运行中")

    async def _run_manual() -> None:
        try:
            await asyncio.to_thread(run_automation_task, task_id, "manual")
        except Exception:
            logger.exception("manual automation run failed task_id=%s", task_id)

    asyncio.create_task(_run_manual())
    return JSONResponse(
        status_code=202,
        content={
            "status": "running",
            "message": "任务已开始执行，请稍后查看执行结果",
        },
    )


@router.post("/{task_id}/approve")
def approve_automation(task_id: int, user: dict = Depends(get_current_user)):
    """pending_approval → building + submit_build。响应不等待构建。其它状态 409。"""
    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        current = _task_status(row)
        if current != "pending_approval":
            raise HTTPException(status_code=409, detail="仅待批准任务可以批准")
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
    body: Optional[RejectBody] = None,
    user: dict = Depends(get_current_user),
):
    """pending_approval → rejected；reason 可选。其它状态 409。"""
    reason = (body.reason if body else None) or ""
    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        current = _task_status(row)
        if current != "pending_approval":
            raise HTTPException(status_code=409, detail="仅待批准任务可以拒绝")
        assert_transition(current, "rejected")
        conn.execute(
            "UPDATE automation_task SET status = 'rejected', enabled = 0, "
            "rejected_reason = ? WHERE id = ? AND user_id = ?",
            (reason.strip(), task_id, user["id"]),
        )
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

        if "status" in updates and updates["status"] is not None:
            assert_transition(current_status, str(updates["status"]))

        if "enabled" in updates and current_status in ("active", "paused"):
            next_status = "active" if updates["enabled"] else "paused"
            if current_status != next_status:
                assert_transition(current_status, next_status)
            updates["status"] = next_status

        set_sql, values = [], []
        for key, val in updates.items():
            set_sql.append(f"{key} = ?")
            if key in ("symbols", "proposal", "clarification"):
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
    return _row_to_dict(row)


@router.delete("/{task_id}", status_code=204)
def delete_automation(task_id: int, user: dict = Depends(get_current_user)):
    """删除（仅本人）。不存在/非本人返回 404；building 返回 409。"""
    with get_conn() as conn:
        row = _get_task_or_404(conn, task_id, user["id"])
        _raise_if_building(row)
        conn.execute("DELETE FROM automation_task WHERE id = ?", (task_id,))
    return None
