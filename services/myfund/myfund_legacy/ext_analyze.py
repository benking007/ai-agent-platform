"""Single-shot stock or listed-fund brief for /ext/v1/analyze.

One question in, one short Chinese brief out: a stance, evidence that cites
numbers already in the material, and when that judgment stops holding. Reuses
identity resolution, tech_snapshot, stock search and chat_completion. Wording
is excerpted per question from the in-repo stock guides. Factor percentiles,
money flow and financial statements stay marked missing; this entry does not
open another data feed. No MySQL writes, no billing.
"""

from __future__ import annotations

import json
import logging
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.asset_identity import resolve_asset_identity
from app.asset_registry import get_asset_registry, resolve_asset_reference
from app.db import get_conn, table_columns
from app.llm import LLMError
from app.model_routing import resolve_default_backend
from app.workflow.nodes.base import run_coro

logger = logging.getLogger(__name__)

DISCLAIMER = (
    "本分析基于公开或已接入数据，仅供信息参考，不构成投资建议。投资有风险，请独立判断。"
)
ANALYSIS_SYSTEM_PROMPT = (
    "你是股票分析助手。只用中文、说人话。"
    "这是一份仍然短的结构化简报，不是研报。"
    "必须使用这三个小标题：结论、依据、失效。"
    "结论用关注、观察或回避三档之一概括判断，并点明标的。"
    "不要展开公司沿革、行业长文、情景表或监测清单。"
    "依据分条写。每条先标明「事实」或「推断」。"
    "事实只能引用材料里的数字，并带单位（元、%、倍等）。"
    "推断必须从这些事实推出来，不能另编数字。"
    "失效要写清什么情况下这个判断不再成立，包括触发条件。"
    "可以写关注、观察或回避，不要写成买入、卖出、加仓或减仓指令。"
    "材料已标注「未核实/数据缺失」的内容必须原样标明，不得编造，不得写成 0。"
    "禁止输出字段代码、内部路径、接口名、表名或技术串。"
    "只使用材料里的事实，不要装作已经核验缺失数据。"
)
_TZ = ZoneInfo("Asia/Shanghai")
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
_BOLL_POS_ZH = {
    "mid": "正在中轨",
    "upper": "触及或站上上轨",
    "lower": "触及或跌破下轨",
    "inside": "处在上下轨之间",
}
_BOLL_BREAK_ZH = {"up": "收在上轨之外", "down": "收在下轨之外", "none": "未突破轨道"}
_SOURCE_ZH = {"realtime": "盘中", "daily": "最近收盘"}
_ADJ_ZH = {"qfq": "前复权", "hfq": "后复权", "none": "不复权"}
_MISSING = "未核实/数据缺失"
# 这条入口今天只有技术快照。因子分位、资金筹码、财务没有另接数据源。
_ENTRY_GAPS = ("因子与市场分位", "资金与筹码", "财务与基本面")
_FACT_GROUPS: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
    (
        "行情",
        (
            ("现价", "last", "yuan"),
            ("前收", "prev_close", "yuan"),
            ("涨跌幅", "change_percent", "pct"),
            ("报价时点", "price_source", "price_source"),
            ("复权", "adj", "adj"),
        ),
    ),
    (
        "均线",
        (
            ("5日均线", "ma5", "yuan"),
            ("10日均线", "ma10", "yuan"),
            ("20日均线", "ma20", "yuan"),
            ("60日均线", "ma60", "yuan"),
            ("均线形态", "ma_align", "align"),
            ("相对20日均线", "price_vs_ma20", "vs"),
            ("5日与20日均线", "ma5_cross_ma20", "cross"),
        ),
    ),
    (
        "量能",
        (
            ("成交量", "vol", "volume"),
            ("5日均量", "vol_ma5", "volume"),
            ("5日量能比", "vol_ratio_5d", "ratio"),
            ("量能", "vol_state", "vol"),
        ),
    ),
    (
        "MACD",
        (
            ("MACD快线", "macd_dif", "yuan"),
            ("MACD信号线", "macd_dea", "yuan"),
            ("MACD柱", "macd_hist", "yuan"),
            ("MACD交叉", "macd_cross", "cross"),
        ),
    ),
    (
        "随机指标",
        (
            ("随机指标K", "kdj_k", "index"),
            ("随机指标D", "kdj_d", "index"),
            ("随机指标J", "kdj_j", "index"),
            ("随机指标交叉", "kdj_cross", "cross"),
        ),
    ),
    (
        "相对强弱",
        (
            ("6日相对强弱", "rsi6", "index"),
            ("14日相对强弱", "rsi14", "index"),
        ),
    ),
    (
        "布林",
        (
            ("布林上轨", "boll_upper", "yuan"),
            ("布林中轨", "boll_mid", "yuan"),
            ("布林下轨", "boll_lower", "yuan"),
            ("布林位置", "boll_pos", "boll_pos"),
            ("布林突破", "boll_break", "boll_break"),
        ),
    ),
    (
        "估值",
        (
            ("市盈率TTM", "pe_ttm", "times"),
            ("市盈率", "pe", "times"),
            ("市净率", "pb", "times"),
            ("总市值", "total_mv", "mv"),
        ),
    ),
    (
        "交易",
        (
            ("换手率", "turnover_rate", "pct"),
            ("量比", "volume_ratio", "ratio"),
        ),
    ),
)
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
    governance_flag: str = ""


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
    coarse = str(row.get("instrument_type") or "").strip().lower()
    if coarse:
        kind = coarse
    else:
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
        from app.intent_classifier import resolve_routing_entities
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
            columns = table_columns(conn, "security_catalog")
            extra = ", instrument_type" if "instrument_type" in columns else ""
            rows = conn.execute(
                f"""
                SELECT code, name, type, market, exchange{extra}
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


def _master_items_for_query(query: str) -> list[dict[str, Any]] | None:
    """主表行。None 表示主表不可用，空列表表示没有命中。"""
    from app.asset_identity import get_asset_identity_resolver
    from app.dossier_identity import fetch_instrument_items

    resolver = get_asset_identity_resolver()
    preview = resolver.resolve(query)
    probes: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for identity in preview.candidates:
        if identity.market == "CN":
            api_market = "A"
        elif identity.market in {"HK", "US"}:
            api_market = identity.market
        else:
            continue
        code = identity.normalized_code.upper()
        key = (api_market, code)
        if not code or key in seen:
            continue
        seen.add(key)
        probes.append(key)
        if len(probes) >= 4:
            break
    if not probes:
        return fetch_instrument_items(
            {"name": query, "limit": 5, "include_quarantine": True}
        )
    found: list[dict[str, Any]] = []
    failures = 0
    for api_market, code in probes:
        rows = fetch_instrument_items(
            {
                "market": api_market,
                "code": code,
                "limit": 5,
                "include_quarantine": True,
            }
        )
        if rows is None:
            failures += 1
            continue
        found.extend(rows)
    if failures == len(probes) and not found:
        return None
    return found


def _target_from_master_row(row: dict[str, Any]) -> AnalysisTarget | None:
    """主表一行变成分析标的。粗类为空时沿用 equity，不用名称猜 ETF/指数。"""
    from app.dossier_identity import master_view

    market = str(row.get("market") or "").upper()
    code = str(row.get("code") or "").strip().upper()
    symbol = str(row.get("symbol") or "").strip().upper()
    if market in {"SH", "SZ", "BJ"}:
        snap = "A"
        ts_code = symbol if symbol.endswith(f".{market}") else f"{code}.{market}"
    elif market == "HK":
        snap = "HK"
        if code.isdigit():
            code = code.zfill(5)
        ts_code = symbol if symbol.endswith(".HK") else f"{code}.HK"
    elif market == "US":
        snap = "US"
        if code.endswith(".US"):
            code = code[:-3]
        ts_code = code or symbol.removesuffix(".US")
    else:
        return None
    if not ts_code:
        return None
    view = master_view(row) or {}
    if view.get("governance_flag") == "quarantine":
        kind = "quarantine"
    elif view.get("instrument_type"):
        kind = str(view["instrument_type"])
    else:
        kind = "equity"
    return AnalysisTarget(
        symbol=ts_code,
        name=str(view.get("name") or "").strip() or None,
        market=snap,
        asset_kind=kind,
        reason="core_instruments",
        governance_flag=str(view.get("governance_flag") or ""),
    )


def _merge_master_target(
    target: AnalysisTarget | None, row: dict[str, Any]
) -> AnalysisTarget | None:
    fresh = _target_from_master_row(row)
    if fresh is None:
        return target
    if target is None:
        return fresh
    if target.symbol.split(".")[0].upper() != fresh.symbol.split(".")[0].upper():
        return target
    kind = target.asset_kind
    if fresh.governance_flag == "quarantine":
        kind = "quarantine"
    elif fresh.asset_kind in {"equity", "etf", "index", "other"} and (
        fresh.reason == "core_instruments"
    ):
        # 粗类为空时 _target_from_master_row 仍写成 equity，这时保留原细类。
        from app.dossier_identity import master_view

        view = master_view(row) or {}
        if view.get("instrument_type"):
            kind = str(view["instrument_type"])
    return AnalysisTarget(
        symbol=fresh.symbol or target.symbol,
        name=fresh.name or target.name,
        market=target.market or fresh.market,
        asset_kind=kind,
        reason="core_instruments",
        governance_flag=fresh.governance_flag,
    )


def _prefer_master_target(target: AnalysisTarget | None, query: str):
    rows = _master_items_for_query(query)
    if not rows:
        return target
    merged: list[AnalysisTarget] = []
    seen: set[str] = set()
    for row in rows:
        item = _merge_master_target(target, row)
        if item is None or item.symbol in seen:
            continue
        seen.add(item.symbol)
        merged.append(item)
    if not merged:
        return target
    if len(merged) == 1:
        return merged[0]
    return merged


def _search_name(query: str) -> list[AnalysisTarget]:
    """Prefer master, then the local directory, then stock-search."""
    q = str(query or "").strip()
    if not q or len(q) > 64:
        return []
    master_rows = _master_items_for_query(q)
    if master_rows:
        found: list[AnalysisTarget] = []
        seen: set[str] = set()
        for row in master_rows:
            target = _target_from_master_row(row)
            if target is None or target.symbol in seen:
                continue
            seen.add(target.symbol)
            found.append(target)
        if found:
            return found
    catalog = _search_catalog(q)
    if catalog:
        return catalog
    try:
        from app.agent_tools import _h_stock_search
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
        preferred = _prefer_master_target(target, raw_symbol)
        if isinstance(preferred, list):
            return preferred
        if preferred is not None:
            return preferred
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
        preferred = _prefer_master_target(target, target.symbol)
        if isinstance(preferred, list):
            return preferred
        return preferred or target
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

    from app.config import TASK_SCRIPTS_TEMPLATE_DIR

    script = TASK_SCRIPTS_TEMPLATE_DIR / "tech_snapshot.py"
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


def _fmt_kind(kind: str, value: Any, market: str | None) -> str:
    if kind == "yuan":
        return _fmt_number(value, " 元")
    if kind == "pct":
        return _fmt_number(value, "%")
    if kind in {"times", "ratio"}:
        return _fmt_number(value, " 倍")
    if kind == "mv":
        return _fmt_number(value, " 万元")
    if kind == "index":
        return _fmt_number(value, "")
    if kind == "volume":
        unit = " 手" if str(market or "A").upper() == "A" else " 百股"
        return _fmt_number(value, unit)
    if kind == "cross":
        return _fmt_label(value, _CROSS_ZH)
    if kind == "align":
        return _fmt_label(value, _ALIGN_ZH)
    if kind == "vs":
        return _fmt_label(value, _VS_ZH)
    if kind == "vol":
        return _fmt_label(value, _VOL_ZH)
    if kind == "boll_pos":
        return _fmt_label(value, _BOLL_POS_ZH)
    if kind == "boll_break":
        return _fmt_label(value, _BOLL_BREAK_ZH)
    if kind == "price_source":
        return _fmt_label(value, _SOURCE_ZH)
    if kind == "adj":
        return _fmt_label(value, _ADJ_ZH)
    return _MISSING


def _snapshot_facts(
    data: dict[str, Any], market: str | None = None
) -> tuple[list[str], list[str]]:
    """Keep calculated readings. Missing stays missing; never coerce to 0."""
    facts: list[str] = []
    gaps: list[str] = []
    for _group, rows in _FACT_GROUPS:
        for label, key, kind in rows:
            text = _fmt_kind(kind, data.get(key), market)
            if text == _MISSING:
                gaps.append(label)
            else:
                facts.append(f"{label}：{text}")
    return facts, gaps


def _grouped_facts(
    data: dict[str, Any], market: str | None
) -> tuple[list[str], list[str]]:
    lines: list[str] = []
    gaps: list[str] = []
    for group, rows in _FACT_GROUPS:
        group_lines: list[str] = []
        for label, key, kind in rows:
            text = _fmt_kind(kind, data.get(key), market)
            if text == _MISSING:
                gaps.append(label)
            else:
                group_lines.append(f"- {label}：{text}")
        if group_lines:
            lines.append(group)
            lines.extend(group_lines)
    return lines, gaps


_HEADING_RE = re.compile(r"^(#{2,3})\s+(.+?)\s*$", re.MULTILINE)
_LEAK_RE = re.compile(
    r"/api/|tushare|daily-basic|stock_dossier|`[^`]*`|SKILL\.md|mcp_|fin_data_",
    re.IGNORECASE,
)
_OUTLINE_MAX_CHARS = 2400
_DOMAIN_BY_QUESTION: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"贵(?!州)|估值|市盈|市净|便宜|性价比"), "域一：估值成长质量"),
    (re.compile(r"财务|盈利|赚钱|质地|毛利|基本面|成长|ROE", re.I), "域一：估值成长质量"),
    (
        re.compile(
            r"涨|跌|走势|技术|均线|动量|强弱|MACD|KDJ|布林|超买|超卖|放量|缩量",
            re.I,
        ),
        "域二：动量技术择时",
    ),
    (re.compile(r"资金|筹码|主力|北向|融资|股东|龙虎"), "域三：资金筹码股东热度事件"),
    (re.compile(r"风险|波动|回撤|贝塔|夏普"), "域四：风险收益"),
)
_FRAMEWORK_FILES = (
    "STOCK_ANALYSIS_GUIDE.md",
    "skills/stock-diagnose/SKILL.md",
    "skills/factor-reading/SKILL.md",
)


def _service_root() -> Path:
    from app.config import SERVICE_DIR

    return SERVICE_DIR


@lru_cache(maxsize=4)
def _read_framework(relative: str) -> str:
    if relative not in _FRAMEWORK_FILES:
        return ""
    path = _service_root() / relative
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        logger.warning("analysis framework unreadable")
        return ""


def _section(text: str, title_needle: str) -> str:
    matches = list(_HEADING_RE.finditer(text))
    for index, match in enumerate(matches):
        if title_needle not in match.group(2):
            continue
        level = len(match.group(1))
        end = len(text)
        for later in matches[index + 1 :]:
            if len(later.group(1)) <= level:
                end = later.start()
                break
        return text[match.end() : end]
    return ""


def _clean_lines(body: str) -> list[str]:
    lines: list[str] = []
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith(("```", "|", ">")):
            continue
        if _LEAK_RE.search(line):
            continue
        lines.append(line)
    return lines


def _trap_lines(body: str) -> list[str]:
    marker = "**失效与陷阱**"
    index = body.find(marker)
    if index < 0:
        return []
    rest = body[index + len(marker) :].lstrip("：: \n")
    chunk: list[str] = []
    for raw in rest.splitlines():
        stripped = raw.strip()
        if stripped.startswith(("### ", "## ")):
            break
        if stripped.startswith("**") and stripped.endswith("**") and len(stripped) > 4:
            break
        chunk.append(raw)
    return _clean_lines("\n".join(chunk))


def _tier_lines(diagnose: str) -> list[str]:
    body = "\n".join(
        (
            _section(diagnose, "评分卡与结论结构"),
            _section(diagnose, "结论必须条件化"),
        )
    )
    kept: list[str] = []
    for line in _clean_lines(body):
        if "不触发" in line:
            continue
        if re.search(r"三档|触发条件|失效边界|关注：|观察：|回避：", line):
            kept.append(line)
    return kept


def _gap_rule_lines(factor: str) -> list[str]:
    kept: list[str] = []
    for line in _clean_lines(_section(factor, "阈值与口径原则")):
        if re.search(r"缺失|暂无读数|不得写成|禁止混比", line):
            kept.append(line)
    return kept


def _boundary_lines(guide: str) -> list[str]:
    kept: list[str] = []
    pattern = re.compile(r"不单独|不要用单日")
    for needle in ("模块 D：", "模块 B："):
        for line in _clean_lines(_section(guide, needle)):
            for sentence in re.split(r"(?<=。)", line):
                text = sentence.strip()
                if text and pattern.search(text):
                    kept.append(text)
    return kept


def _domains_for_question(question: str) -> list[str]:
    found: list[str] = []
    text = str(question or "")
    for pattern, title in _DOMAIN_BY_QUESTION:
        if len(found) >= 2:
            break
        if title in found or pattern.search(text) is None:
            continue
        found.append(title)
    return found


def select_brief_outline(question: str) -> str:
    """Excerpt the brief structure this question needs. Never the whole guide."""
    guide = _read_framework("STOCK_ANALYSIS_GUIDE.md")
    diagnose = _read_framework("skills/stock-diagnose/SKILL.md")
    factor = _read_framework("skills/factor-reading/SKILL.md")
    chunks: list[str] = []

    def add(title: str, lines: list[str]) -> None:
        if lines:
            chunks.append(title)
            chunks.extend(lines)

    add("事实和推断", _clean_lines(_section(guide, "证据标签")))
    add("关注观察回避", _tier_lines(diagnose))
    add("缺数", _gap_rule_lines(factor))
    add("边界", [line for line in _boundary_lines(guide) if not line.startswith("- **")])
    for title in _domains_for_question(question):
        add(title, _trap_lines(_section(factor, title)))
    text = "\n".join(chunks).strip()
    if len(text) > _OUTLINE_MAX_CHARS:
        text = text[:_OUTLINE_MAX_CHARS].rsplit("\n", 1)[0].strip()
    if text:
        return text
    return (
        "事实和推断分开写。结论用关注、观察或回避。"
        "写明触发与失效。缺数标未核实/数据缺失，不要写成 0。"
    )


def build_analysis_messages(
    question: str,
    target: AnalysisTarget,
    snapshot: dict[str, Any] | None,
    gaps: list[str] | None = None,
) -> list[dict[str, str]]:
    data = dict(snapshot or {})
    verified, computed_gaps = _grouped_facts(data, target.market)
    missing: list[str] = []
    for item in [*(gaps or []), *computed_gaps, *_ENTRY_GAPS]:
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
    lines.extend(verified) if verified else lines.append(f"- {_MISSING}")
    lines.extend(["", "缺失数据（必须标注「未核实/数据缺失」，禁止编造，禁止写成 0）："])
    lines.extend(f"- {item}" for item in missing) if missing else lines.append("- 无")
    lines.extend(
        [
            "",
            "本条简报采用的结构（按问题从分析框架摘出，不是全文）：",
            select_brief_outline(question),
            "",
            "请按系统要求，用结论、依据、失效写一份短简报。"
            "依据里带上材料中的数字。不要写成研报，不要给买卖指令。",
        ]
    )
    return [
        {"role": "system", "content": ANALYSIS_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(lines)},
    ]


def _fallback_answer(
    target: AnalysisTarget, snapshot: dict[str, Any], gaps: list[str]
) -> str:
    data = dict(snapshot or {})
    name = (target.name or str(data.get("name") or target.symbol)).strip()
    facts, computed = _snapshot_facts(data, target.market)
    missing = list(dict.fromkeys([*gaps, *computed, *_ENTRY_GAPS]))
    named = list(dict.fromkeys([*missing[:4], *_ENTRY_GAPS]))
    gap_text = "、".join(named) if named else "无"
    if not facts:
        return (
            f"结论：观察。{name}的关键行情未核实/数据缺失，当前无法判断强弱或贵贱。\n"
            "依据：\n"
            "- 事实：未核实/数据缺失。没有读数，不能写成 0。\n"
            "- 推断：材料不足，不能从缺失推出方向。\n"
            f"失效：{gap_text}补齐之前，这次判断不成立。"
        )
    sampled: list[str] = []
    seen: set[str] = set()
    for _group, rows in _FACT_GROUPS:
        for label, key, kind in rows:
            text = _fmt_kind(kind, data.get(key), target.market)
            if text == _MISSING:
                continue
            line = f"{label}：{text}"
            if line not in seen:
                sampled.append(line)
                seen.add(line)
            break
    fact_text = "；".join(sampled or facts[:8])
    return (
        f"结论：观察。{name}目前只能依据已核实的行情和技术读数。\n"
        "依据：\n"
        f"- 事实：{fact_text}。\n"
        "- 推断：这些读数只说明已核实的价格和指标位置。\n"
        f"失效：{gap_text}仍为未核实/数据缺失。"
        "若价格、均线或估值与上述事实相反，这次判断不再成立。"
    )


def _analyze_with_harness(messages: list[dict[str, str]], symbol: str) -> str:
    """Default analysis goes through the shared agent harness, same as chat.

    Chat's normal route is adaptive and resolves to a single ``run_agent``.
    The orchestrated adapter stays registered; this route does not select it.
    """
    from app.agent_harness import (
        AgentExecutionMode,
        AgentRunIdentity,
        AgentRunSpec,
        AgentSurface,
        execute_async_agent_run,
    )
    from app.agent_orchestrator import run_orchestrated_chat
    from app.agent_runtime import run_agent
    from app.orchestration_core import (
        AdaptiveResearchDecision,
        ResearchDepth,
        ResearchMode,
    )

    system = ""
    prompt = ""
    for message in messages:
        role = message.get("role")
        content = message.get("content") or ""
        if role == "system":
            system = content
        elif role == "user":
            prompt = content
    decision = AdaptiveResearchDecision(
        effective_mode=ResearchMode.SINGLE,
        depth=ResearchDepth.QUICK,
        asset_research=False,
        asset_types=(),
        score=0,
        reasons=("adaptive_goal:chat_single_after_retirement",),
        required_dimensions=(),
        initial_child_count=0,
        max_waves=1,
        max_followup_children=0,
    )
    spec = AgentRunSpec(
        identity=AgentRunIdentity.create(
            surface=AgentSurface.CHAT,
            mode=AgentExecutionMode.ADAPTIVE,
            role="invest",
            backend=resolve_default_backend(),
        ),
        prompt=prompt,
        symbols=[symbol] if symbol else None,
        system_extra=system or None,
        max_tokens=1200,
    )

    async def run() -> str:
        harness_result = await execute_async_agent_run(
            spec,
            run_single=run_agent,
            run_orchestrated=run_orchestrated_chat,
            select_mode=lambda _spec: decision,
        )
        result = harness_result.result
        if isinstance(result, dict):
            error = result.get("error")
            content = result.get("answer") or result.get("content")
        else:
            error = getattr(result, "error", None)
            content = getattr(result, "answer", None)
        if error:
            raise LLMError(str(error))
        if not isinstance(content, str) or not content.strip():
            raise LLMError("模型未返回有效正文")
        return content.strip()

    return run_coro(run())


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
    if resolved.governance_flag == "quarantine":
        label = resolved.name or resolved.symbol
        return _payload(
            f"{label}在产品主档中标记为隔离，不按普通股票展示或分析。",
            symbol=resolved.symbol,
            name=resolved.name,
            generated_at=generated_at,
        )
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
        gaps = []
    name = (resolved.name or str(snapshot.get("name") or "")).strip() or None
    target = AnalysisTarget(
        symbol=resolved.symbol,
        name=name,
        market=resolved.market,
        asset_kind=resolved.asset_kind,
        reason=resolved.reason,
        governance_flag=resolved.governance_flag,
    )
    messages = build_analysis_messages(question, target, snapshot, gaps)
    try:
        answer = _analyze_with_harness(messages, target.symbol)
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
    "select_brief_outline",
]
