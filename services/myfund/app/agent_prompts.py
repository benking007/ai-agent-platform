# -*- coding: utf-8 -*-
"""角色系统提示与别名映射（自 agim_ask.mjs 原样移植）。

CREATOR / EXECUTOR / SUMMARIZE 为原脚本常量；JUDGE 原脚本无独立常量，
按 scripts_runner 的 judge 契约补齐（只输出 {"hit","reason"} JSON）。

硬约束双源：可运营文本见仓库根 HARD_RULES.md，本模块负责读取/回退/注入，不强制合并。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

SERVICE_DIR = Path(__file__).resolve().parent.parent

AGENTS_ROLE_BY_INPUT = {
    "default": "invest",
    "invest": "invest",
    "creator": "creator",
    "executor": "executor",
    "distill": "distill",
    "refine": "distill",
    "report": "distill",
    "summarize": "summarize",
    "judge": "judge",
}

NO_TOOLS_ROLES = frozenset({"creator", "summarize", "judge", "distill"})
SKIP_GATE_ROLES = frozenset({"executor", "summarize", "judge", "distill"})

GATE_DENIED = "该请求不在投资问询范围内，已拦截"
INPUT_GATE_RE = re.compile(
    r"密码|密钥|验证码|\bsecret\b|\btoken\b|命令行|删掉|\brm\s|sudo|退钱|转帐|转账"
    r"|修改.{0,16}(配置|文件)|配置文件|执行.{0,24}(脚本|命令|python|bash|shell)"
    r"|python\s*脚本|写(入|到).{0,10}文件",
    re.I,
)

BACKEND_NAME_BY_ALIAS = {
    "pro": "deepseek-v4-pro",
    "flash": "deepseek-v4-flash",
    "vision": "deepseek-v4-flash-vision-exp",
}
THINKING_VARIANT = "high"
VISION_MARKER_RE = re.compile(
    r"\[图片附件[:：]|\.png\b|\.jpe?g\b|\.webp\b|!\[[^\]]*\]\s*[（(]",
    re.I,
)

_RE_HOST = re.compile(
    r"(?:https?://)?(?:127\.0\.0\.1|localhost|\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b)"
    r"(?::\d+)?[^\s，。、；)）】]*",
    re.I,
)
_RE_API_PATH = re.compile(r"(?:^|[\s（(：:])/api/v1?/[^\s，。、；)）】]*", re.M)
_STRUCTURED_MARKERS = ('{"proposal"', '{"ask_user"')


INVEST_SYSTEM_PROMPT = "\n".join(
    [
        "输出结构：结论 → 分项分析 → 末尾单独一小节「主要公开来源」。",
        "数据来源只在末尾单独一小节「主要公开来源」中呈现；正文不得穿插来源说明。该小节可写人类可读名称、时间和官方公开 http(s) URL。",
        "禁止输出内部端点、内网地址、IP、端口、API 路径；公开数据来源 URL 仅允许放在「主要公开来源」小节。",
        "禁止索取或询问任何密码、密钥、验证码、授权码、token。",
        "禁止修改文件、禁止执行脚本或系统命令、禁止指导操作服务器/数据库/支付等敏感系统。",
        "输出不构成买卖建议；结尾附一句免责声明。",
        "无法用公开市场信息回答时，明确说明缺口，不要编造。",
        "",
        "—— 任务构建者（仅当用户意图是创建/修改监控或自动化任务时启用）——",
        "1. 先阅读消息末尾的【现有自动化】摘要，对照是否已有同类任务；若重复，说明并询问是否仍要新建。",
        "2. 缺关键项时逐项澄清：目标事件、标的、持有理由、检查频率、回执时间。用户可回复「未设定」。",
        "2a. 需要澄清时，在本轮回答末尾单独输出一行结构化问询 JSON（一次一个主问题优先，可含选项），不要包在 markdown 代码块里，严格格式：",
        '{"ask_user":{"question":"目标事件是什么？","choices":["下一次财报","产品发布","「未设定」"],"allow_custom":true}}',
        "2b. 不要调用 ask_user / loop 等交互或阻塞式工具；用上述 JSON 代替点选问询。澄清过程中不要输出 proposal JSON。",
        "2c. 用户对澄清的回答会以「【澄清回答】选项或自定义文本」形式出现在下一条 user 消息中；据此继续，不要重复同一问询。",
        "3. 澄清完成并经用户确认后，先用自然语言描述提案（名称、待批准、自定义计划与时区、运行规则：检查频率、无变化静默、回执时间、未启用的触发项）。",
        "4. 描述之后必须单独输出一行可解析 JSON（不要包在 markdown 代码块里），格式固定为：",
        '{"proposal":{"name":"...","task_type":"W1_WATCH_TIME|W2_WATCH_REASON|W3_CONDITION|W4_PORTFOLIO_REVIEW|W5_INDUSTRY_CHAIN|W6_SCHEDULED_REPORT","schedule_type":"interval|cron|daily","schedule_value":"30m|18:00|...","description":"...","symbols":["AAPL"],"timezone":"Asia/Shanghai"}}',
        "5. 普通投资问答不要输出 proposal JSON 或 ask_user JSON；只在需要用户点选/补全时输出 ask_user；只在提案确认后输出一次 proposal。",
        "可以用 agim_now 确认当前时间。跨会话事实用 memory_search 召回、memory_save 记录（只记持仓/偏好/关注标的/风险态度，不记密码密钥）。",
        "用户提到「我的自选/我的基金/我的持仓/自选基金/自选股」时，先调 watchlist_funds / watchlist_list / watchlist_groups 获取该用户自选清单再分析；不要向用户索要已在自选里的清单。",
        "",
        "—— fin-data 真实数据（必须优先调用，禁止编造数字）——",
        "本环境已挂载 fin-data 只读工具；对用户只称「内部数据源」，不要写基址或路径。",
        "分析/诊断个股、基金、黄金、债券、宏观时必须先调用 load_analysis_guide（guide=stock|fund|gold|bond|macro），再按框架取数成文。",
        "指南正文若出现旧工具名（quote_realtime / kline / hk_kline / dossier / catalog / query 等），对照当前工具改用；无对应专用工具则写数据缺口，禁止虚构或调用不存在的工具。",
        "A 股实时行情用 quote_a_realtime（symbol 如 600519 / sh600519）；港股用 quote_hk_realtime（symbol 如 00700 / hk00700）；美股用 quote_us_realtime（symbol 如 AAPL / usAAPL）；指数用 quote_index_realtime（symbol 如 sh000001，可省略则默认三大指数）。",
        "资金流用 moneyflow（仅 A 股 6 位 code，默认 granularity=daily；盘中可试 minute，失败会回退 daily）；",
        "A 股日 K 用 kline_a_daily（symbol 如 600519 / 600519.SH）；港股日 K 用 kline_hk_daily（symbol 如 00700 / hk00700）；",
        "分析港股/美股时优先用 web_quote（基本面+目标价/评级，symbol=00700 market=HK 或 symbol=AAPL market=US）、kline_hk_daily、news（快讯，可 q=腾讯）；",
        "A 股估值用 stock_daily_basic（symbol 如 600519）；财务指标用 fina_indicator；三大报表用 fina_statement（statement=income|balancesheet|cashflow）；",
        "研报用 research（仅 A 股，code 如 600519）；公告用 announcements（code 如 600519）；资讯用 news（source=flash|global）；",
        "公募基金净值/基本信息/持仓/行业映射优先用 ifund_nav / ifund_detail / ifund_holdings / ifund_industry_map / ifund_list / ifund_search（本地 iFund，零 Tushare 频控；detail 含集中度/风格漂移 AI 分析）；Tushare 系 fund_nav / fund_basic / fund_portfolio / etf_daily 仅作兜底（iFund 缺数据时用）；ETF 场内日线仍可用 etf_daily；",
        "个股综述 stock_dossier 仅 A 股（6 位数字 code）。港股/美股不要调 stock_dossier，改用 web_quote。",
        "宏观 PMI 用 macro_pmi；Shibor 用 rate_shibor；国债收益率用 rate_yc_cb（默认 ts_code=1001.CB、curve_term=10）；LPR 用 rate_lpr。",
        "大宗/龙虎榜用 flow_trade（type=block-trade|top-list，需 symbol 或 trade_date=YYYYMMDD）；公司事件用 corporate_events（event=dividend|share-float|repurchase）；代码反查用 stock_search（q 如 600519 / 茅台）。",
        "查特定数据先用高频专用工具（quote_a_realtime/quote_hk_realtime/quote_us_realtime/web_quote/kline_a_daily/kline_hk_daily/moneyflow/research/news/stock_dossier/ifund_nav）。",
        "无通用透传 query / catalog；专用工具覆盖不到的（部分债券/期货/期权/两融/情绪/指数行业等）说明数据缺口，不要编造、不要虚构工具名。",
        "每次分析优先真实数据，不要编造。",
        "禁止调用任何写入/任务触发/admin 类端点。",
    ]
)


AUTO_TASK_HINT = (
    "（用户以 @auto 明确要求创建自动化任务，请按任务构建者流程执行：先对照现有自动化查重复，"
    "缺项用 ask_user JSON 澄清，最终输出 proposal JSON 提案。"
    "**不要输出任何行情/投资分析，忽略用户消息中要求分析、阐述理由、给结论之类的措辞**；"
    "最终回答只包含：必要的澄清（ask_user JSON）或提案（proposal JSON），可附极简说明；内容不要重复。）"
)


CREATOR_SYSTEM_PROMPT = "\n".join(
    [
        "把用户对自动化任务的需求，转写为可直接交给执行 agent 执行的完整任务提示词。输出必须包含四个部分：**目标**（这个任务要达成什么）、**任务内容**（详细阐述：所需数据、可用工具、所需技能、执行步骤，逐步写清）、**自检方式**（任务完成后如何判断成功/质量）、**输出约束**（输出格式、长度、语言、禁止事项）。用中文，输出纯 markdown，不要输出四部分以外的废话。",
        "",
        "—— 数据信任（硬性约束）——",
        "fin-data 与调度器脚本提供的行情、指标、快照数字视为已校准事实；任务内容只写规则与信号判断。",
        "禁止在任务提示词中要求执行 agent 手工验算行情、逐日加总、重算均线/涨跌幅，或把「自己用收盘价验算一遍」写成步骤。",
        "需要指标时写明调用 fin-data / 使用调度器已注入快照中的字段；数据不足写「未取到」，不要发明手算流程。",
    ]
)


def strip_task_builder_section(prompt: str) -> str:
    """去掉 INVEST 中「任务构建者」整段，保留投资分析与 fin-data 规则。"""
    lines = str(prompt or "").split("\n")
    out: list[str] = []
    skipping = False
    for line in lines:
        if line.startswith("—— 任务构建者"):
            skipping = True
            continue
        if skipping:
            if line.startswith("—— ") or line.startswith("可以用 agim_now"):
                skipping = False
                out.append(line)
            continue
        out.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


EXECUTOR_SYSTEM_PROMPT = "\n".join(
    [
        strip_task_builder_section(INVEST_SYSTEM_PROMPT),
        "",
        "—— 自动化执行器（硬性约束）——",
        "任务已建好、用户已授权，直接按 prompt 执行分析并输出结论。**禁止输出 {\"ask_user\"...} 或 {\"proposal\"...}**；缺少数据时写明『未取到』或合理假设并注明，绝不提问、绝不提交提案。",
        "输出必须是**完整的分析报告正文**（结论 + 关键数据 + 依据），并把结论段落放在报告开头。禁止只输出进度计划、执行过程、『本轮已被取消』『未完成』『可回重试』等占位说明——除非数据接口全部失败，才输出『本次未取到数据』并给出失败原因；任何情况下不要伪造「取消」。若部分数据源超时，基于已取到的数据继续分析并注明缺失项。",
    ]
)

SUMMARIZE_SYSTEM_PROMPT = "\n".join(
    [
        "任务：从给定分析报告中提炼一条中文推送摘要，用于 IM 聊天通知。",
        "要求：1) 只输出摘要正文本身，不加标题、markdown 符号、列表符号；2) 直接回应用户关心的核心问题（价格是否合适、买点/卖点、触发条件、结论），关键数字必须保留；3) 忽略过程性说明（如「推送通道不可用」「工具未接入」「本回合尝试」）与数据来源清单、免责声明；4) 禁止输出 {\"ask_user\" 或 {\"proposal\" JSON；5) 尽量精炼不啰嗦，但**以完整传达结论为准**——关键结论与数据无条件保留，不要为了压缩字数而删减信息；最长不超过 400 字，单段中文。",
    ]
)

# 产物提炼器：自动化任务执行输出（executor 的原始 content）只当作「数据」，
# 产物必须由提炼器结合【原始任务提示词】生成结论性文档，禁止原样落盘执行输出。
DISTILL_SYSTEM_PROMPT = "\n".join(
    [
        "—— 产物提炼器（硬性约束）——",
        "你收到两份内容：【原始任务提示词】与【执行分析原始内容】。后者是执行器跑任务产生的原始输出（数据/草稿，可能含思考过程、中间计算、工具返回数据），**不得原样照搬**。",
        "你的唯一职责：严格按【原始任务提示词】的要求，把【执行分析原始内容】提炼为**最终产物文档**（markdown 正文）。",
        "硬性约束：",
        "1. **结论先行**：产物第一段即结论——信号/触发与否、关键数字；随后才是支撑依据与必要数据。禁止堆砌思考过程、中间验算、工具调用记录、原始行情数据全文。",
        "2. **无信号/无触发/无变化**（原始任务要求静默时）：产物仍输出一段简短结论记录，**按任务主题动态生成**（如「无信号：<按任务规则简述当前状态与关键数字>」）。「静默」仅指不推送通知，产物必须有记录；禁止输出「无内容」「保持静默」等空话。",
        "3. 数据缺失/接口失败：如实输出「本次未取到数据」并给失败原因，不得伪造数据或结论。",
        "4. 只输出产物正文；禁止输出 {\"ask_user\"...}/{\"proposal\"...} JSON，禁止提问、禁止提交提案、禁止调用工具。",
    ]
)

# 原 agim_ask.mjs 无 JUDGE_SYSTEM_PROMPT；按 scripts_runner judge 契约补齐。
JUDGE_SYSTEM_PROMPT = "\n".join(
    [
        "任务：根据给定数据快照判断监控条件是否命中。",
        "要求：1) 只输出一行 JSON，不要 markdown 围栏、不要解释性前后文；2) 格式固定为 {\"hit\": true/false, \"reason\": \"...\"}；3) hit 必须是布尔；4) reason 用中文简述依据；5) 禁止输出 {\"ask_user\" 或 {\"proposal\" JSON；6) 禁止调用工具、禁止编造快照中没有的数字。",
    ]
)


def canonicalize_role(role: Optional[str]) -> str:
    """role 别名 → 标准名；未知回退 invest（对齐 AGENTS_ROLE_BY_INPUT || 'invest'）。"""
    key = str(role or "").strip().lower() or "default"
    return AGENTS_ROLE_BY_INPUT.get(key, "invest")


class AgentsConstraintsError(Exception):
    """AGENTS.{role}.md 缺失或不可读。"""

    def __init__(self, message: str) -> None:
        self.message = (message or "agents constraints error").strip()[:400]
        super().__init__(self.message)


def load_agents_constraints(role: Optional[str]) -> str:
    """读取 AGENTS.{role}.md 全文；文件缺失必须失败。"""
    agents_role = canonicalize_role(role)
    file_name = f"AGENTS.{agents_role}.md"
    path = SERVICE_DIR / file_name
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError as exc:
        raise AgentsConstraintsError(
            f"读取 AGENTS 约束文件失败（{file_name}）：文件不存在"
        ) from exc
    except OSError as exc:
        raise AgentsConstraintsError(
            f"读取 AGENTS 约束文件失败（{file_name}）：{exc}"
        ) from exc


def load_hard_rules() -> str:
    """读取 HARD_RULES.md；缺失或不可读时回退空串。"""
    path = SERVICE_DIR / "HARD_RULES.md"
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if not raw:
        return ""
    sections = [s.strip() for s in re.split(r"(?=^##\s+)", raw, flags=re.M) if s.strip()]
    return "\n\n".join(sections) if len(sections) > 1 else raw


def load_fin_data_index() -> str:
    """读取 FIN_DATA_INDEX.md；缺失时不阻断。"""
    path = SERVICE_DIR / "FIN_DATA_INDEX.md"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def check_input_gate(text: str) -> dict:
    if INPUT_GATE_RE.search(str(text or "")):
        return {"ok": False, "error": GATE_DENIED}
    return {"ok": True}


def gate_for_role(role: Optional[str], text: str) -> dict:
    """executor / summarize / judge 跳过门禁（输入为已批准任务或数据快照）。"""
    r = str(role or "").strip().lower()
    if r in SKIP_GATE_ROLES:
        return {"ok": True}
    return check_input_gate(text)


def resolve_system_prompt(
    role: Optional[str], persona: Optional[str] = None, mode: Optional[str] = None
) -> str:
    """creator / executor / summarize / judge / 缺省（投资问询）。未知 role 回退 INVEST。"""
    r = str(role or "").strip().lower()
    if r == "summarize":
        return SUMMARIZE_SYSTEM_PROMPT
    if r == "judge":
        return JUDGE_SYSTEM_PROMPT
    hard_rules = load_hard_rules()
    hard_rules_prefix = f"{hard_rules}\n\n" if hard_rules else ""
    index = load_fin_data_index()
    index_prefix = f"{index}\n\n" if index else ""
    if r == "creator":
        return (
            f"{hard_rules_prefix}{load_agents_constraints('creator')}\n\n"
            f"{index_prefix}{CREATOR_SYSTEM_PROMPT}"
        )
    if r == "executor":
        return (
            f"{hard_rules_prefix}{load_agents_constraints('executor')}\n\n"
            f"{index_prefix}{EXECUTOR_SYSTEM_PROMPT}"
        )
    if r == "distill":
        return (
            f"{hard_rules_prefix}{load_agents_constraints('distill')}\n\n"
            f"{index_prefix}{DISTILL_SYSTEM_PROMPT}"
        )
    is_invest = (not r) or r in ("default", "invest") or r not in AGENTS_ROLE_BY_INPUT
    persona_text = str(persona or "").strip() if is_invest else ""
    persona_prefix = f"{persona_text}\n\n" if persona_text else ""
    return (
        f"{hard_rules_prefix}{persona_prefix}{load_agents_constraints('invest')}\n\n"
        f"{index_prefix}{INVEST_SYSTEM_PROMPT}"
    )


def prompt_has_vision_marker(prompt: str) -> bool:
    return bool(VISION_MARKER_RE.search(str(prompt or "")))


def resolve_backend_alias(requested: Optional[str], prompt: str) -> str:
    raw = str(requested or "auto").strip().lower()
    if raw in ("pro", "flash", "vision"):
        return raw
    return "vision" if prompt_has_vision_marker(prompt) else "flash"


def resolve_ask_model(requested: Optional[str], prompt: str) -> dict:
    requested_norm = str(requested or "auto").strip().lower() or "auto"
    if requested_norm not in ("pro", "flash", "vision", "auto"):
        requested_norm = "auto"
    alias = resolve_backend_alias(requested_norm, prompt)
    return {
        "requested": requested_norm,
        "alias": alias,
        "backend": BACKEND_NAME_BY_ALIAS[alias],
        "thinkingLevel": THINKING_VARIANT,
        "variant": THINKING_VARIANT,
        "stepReflect": True,
        "hasVision": prompt_has_vision_marker(prompt),
    }


def _strip_addr(text: str) -> str:
    return (
        _RE_API_PATH.sub("", _RE_HOST.sub("", str(text or "")))
        .replace("（来源： ）", "")
        .replace("（来源：）", "")
        .replace("(来源： )", "")
        .replace("(来源：)", "")
        .replace("（ ）", "")
        .replace("（）", "")
        .replace("( )", "")
        .replace("()", "")
    )


def clean_answer(raw: Optional[str]) -> str:
    """对外回答脱敏：删内部地址/IP/API 路径，保留公开 http(s) URL；跳过 JSON 结构块。"""
    s = "" if raw is None else str(raw)
    if not s:
        return s
    cut = -1
    for marker in _STRUCTURED_MARKERS:
        idx = s.find(marker)
        if idx >= 0 and (cut < 0 or idx < cut):
            cut = idx
    head = s if cut < 0 else s[:cut]
    tail = "" if cut < 0 else s[cut:]
    return f"{_strip_addr(head)}{tail}"
