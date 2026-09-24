"""Single-shot stock analysis for the upcoming /ext/v1/analyze surface.

One natural-language question in, one structured Chinese answer out. Reuses
existing identity resolution, tech_snapshot, stock search and chat_completion.
No new data channel, no MySQL writes, no billing.
"""

from __future__ import annotations

import json
import logging
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .asset_identity import resolve_asset_identity
from .asset_registry import get_asset_registry, resolve_asset_reference
from .db import get_conn
from .llm import LLMError, chat_completion
from .model_routing import resolve_default_backend
from .workflow.nodes.base import run_coro

logger = logging.getLogger(__name__)

DISCLAIMER = (
    "本分析基于公开或已接入数据，仅供信息参考，不构成投资建议。投资有风险，请独立判断。"
)
ANALYSIS_SYSTEM_PROMPT = (
    "你是股票分析助手。只用中文、说人话。"
    "全文不超过300字。"
    "必须按这个结构写：先给一句话结论，再写2到3条依据，最后给风险提示。"
    "数值必须带单位（元、%、倍等）。"
    "禁止输出字段代码、内部路径、接口名或技术串。"
    "只使用材料里的事实；材料已标注「未核实/数据缺失」的内容不得编造，必须原样标明。"
    "不要给出买卖指令，也不要装作已经核验缺失数据。"
)
_TZ = ZoneInfo("Asia/Shanghai")
_LLM_TIMEOUT_SEC = 18.0
_SNAPSHOT_DAYS = 120
_MAX_NAME_QUERY = 16
_STOCK_KINDS = frozenset({"equity", "etf", "stock"})
_MARKET_FOR_SNAPSHOT = {"CN": "A", "HK": "HK", "US": "US"}
_QUESTION_PREFIX = re.compile(
    r"^(?:请|麻烦|帮我|帮忙|劳驾)*"
    r"(?:分析一下|分析下|解读一下|研究一下|点评一下|看一下|看看|分析)?"
)
_TRAILING_PARTICLES = re.compile(r"[，。！？、,.!?的吧呢啊呀～\s]+$")
_CJK_NAME = re.compile(r"[\u4e00-\u9fff]{2,8}")
_STOP_PHRASES = frozenset(
    {
        "分析一下",
        "分析下",
        "解读一下",
        "研究一下",
        "点评一下",
        "看一下",
        "帮我分析",
        "麻烦分析",
        "怎么样",
        "怎么看",
        "如何看",
    }
)
_CROSS_ZH = {"golden": "金叉", "dead": "死叉", "none": "未交叉"}
_ALIGN_ZH = {"golden": "多头排列", "bear": "空头排列", "mixed": "均线纠结"}
_VS_ZH = {"above": "站上", "below": "跌破"}
_VOL_ZH = {"heavy": "放量", "light": "缩量", "normal": "量能正常"}
_MISSING = "未核实/数据缺失"
_UNRESOLVED = (
    "没能确定要分析哪只股票。请直接说股票名称或代码，例如「贵州茅台」或「600519」。"
)
_UNSUPPORTED = "当前只支持股票（含场内ETF）的单次分析，暂不支持该标的。"


@dataclass(frozen=True)
class AnalysisTarget:
    """Resolved listing used by the one-shot analyzer."""

    symbol: str
    name: str | None
    market: str
    asset_kind: str
    reason: str = ""


def _now_text() -> str:
    return datetime.now(_TZ).isoformat(timespec="seconds")


def _payload(
    answer: str,
    *,
    symbol: str | None = None,
    name: str | None = None,
    generated_at: str | None = None,
) -> dict[str, str | None]:
    return {
        "answer": str(answer or "").strip() or _UNRESOLVED,
        "symbol": symbol,
        "name": name,
        "generated_at": generated_at or _now_text(),
        "disclaimer": DISCLAIMER,
    }


def _clean_query(text: str) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).strip()
    value = _QUESTION_PREFIX.sub("", value).strip()
    return _TRAILING_PARTICLES.sub("", value).strip()


def _name_queries(question: str) -> list[str]:
    text = unicodedata.normalize("NFKC", str(question or "")).strip()
    queries: list[str] = []
    cleaned = _clean_query(text)
    if cleaned and cleaned not in _STOP_PHRASES:
        queries.append(cleaned)
    for match in _CJK_NAME.finditer(text):
        token = match.group(0)
        if token in _STOP_PHRASES or token in queries:
            continue
        queries.append(token)
    if text and text not in queries:
        queries.append(text)
    return [item for item in queries if 1 <= len(item) <= 32][:6]


def _snapshot_market(market: str | None) -> str | None:
    key = str(market or "").strip().upper()
    if key in {"A", "HK", "US"}:
        return key
    return _MARKET_FOR_SNAPSHOT.get(key)


def _is_stock_kind(kind: str | None) -> bool:
    return str(kind or "").strip().lower() in _STOCK_KINDS


def _target_from_identity(
    resolution, *, name: str | None = None, reason: str = ""
) -> AnalysisTarget | None:
    if resolution is None or not getattr(resolution, "resolved", False):
        return None
    identity = resolution.identity
    if identity is None or not _is_stock_kind(identity.asset_kind):
        return None
    market = _snapshot_market(identity.market)
    if market is None:
        return None
    symbol = (
        identity.output("ts_code")
        or identity.normalized_code
        or str(resolution.normalized_code or "")
    ).strip()
    if not symbol:
        return None
    return AnalysisTarget(
        symbol=symbol,
        name=(name or identity.name or "").strip() or None,
        market=market,
        asset_kind=identity.asset_kind,
        reason=reason or resolution.source,
    )


def _target_from_reference(
    reference, *, name: str | None = None
) -> AnalysisTarget | None:
    if reference is None or not _is_stock_kind(reference.asset_type):
        return None
    market = _snapshot_market(reference.market)
    if market is None:
        return None
    symbol = (
        reference.output("ts_code") or reference.canonical or reference.code
    ).strip()
    if not symbol:
        return None
    return AnalysisTarget(
        symbol=symbol,
        name=(name or "").strip() or None,
        market=market,
        asset_kind=reference.asset_type,
        reason=reference.rule_id,
    )


def _target_from_row(row: dict[str, Any], *, reason: str) -> AnalysisTarget | None:
    raw = str(
        row.get("ts_code")
        or row.get("symbol")
        or row.get("code")
        or row.get("canonical")
        or ""
    ).strip()
    if not raw:
        return None
    name = str(row.get("name") or row.get("csname") or "").strip() or None
    kind = str(row.get("asset_kind") or row.get("type") or "equity")
    if kind.lower() in {"hk", "us"}:
        kind = "equity"
    resolution = resolve_asset_identity(
        raw,
        market=str(row.get("market") or "") or None,
        exchange=str(row.get("exchange") or "") or None,
        asset_kind=kind if _is_stock_kind(kind) else "equity",
        records=[row],
    )
    target = _target_from_identity(resolution, name=name, reason=reason)
    if target is not None:
        return target
    reference = resolve_asset_reference(raw)
    return _target_from_reference(reference, name=name)


def _entities_from_catalog(question: str) -> list[AnalysisTarget]:
    """Read-only name/code hits from the existing security catalog adapter."""
    try:
        from .intent_classifier import resolve_routing_entities
    except ImportError:
        return []
    try:
        entities = resolve_routing_entities(question, user_id=0)
    except Exception:
        logger.warning("catalog entity extraction skipped", exc_info=True)
        return []
    found: list[AnalysisTarget] = []
    for entity in entities:
        code = str(getattr(entity, "code", "") or "").strip()
        name = str(getattr(entity, "name", "") or "").strip() or None
        kind = str(getattr(entity, "entity_type", "") or "stock")
        if not code:
            continue
        target = _target_from_row(
            {"ts_code": code, "name": name or "", "type": kind},
            reason="security_catalog",
        )
        if target is not None:
            found.append(target)
    return found


def _parse_search_payload(raw: str) -> list[dict[str, Any]]:
    text = str(raw or "").strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return []
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("items")
        if not isinstance(rows, list) and isinstance(payload.get("data"), dict):
            rows = payload["data"].get("items")
    else:
        rows = None
    return [dict(row) for row in (rows or []) if isinstance(row, dict)]


def _search_catalog(query: str) -> list[AnalysisTarget]:
    """Search the local directory, excluding off-exchange funds and metals."""
    q = str(query or "").strip().lower()
    if not q or len(q) > 64:
        return []
    like = f"%{q}%"
    prefix = f"{q}%"
    try:
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT code, name, type, market, exchange
                FROM security_catalog
                WHERE (kw LIKE ? OR lower(code) LIKE ? OR lower(name) LIKE ?)
                  AND (
                    lower(type) IN ('stock', 'hk', 'us')
                    OR (
                        lower(type) = 'fund'
                        AND upper(exchange) IN
                            ('SH', 'SZ', 'BJ', 'XSHG', 'XSHE', 'SSE', 'SZSE', 'BSE')
                        AND lower(code) NOT LIKE '%.of'
                    )
                  )
                ORDER BY
                    CASE WHEN lower(code) LIKE ? THEN 0 ELSE 1 END,
                    CASE WHEN lower(name) LIKE ? THEN 0 ELSE 1 END,
                    code
                LIMIT ?
                """,
                (like, like, like, prefix, like, 5),
            ).fetchall()
    except Exception:
        logger.warning("catalog name search failed q=%s", q, exc_info=True)
        return []
    found: list[AnalysisTarget] = []
    seen: set[str] = set()
    for row in rows:
        record = dict(row)
        # The catalog stores exchange-listed ETF/LOF rows as "fund".
        if str(record.get("type") or "").lower() == "fund":
            record["asset_kind"] = "etf"
        target = _target_from_row(record, reason="security_catalog")
        if target is None or target.symbol in seen:
            continue
        seen.add(target.symbol)
        found.append(target)
    return found


def _search_name(query: str) -> list[AnalysisTarget]:
    """Prefer the local directory, then reuse the existing stock-search tool."""
    q = str(query or "").strip()
    if not q or len(q) > 64:
        return []
    catalog = _search_catalog(q)
    if catalog:
        return catalog
    try:
        from .agent_tools import _h_stock_search
    except ImportError:
        return []
    try:
        raw = run_coro(_h_stock_search({"q": q, "limit": 5}))
    except Exception:
        logger.warning("stock name search failed q=%s", q, exc_info=True)
        return []
    found: list[AnalysisTarget] = []
    seen: set[str] = set()
    for row in _parse_search_payload(str(raw)):
        target = _target_from_row(row, reason="stock_search")
        if target is None or target.symbol in seen:
            continue
        seen.add(target.symbol)
        found.append(target)
    return found


def _pick_unique(
    candidates: list[AnalysisTarget],
) -> AnalysisTarget | list[AnalysisTarget] | None:
    unique: list[AnalysisTarget] = []
    seen: set[str] = set()
    for item in candidates:
        if item.symbol in seen:
            continue
        seen.add(item.symbol)
        unique.append(item)
    if not unique:
        return None
    if len(unique) == 1:
        return unique[0]
    return unique


def resolve_analysis_target(
    question: str, symbol: str | None = None
) -> AnalysisTarget | list[AnalysisTarget] | None:
    """Prefer an explicit symbol, otherwise extract one from the question."""
    raw_symbol = str(symbol or "").strip()
    if raw_symbol:
        target = _target_from_identity(
            resolve_asset_identity(raw_symbol), reason="symbol_param"
        ) or _target_from_reference(resolve_asset_reference(raw_symbol))
        if target is not None:
            return target
        named = _pick_unique(_search_name(raw_symbol))
        if named is not None:
            return named
        return None

    text = str(question or "").strip()
    if not text:
        return None
    target = _target_from_identity(
        resolve_asset_identity(text), reason="question_identity"
    )
    if target is not None:
        return target
    located = get_asset_registry().find_references(text)
    refs = [_target_from_reference(item.reference) for item in located]
    picked = _pick_unique([item for item in refs if item is not None])
    if picked is not None:
        return picked
    catalog = _pick_unique(_entities_from_catalog(text))
    if catalog is not None:
        return catalog
    for query in _name_queries(text):
        if len(query) > _MAX_NAME_QUERY and query != _clean_query(text):
            continue
        named = _pick_unique(_search_name(query))
        if named is not None:
            return named
    return None


def _load_tech_snapshot():
    import importlib.util
    import sys
    from pathlib import Path

    script = (
        Path(__file__).resolve().parent.parent
        / "templates"
        / "task_scripts"
        / "tech_snapshot.py"
    )
    parent = str(script.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    spec = importlib.util.spec_from_file_location("myfund_ext_tech_snapshot", script)
    if spec is None or spec.loader is None:
        raise RuntimeError("tech_snapshot unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fetch_min_snapshot(symbol: str, market: str | None = None) -> dict[str, Any]:
    """Reuse tech_snapshot.snapshot; never invent a replacement feed."""
    tech = _load_tech_snapshot()
    return dict(tech.snapshot(symbol, market, days=_SNAPSHOT_DAYS) or {})


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _fmt_number(value: Any, unit: str, *, digits: int = 2) -> str:
    number = _number(value)
    if number is None:
        return _MISSING
    return f"{number:.{digits}f}{unit}"


def _fmt_label(value: Any, mapping: dict[str, str]) -> str:
    key = str(value or "").strip()
    if not key:
        return _MISSING
    return mapping.get(key, _MISSING)


def _snapshot_facts(data: dict[str, Any]) -> tuple[list[str], list[str]]:
    facts: list[str] = []
    gaps: list[str] = []

    def add(label: str, text: str) -> None:
        if text == _MISSING:
            gaps.append(label)
        else:
            facts.append(f"{label}：{text}")

    add("现价", _fmt_number(data.get("last"), " 元"))
    add("涨跌幅", _fmt_number(data.get("change_percent"), "%"))
    add("5日均线", _fmt_number(data.get("ma5"), " 元"))
    add("20日均线", _fmt_number(data.get("ma20"), " 元"))
    add("相对20日均线", _fmt_label(data.get("price_vs_ma20"), _VS_ZH))
    add("均线形态", _fmt_label(data.get("ma_align"), _ALIGN_ZH))
    add("MACD", _fmt_label(data.get("macd_cross"), _CROSS_ZH))
    add("量能", _fmt_label(data.get("vol_state"), _VOL_ZH))
    add("14日相对强弱", _fmt_number(data.get("rsi14"), ""))
    return facts, gaps


def build_analysis_messages(
    question: str,
    target: AnalysisTarget,
    snapshot: dict[str, Any] | None,
    gaps: list[str] | None = None,
) -> list[dict[str, str]]:
    data = dict(snapshot or {})
    facts, computed_gaps = _snapshot_facts(data)
    missing = list(gaps or [])
    for item in computed_gaps:
        if item not in missing:
            missing.append(item)
    name = (target.name or str(data.get("name") or "")).strip() or "未核实/数据缺失"
    as_of = str(data.get("as_of") or "").strip() or _MISSING
    lines = [
        f"用户问题：{str(question or '').strip() or '（空）'}",
        f"标的：{name}（{target.symbol}）",
        f"数据时间：{as_of}",
        "",
        "已核实数据：",
    ]
    lines.extend(f"- {item}" for item in facts) if facts else lines.append(
        f"- {_MISSING}"
    )
    lines.extend(["", "缺失数据（必须标注「未核实/数据缺失」，禁止编造）："])
    lines.extend(f"- {item}" for item in missing) if missing else lines.append("- 无")
    lines.append("")
    lines.append("请按系统要求输出不超过300字的中文分析。")
    return [
        {"role": "system", "content": ANALYSIS_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(lines)},
    ]


def _fallback_answer(
    target: AnalysisTarget, snapshot: dict[str, Any], gaps: list[str]
) -> str:
    data = dict(snapshot or {})
    name = (target.name or str(data.get("name") or target.symbol)).strip()
    facts, computed = _snapshot_facts(data)
    missing = list(dict.fromkeys([*gaps, *computed]))
    if not facts:
        body = (
            f"结论：{name}的关键行情未核实/数据缺失，当前无法给出价格判断。\n"
            "依据：现价、涨跌幅等最小数据集均未取得。\n"
            "风险提示：在数据补齐前不要把本次结果当成交易依据。"
        )
    else:
        fact_text = "；".join(facts[:3])
        gap_text = "、".join(missing[:4]) if missing else "无"
        body = (
            f"结论：根据已核实数据，{name}{facts[0].split('：', 1)[-1]}。\n"
            f"依据：{fact_text}。\n"
            f"风险提示：{gap_text}仍为未核实/数据缺失，结论仅供参考。"
        )
    return body


def _invoke_llm(messages: list[dict[str, str]]) -> str:
    import asyncio

    async def generate() -> dict[str, Any]:
        return await asyncio.wait_for(
            chat_completion(
                resolve_default_backend(),
                messages,
                stream=False,
                max_tokens=768,
                temperature=0.2,
                thinking={"type": "disabled"},
            ),
            timeout=_LLM_TIMEOUT_SEC,
        )

    result = run_coro(generate())
    if not isinstance(result, dict):
        raise LLMError("chat_completion 返回非对象")
    content = result.get("content")
    if not isinstance(content, str) or not content.strip():
        raise LLMError("模型未返回有效正文")
    return content.strip()


def _ambiguous_answer(candidates: list[AnalysisTarget]) -> str:
    parts = []
    for item in candidates[:5]:
        label = item.name or item.symbol
        parts.append(f"{label}（{item.symbol}）")
    return "找到多个可能标的，请补充更完整的名称或代码：" + "、".join(parts) + "。"


def run_analysis(
    question: str,
    symbol: str | None = None,
    *,
    idempotency_key: str | None = None,
) -> dict[str, str | None]:
    """Run one stock analysis. Never raises to the caller.

    ``idempotency_key`` is the pay order number. direct 不传。结果是否重放由
    订单行决定，这里不写 ext_pay_order。
    """
    del idempotency_key
    generated_at = _now_text()
    try:
        resolved = resolve_analysis_target(question, symbol)
    except Exception:
        logger.warning("analysis target resolution failed", exc_info=True)
        resolved = None
    if isinstance(resolved, list):
        return _payload(
            _ambiguous_answer(resolved),
            generated_at=generated_at,
        )
    if resolved is None:
        return _payload(_UNRESOLVED, generated_at=generated_at)
    if not _is_stock_kind(resolved.asset_kind):
        return _payload(
            _UNSUPPORTED,
            symbol=resolved.symbol,
            name=resolved.name,
            generated_at=generated_at,
        )

    snapshot: dict[str, Any] = {}
    gaps: list[str] = []
    try:
        snapshot = fetch_min_snapshot(resolved.symbol, resolved.market) or {}
    except Exception:
        logger.warning(
            "tech snapshot unavailable symbol=%s", resolved.symbol, exc_info=True
        )
        snapshot = {}
        gaps = ["现价", "涨跌幅", "关键技术位"]
    name = (resolved.name or str(snapshot.get("name") or "")).strip() or None
    target = AnalysisTarget(
        symbol=resolved.symbol,
        name=name,
        market=resolved.market,
        asset_kind=resolved.asset_kind,
        reason=resolved.reason,
    )
    messages = build_analysis_messages(question, target, snapshot, gaps)
    try:
        answer = _invoke_llm(messages)
    except Exception:
        logger.warning("analysis llm failed symbol=%s", target.symbol, exc_info=True)
        answer = _fallback_answer(target, snapshot, gaps)
    return _payload(
        answer,
        symbol=target.symbol,
        name=target.name,
        generated_at=generated_at,
    )


__all__ = [
    "ANALYSIS_SYSTEM_PROMPT",
    "DISCLAIMER",
    "AnalysisTarget",
    "build_analysis_messages",
    "fetch_min_snapshot",
    "resolve_analysis_target",
    "run_analysis",
]
