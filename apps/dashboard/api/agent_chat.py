"""AI 金融分析师 chat 通道：SSE 流式 + 只读 fin-data 工具 + 读技能。"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, AsyncIterator, Iterable
from urllib.parse import urljoin

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from api.common import read_text_prefix, safe_child_path
from api.model_config import (
    DEFAULT_LLM_BASE_URL,
    DEFAULT_LLM_MODEL,
    llm_model_meta,
    resolve_llm_runtime,
)
from api.skills import SKILLS_DIR

logger = logging.getLogger("dashboard.agent_chat")

router = APIRouter(prefix="/api/agent", tags=["agent-chat"])

# ─── 可配置常量 ──────────────────────────────────────────
MAX_TOOL_ROUNDS = 50
HISTORY_LIMIT = 20
ROUNDS_EXHAUSTED_HINT = "数据已尽力收集，基于现有数据总结如下。"
SKILL_READ_LIMIT = 8192
TOOL_RESULT_LIMIT = 12000
LLM_TIMEOUT_S = 90.0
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
- ASPD 系列（/api/v1/aspd/*、/api/v1/composite/*）用 code=6位数字；Tushare 系列（/api/v1/tushare/*）用 ts_code=XXXX.SZ/.SH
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

## 港股 / 美股 / ETF / 基金 / 期货 / 可转债
- GET /api/v1/tushare/hk/*  GET /api/v1/tushare/us/*  GET /api/v1/tushare/etf/*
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


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=8000)
    history: list[ChatHistoryItem] = Field(default_factory=list)


# ─── Key / URL（永不把 key 写入日志或响应细节） ──────────────
def get_llm_api_key() -> str:
    return str(resolve_llm_runtime().get("api_key") or "")


def missing_key_message() -> str:
    return (
        "未配置大模型密钥：请在右侧栏「大模型配置」填写 API key，"
        "或在 dashboard 进程环境设置 DEEPSEEK_API_KEY / LLM_API_KEY"
        "（不要写进前端、不要写进日志）。"
    )


def get_llm_model() -> str:
    return str(resolve_llm_runtime().get("model") or DEFAULT_LLM_MODEL)


def get_llm_base_url() -> str:
    return str(resolve_llm_runtime().get("base_url") or DEFAULT_LLM_BASE_URL).rstrip("/") or DEFAULT_LLM_BASE_URL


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
def format_sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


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
    return best


# ─── 技能清单 / system prompt ──────────────────────────────
def _skill_description(skill_md: str) -> str:
    for line in skill_md.splitlines()[:40]:
        low = line.lower()
        if "description" in low and ":" in line:
            return line.split(":", 1)[1].strip().strip("\"'")[:180]
    text = " ".join(skill_md.split())
    return text[:180]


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
    lines = [f"- {s.get('slug', '')}: {s.get('description', '')}" for s in items if s.get("slug")]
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
        return {"ok": False, "error": reason}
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
    try:
        if m == "GET":
            resp = await http.get(url, params=q, headers=headers)
        else:
            resp = await http.post(url, params=q, json=body or {}, headers=headers)
    except httpx.TimeoutException:
        return {"ok": False, "error": f"fin-data 超时（{FINDATA_TIMEOUT_S:.0f}s）：{norm}"}
    except httpx.RequestError as e:
        logger.warning("fin_data_query network path=%s err=%s", norm, type(e).__name__)
        return {"ok": False, "error": f"fin-data 不可达：{type(e).__name__}"}
    finally:
        if own_client:
            await http.aclose()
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
        return result
    if name == "read_skill":
        return read_skill(str(arguments.get("slug") or ""))
    return {"ok": False, "error": f"未知工具：{name}"}


def _parse_tool_args(raw: str) -> dict[str, Any]:
    raw = (raw or "").strip() or "{}"
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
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
        if role == "tool" and item.tool_call_id:
            msg["tool_call_id"] = item.tool_call_id
            if item.name:
                msg["name"] = item.name
        out.append(msg)
    return out


async def _finalize_with_collected_data(
    client: httpx.AsyncClient,
    messages: list[dict[str, Any]],
) -> AsyncIterator[str]:
    """轮次耗尽后不再调工具，基于已收集上下文生成最终结论。"""
    yield format_sse("status", {
        "state": "streaming",
        "text": "基于已有数据总结…",
        "model": get_llm_model_meta(),
    })
    yield format_sse("delta", {"text": ROUNDS_EXHAUSTED_HINT + "\n\n"})
    messages.append({
        "role": "user",
        "content": (
            "工具调用轮次已达上限，不要再调用工具。"
            f"{ROUNDS_EXHAUSTED_HINT}请直接给出最终分析。"
        ),
    })
    streamed_any = False
    async for ev in stream_llm_turn(client, messages, tools=None):
        kind = ev.get("type")
        if kind == "error":
            yield format_sse("error", {"message": ev.get("message") or "大模型错误"})
            return
        if kind == "delta":
            streamed_any = True
            yield format_sse("delta", {"text": ev.get("text") or ""})
        elif kind == "stop":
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


async def stream_llm_turn(
    client: httpx.AsyncClient,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None,
) -> AsyncIterator[dict[str, Any]]:
    """产出 {type: delta|tool_calls|error, ...}。不把 key 放入任何 yield。"""
    key = get_llm_api_key()
    if not key:
        yield {"type": "error", "message": missing_key_message(), "http_status": 503}
        return
    url = get_llm_base_url() + "/chat/completions"
    payload: dict[str, Any] = {
        "model": get_llm_model(),
        "messages": messages,
        "stream": True,
        "temperature": 0.2,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    try:
        async with client.stream("POST", url, json=payload, headers=headers) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", "replace")[:400]
                logger.warning("llm http_status=%s", resp.status_code)
                yield {
                    "type": "error",
                    "message": f"大模型接口错误 HTTP {resp.status_code}。请稍后重试。",
                    "http_status": 502,
                }
                logger.debug("llm error body_len=%s", len(body))
                return
            tool_acc: dict[int, dict[str, str]] = {}
            async for chunk in _iter_openai_sse_lines(resp):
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
                    yield {"type": "tool_calls", "tool_calls": calls}
                    return
                if finish == "stop":
                    yield {"type": "stop"}
                    return
            yield {"type": "stop"}
    except httpx.TimeoutException:
        yield {"type": "error", "message": f"大模型请求超时（{LLM_TIMEOUT_S:.0f}s），请稍后重试。"}
    except httpx.RequestError as e:
        logger.warning("llm network err=%s", type(e).__name__)
        yield {"type": "error", "message": "无法连接大模型服务，请检查网络或稍后重试。"}


async def run_agent_loop(
    user_message: str,
    history: list[ChatHistoryItem],
    *,
    llm_client: httpx.AsyncClient | None = None,
) -> AsyncIterator[str]:
    if not get_llm_api_key():
        yield format_sse("error", {"message": missing_key_message(), "code": "missing_llm_key"})
        return

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": build_system_prompt()},
        *_history_to_messages(history),
        {"role": "user", "content": user_message},
    ]
    yield format_sse("status", {
        "state": "thinking",
        "text": "思考中…",
        "model": get_llm_model_meta(),
    })
    own = llm_client is None
    client = llm_client or httpx.AsyncClient(timeout=LLM_TIMEOUT_S)
    try:
        for round_i in range(MAX_TOOL_ROUNDS + 1):
            tool_calls: list[dict[str, Any]] | None = None
            streamed_any = False
            async for ev in stream_llm_turn(client, messages, tools=TOOL_DEFINITIONS):
                kind = ev.get("type")
                if kind == "error":
                    yield format_sse("error", {"message": ev.get("message") or "大模型错误"})
                    return
                if kind == "delta":
                    if not streamed_any:
                        yield format_sse("status", {"state": "streaming", "text": "生成中…"})
                        streamed_any = True
                    yield format_sse("delta", {"text": ev.get("text") or ""})
                elif kind == "tool_calls":
                    tool_calls = ev.get("tool_calls") or []
                elif kind == "stop":
                    break
            if not tool_calls:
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
            messages.append(assistant_msg)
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
                messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": _truncate(_json_safe(result), TOOL_RESULT_LIMIT),
                })
            yield format_sse("status", {"state": "thinking", "text": "已取数，继续分析…"})
        yield format_sse("done", {"ok": True, "ts": int(time.time()), "model": get_llm_model_meta()})
    finally:
        if own:
            await client.aclose()


@router.post("/chat")
async def agent_chat(body: ChatRequest, request: Request):
    if not (body.message or "").strip():
        return JSONResponse({"error": "消息不能为空"}, status_code=400)
    if not get_llm_api_key():
        return JSONResponse({"error": missing_key_message()}, status_code=503)

    async def event_generator() -> AsyncIterator[str]:
        try:
            async for chunk in run_agent_loop(body.message.strip(), body.history):
                if await request.is_disconnected():
                    break
                yield chunk
        except Exception as e:
            logger.exception("agent chat failed err=%s", type(e).__name__)
            yield format_sse("error", {"message": "分析师内部错误，请稍后重试。"})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
