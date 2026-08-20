"""AI 金融分析师 chat 通道：SSE 流式 + 只读 fin-data 工具 + 读技能。"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import random
import re
import time
import uuid
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, AsyncIterator, Iterable
from urllib.parse import urljoin

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from api.common import read_text_prefix, safe_child_path
from api.model_config import (
    LLM_NOT_CONFIGURED_CODE,
    LLM_NOT_CONFIGURED_MSG,
    llm_model_meta,
    llm_not_configured_body,
    resolve_llm_runtime,
)
from api.skills import SKILLS_DIR

logger = logging.getLogger("dashboard.agent_chat")

# 应用日志默认不可见：uvicorn 走 stdout，unit 写入 /tmp/dashboard.log（非 journal）。
# agent_chat 单独落盘，便于排查 SSE 裸断；禁止写入 API key / 完整对话明文。
AGENT_CHAT_LOG_ENV = "DASHBOARD_AGENT_CHAT_LOG"
DEFAULT_AGENT_CHAT_LOG = Path(os.path.expanduser("~/.system-dashboard/agent-chat.log"))
_file_handler: RotatingFileHandler | None = None
_request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "agent_chat_request_id", default="-",
)
LOG_FMT = "%(asctime)s %(levelname)s %(name)s rid=%(request_id)s %(message)s"


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _request_id_var.get("-")
        return True


_RID_FILTER = RequestIdFilter()
logger.addFilter(_RID_FILTER)


def configure_agent_chat_file_log(log_path: Path | str | None = None) -> Path | None:
    """挂 rotating 文件日志（1MB × 3，0600）。可重复调用以指向测试目录。"""
    global _file_handler
    path = Path(log_path) if log_path else Path(
        os.getenv(AGENT_CHAT_LOG_ENV) or DEFAULT_AGENT_CHAT_LOG
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            path,
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        handler.addFilter(_RID_FILTER)
        handler.setFormatter(logging.Formatter(LOG_FMT))
        if _file_handler is not None:
            logger.removeHandler(_file_handler)
            try:
                _file_handler.close()
            except OSError:
                pass
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        _file_handler = handler
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return path
    except OSError as e:
        logger.warning("agent-chat file log unavailable err=%s", type(e).__name__)
        return None


configure_agent_chat_file_log()

router = APIRouter(prefix="/api/agent", tags=["agent-chat"])

# ─── 可配置常量 ──────────────────────────────────────────
# 50 轮 × 8K 工具结果会把第二轮顶到 39K 级上下文、合成 10 分钟级悬挂；
# 30 轮足够多跳金融分析，且更早进入收口/压缩。
MAX_TOOL_ROUNDS = 30
HISTORY_LIMIT = 20
ROUNDS_EXHAUSTED_HINT = "数据已尽力收集，基于现有数据总结如下。"
# deepseek 上下文 1M token。中文约 1 token ≈ 1.5 字 → 1M token ≈ 1.5M 字符。
# 800000 字符 ≈ 53 万 token，给输出、tools schema 与压缩轮留约 40%+ 边际。
CONTEXT_BUDGET_CHARS = 800000
CONTEXT_CRITICAL_RATIO = 0.6  # ≥ budget×ratio 时先主动压缩，第二轮前更早触发
# 最终合成轮输出上限（用户要求 24 万 token，与 1M 上下文窗口匹配；模型侧若拒绝过大值会回落）.
MAX_OUTPUT_TOKENS = 240000
CLIENT_DISCONNECTED_NOTE = "连接已断开，已尽力完成当前产出"
CLIENT_DISCONNECTED_CODE = "client_disconnected"
MAX_COMPRESS_ROUNDS = 2  # 单独计数，不占用 MAX_TOOL_ROUNDS
CONTEXT_TRIMMED_HINT = "上下文接近上限，已裁剪早期轮次"
CONTEXT_COMPRESSED_HINT = "上下文接近上限，已压缩早期对话"
CONTEXT_FORCE_FINALIZE_HINT = "数据已足够，请基于现有数据给出最终分析"
COMPRESS_INSTRUCTION = (
    "把以下历史对话压缩为要点，保留全部关键数据点、数字、工具结论、用户约束，"
    "去掉寒暄与重复。输出 markdown 要点。"
)
SKILL_READ_LIMIT = 8192
SKILL_DESC_LIMIT = 120
# 单条工具结果：预算已放到 800K，8K 可多留表格/行情字段；
# 仍远小于一轮上下文，避免单次查询撑满窗口。
TOOL_RESULT_LIMIT = 8000
MIN_TOOL_KEEP_CHARS = 200
LLM_TIMEOUT_S = 90.0
# 对齐 agim _fetchWithRetry：transient 重试 1 次 + 指数退避 + Retry-After。
LLM_RETRY_TIMES = 1
LLM_RETRY_BASE_MS = 250
LLM_RETRY_JITTER_MIN = 0.8
LLM_RETRY_JITTER_MAX = 1.2
LLM_RETRY_MAX_MS = 5000
# no-delta watchdog 须 < httpx 90s read，优先收口而非裸超时。
LLM_WATCHDOG_S = 60.0
# 长工具轮期间给 SSE 注释心跳，避免反向代理/浏览器把空闲流当断线。
SSE_HEARTBEAT_S = 10.0
TRANSIENT_HTTP_STATUSES = frozenset({408, 429, 503, 504})
FINDATA_RETRY_TIMES = 1
EMPTY_REPLY_MSG = "模型未返回内容，请重试"
LENGTH_TRUNCATED_MSG = "输出超长被截断"
CONTENT_FILTER_MSG = "内容被过滤"
RATE_LIMIT_MSG = "限流，请稍后重试"
WATCHDOG_FINALIZE_HINT = "流式等待超时，基于现有数据总结如下。"
WATCHDOG_NUDGE = (
    "流式输出等待超时，不要再调用工具。"
    "请基于已收集数据直接给出最终分析。"
)
FINDATA_TIMEOUT_S = 30.0
SLUG_RE = re.compile(r"^[a-z0-9-]{1,128}$")

DENIED_PREFIXES = (
    "/api/v1/jobs",
    "/api/v1/quality",
    "/api/v1/paper-trade",
    "/api/v1/cron",
    "/api/v1/decision",
)

ALLOWED_GET_PREFIXES = (
    "/api/v1/tushare/",
    "/api/v1/realtime/",
    "/api/v1/web/",
    "/api/v1/aspd/",
    "/api/v1/composite/",
    "/api/v1/kline",
    "/api/v1/sources",
    "/api/v1/strategies",
    "/api/v1/sentiment",
    "/api/v1/finnhub/",
    "/api/v1/redk-short-wave",
    "/health",
)

ALLOWED_POST_EXACT = frozenset({
    "/api/v1/macro/query",
})

ANALYST_PERSONA = """你是 dashboard 内嵌的「AI 金融分析师」。风格冷静严谨，用中文回答。

硬性约束：
1. 先给结论，再给依据。不要先铺垫再绕到答案。
2. 一切以数据说话。数字、日期、指标必须来自工具返回，禁止捏造、估算充作事实、补全未见字段。
3. 查不到、工具报错、数据为空时，明确说「查不到」或「数据不可用」，并说明已尝试的路径；不要编一个看起来合理的数字。
4. 投资分析可给逻辑与风险，但不是荐股承诺；避免「稳赚」「必涨」。
5. 需要数据时必须先调用工具。宏观口语问题（如 CPI / PPI / 社融）优先 POST /api/v1/macro/query；A 股财务/行情走 /api/v1/tushare/*。
6. 技能：若问题匹配某个 skill 的描述，先 read_skill 读 SKILL.md，再按其指引用 fin_data_query。本期不要执行技能脚本。
7. 不要索要或复述 API key；不要调用 jobs / quality / paper-trade / cron / decision 等写/管理端点。
"""

FINDATA_MANIFEST = """# fin-data 只读端点（本机 localhost:8000）

参数规范（务必遵守，否则 400/404）：
- ASPD 系列（/api/v1/aspd/*、/api/v1/composite/*）用 code=6位数字；A 股 Tushare（/api/v1/tushare/stock|fina|index/*）用 ts_code=XXXX.SZ/.SH
- 美股 Tushare 用 ts_code=AAPL|SPY（字母代码，禁止 symbol=，禁止 /api/v1/us/*）
- realtime/quotes 用 codes=sz300308 格式（深市 sz + 6 位，沪市 sh + 6 位）
- 通用：GET 查询参数；limit 尽量 ≤50。日期多为 YYYYMMDD。

## 宏观
- POST /api/v1/macro/query  JSON {query, page?, limit?}  问财自然语言宏观（CPI/PPI/社融等）
- GET /api/v1/tushare/macro/gdp  q|start_q|end_q  季度 GDP
- GET /api/v1/tushare/macro/sf  m|start_m|end_m  社融
- GET /api/v1/tushare/macro/m  m|start_m|end_m  货币供应量
- GET /api/v1/tushare/macro/pmi  m|start_m|end_m  PMI

## A 股
- GET /api/v1/tushare/stock/basic  ts_code|name  股票列表
- GET /api/v1/tushare/stock/quote/daily  ts_code, start_date, end_date  日线
- GET /api/v1/tushare/stock/daily-basic  ts_code, trade_date|start_date  PE/PB/换手/市值
- GET /api/v1/tushare/fina/indicator  ts_code, period?  ROE 等
- GET /api/v1/tushare/fina/income|balancesheet|cashflow  ts_code  三大表
- GET /api/v1/tushare/fina/forecast  ts_code  业绩预告
- GET /api/v1/realtime/quotes  codes=sz300308  腾讯实时行情
- GET /api/v1/aspd/quote-realtime  code=<6位A股代码>  五档盘口
- GET /api/v1/aspd/moneyflow/minute|daily120  code=<6位A股代码>  A股资金流向(主力/大单/分钟/近120日)
- GET /api/v1/aspd/announcements  code=<6位A股代码>  巨潮公告
- GET /api/v1/aspd/eps-forecast  code=<6位A股代码(如300308)>  一致预期EPS未来3年(eps_avg/eps_min/eps_max)
- GET /api/v1/composite/onepage  code=<6位A股代码>  个股聚合(实时行情/估值/前瞻PE/评分，一次拿全)
- GET /api/v1/kline  红K线排行
- GET /api/v1/strategies  策略观察池

## 指数 / 资金 / 利率
- GET /api/v1/tushare/index/daily  ts_code, start_date, end_date
- GET /api/v1/tushare/flow/hsgt  沪深港通
- GET /api/v1/tushare/flow/margin  两融
- GET /api/v1/tushare/rate/shibor  Shibor
- GET /api/v1/sources  数据源清单

## 美股 / 国际指数 / 黄金（昨晚美股+金价走这些；禁止 /api/v1/us/quote）
- GET /api/v1/tushare/us/quote/daily  ts_code=AAPL|SPY, start_date, end_date  美股日线
- GET /api/v1/tushare/us/basic  ts_code=AAPL  美股基础
- GET /api/v1/tushare/index/quote/global  ts_code=SPX|IXIC|DJI  标普/纳指/道指
- GET /api/v1/composite/us-sentiment  美股情绪+QDII
- GET /api/v1/realtime/precious-metals  products=hf_XAU  伦敦金实时
- GET /api/v1/tushare/spot/gold/daily  ts_code, start_date, end_date  上金所日线

## 港股 / ETF / 基金 / 期货 / 可转债
- GET /api/v1/tushare/hk/*  GET /api/v1/tushare/etf/*
- GET /api/v1/tushare/fund/*  GET /api/v1/tushare/fut/*  GET /api/v1/tushare/opt/*
- GET /api/v1/tushare/cb/*  GET /api/v1/web/*

禁止：/api/v1/jobs /quality /paper-trade /cron /decision（写与管理）。
"""

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "fin_data_query",
            "description": (
                "查询本机 fin-data 只读 API。path 为 /api/v1/... ；"
                "GET 用 params；POST /api/v1/macro/query 用 json_body。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "以 / 开头的 API 路径，不含 host"},
                    "method": {
                        "type": "string",
                        "enum": ["GET", "POST"],
                        "description": "默认 GET；宏观问财用 POST",
                    },
                    "params": {
                        "type": "object",
                        "description": "GET 查询参数",
                    },
                    "json_body": {
                        "type": "object",
                        "description": "POST JSON 体，如 {query: '最近一期CPI'}",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_skill",
            "description": "读取 /root/workspace/skills/<slug>/SKILL.md 前 8KB。先读技能再按其中端点查询。",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {
                        "type": "string",
                        "description": "技能目录名，仅 [a-z0-9-]",
                    },
                },
                "required": ["slug"],
            },
        },
    },
]


class ChatHistoryItem(BaseModel):
    role: str
    content: str = ""
    tool_call_id: str | None = None
    name: str | None = None
    tool_calls: list[dict[str, Any]] | None = None


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=8000)
    history: list[ChatHistoryItem] = Field(default_factory=list)
    session_id: str | None = Field(default=None, max_length=64)


# ─── Key / URL（永不把 key 写入日志或响应细节；不再读环境变量兜底） ─
def get_llm_runtime() -> dict[str, Any]:
    return resolve_llm_runtime()


def is_llm_configured() -> bool:
    return bool(resolve_llm_runtime().get("configured"))


def get_llm_api_key() -> str:
    rt = resolve_llm_runtime()
    if not rt.get("configured"):
        return ""
    return str(rt.get("api_key") or "")


def missing_key_message() -> str:
    return LLM_NOT_CONFIGURED_MSG


def get_llm_model() -> str:
    return str(resolve_llm_runtime().get("model") or "")


def get_llm_base_url() -> str:
    return str(resolve_llm_runtime().get("base_url") or "").rstrip("/")


def get_llm_model_meta() -> dict[str, str]:
    return llm_model_meta()


def get_fin_data_url() -> str:
    return os.getenv("FIN_DATA_URL", "http://localhost:8000").strip().rstrip("/")


def _fin_data_token() -> str:
    token = os.getenv("FIN_DATA_TOKEN", "").strip().strip("'\"")
    if token:
        return token
    path = Path(os.getenv("FIN_DATA_TOKEN_FILE", os.path.expanduser("~/.fin-data/token")))
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    return ""


# ─── SSE ──────────────────────────────────────────────────
SERVER_ERROR_MSG = "服务处理异常，请重试。"
SERVER_ERROR_CODE = "server_error"


def format_sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


def format_sse_comment(text: str = "keepalive") -> str:
    return f": {text}\n\n"


async def iter_with_sse_heartbeat(
    agen: AsyncIterator[str],
    interval: float | None = None,
) -> AsyncIterator[str]:
    """在内层迭代空闲时产出 SSE 注释，防止代理把长思考当成断线。"""
    gap = SSE_HEARTBEAT_S if interval is None else float(interval)
    aiter = agen.__aiter__()
    nxt: asyncio.Task[str] = asyncio.create_task(aiter.__anext__())
    try:
        while True:
            done, _ = await asyncio.wait({nxt}, timeout=gap)
            if not done:
                yield format_sse_comment()
                continue
            try:
                chunk = nxt.result()
            except StopAsyncIteration:
                return
            yield chunk
            nxt = asyncio.create_task(aiter.__anext__())
    finally:
        if not nxt.done():
            nxt.cancel()
            try:
                await nxt
            except (asyncio.CancelledError, StopAsyncIteration):
                pass


def format_server_error_sse(exc: BaseException) -> str:
    """任意异常 → SSE error。detail 只给类型名，不含路径/key。"""
    return format_sse("error", {
        "message": SERVER_ERROR_MSG,
        "code": SERVER_ERROR_CODE,
        "detail": type(exc).__name__,
    })


def _sse_from_llm_error(ev: dict[str, Any]) -> str:
    data: dict[str, Any] = {"message": ev.get("message") or "大模型错误"}
    if ev.get("code"):
        data["code"] = ev["code"]
    if ev.get("detail"):
        data["detail"] = ev["detail"]
    return format_sse("error", data)


def _safe_fallback_messages(messages: Iterable[Any]) -> list[dict[str, Any]]:
    return [m for m in messages if isinstance(m, dict)]


def _log_messages_meta(tag: str, messages: Iterable[dict[str, Any]]) -> None:
    msgs = list(messages)
    logger.info("ctx %s msgs=%s chars=%s", tag, len(msgs), messages_char_count(msgs))


def new_request_id() -> str:
    return uuid.uuid4().hex[:8]


def get_request_id() -> str:
    return _request_id_var.get()


def bind_request_id(request_id: str | None = None) -> str:
    rid = request_id or new_request_id()
    _request_id_var.set(rid)
    return rid


def parse_retry_after(header: str | None) -> float | None:
    """RFC 9110 Retry-After → 距现在的秒数。支持 delta-seconds 与 HTTP-date。"""
    if not header:
        return None
    s = str(header).strip()
    if not s:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        n = float(s)
        return n if n >= 0 else None
    if len(s) < 20:
        return None
    try:
        dt = parsedate_to_datetime(s)
    except (TypeError, ValueError, OverflowError, IndexError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())


def compute_backoff_s(
    attempt: int,
    retry_after_s: float | None = None,
    *,
    base_ms: float = LLM_RETRY_BASE_MS,
    cap_ms: float = LLM_RETRY_MAX_MS,
    jitter: float | None = None,
) -> float:
    """attempt 为 1-based。Retry-After 作下限，指数退避 + 抖动，封顶 cap。"""
    if jitter is None:
        jitter = LLM_RETRY_JITTER_MIN + random.random() * (
            LLM_RETRY_JITTER_MAX - LLM_RETRY_JITTER_MIN
        )
    exp_ms = min(cap_ms, base_ms * (2 ** max(0, attempt - 1)))
    with_jitter = exp_ms * jitter
    floor_ms = max(0.0, (retry_after_s or 0.0) * 1000.0)
    return min(cap_ms, max(floor_ms, with_jitter)) / 1000.0


def is_transient_http(status: int) -> bool:
    try:
        return int(status) in TRANSIENT_HTTP_STATUSES
    except (TypeError, ValueError):
        return False


def _is_user_abort(exc: BaseException) -> bool:
    if isinstance(exc, asyncio.CancelledError):
        return True
    if type(exc).__name__ in {"AbortError", "CancelledError"}:
        return True
    cause = getattr(exc, "__cause__", None)
    if cause is not None and type(cause).__name__ in {"AbortError", "CancelledError"}:
        return True
    return False


def _llm_http_error_event(
    status: int,
    snippet: str,
    retry_after_s: float | None = None,
) -> dict[str, Any]:
    if status == 429:
        message = RATE_LIMIT_MSG
    else:
        message = f"大模型接口错误 HTTP {status}：{snippet}"
    return {
        "type": "error",
        "message": message,
        "http_status": 502,
        "status": status,
        "retryable": is_transient_http(status),
        "retry_after_s": retry_after_s,
    }


# ─── 白名单 ────────────────────────────────────────────────
def normalize_api_path(path: str) -> str | None:
    raw = (path or "").strip()
    if not raw:
        return None
    if any(ch in raw for ch in ("\\", "\x00", " ")):
        return None
    if "://" in raw:
        return None
    raw = raw.split("?", 1)[0].split("#", 1)[0]
    if not raw.startswith("/"):
        raw = "/" + raw
    collapsed = re.sub(r"/{2,}", "/", raw)
    parts: list[str] = []
    for seg in collapsed.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            return None
        parts.append(seg)
    return "/" + "/".join(parts)


def is_readonly_allowed(method: str, path: str) -> tuple[bool, str]:
    """返回 (allowed, reason)。reason 在拒绝时给中文说明。"""
    m = (method or "GET").upper().strip()
    if m not in {"GET", "POST"}:
        return False, f"不允许的方法 {m}（仅 GET，以及白名单 POST）"
    norm = normalize_api_path(path)
    if not norm:
        return False, "非法路径（禁止穿越、绝对 URL 或空路径）"
    for denied in DENIED_PREFIXES:
        if norm == denied or norm.startswith(denied + "/"):
            return False, f"拒绝管理/写入端点：{norm}"
    if m == "POST":
        if norm in ALLOWED_POST_EXACT:
            return True, "ok"
        return False, f"POST 不在只读白名单：{norm}"
    for prefix in ALLOWED_GET_PREFIXES:
        if norm == prefix.rstrip("/") or norm.startswith(prefix):
            return True, "ok"
    return False, f"GET 路径不在只读白名单：{norm}"


_MANIFEST_LINE_RE = re.compile(r"^\s*-\s+(GET|POST)\s+(/api/v1/\S+)")


def _expand_path_alts(raw_path: str) -> list[str]:
    """'/api/v1/aspd/moneyflow/minute|daily120' → 两条具体路径。"""
    raw_path = (raw_path or "").rstrip("/")
    if "|" not in raw_path:
        return [raw_path]
    head, tail = raw_path.rsplit("/", 1)
    if "|" in tail:
        return [f"{head}/{alt}" for alt in tail.split("|")]
    return [raw_path]


def manifest_hint_for_path(path: str) -> str:
    """从 FINDATA_MANIFEST 匹配该 path 的说明，供 4xx 自愈。"""
    norm = normalize_api_path(path) or (path or "").split("?")[0].strip()
    if not norm:
        return ""
    best = ""
    best_score = -1
    for line in FINDATA_MANIFEST.splitlines():
        m = _MANIFEST_LINE_RE.match(line)
        if not m:
            continue
        stripped = line.strip().lstrip("- ").strip()
        score = -1
        for v in _expand_path_alts(m.group(2)):
            if not v:
                continue
            if norm == v:
                score = max(score, 10000 + len(v))
                continue
            common = os.path.commonprefix([norm, v])
            if norm.startswith(v + "/") or v.startswith(norm + "/"):
                score = max(score, 5000 + len(common))
            elif common.count("/") >= 3 and len(common) >= 12:
                score = max(score, len(common))
        if score > best_score:
            best_score = score
            best = stripped
    if best:
        return best
    low = norm.lower()
    if low.startswith("/api/v1/us") or "/us/quote" in low:
        return (
            "GET /api/v1/tushare/us/quote/daily  ts_code=AAPL|SPY"
            "（禁止 symbol= 与 /api/v1/us/*）"
        )
    if "gold" in low or "xau" in low or "precious" in low:
        return "GET /api/v1/realtime/precious-metals  products=hf_XAU"
    return ""


# ─── 技能清单 / system prompt ──────────────────────────────
def _skill_description(skill_md: str) -> str:
    for line in skill_md.splitlines()[:40]:
        low = line.lower()
        if "description" in low and ":" in line:
            return line.split(":", 1)[1].strip().strip("\"'")[:SKILL_DESC_LIMIT]
    text = " ".join(skill_md.split())
    return text[:SKILL_DESC_LIMIT]


def list_skill_summaries(skills_dir: Path | None = None, limit: int = 200) -> list[dict[str, str]]:
    root = (skills_dir or SKILLS_DIR).resolve()
    out: list[dict[str, str]] = []
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name.startswith((".", "_")):
            continue
        if not SLUG_RE.fullmatch(d.name):
            continue
        desc = ""
        skill_file = d / "SKILL.md"
        if skill_file.is_file():
            try:
                content, _ = read_text_prefix(skill_file, 1200)
                desc = _skill_description(content)
            except OSError:
                desc = ""
        out.append({"slug": d.name, "description": desc})
        if len(out) >= limit:
            break
    return out


def build_system_prompt(skills: Iterable[dict[str, str]] | None = None) -> str:
    items = list(skills) if skills is not None else list_skill_summaries()
    lines = [
        f"- {s.get('slug', '')}: {str(s.get('description') or '')[:SKILL_DESC_LIMIT]}"
        for s in items
        if s.get("slug")
    ]
    skill_block = "\n".join(lines) if lines else "（技能目录为空或不可读）"
    return (
        f"{ANALYST_PERSONA}\n\n"
        f"{FINDATA_MANIFEST}\n\n"
        "# 可用技能（先 read_skill 再查询）\n"
        f"{skill_block}\n"
    )


def read_skill(slug: str, skills_dir: Path | None = None) -> dict[str, Any]:
    if not slug or not SLUG_RE.fullmatch(slug):
        return {"ok": False, "error": "非法技能 slug（仅允许 [a-z0-9-]）"}
    root = (skills_dir or SKILLS_DIR).resolve()
    target = safe_child_path(root, slug, "SKILL.md")
    if target is None:
        return {"ok": False, "error": "路径非法，已拒绝穿越"}
    if not target.is_file():
        return {"ok": False, "error": f"技能不存在或缺少 SKILL.md：{slug}"}
    try:
        content, truncated = read_text_prefix(target, SKILL_READ_LIMIT)
    except OSError as e:
        logger.warning("read_skill failed slug=%s err=%s", slug, type(e).__name__)
        return {"ok": False, "error": "读取技能文件失败"}
    return {"ok": True, "slug": slug, "content": content, "truncated": truncated}


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…(截断，共 {len(text)} 字符)"


def _json_safe(obj: Any) -> str:
    try:
        return json.dumps(obj, ensure_ascii=False, default=str)
    except TypeError:
        return str(obj)


def _message_chars(msg: dict[str, Any]) -> int:
    return len(_json_safe(msg))


def messages_char_count(messages: Iterable[dict[str, Any]]) -> int:
    return sum(_message_chars(m) for m in messages)


def _split_message_turns(
    messages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[list[dict[str, Any]]]]:
    """拆成 (system_msgs, turns)。

    一轮 = 一条 user 及其后全部 assistant / tool，直到下一条 user。
    这样丢弃时不会把 assistant(tool_calls) 与其 tool 回复拆开。
    """
    systems: list[dict[str, Any]] = []
    turns: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []

    def flush() -> None:
        nonlocal current
        if current:
            turns.append(current)
            current = []

    for msg in messages:
        role = msg.get("role")
        if role == "system":
            flush()
            systems.append(msg)
            continue
        if role == "user":
            flush()
            current = [msg]
            continue
        if not current:
            current = [msg]
        else:
            current.append(msg)
    flush()
    return systems, turns


def _tool_call_ids(msg: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for tc in msg.get("tool_calls") or []:
        if not isinstance(tc, dict):
            continue
        tid = str(tc.get("id") or "").strip()
        if tid:
            ids.append(tid)
    return ids


def sanitize_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """保证发给 LLM 的 messages 满足 DeepSeek / OpenAI tool 协议。失败回退原消息。"""
    try:
        return _sanitize_messages_impl(messages)
    except Exception as e:
        logger.exception("sanitize_messages failed err=%s", type(e).__name__)
        return _safe_fallback_messages(messages)


def _sanitize_messages_impl(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """保证发给 LLM 的 messages 满足 DeepSeek / OpenAI tool 协议。

    - role=tool 必须带 tool_call_id，且能匹配「当前未闭合」assistant.tool_calls 中的 id；
      否则丢弃（孤立 tool 会 400：missing field tool_call_id / 无法配对）。
    - assistant 含 tool_calls 但后续无对应 tool 回复 → 剥离 tool_calls，保留文本。
    """
    out: list[dict[str, Any]] = []
    pending_ids: set[str] = set()
    last_asst_idx: int | None = None

    def close_unanswered_assistant() -> None:
        nonlocal last_asst_idx, pending_ids
        if last_asst_idx is None:
            pending_ids = set()
            return
        asst = out[last_asst_idx]
        tcs = [tc for tc in (asst.get("tool_calls") or []) if isinstance(tc, dict)]
        kept = [tc for tc in tcs if str(tc.get("id") or "").strip() not in pending_ids]
        if len(kept) != len(tcs):
            asst = dict(asst)
            if kept:
                asst["tool_calls"] = kept
            else:
                asst.pop("tool_calls", None)
                if asst.get("content") is None:
                    asst["content"] = ""
            out[last_asst_idx] = asst
        pending_ids = set()
        last_asst_idx = None

    for raw in messages:
        if not isinstance(raw, dict):
            continue
        msg = dict(raw)
        role = msg.get("role")

        if role == "tool":
            tid = str(msg.get("tool_call_id") or "").strip()
            if not tid or tid not in pending_ids:
                continue
            pending_ids.discard(tid)
            out.append(msg)
            continue

        if role == "assistant":
            close_unanswered_assistant()
            ids = _tool_call_ids(msg)
            if ids:
                pending_ids = set(ids)
                last_asst_idx = len(out)
            elif "tool_calls" in msg:
                msg.pop("tool_calls", None)
            out.append(msg)
            continue

        close_unanswered_assistant()
        out.append(msg)

    close_unanswered_assistant()
    return out


def _content_as_str(msg: dict[str, Any]) -> str:
    content = msg.get("content")
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return _json_safe(content)


def _truncate_message_to_chars(msg: dict[str, Any], max_chars: int) -> dict[str, Any]:
    """截断单条 content，使序列化后尽量不超过 max_chars。"""
    if max_chars <= 0:
        out = dict(msg)
        out["content"] = ""
        return out
    if _message_chars(msg) <= max_chars:
        return msg
    text = _content_as_str(msg)
    out = dict(msg)
    if not text:
        if "tool_calls" in out:
            out["tool_calls"] = []
        out["content"] = out.get("content") or ""
        return out
    lo, hi = 0, len(text)
    best = dict(out)
    best["content"] = ""
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = dict(out)
        cand["content"] = _truncate(text, mid) if mid < len(text) else text
        if _message_chars(cand) <= max_chars:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def trim_messages_to_budget(
    messages: list[dict[str, Any]],
    budget: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """超预算时按轮次丢弃最旧非 system 消息，必要时截断单条。失败回退原消息。"""
    try:
        return _trim_messages_to_budget_impl(messages, budget)
    except Exception as e:
        logger.exception("trim_messages_to_budget failed err=%s", type(e).__name__)
        try:
            return sanitize_messages(list(messages)), False
        except Exception:
            return _safe_fallback_messages(messages), False


def _trim_messages_to_budget_impl(
    messages: list[dict[str, Any]],
    budget: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """超预算时按轮次丢弃最旧非 system 消息，必要时截断单条。

    丢弃单元是完整「user + assistant(tool_calls) + tool 回复」。
    单条截断后统一 sanitize，避免孤立 tool。
    返回 (新列表, 是否裁剪)。尽量使结果 ≤ budget。
    """
    limit = CONTEXT_BUDGET_CHARS if budget is None else budget
    if messages_char_count(messages) <= limit:
        return sanitize_messages(list(messages)), False

    systems, turns = _split_message_turns(messages)
    trimmed = False
    while turns and messages_char_count(systems + [m for t in turns for m in t]) > limit:
        if len(turns) <= 1:
            break
        turns.pop(0)
        trimmed = True

    out = systems + [m for t in turns for m in t]
    if messages_char_count(out) <= limit:
        return sanitize_messages(out), trimmed

    # 仍超：从最旧非 system 截断，为较新消息留额度
    sizes = [_message_chars(m) for m in out]
    acc_new = 0
    for i in range(len(out) - 1, -1, -1):
        role = out[i].get("role")
        if role == "system":
            continue
        if acc_new + sizes[i] <= limit:
            acc_new += sizes[i]
            continue
        leftover = limit - acc_new
        head = [m for m in out[:i] if m.get("role") == "system"]
        if leftover > 0:
            kept = _truncate_message_to_chars(out[i], leftover)
            return sanitize_messages(head + [kept] + out[i + 1 :]), True
        return sanitize_messages(head + out[i + 1 :]), True

    # 非 system 已能放下：压缩 system
    rest = [m for m in out if m.get("role") != "system"]
    rest_chars = messages_char_count(rest)
    room = limit - rest_chars
    sys_out: list[dict[str, Any]] = []
    for s in systems:
        sc = _message_chars(s)
        if room <= 0:
            break
        if sc <= room:
            sys_out.append(s)
            room -= sc
        else:
            sys_out.append(_truncate_message_to_chars(s, room))
            room = 0
    return sanitize_messages(sys_out + rest), True


def append_within_budget(
    messages: list[dict[str, Any]],
    extra: list[dict[str, Any]],
    budget: int | None = None,
) -> tuple[list[dict[str, Any]], bool, bool]:
    """把 extra 拼进 messages 并裁剪。失败回退原消息并标记 overflow。"""
    try:
        return _append_within_budget_impl(messages, extra, budget)
    except Exception as e:
        logger.exception("append_within_budget failed err=%s", type(e).__name__)
        try:
            return sanitize_messages(list(messages)), False, True
        except Exception:
            return _safe_fallback_messages(messages), False, True


def _append_within_budget_impl(
    messages: list[dict[str, Any]],
    extra: list[dict[str, Any]],
    budget: int | None = None,
) -> tuple[list[dict[str, Any]], bool, bool]:
    """把 extra 拼进 messages 并裁剪。

    返回 (结果, 是否裁剪, overflow)。
    overflow=True：即便丢掉旧轮，新工具结果仍无法完整容纳（或被截断），应收口。
    """
    limit = CONTEXT_BUDGET_CHARS if budget is None else budget
    extra = [dict(m) for m in extra]
    if not extra:
        out, trimmed = trim_messages_to_budget(messages, limit)
        return sanitize_messages(out), trimmed, False

    systems, turns = _split_message_turns(messages)
    extra_chars = messages_char_count(extra)
    trimmed = False
    while turns and messages_char_count(systems) + messages_char_count(
        [m for t in turns for m in t]
    ) + extra_chars > limit:
        turns.pop(0)
        trimmed = True

    body = systems + [m for t in turns for m in t]
    remaining = limit - messages_char_count(body)
    if extra_chars <= remaining:
        return sanitize_messages(body + extra), trimmed, False

    if remaining < MIN_TOOL_KEEP_CHARS:
        return sanitize_messages(body), trimmed, True

    truncated_extra: list[dict[str, Any]] = []
    room = remaining
    for m in extra:
        mc = _message_chars(m)
        if mc <= room:
            truncated_extra.append(m)
            room -= mc
            continue
        if room < MIN_TOOL_KEEP_CHARS:
            return sanitize_messages(body + truncated_extra), True, True
        truncated_extra.append(_truncate_message_to_chars(m, room))
        room = 0
    return sanitize_messages(body + truncated_extra), True, True


def context_is_critical(
    messages: Iterable[dict[str, Any]],
    budget: int | None = None,
    ratio: float | None = None,
) -> bool:
    """messages 总字符（含 system）是否达到预算临界值。"""
    limit = CONTEXT_BUDGET_CHARS if budget is None else budget
    r = CONTEXT_CRITICAL_RATIO if ratio is None else ratio
    return messages_char_count(messages) >= int(limit * r)


def _render_messages_for_compress(msgs: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for m in msgs:
        role = str(m.get("role") or "?")
        name = str(m.get("name") or "")
        label = f"{role}:{name}" if name else role
        content = _content_as_str(m)
        extra = ""
        if m.get("tool_calls"):
            extra = "\n" + _json_safe(m.get("tool_calls"))
        parts.append(f"[{label}]\n{content}{extra}".rstrip())
    return "\n\n".join(parts)


async def compress_history(
    messages: list[dict[str, Any]],
    client: httpx.AsyncClient,
) -> tuple[list[dict[str, Any]], bool]:
    """把除最近 2 轮外的旧消息交给 LLM 摘要。

    返回 (新列表, summary_ok)。system 原样置顶；摘要作为一条 user 消息
    插在 system 之后、最近 2 轮之前。压缩轮不带 tools。
    失败（4xx / 超时 / 空摘要 / 不足 3 轮）时 summary_ok=False，调用方退化裁剪。
    """
    systems, turns = _split_message_turns(messages)
    if len(turns) <= 2:
        return sanitize_messages(list(messages)), False

    old_msgs = [m for t in turns[:-2] for m in t]
    recent = [m for t in turns[-2:] for m in t]
    if not old_msgs:
        return sanitize_messages(list(messages)), False

    transcript = _render_messages_for_compress(old_msgs)
    transcript = _truncate(transcript, max(4000, int(CONTEXT_BUDGET_CHARS * 0.6)))
    compress_msgs = [
        {"role": "system", "content": COMPRESS_INSTRUCTION},
        {"role": "user", "content": transcript},
    ]
    parts: list[str] = []
    try:
        async for ev in stream_llm_turn(client, compress_msgs, tools=None):
            kind = ev.get("type")
            if kind == "error":
                logger.warning("compress_history llm error")
                return sanitize_messages(list(messages)), False
            if kind == "delta":
                parts.append(ev.get("text") or "")
            elif kind in {"stop", "tool_calls"}:
                break
    except Exception as e:
        logger.warning("compress_history failed err=%s", type(e).__name__)
        return sanitize_messages(list(messages)), False

    summary = "".join(parts).strip()
    if not summary:
        return sanitize_messages(list(messages)), False
    summary_msg = {"role": "user", "content": "【历史对话摘要】\n" + summary}
    return sanitize_messages(systems + [summary_msg] + recent), True


async def fin_data_query(
    path: str,
    method: str = "GET",
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    allowed, reason = is_readonly_allowed(method, path)
    if not allowed:
        out: dict[str, Any] = {"ok": False, "error": reason}
        hint = manifest_hint_for_path(path)
        if hint:
            out["hint"] = hint
        return out
    norm = normalize_api_path(path)
    assert norm is not None
    url = urljoin(get_fin_data_url() + "/", norm.lstrip("/"))
    headers: dict[str, str] = {"Accept": "application/json"}
    token = _fin_data_token()
    if token:
        headers["X-Fin-Data-Token"] = token
    m = method.upper()
    q = params if isinstance(params, dict) else None
    body = json_body if isinstance(json_body, dict) else None
    own_client = client is None
    http = client or httpx.AsyncClient(timeout=FINDATA_TIMEOUT_S)
    resp: httpx.Response | Any = None
    last_error: dict[str, Any] | None = None
    try:
        for attempt in range(FINDATA_RETRY_TIMES + 1):
            try:
                if m == "GET":
                    resp = await http.get(url, params=q, headers=headers)
                else:
                    resp = await http.post(url, params=q, json=body or {}, headers=headers)
            except httpx.TimeoutException:
                last_error = {
                    "ok": False,
                    "error": f"fin-data 超时（{FINDATA_TIMEOUT_S:.0f}s）：{norm}",
                }
                if attempt < FINDATA_RETRY_TIMES:
                    logger.info("fin_data_query retry path=%s err=TimeoutException", norm)
                    continue
                return last_error
            except httpx.RequestError as e:
                logger.warning("fin_data_query network path=%s err=%s", norm, type(e).__name__)
                last_error = {"ok": False, "error": f"fin-data 不可达：{type(e).__name__}"}
                if attempt < FINDATA_RETRY_TIMES:
                    logger.info("fin_data_query retry path=%s err=%s", norm, type(e).__name__)
                    continue
                return last_error
            if resp is not None and resp.status_code >= 500 and attempt < FINDATA_RETRY_TIMES:
                logger.info("fin_data_query retry path=%s status=%s", norm, resp.status_code)
                continue
            break
    finally:
        if own_client:
            await http.aclose()
    if resp is None:
        return last_error or {"ok": False, "error": f"fin-data 不可达：{norm}"}
    text = resp.text
    parsed: Any
    try:
        parsed = resp.json()
        rendered = _truncate(_json_safe(parsed), TOOL_RESULT_LIMIT)
    except ValueError:
        rendered = _truncate(text, TOOL_RESULT_LIMIT)
        parsed = None
    if resp.status_code >= 400:
        hint = manifest_hint_for_path(norm)
        out: dict[str, Any] = {
            "ok": False,
            "status": resp.status_code,
            "error": f"fin-data HTTP {resp.status_code}",
            "body": rendered[:2000],
        }
        if hint:
            out["hint"] = hint
        return out
    return {"ok": True, "status": resp.status_code, "data": parsed if parsed is not None else rendered}


# ─── 工具执行 ──────────────────────────────────────────────
def _error_body_snippet(result: dict[str, Any], limit: int = 300) -> str:
    body = result.get("body")
    if body is None:
        return ""
    text = body if isinstance(body, str) else _json_safe(body)
    return text[:limit]


def _summarize_tool_result(result: dict[str, Any], *, path: str = "") -> str:
    if not result.get("ok"):
        parts = [str(result.get("error") or "工具失败")]
        snippet = _error_body_snippet(result)
        if snippet:
            parts.append(snippet)
        hint = str(result.get("hint") or "").strip() or manifest_hint_for_path(path)
        if hint:
            parts.append(f"hint: {hint}")
        return " | ".join(parts)[:900]
    data = result.get("data")
    if isinstance(data, dict):
        if "count" in data:
            return f"ok count={data.get('count')}"
        keys = ",".join(list(data.keys())[:8])
        return f"ok keys={keys}"
    if isinstance(data, list):
        return f"ok list[{len(data)}]"
    if result.get("content"):
        return f"ok skill {result.get('slug', '')} {len(str(result.get('content', '')))} chars"
    return "ok"


async def execute_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    try:
        if name == "fin_data_query":
            path = str(arguments.get("path") or "")
            result = await fin_data_query(
                path,
                str(arguments.get("method") or "GET"),
                arguments.get("params") if isinstance(arguments.get("params"), dict) else None,
                arguments.get("json_body") if isinstance(arguments.get("json_body"), dict) else None,
            )
            status = result.get("status")
            if (
                not result.get("ok")
                and isinstance(status, int)
                and status >= 400
                and not result.get("hint")
            ):
                hint = manifest_hint_for_path(path)
                if hint:
                    result["hint"] = hint
            logger.info("tool name=%s ok=%s", name, result.get("ok"))
            return result
        if name == "read_skill":
            result = read_skill(str(arguments.get("slug") or ""))
            logger.info("tool name=%s ok=%s", name, result.get("ok"))
            return result
        logger.info("tool name=%s ok=False reason=unknown", name)
        return {"ok": False, "error": f"未知工具：{name}"}
    except Exception as e:
        logger.exception("execute_tool unexpected name=%s err=%s", name, type(e).__name__)
        return {"ok": False, "error": f"工具执行异常：{type(e).__name__}"}


def _parse_tool_args(raw: str) -> dict[str, Any]:
    raw = (raw or "").strip() or "{}"
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        logger.warning("tool args json invalid chars=%s", len(raw))
        return {}


def _history_to_messages(history: list[ChatHistoryItem]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in history[-HISTORY_LIMIT:]:
        role = (item.role or "").strip().lower()
        if role not in {"user", "assistant", "tool", "system"}:
            continue
        if role == "system":
            continue
        msg: dict[str, Any] = {"role": role, "content": item.content or ""}
        if role == "tool":
            if item.tool_call_id:
                msg["tool_call_id"] = item.tool_call_id
            if item.name:
                msg["name"] = item.name
        if role == "assistant" and item.tool_calls:
            msg["tool_calls"] = item.tool_calls
        out.append(msg)
    return out


async def _finalize_with_collected_data(
    client: httpx.AsyncClient,
    messages: list[dict[str, Any]],
    *,
    user_nudge: str | None = None,
    hint: str | None = None,
    status_text: str = "基于已有数据总结…",
) -> AsyncIterator[str]:
    """不再调工具，基于已收集上下文生成最终结论。"""
    messages, _ = trim_messages_to_budget(messages)
    messages = sanitize_messages(messages)
    hint_text = hint if hint is not None else ROUNDS_EXHAUSTED_HINT
    yield format_sse("status", {
        "state": "streaming",
        "text": status_text,
        "model": get_llm_model_meta(),
    })
    yield format_sse("delta", {"text": hint_text + "\n\n"})
    nudge = user_nudge or (
        "工具调用轮次已达上限，不要再调用工具。"
        f"{ROUNDS_EXHAUSTED_HINT}请直接给出最终分析。"
    )
    messages.append({"role": "user", "content": nudge})
    messages, _ = trim_messages_to_budget(messages)
    messages = sanitize_messages(messages)
    streamed_any = False
    async for ev in stream_llm_turn(client, messages, tools=None):
        kind = ev.get("type")
        if kind == "error":
            if ev.get("code") == "length" and streamed_any:
                yield format_sse("delta", {"text": "\n\n（" + LENGTH_TRUNCATED_MSG + "）"})
                break
            yield _sse_from_llm_error(ev)
            return
        if kind == "delta":
            text = ev.get("text") or ""
            if text.strip():
                streamed_any = True
                yield format_sse("delta", {"text": text})
        elif kind == "stop":
            break
        elif kind == "watchdog":
            break
    if not streamed_any:
        yield format_sse("error", {"message": "未能基于已有数据生成结论，请缩小问题后重试。"})
        return
    yield format_sse("done", {"ok": True, "ts": int(time.time()), "model": get_llm_model_meta()})


# ─── LLM 流式 ──────────────────────────────────────────────
async def _iter_openai_sse_lines(resp: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    async for line in resp.aiter_lines():
        if not line:
            continue
        if line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            yield json.loads(data)
        except json.JSONDecodeError:
            continue


def _retry_after_from_resp(resp: Any) -> float | None:
    headers = getattr(resp, "headers", None)
    if headers is None:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    return parse_retry_after(raw)


def _consume_finish_reason(
    finish: str | None,
    tool_acc: dict[int, dict[str, str]],
) -> dict[str, Any] | None:
    if finish == "length":
        return {"type": "error", "message": LENGTH_TRUNCATED_MSG, "code": "length"}
    if finish == "content_filter":
        return {"type": "error", "message": CONTENT_FILTER_MSG, "code": "content_filter"}
    if finish == "tool_calls" or (finish and tool_acc):
        calls = []
        for i in sorted(tool_acc):
            slot = tool_acc[i]
            calls.append({
                "id": slot["id"] or f"call_{i}",
                "type": "function",
                "function": {
                    "name": slot["name"],
                    "arguments": slot["arguments"] or "{}",
                },
            })
        return {"type": "tool_calls", "tool_calls": calls}
    if finish == "stop":
        return {"type": "stop"}
    return None


async def _stream_llm_turn_once(
    client: httpx.AsyncClient,
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
) -> AsyncIterator[dict[str, Any]]:
    """单次 LLM 流式请求。transient HTTP / 网络错误向上抛或标 retryable。

    watchdog 从 client.stream 响应头等待覆盖到首个 chunk，之后仍逐 chunk 计时。
    """
    cm: Any = None
    entered = False
    try:
        cm = client.stream("POST", url, json=payload, headers=headers)
        try:
            resp = await asyncio.wait_for(cm.__aenter__(), timeout=LLM_WATCHDOG_S)
            entered = True
        except asyncio.TimeoutError:
            logger.warning("llm watchdog first-byte timeout=%.0fs", LLM_WATCHDOG_S)
            yield {"type": "watchdog"}
            return
        if resp.status_code >= 400:
            body = (await resp.aread()).decode("utf-8", "replace")
            snippet = body[:300]
            logger.warning("llm http_status=%s body_len=%s", resp.status_code, len(body))
            yield _llm_http_error_event(
                resp.status_code, snippet, _retry_after_from_resp(resp),
            )
            return
        aiter = _iter_openai_sse_lines(resp).__aiter__()
        tool_acc: dict[int, dict[str, str]] = {}
        while True:
            try:
                chunk = await asyncio.wait_for(aiter.__anext__(), timeout=LLM_WATCHDOG_S)
            except StopAsyncIteration:
                yield {"type": "stop"}
                return
            except asyncio.TimeoutError:
                logger.warning("llm watchdog no-delta timeout=%.0fs", LLM_WATCHDOG_S)
                yield {"type": "watchdog"}
                return
            choices = chunk.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            delta = choice.get("delta") or {}
            finish = choice.get("finish_reason")
            content = delta.get("content")
            if content:
                yield {"type": "delta", "text": content}
            for tc in delta.get("tool_calls") or []:
                idx = int(tc.get("index") or 0)
                slot = tool_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["arguments"] += fn["arguments"]
            terminal = _consume_finish_reason(finish, tool_acc)
            if terminal is not None:
                yield terminal
                return
    except (httpx.RequestError, asyncio.CancelledError):
        raise
    except Exception as e:
        logger.exception("stream_llm_turn unexpected err=%s", type(e).__name__)
        yield {
            "type": "error",
            "message": "大模型返回异常，请重试。",
            "code": SERVER_ERROR_CODE,
            "detail": type(e).__name__,
        }
    finally:
        if cm is not None and entered:
            try:
                await cm.__aexit__(None, None, None)
            except Exception:
                pass


async def stream_llm_turn(
    client: httpx.AsyncClient,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None,
    max_tokens: int | None = MAX_OUTPUT_TOKENS,
) -> AsyncIterator[dict[str, Any]]:
    """产出 {type: delta|tool_calls|error|watchdog, ...}。不把 key 放入任何 yield。"""
    key = get_llm_api_key()
    if not key:
        yield {
            "type": "error",
            "message": missing_key_message(),
            "code": LLM_NOT_CONFIGURED_CODE,
            "http_status": 428,
        }
        return
    url = get_llm_base_url() + "/chat/completions"
    messages[:] = sanitize_messages(messages)
    payload: dict[str, Any] = {
        "model": get_llm_model(),
        "messages": messages,
        "stream": True,
        "temperature": 0.2,
    }
    if max_tokens is not None:
        payload["max_tokens"] = int(max_tokens)
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    max_attempts = LLM_RETRY_TIMES + 1
    attempt = 0
    while attempt < max_attempts:
        attempt += 1
        retry = False
        try:
            async for ev in _stream_llm_turn_once(client, url, payload, headers):
                if ev.get("type") == "error" and ev.get("retryable") and attempt < max_attempts:
                    logger.info(
                        "llm retry attempt=%s status=%s",
                        attempt, ev.get("status"),
                    )
                    await asyncio.sleep(compute_backoff_s(attempt, ev.get("retry_after_s")))
                    retry = True
                    break
                yield ev
                if ev.get("type") in {"stop", "tool_calls", "watchdog", "error"}:
                    return
            if retry:
                continue
            return
        except asyncio.CancelledError:
            raise
        except httpx.RequestError as e:
            if _is_user_abort(e):
                raise
            logger.warning("llm network err=%s attempt=%s", type(e).__name__, attempt)
            if attempt < max_attempts:
                logger.info("llm retry attempt=%s err=%s", attempt, type(e).__name__)
                await asyncio.sleep(compute_backoff_s(attempt, None))
                continue
            if isinstance(e, httpx.TimeoutException):
                yield {
                    "type": "error",
                    "message": f"大模型请求超时（{LLM_TIMEOUT_S:.0f}s），请稍后重试。",
                }
            else:
                yield {"type": "error", "message": "无法连接大模型服务，请检查网络或稍后重试。"}
            return


async def run_agent_loop(
    user_message: str,
    history: list[ChatHistoryItem],
    *,
    llm_client: httpx.AsyncClient | None = None,
) -> AsyncIterator[str]:
    own = False
    client: httpx.AsyncClient | None = None
    try:
        if get_request_id() == "-":
            bind_request_id()
        logger.info("loop start")
        if not get_llm_api_key():
            yield format_sse("error", {
                "message": missing_key_message(),
                "code": LLM_NOT_CONFIGURED_CODE,
            })
            return

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": build_system_prompt()},
            *_history_to_messages(history),
            {"role": "user", "content": user_message},
        ]
        messages = sanitize_messages(messages)
        messages, hist_trimmed = trim_messages_to_budget(messages)
        messages = sanitize_messages(messages)
        _log_messages_meta("start", messages)
        yield format_sse("status", {
            "state": "thinking",
            "text": CONTEXT_TRIMMED_HINT if hist_trimmed else "思考中…",
            "model": get_llm_model_meta(),
        })
        own = llm_client is None
        client = llm_client or httpx.AsyncClient(timeout=LLM_TIMEOUT_S)
        trim_streak = 0
        compress_used = 0
        for round_i in range(MAX_TOOL_ROUNDS + 1):
            # 每轮开始先查临界值；压缩成功则本轮不再重复检查。压缩不占工具轮。
            if compress_used < MAX_COMPRESS_ROUNDS and context_is_critical(messages):
                compress_used += 1
                new_messages, summary_ok = await compress_history(messages, client)
                if summary_ok:
                    messages = new_messages
                    trim_streak = 0
                    yield format_sse("status", {
                        "state": "thinking",
                        "text": CONTEXT_COMPRESSED_HINT,
                        "model": get_llm_model_meta(),
                    })
                else:
                    messages, pre_trimmed = trim_messages_to_budget(messages)
                    if pre_trimmed:
                        trim_streak += 1
                        yield format_sse("status", {
                            "state": "thinking",
                            "text": CONTEXT_TRIMMED_HINT,
                            "model": get_llm_model_meta(),
                        })
            else:
                messages, pre_trimmed = trim_messages_to_budget(messages)
                if pre_trimmed:
                    trim_streak += 1
                    yield format_sse("status", {
                        "state": "thinking",
                        "text": CONTEXT_TRIMMED_HINT,
                        "model": get_llm_model_meta(),
                    })
            messages = sanitize_messages(messages)
            _log_messages_meta(f"round={round_i}", messages)
            if messages_char_count(messages) > CONTEXT_BUDGET_CHARS or trim_streak >= 2:
                async for chunk in _finalize_with_collected_data(
                    client,
                    messages,
                    user_nudge=(
                        f"{CONTEXT_FORCE_FINALIZE_HINT}。"
                        "不要再调用工具，请直接给出最终分析。"
                    ),
                    hint=CONTEXT_FORCE_FINALIZE_HINT + "。",
                ):
                    yield chunk
                return
            tool_calls: list[dict[str, Any]] | None = None
            streamed_any = False
            watchdog_hit = False
            async for ev in stream_llm_turn(client, messages, tools=TOOL_DEFINITIONS):
                kind = ev.get("type")
                if kind == "error":
                    if ev.get("code") == "length" and streamed_any:
                        yield format_sse("delta", {"text": "\n\n（" + LENGTH_TRUNCATED_MSG + "）"})
                        tool_calls = None
                        break
                    yield _sse_from_llm_error(ev)
                    return
                if kind == "watchdog":
                    logger.warning("llm watchdog finalize")
                    watchdog_hit = True
                    break
                if kind == "delta":
                    text = ev.get("text") or ""
                    if text.strip():
                        if not streamed_any:
                            yield format_sse("status", {"state": "streaming", "text": "生成中…"})
                            streamed_any = True
                        yield format_sse("delta", {"text": text})
                elif kind == "tool_calls":
                    tool_calls = ev.get("tool_calls") or []
                elif kind == "stop":
                    break
            if watchdog_hit:
                async for chunk in _finalize_with_collected_data(
                    client,
                    messages,
                    user_nudge=WATCHDOG_NUDGE,
                    hint=WATCHDOG_FINALIZE_HINT,
                    status_text="流式超时，基于已有数据总结…",
                ):
                    yield chunk
                return
            if not tool_calls:
                if not streamed_any:
                    logger.warning("empty reply")
                    yield format_sse("error", {
                        "message": EMPTY_REPLY_MSG,
                        "code": "empty_reply",
                    })
                    return
                yield format_sse("done", {"ok": True, "ts": int(time.time()), "model": get_llm_model_meta()})
                return
            if round_i >= MAX_TOOL_ROUNDS:
                async for chunk in _finalize_with_collected_data(client, messages):
                    yield chunk
                return
            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": None,
                "tool_calls": tool_calls,
            }
            extra: list[dict[str, Any]] = [assistant_msg]
            for tc in tool_calls:
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "")
                args = _parse_tool_args(str(fn.get("arguments") or "{}"))
                call_id = str(tc.get("id") or name)
                yield format_sse("tool", {
                    "id": call_id,
                    "name": name,
                    "status": "start",
                    "args": args,
                })
                result = await execute_tool(name, args)
                path_for_hint = str(args.get("path") or "") if name == "fin_data_query" else ""
                summary = _summarize_tool_result(result, path=path_for_hint)
                yield format_sse("tool", {
                    "id": call_id,
                    "name": name,
                    "status": "done" if result.get("ok") else "error",
                    "args": args,
                    "result_summary": summary,
                })
                extra.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": _truncate(_json_safe(result), TOOL_RESULT_LIMIT),
                })
            messages, trimmed, overflow = append_within_budget(messages, extra)
            messages = sanitize_messages(messages)
            if trimmed:
                trim_streak += 1
                yield format_sse("status", {
                    "state": "thinking",
                    "text": CONTEXT_TRIMMED_HINT,
                    "model": get_llm_model_meta(),
                })
            else:
                trim_streak = 0
            if overflow or trim_streak >= 2:
                async for chunk in _finalize_with_collected_data(
                    client,
                    messages,
                    user_nudge=(
                        f"{CONTEXT_FORCE_FINALIZE_HINT}。"
                        "不要再调用工具，请直接给出最终分析。"
                    ),
                    hint=CONTEXT_FORCE_FINALIZE_HINT + "。",
                ):
                    yield chunk
                return
            yield format_sse("status", {"state": "thinking", "text": "已取数，继续分析…"})
        yield format_sse("done", {"ok": True, "ts": int(time.time()), "model": get_llm_model_meta()})
    except asyncio.CancelledError:
        logger.warning("loop cancelled")
        yield format_sse("done", {
            "ok": False,
            "ts": int(time.time()),
            "model": get_llm_model_meta(),
            "note": CLIENT_DISCONNECTED_NOTE,
            "code": CLIENT_DISCONNECTED_CODE,
        })
        return
    except Exception as e:
        logger.exception("run_agent_loop failed err=%s", type(e).__name__)
        yield format_server_error_sse(e)
    finally:
        if own and client is not None:
            await client.aclose()


def _parse_sse_events(chunk: str) -> list[tuple[str, dict[str, Any]]]:
    """从一段 SSE 文本拆出 (event, payload)。心跳注释忽略。"""
    out: list[tuple[str, dict[str, Any]]] = []
    buf = str(chunk or "").replace("\r\n", "\n").replace("\r", "\n")
    parts = buf.split("\n\n")
    for raw in parts:
        if not raw.strip() or raw.lstrip().startswith(":"):
            continue
        event = "message"
        data_lines: list[str] = []
        for line in raw.split("\n"):
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if not data_lines:
            continue
        try:
            payload = json.loads("\n".join(data_lines))
        except json.JSONDecodeError:
            payload = {}
        if isinstance(payload, dict):
            out.append((event, payload))
    return out


def _inject_session_id(chunk: str, session_id: str | None) -> str:
    if not session_id or "event: done" not in chunk:
        return chunk
    rewritten: list[str] = []
    changed = False
    buf = str(chunk or "").replace("\r\n", "\n").replace("\r", "\n")
    parts = buf.split("\n\n")
    trailing = buf.endswith("\n\n")
    for raw in parts:
        if not raw.strip():
            continue
        if "event: done" not in raw:
            rewritten.append(raw)
            continue
        event = "done"
        data_lines: list[str] = []
        for line in raw.split("\n"):
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        try:
            payload = json.loads("\n".join(data_lines)) if data_lines else {}
        except json.JSONDecodeError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        payload["session_id"] = session_id
        rewritten.append(format_sse(event, payload).rstrip("\n"))
        changed = True
    if not changed:
        return chunk
    body = "\n\n".join(rewritten)
    return body + ("\n\n" if trailing or True else "")


async def _persist_chat_session(
    session_id: str | None,
    user_message: str,
    assistant_text: str,
    tool_calls: list[dict[str, Any]],
    tools: list[dict[str, Any]],
) -> None:
    if not session_id:
        return
    try:
        from api.agent_sessions import persist_chat_turn
        await asyncio.to_thread(
            persist_chat_turn,
            session_id,
            user_message,
            assistant_text,
            tool_calls=tool_calls or None,
            tools=tools or None,
            title_hint=user_message,
        )
    except Exception as e:
        logger.warning("persist chat turn failed err=%s", type(e).__name__)


@router.post("/chat")
async def agent_chat(body: ChatRequest, request: Request):
    if not (body.message or "").strip():
        return JSONResponse({"error": "消息不能为空"}, status_code=400)
    if not is_llm_configured():
        return JSONResponse(llm_not_configured_body(), status_code=428)

    request_id = new_request_id()
    session_id = (body.session_id or "").strip() or None

    async def event_generator() -> AsyncIterator[str]:
        token = _request_id_var.set(request_id)
        logger.info("chat start")
        assistant_parts: list[str] = []
        tool_calls_acc: list[dict[str, Any]] = []
        tools_acc: list[dict[str, Any]] = []
        persisted = False

        async def flush_persist() -> None:
            nonlocal persisted
            if persisted or not session_id:
                return
            persisted = True
            await _persist_chat_session(
                session_id,
                body.message.strip(),
                "".join(assistant_parts),
                tool_calls_acc,
                tools_acc,
            )

        try:
            async for chunk in iter_with_sse_heartbeat(
                run_agent_loop(body.message.strip(), body.history),
            ):
                for event, data in _parse_sse_events(chunk):
                    if event == "delta":
                        assistant_parts.append(str(data.get("text") or ""))
                    elif event == "tool":
                        tools_acc.append(data)
                        tid = str(data.get("id") or data.get("name") or "")
                        if data.get("status") == "start" and tid:
                            tool_calls_acc.append({
                                "id": tid,
                                "type": "function",
                                "function": {
                                    "name": data.get("name") or "",
                                    "arguments": json.dumps(
                                        data.get("args") or {},
                                        ensure_ascii=False,
                                    ),
                                },
                            })
                    elif event == "done":
                        await flush_persist()
                if await request.is_disconnected():
                    logger.warning("client disconnected")
                    await flush_persist()
                    yield format_sse("done", {
                        "ok": False,
                        "ts": int(time.time()),
                        "model": get_llm_model_meta(),
                        "note": CLIENT_DISCONNECTED_NOTE,
                        "code": CLIENT_DISCONNECTED_CODE,
                        "session_id": session_id,
                    })
                    break
                yield _inject_session_id(chunk, session_id)
            else:
                await flush_persist()
                logger.info("chat done")
        except asyncio.CancelledError:
            logger.warning("client cancelled")
            try:
                await flush_persist()
            except Exception:
                pass
            try:
                yield format_sse("done", {
                    "ok": False,
                    "ts": int(time.time()),
                    "model": get_llm_model_meta(),
                    "note": CLIENT_DISCONNECTED_NOTE,
                    "code": CLIENT_DISCONNECTED_CODE,
                    "session_id": session_id,
                })
            except (asyncio.CancelledError, GeneratorExit):
                raise
            except Exception:
                pass
            return
        except Exception as e:
            logger.exception("agent chat event_generator failed err=%s", type(e).__name__)
            yield format_server_error_sse(e)
        finally:
            _request_id_var.reset(token)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
