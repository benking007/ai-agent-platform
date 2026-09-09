"""Markdown knowledge extraction and persistence.

The pipeline is deliberately rule based: security candidates must be backed by
the security catalog or the user's watchlist, except for explicit exchange-
suffixed codes and task-declared symbols.  Ingestion failures are persisted on
``knowledge_doc`` and never escape to artifact writers.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from typing import Any

from . import config
from .db import get_conn
from .knowledge_relations import (
    RelationJudgmentError,
    judge_co_occur_pairs_sync,
    relation_backend_available,
    relation_backend_key,
    relation_concurrency,
    relation_judging_off,
)

logger = logging.getLogger(__name__)

CATALOG_CACHE_TTL_SECONDS = 30 * 60

_A_SHARE_FULL_RE = re.compile(
    r"(?<![0-9A-Z])(\d{6}\.(?:SH|SZ|BJ))(?![0-9A-Z])", re.IGNORECASE
)
_HK_FULL_RE = re.compile(r"(?<![0-9A-Z])(\d{5}\.HK)(?![0-9A-Z])", re.IGNORECASE)
_BARE_SIX_RE = re.compile(r"(?<![0-9A-Z])(\d{6})(?![0-9A-Z]|\.(?:SH|SZ|BJ|OF))")
_BARE_HK_RE = re.compile(r"(?<![0-9A-Z])(\d{5})(?![0-9A-Z]|\.HK)")
_US_TICKER_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,5})(?![A-Za-z0-9])")
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_CN_DATE_RE = re.compile(r"(?<!\d)(\d{4})年(\d{1,2})月(\d{1,2})日")
_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.+?)\s*$", re.MULTILINE)
_ATX_HEADING_LINE_RE = re.compile(r"^\s{0,3}#{1,6}(?:\s+|$)")
_SETEXT_HEADING_LINE_RE = re.compile(r"^\s{0,3}(?:=+|-+)\s*$")
_TABLE_LINE_RE = re.compile(r"^\s{0,3}\|.*\|")
_LIST_ITEM_LINE_RE = re.compile(r"^\s{0,3}(?:[-+*]|\d{1,9}[.)])\s+")
_FENCE_LINE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_HORIZONTAL_RULE_LINE_RE = re.compile(
    r"^\s{0,3}(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,})$"
)
_TOPIC_RE = re.compile(
    r"(?<![\u4e00-\u9fff])([\u4e00-\u9fff]{2,6}?(?<![或和及与的之])(?:概念|板块|产业链))"
)
_HEADING_INDUSTRY_RE = re.compile(r"([\u4e00-\u9fff]{2,10}?行业)")

_FUND_CONTEXT_WORDS = ("基金", "etf", "净值", "份额", "申购", "赎回")
_STOCK_CONTEXT_WORDS = ("股票", "个股", "股价", "涨停", "跌停", "市盈率", "收盘价")
_SECURITY_TYPES = {"stock", "hk", "us", "fund"}
_AMBIGUOUS_US_ABBREVIATIONS = frozenset(
    {
        "AI",
        "API",
        "ARR",
        "ARPU",
        "AUM",
        "B",
        "CAGR",
        "CAPEX",
        "DCF",
        "EBITDA",
        "EP",
        "EPS",
        "ETF",
        "EV",
        "FCF",
        "GM",
        "GMV",
        "IPO",
        "IT",
        "MA",
        "MACD",
        "NAV",
        "OPEX",
        "PB",
        "PE",
        "PEG",
        "PS",
        "QDII",
        "ROA",
        "ROE",
        "TTM",
    }
)


@dataclass(frozen=True)
class SecurityRef:
    entity_type: str
    code: str
    name: str
    market: str = ""
    exchange: str = ""
    watchlist_ids: tuple[int, ...] = ()


@dataclass
class CatalogCache:
    expires_at: float
    by_token: dict[str, list[SecurityRef]]
    by_name: dict[str, list[SecurityRef]]


@dataclass
class EntityHit:
    entity_type: str
    code: str | None
    name: str
    mentions: int = 0
    source_codes: set[str] = field(default_factory=set)
    watchlist_ids: set[int] = field(default_factory=set)
    market: str = ""
    exchange: str = ""


@dataclass(frozen=True)
class EntityExtractionContext:
    catalog: CatalogCache
    watch_by_token: dict[str, list[SecurityRef]]
    watch_by_name: dict[str, list[SecurityRef]]
    name_refs: dict[str, list[SecurityRef]]
    names_by_first: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class MarkdownBlock:
    text: str
    kind: str
    co_occur_eligible: bool


_catalog_cache: CatalogCache | None = None
_catalog_cache_lock = threading.Lock()
# Database graph mutations use read-modify-write updates (notably edge doc_ids),
# so keep those short transactions process-serial. LLM calls never hold this lock.
_ingest_lock = threading.RLock()
_document_ingest_locks_guard = threading.Lock()
_document_ingest_locks: dict[tuple[int, str], threading.Lock] = {}
_REINDEX_PROGRESS_KEYS = ("scanned", "added", "updated", "skipped", "failed")
_reindex_status_lock = threading.Lock()
_reindex_status_by_user: dict[int, dict[str, Any]] = {}


def _now_text() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _json_loads(value: Any, default):
    if not value:
        return default
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return default
    return parsed


def _stock_suffix(code: str, exchange: str = "") -> str:
    exchange_u = str(exchange or "").upper()
    if exchange_u in {"XSHG", "SSE", "SH", "SHSE"}:
        return "SH"
    if exchange_u in {"XSHE", "SZSE", "SZ"}:
        return "SZ"
    if exchange_u in {"BJ", "BSE", "XBSE"}:
        return "BJ"
    if code.startswith(("4", "8")):
        return "BJ"
    if code.startswith(("5", "6", "9")):
        return "SH"
    return "SZ"


def _normalize_security_code(
    raw_code: str, entity_type: str, exchange: str = ""
) -> str:
    raw = str(raw_code or "").strip().upper()
    kind = str(entity_type or "").strip().lower()
    if kind == "stock":
        matched = re.fullmatch(r"(\d{6})\.(SH|SZ|BJ)", raw)
        if matched:
            return f"{matched.group(1)}.{matched.group(2)}"
        digits = raw.split(".", 1)[0]
        if re.fullmatch(r"\d{6}", digits):
            return f"{digits}.{_stock_suffix(digits, exchange)}"
    elif kind == "hk":
        digits = raw.split(".", 1)[0]
        if digits.isdigit() and 1 <= len(digits) <= 5:
            return f"{digits.zfill(5)}.HK"
    elif kind == "fund":
        digits = raw.split(".", 1)[0]
        if re.fullmatch(r"\d{6}", digits):
            return digits
    elif kind == "us" and re.fullmatch(r"[A-Z]{1,5}", raw):
        return raw
    return raw


def _security_ref(row, *, watchlist_id: int | None = None) -> SecurityRef | None:
    entity_type = str(row["type"] or "").strip().lower()
    if entity_type not in _SECURITY_TYPES:
        return None
    keys = row.keys()
    exchange = str(row["exchange"] or "") if "exchange" in keys else ""
    code_key = "code" if "code" in keys else "symbol"
    code = _normalize_security_code(str(row[code_key] or ""), entity_type, exchange)
    if not code:
        return None
    ids = (int(watchlist_id),) if watchlist_id is not None else ()
    return SecurityRef(
        entity_type=entity_type,
        code=code,
        name=str(row["name"] or "").strip() or code,
        market=str(row["market"] or "") if "market" in keys else "",
        exchange=exchange,
        watchlist_ids=ids,
    )


def _ref_aliases(ref: SecurityRef) -> set[str]:
    aliases = {ref.code.upper()}
    if ref.entity_type in {"stock", "hk", "fund"}:
        aliases.add(ref.code.split(".", 1)[0].upper())
    return aliases


def _load_catalog_cache(conn) -> CatalogCache:
    global _catalog_cache
    now = time.monotonic()
    with _catalog_cache_lock:
        if _catalog_cache is not None and _catalog_cache.expires_at > now:
            return _catalog_cache
        rows = conn.execute(
            "SELECT code, name, type, market, exchange FROM security_catalog"
        ).fetchall()
        by_token: dict[str, list[SecurityRef]] = {}
        by_name: dict[str, list[SecurityRef]] = {}
        for row in rows:
            ref = _security_ref(row)
            if ref is None:
                continue
            for alias in _ref_aliases(ref):
                by_token.setdefault(alias, []).append(ref)
            name = ref.name.strip()
            if 2 <= len(name) <= 10:
                by_name.setdefault(name, []).append(ref)
        _catalog_cache = CatalogCache(
            expires_at=now + CATALOG_CACHE_TTL_SECONDS,
            by_token=by_token,
            by_name=by_name,
        )
        return _catalog_cache


def _clear_catalog_cache() -> None:
    """Test/support hook used after an explicit catalog refresh."""
    global _catalog_cache
    with _catalog_cache_lock:
        _catalog_cache = None


def _load_watchlist(
    conn, user_id: int
) -> tuple[dict[str, list[SecurityRef]], dict[str, list[SecurityRef]]]:
    rows = conn.execute(
        "SELECT id, symbol, name, type, market, exchange "
        "FROM watchlist_item WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    by_token: dict[str, list[SecurityRef]] = {}
    by_name: dict[str, list[SecurityRef]] = {}
    for row in rows:
        ref = _security_ref(row, watchlist_id=int(row["id"]))
        if ref is None:
            continue
        for alias in _ref_aliases(ref):
            by_token.setdefault(alias, []).append(ref)
        name = ref.name.strip()
        if 2 <= len(name) <= 10:
            by_name.setdefault(name, []).append(ref)
    return by_token, by_name


def _dedupe_refs(refs: Iterable[SecurityRef]) -> list[SecurityRef]:
    merged: dict[tuple[str, str], SecurityRef] = {}
    for ref in refs:
        key = (ref.entity_type, ref.code)
        current = merged.get(key)
        if current is None:
            merged[key] = ref
            continue
        watch_ids = tuple(sorted(set(current.watchlist_ids) | set(ref.watchlist_ids)))
        preferred = (
            ref if ref.watchlist_ids or current.name == current.code else current
        )
        merged[key] = SecurityRef(
            preferred.entity_type,
            preferred.code,
            preferred.name,
            preferred.market or current.market,
            preferred.exchange or current.exchange,
            watch_ids,
        )
    return list(merged.values())


def _context_type(context: str) -> str | None:
    lowered = str(context or "").lower()
    if any(word in lowered for word in _FUND_CONTEXT_WORDS):
        return "fund"
    if any(word in lowered for word in _STOCK_CONTEXT_WORDS):
        return "stock"
    return None


def _choose_ref(
    refs: Iterable[SecurityRef],
    context: str,
    *,
    forced_type: str | None = None,
) -> SecurityRef | None:
    candidates = _dedupe_refs(refs)
    if forced_type:
        candidates = [ref for ref in candidates if ref.entity_type == forced_type]
    if not candidates:
        return None

    # A user's explicit watchlist type outranks catalog ambiguity and prose context.
    watchlisted = [ref for ref in candidates if ref.watchlist_ids]
    if watchlisted:
        candidates = watchlisted
    types = {ref.entity_type for ref in candidates}
    if len(types) > 1:
        contextual_type = _context_type(context)
        if contextual_type:
            contextual = [
                ref for ref in candidates if ref.entity_type == contextual_type
            ]
            if contextual:
                candidates = contextual
        if len({ref.entity_type for ref in candidates}) > 1:
            stocks = [ref for ref in candidates if ref.entity_type == "stock"]
            if stocks:
                candidates = stocks
    return min(
        candidates,
        key=lambda ref: (
            not bool(ref.watchlist_ids),
            ref.name == ref.code,
            ref.entity_type,
            ref.code,
        ),
    )


def _candidate_refs(
    token: str,
    catalog: CatalogCache,
    watch_by_token: dict[str, list[SecurityRef]],
) -> list[SecurityRef]:
    key = str(token or "").strip().upper()
    aliases = {key}
    if "." in key:
        aliases.add(key.split(".", 1)[0])
    refs: list[SecurityRef] = []
    for alias in aliases:
        refs.extend(watch_by_token.get(alias, ()))
        refs.extend(catalog.by_token.get(alias, ()))
    return refs


def _resolve_token(
    token: str,
    context: str,
    catalog: CatalogCache,
    watch_by_token: dict[str, list[SecurityRef]],
    *,
    forced_type: str | None = None,
    allow_declared: bool = False,
) -> SecurityRef | None:
    raw = str(token or "").strip().upper()
    refs = _candidate_refs(raw, catalog, watch_by_token)
    chosen = _choose_ref(refs, context, forced_type=forced_type)
    if chosen is not None:
        return chosen

    # Explicit market suffixes are self-validating.  Bare codes remain catalog/
    # watchlist-gated unless they came from automation_task.symbols.
    if forced_type == "stock" and re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", raw):
        return SecurityRef("stock", raw, raw, "CN", raw.rsplit(".", 1)[1])
    if forced_type == "hk" and re.fullmatch(r"\d{5}\.HK", raw):
        return SecurityRef("hk", raw, raw, "HK", "HKEX")
    if (
        forced_type is None
        and re.fullmatch(r"\d{6}", raw)
        and _context_type(context) == "fund"
    ):
        return SecurityRef("fund", raw, raw, "CN", "OF")
    if not allow_declared:
        return None
    if re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", raw):
        return SecurityRef("stock", raw, raw, "CN", raw.rsplit(".", 1)[1])
    if re.fullmatch(r"\d{5}\.HK", raw):
        return SecurityRef("hk", raw, raw, "HK", "HKEX")
    if re.fullmatch(r"[A-Z]{1,5}", raw):
        return SecurityRef("us", raw, raw, "US", "")
    if re.fullmatch(r"\d{6}\.OF", raw):
        return SecurityRef("fund", raw[:6], raw[:6], "CN", "OF")
    if re.fullmatch(r"\d{6}", raw):
        kind = _context_type(context) or "stock"
        code = _normalize_security_code(raw, kind)
        return SecurityRef(kind, code, code, "CN", "OF" if kind == "fund" else "")
    if re.fullmatch(r"\d{5}", raw):
        return SecurityRef("hk", f"{raw}.HK", f"{raw}.HK", "HK", "HKEX")
    return None


def _hit_key(hit: EntityHit) -> tuple[str, str]:
    return (hit.entity_type, hit.code or hit.name)


def _add_security_hit(
    hits: dict[tuple[str, str], EntityHit],
    ref: SecurityRef,
    source: str,
    *,
    mentions: int = 1,
) -> tuple[str, str]:
    hit = EntityHit(
        entity_type=ref.entity_type,
        code=ref.code,
        name=ref.name or ref.code,
        mentions=max(0, int(mentions)),
        source_codes={source} if source else set(),
        watchlist_ids=set(ref.watchlist_ids),
        market=ref.market,
        exchange=ref.exchange,
    )
    key = _hit_key(hit)
    current = hits.get(key)
    if current is None:
        hits[key] = hit
        return key
    current.mentions += hit.mentions
    current.source_codes.update(hit.source_codes)
    current.watchlist_ids.update(hit.watchlist_ids)
    if current.name == current.code and hit.name != hit.code:
        current.name = hit.name
    current.market = current.market or hit.market
    current.exchange = current.exchange or hit.exchange
    return key


def _add_named_hit(
    hits: dict[tuple[str, str], EntityHit], entity_type: str, name: str, mentions: int
) -> None:
    cleaned = str(name or "").strip(" \t\r\n#*_-—：:，,。.;；‘’“”\"'《》")
    if len(cleaned) < 2:
        return
    hit = EntityHit(entity_type=entity_type, code=None, name=cleaned, mentions=mentions)
    key = _hit_key(hit)
    current = hits.get(key)
    if current is None:
        hits[key] = hit
    else:
        current.mentions += mentions


def _context_window(text: str, start: int, end: int, radius: int = 36) -> str:
    return text[max(0, start - radius) : min(len(text), end + radius)]


def _extraction_context_window(
    text: str,
    start: int,
    end: int,
    *,
    context_text: str | None = None,
    context_offset: int = 0,
) -> str:
    if context_text is None:
        return _context_window(text, start, end)
    return _context_window(
        context_text,
        context_offset + start,
        context_offset + end,
    )


def _nearest_nonspace(text: str, index: int, step: int) -> str:
    while 0 <= index < len(text):
        char = text[index]
        if not char.isspace():
            return char
        index += step
    return ""


def _has_chinese_abbreviation_context(text: str, start: int, end: int) -> bool:
    """Detect high-confidence Chinese prose around an ambiguous US symbol."""
    left = _nearest_nonspace(text, start - 1, -1)
    right = _nearest_nonspace(text, end, 1)
    return any(
        "\u3400" <= char <= "\u9fff"
        or "\u3000" <= char <= "\u303f"
        or "\uff01" <= char <= "\uff65"
        for char in (left, right)
        if char
    )


def _extract_code_hits(
    text: str,
    hits: dict[tuple[str, str], EntityHit],
    catalog: CatalogCache,
    watch_by_token: dict[str, list[SecurityRef]],
    *,
    context_text: str | None = None,
    context_offset: int = 0,
) -> None:
    occupied: list[tuple[int, int]] = []
    patterns = (
        (_A_SHARE_FULL_RE, "stock"),
        (_HK_FULL_RE, "hk"),
        (_BARE_SIX_RE, None),
        (_BARE_HK_RE, "hk"),
        (_US_TICKER_RE, "us"),
    )
    for pattern, forced_type in patterns:
        for matched in pattern.finditer(text):
            start, end = matched.span(1)
            if any(
                start < used_end and end > used_start
                for used_start, used_end in occupied
            ):
                continue
            token = matched.group(1)
            if (
                forced_type == "us"
                and token.upper() in _AMBIGUOUS_US_ABBREVIATIONS
                and _has_chinese_abbreviation_context(text, start, end)
            ):
                continue
            context = _extraction_context_window(
                text,
                start,
                end,
                context_text=context_text,
                context_offset=context_offset,
            )
            ref = _resolve_token(
                token,
                context,
                catalog,
                watch_by_token,
                forced_type=forced_type,
            )
            if ref is None:
                continue
            occupied.append((start, end))
            _add_security_hit(hits, ref, token)


def _extract_name_hits(
    text: str,
    hits: dict[tuple[str, str], EntityHit],
    catalog: CatalogCache,
    watch_by_name: dict[str, list[SecurityRef]],
    *,
    name_refs: dict[str, list[SecurityRef]] | None = None,
    names_by_first: dict[str, tuple[str, ...]] | None = None,
    context_text: str | None = None,
    context_offset: int = 0,
) -> None:
    if name_refs is None or names_by_first is None:
        name_refs, names_by_first = _build_name_index(catalog, watch_by_name)

    index = 0
    while index < len(text):
        matched_name = ""
        for name in names_by_first.get(text[index], ()):
            if text.startswith(name, index):
                matched_name = name
                break
        if not matched_name:
            index += 1
            continue
        end = index + len(matched_name)
        ref = _choose_ref(
            name_refs[matched_name],
            _extraction_context_window(
                text,
                index,
                end,
                context_text=context_text,
                context_offset=context_offset,
            ),
        )
        if ref is not None:
            _add_security_hit(hits, ref, matched_name)
        index = end


def _extract_date_hits(text: str, hits: dict[tuple[str, str], EntityHit]) -> None:
    dates: list[str] = []
    for matched in _ISO_DATE_RE.finditer(text):
        dates.append(
            f"{int(matched.group(1)):04d}-{int(matched.group(2)):02d}-{int(matched.group(3)):02d}"
        )
    for matched in _CN_DATE_RE.finditer(text):
        dates.append(
            f"{int(matched.group(1)):04d}-{int(matched.group(2)):02d}-{int(matched.group(3)):02d}"
        )
    for value in sorted(set(dates)):
        _add_named_hit(hits, "date", value, dates.count(value))


def _extract_topic_hits(text: str, hits: dict[tuple[str, str], EntityHit]) -> None:
    topics = {matched.group(1) for matched in _TOPIC_RE.finditer(text)}
    for heading in _HEADING_RE.findall(text):
        for matched in _HEADING_INDUSTRY_RE.finditer(heading):
            candidate = matched.group(1)
            if candidate not in {"行业", "行业分析", "行业研究"}:
                topics.add(candidate)
    for topic in sorted(topics):
        entity_type = "industry" if topic.endswith("行业") else "concept"
        _add_named_hit(hits, entity_type, topic, max(1, text.count(topic)))


def _build_name_index(
    catalog: CatalogCache, watch_by_name: dict[str, list[SecurityRef]]
) -> tuple[dict[str, list[SecurityRef]], dict[str, tuple[str, ...]]]:
    name_refs = {name: list(refs) for name, refs in catalog.by_name.items()}
    for name, refs in watch_by_name.items():
        name_refs.setdefault(name, []).extend(refs)
    names_by_first: dict[str, list[str]] = {}
    for name in name_refs:
        names_by_first.setdefault(name[0], []).append(name)
    return name_refs, {
        first: tuple(sorted(names, key=lambda value: (-len(value), value)))
        for first, names in names_by_first.items()
    }


def _load_entity_extraction_context(conn, user_id: int) -> EntityExtractionContext:
    catalog = _load_catalog_cache(conn)
    watch_by_token, watch_by_name = _load_watchlist(conn, user_id)
    name_refs, names_by_first = _build_name_index(catalog, watch_by_name)
    return EntityExtractionContext(
        catalog,
        watch_by_token,
        watch_by_name,
        name_refs,
        names_by_first,
    )


def _extract_entity_hits(
    text: str,
    context: EntityExtractionContext,
    *,
    context_text: str | None = None,
    context_offset: int = 0,
) -> dict[tuple[str, str], EntityHit]:
    hits: dict[tuple[str, str], EntityHit] = {}
    _extract_code_hits(
        text,
        hits,
        context.catalog,
        context.watch_by_token,
        context_text=context_text,
        context_offset=context_offset,
    )
    _extract_name_hits(
        text,
        hits,
        context.catalog,
        context.watch_by_name,
        name_refs=context.name_refs,
        names_by_first=context.names_by_first,
        context_text=context_text,
        context_offset=context_offset,
    )
    _extract_date_hits(text, hits)
    _extract_topic_hits(text, hits)
    return hits


def _extract_entities(
    conn,
    user_id: int,
    text: str,
    *,
    context: EntityExtractionContext | None = None,
) -> tuple[
    dict[tuple[str, str], EntityHit], CatalogCache, dict[str, list[SecurityRef]]
]:
    resolved = context or _load_entity_extraction_context(conn, user_id)
    hits = _extract_entity_hits(text, resolved)
    return hits, resolved.catalog, resolved.watch_by_token


def _is_markdown_table_line(line: str) -> bool:
    """Conservatively recognize a leading-pipe Markdown table row."""
    return bool(_TABLE_LINE_RE.match(line))


def _split_markdown_blocks(text: str) -> list[MarkdownBlock]:
    """Split Markdown into table and narrative blocks for co-occurrence.

    Only ordinary prose paragraphs are eligible. Headings, fenced code, and each
    list item are retained as narrative blocks for structural completeness but
    are deliberately ineligible: flat lists are usually inventories, not claims
    that their entities are related.
    """
    lines = str(text or "").splitlines()
    blocks: list[MarkdownBlock] = []
    prose_lines: list[str] = []

    def append_block(block_lines: list[str], kind: str, eligible: bool) -> None:
        content = "\n".join(block_lines).strip()
        if content:
            blocks.append(MarkdownBlock(content, kind, eligible))

    def flush_prose(*, eligible: bool = True) -> None:
        nonlocal prose_lines
        append_block(prose_lines, "narrative", eligible)
        prose_lines = []

    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            flush_prose()
            index += 1
            continue

        fence = _FENCE_LINE_RE.match(line)
        if fence:
            flush_prose()
            marker = fence.group(1)
            fenced_lines = [line]
            index += 1
            closing_re = re.compile(
                rf"^\s{{0,3}}{re.escape(marker[0])}{{{len(marker)},}}\s*$"
            )
            while index < len(lines):
                fenced_line = lines[index]
                fenced_lines.append(fenced_line)
                index += 1
                if closing_re.match(fenced_line):
                    break
            append_block(fenced_lines, "narrative", False)
            continue

        if _is_markdown_table_line(line):
            flush_prose()
            table_lines = [line]
            index += 1
            while index < len(lines) and _is_markdown_table_line(lines[index]):
                table_lines.append(lines[index])
                index += 1
            append_block(table_lines, "table", False)
            continue

        if _ATX_HEADING_LINE_RE.match(line):
            flush_prose()
            append_block([line], "narrative", False)
            index += 1
            continue

        if _SETEXT_HEADING_LINE_RE.match(line) and prose_lines:
            prose_lines.append(line)
            flush_prose(eligible=False)
            index += 1
            continue

        if _HORIZONTAL_RULE_LINE_RE.match(line):
            flush_prose()
            append_block([line], "narrative", False)
            index += 1
            continue

        if _LIST_ITEM_LINE_RE.match(line):
            flush_prose()
            item_lines = [line]
            index += 1
            while index < len(lines):
                continuation = lines[index]
                if (
                    not continuation.strip()
                    or _LIST_ITEM_LINE_RE.match(continuation)
                    or _is_markdown_table_line(continuation)
                    or _ATX_HEADING_LINE_RE.match(continuation)
                    or _FENCE_LINE_RE.match(continuation)
                ):
                    break
                item_lines.append(continuation)
                index += 1
            append_block(item_lines, "narrative", False)
            continue

        prose_lines.append(line)
        index += 1

    flush_prose()
    return blocks


def _merge_entity_hits(
    target: dict[tuple[str, str], EntityHit],
    incoming: dict[tuple[str, str], EntityHit],
) -> None:
    for key, hit in incoming.items():
        current = target.get(key)
        if current is None:
            target[key] = hit
            continue
        current.mentions += hit.mentions
        current.source_codes.update(hit.source_codes)
        current.watchlist_ids.update(hit.watchlist_ids)
        if current.name == current.code and hit.name != hit.code:
            current.name = hit.name
        current.market = current.market or hit.market
        current.exchange = current.exchange or hit.exchange


def _extract_eligible_entity_hits(
    blocks: list[MarkdownBlock],
    context: EntityExtractionContext,
) -> tuple[dict[tuple[str, str], EntityHit], list[set[tuple[str, str]]]]:
    """Extract only eligible blocks while retaining nearby document context."""
    context_parts: list[str] = []
    context_offsets: list[int] = []
    context_length = 0
    for block in blocks:
        if context_parts:
            context_length += 2
        context_offsets.append(context_length)
        context_parts.append(block.text)
        context_length += len(block.text)
    context_text = "\n\n".join(context_parts)

    hits: dict[tuple[str, str], EntityHit] = {}
    keys_by_block: list[set[tuple[str, str]]] = []
    for block, context_offset in zip(blocks, context_offsets, strict=True):
        if not block.co_occur_eligible:
            keys_by_block.append(set())
            continue
        block_hits = _extract_entity_hits(
            block.text,
            context,
            context_text=context_text,
            context_offset=context_offset,
        )
        keys_by_block.append(set(block_hits))
        _merge_entity_hits(hits, block_hits)
    return hits, keys_by_block


def _evidence_aliases(
    entity_keys_by_block: Mapping[tuple[str, str], Iterable[str] | str]
    | Iterable[tuple[str, str]],
) -> dict[tuple[str, str], tuple[str, ...]]:
    if isinstance(entity_keys_by_block, Mapping):
        items = entity_keys_by_block.items()
    else:
        items = ((key, ()) for key in entity_keys_by_block)

    aliases_by_key: dict[tuple[str, str], tuple[str, ...]] = {}
    for key, aliases in items:
        supplied = (aliases,) if isinstance(aliases, str) else tuple(aliases)
        values = (str(key[1]), *(str(value) for value in supplied))
        aliases_by_key[key] = tuple(
            dict.fromkeys(value.strip() for value in values if value.strip())
        )
    return aliases_by_key


def _evidence_spans(text: str, aliases: Iterable[str]) -> list[tuple[int, int]]:
    spans: set[tuple[int, int]] = set()
    for alias in aliases:
        spans.update(
            matched.span()
            for matched in re.finditer(re.escape(alias), text, re.IGNORECASE)
        )
    return sorted(spans)


def _evidence_window(
    text: str,
    first_span: tuple[int, int],
    second_span: tuple[int, int],
    max_chars: int,
) -> str:
    limit = min(200, max(1, int(max_chars)))
    core_start = min(first_span[0], second_span[0])
    core_end = max(first_span[1], second_span[1])
    core_length = core_end - core_start
    if core_length <= limit:
        spare = limit - core_length
        start = max(0, core_start - spare // 2)
        end = min(len(text), core_end + (spare - (core_start - start)))
        start = max(0, start - max(0, limit - (end - start)))
        return text[start:end].strip()

    head_length = (limit - 1) // 2
    tail_length = limit - 1 - head_length
    return (
        text[core_start : core_start + head_length]
        + "…"
        + text[core_end - tail_length : core_end]
    ).strip()


def build_co_occur_evidence(
    block_text: str,
    entity_keys_by_block: Mapping[tuple[str, str], Iterable[str] | str]
    | Iterable[tuple[str, str]],
    *,
    max_chars: int = 200,
) -> list[tuple[tuple[str, str], tuple[str, str], str]]:
    """Build bounded same-block evidence snippets without persisting them."""
    text = str(block_text or "")
    aliases_by_key = _evidence_aliases(entity_keys_by_block)
    spans_by_key = {
        key: _evidence_spans(text, aliases) for key, aliases in aliases_by_key.items()
    }
    evidence: list[tuple[tuple[str, str], tuple[str, str], str]] = []
    for first_key, second_key in combinations(sorted(aliases_by_key), 2):
        candidates = [
            (first_span, second_span)
            for first_span in spans_by_key[first_key]
            for second_span in spans_by_key[second_key]
            if first_span != second_span
        ]
        if not candidates:
            continue
        first_span, second_span = min(
            candidates,
            key=lambda pair: (
                max(pair[0][1], pair[1][1]) - min(pair[0][0], pair[1][0]),
                pair,
            ),
        )
        evidence.append(
            (
                first_key,
                second_key,
                _evidence_window(text, first_span, second_span, max_chars),
            )
        )
    return evidence


def _token_appears(text: str, token: str) -> bool:
    cleaned = str(token or "").strip()
    if not cleaned:
        return False
    return bool(
        re.search(
            rf"(?<![0-9A-Za-z]){re.escape(cleaned)}(?![0-9A-Za-z])",
            text,
            re.IGNORECASE,
        )
    )


def _co_occur_aliases(
    hit: EntityHit,
    task_tokens: Iterable[str] = (),
) -> tuple[str, ...]:
    values = (
        hit.name,
        hit.code or "",
        *sorted(hit.source_codes),
        *sorted(str(token) for token in task_tokens),
    )
    return tuple(dict.fromkeys(value.strip() for value in values if value.strip()))


def _co_occur_entity_info(entity_id: int, hit: EntityHit) -> dict[str, Any]:
    return {
        "ref": f"entity:{int(entity_id)}",
        "entity_type": hit.entity_type,
        "code": hit.code,
        "name": hit.name,
    }


def _set_co_occur_relation_metadata(
    conn,
    user_id: int,
    source_id: int,
    target_id: int,
    *,
    relation_note: str | None,
    relation_type: str | None,
    relation_checked: int,
) -> None:
    conn.execute(
        "UPDATE knowledge_edge SET relation_note = ?, relation_type = ?, "
        "relation_checked = ? WHERE user_id = ? AND source_kind = 'entity' "
        "AND source_id = ? AND target_kind = 'entity' AND target_id = ? "
        "AND rel_type = 'co_occur'",
        (
            relation_note,
            relation_type,
            int(relation_checked),
            user_id,
            source_id,
            target_id,
        ),
    )


def _document_metadata(rel_path: str, text: str) -> tuple[str, str, str | None]:
    normalized = str(rel_path or "").replace("\\", "/")
    kind = "analysis" if "/analyses/" in f"/{normalized.strip('/')}" else "automation"
    heading = _HEADING_RE.search(text)
    title = heading.group(1).strip() if heading else Path(normalized).stem
    source = f"{Path(normalized).name}\n{title}"
    matched = _ISO_DATE_RE.search(source)
    if matched:
        doc_date = (
            f"{int(matched.group(1)):04d}-{int(matched.group(2)):02d}-"
            f"{int(matched.group(3)):02d}"
        )
    else:
        matched = _CN_DATE_RE.search(source)
        doc_date = (
            f"{int(matched.group(1)):04d}-{int(matched.group(2)):02d}-{int(matched.group(3)):02d}"
            if matched
            else None
        )
    return kind, title, doc_date


def _normalize_rel_path(rel_path: str) -> str:
    return "/".join(
        part
        for part in str(rel_path or "").strip().replace("\\", "/").split("/")
        if part
    )


def _document_ingest_lock(user_id: int, rel_path: str) -> threading.Lock:
    """Serialize replacement of the same document without blocking other LLM calls."""
    key = (int(user_id), _normalize_rel_path(rel_path))
    with _document_ingest_locks_guard:
        return _document_ingest_locks.setdefault(key, threading.Lock())


def _run_path_candidates(user_id: int, rel_path: str) -> list[str]:
    normalized = _normalize_rel_path(rel_path)
    parts = normalized.split("/") if normalized else []
    candidates = {normalized, Path(normalized).name if normalized else ""}
    if parts and parts[0] == str(user_id):
        candidates.add("/".join(parts[1:]))
        if len(parts) >= 3 and parts[1] == "artifacts":
            candidates.add("/".join(parts[2:]))
    return sorted(value for value in candidates if value)


def _resolve_task_run_ids(
    conn,
    user_id: int,
    rel_path: str,
    task_id: int | None,
    run_id: int | None,
) -> tuple[int | None, int | None]:
    resolved_task: int | None = None
    resolved_run: int | None = None
    if run_id is not None:
        row = conn.execute(
            "SELECT id, task_id FROM automation_run WHERE id = ? AND user_id = ?",
            (int(run_id), user_id),
        ).fetchone()
        if row is not None:
            resolved_run = int(row["id"])
            if row["task_id"] is not None:
                resolved_task = int(row["task_id"])
    if task_id is not None:
        row = conn.execute(
            "SELECT id FROM automation_task WHERE id = ? AND user_id = ?",
            (int(task_id), user_id),
        ).fetchone()
        if row is not None:
            resolved_task = int(row["id"])
    if resolved_run is None:
        candidates = _run_path_candidates(user_id, rel_path)
        if candidates:
            clauses = " OR ".join("output_path = ?" for _ in candidates)
            params: list[Any] = [user_id, *candidates, Path(rel_path).name]
            row = conn.execute(
                "SELECT id, task_id FROM automation_run WHERE user_id = ? AND ("
                + clauses
                + " OR output_name = ?) ORDER BY id DESC LIMIT 1",
                params,
            ).fetchone()
            if row is not None:
                resolved_run = int(row["id"])
                if resolved_task is None and row["task_id"] is not None:
                    resolved_task = int(row["task_id"])
    return resolved_task, resolved_run


def _flatten_symbol_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in re.split(r"[,，\s]+", value) if part.strip()]
    if isinstance(value, list):
        values: list[str] = []
        for item in value:
            values.extend(_flatten_symbol_values(item))
        return values
    if isinstance(value, dict):
        values: list[str] = []
        for key in ("symbol", "symbols", "code", "codes", "value"):
            if key in value:
                values.extend(_flatten_symbol_values(value[key]))
        return values
    return []


def _task_symbols(conn, user_id: int, task_id: int | None) -> list[str]:
    if task_id is None:
        return []
    row = conn.execute(
        "SELECT symbols FROM automation_task WHERE id = ? AND user_id = ?",
        (task_id, user_id),
    ).fetchone()
    if row is None:
        return []
    raw = row["symbols"]
    parsed = _json_loads(raw, raw)
    return list(dict.fromkeys(_flatten_symbol_values(parsed)))


def _entity_meta(hit: EntityHit) -> dict:
    payload: dict[str, Any] = {
        "source_codes": sorted(hit.source_codes),
        "matched_watchlist_ids": sorted(hit.watchlist_ids),
        "watchlisted": bool(hit.watchlist_ids),
    }
    if hit.market:
        payload["market"] = hit.market
    if hit.exchange:
        payload["exchange"] = hit.exchange
    return payload


def _merge_meta(current: Any, incoming: dict) -> dict:
    merged = _json_loads(current, {})
    if not isinstance(merged, dict):
        merged = {}
    merged["source_codes"] = sorted(
        set(merged.get("source_codes") or ()) | set(incoming.get("source_codes") or ())
    )
    merged["matched_watchlist_ids"] = sorted(
        set(merged.get("matched_watchlist_ids") or ())
        | set(incoming.get("matched_watchlist_ids") or ())
    )
    merged["watchlisted"] = bool(merged["matched_watchlist_ids"])
    for key in ("market", "exchange"):
        if incoming.get(key):
            merged[key] = incoming[key]
    return merged


def _find_entity(conn, user_id: int, hit: EntityHit):
    if hit.code is not None:
        return conn.execute(
            "SELECT * FROM knowledge_entity "
            "WHERE user_id = ? AND entity_type = ? AND code = ? ORDER BY id LIMIT 1",
            (user_id, hit.entity_type, hit.code),
        ).fetchone()
    return conn.execute(
        "SELECT * FROM knowledge_entity "
        "WHERE user_id = ? AND entity_type = ? AND code IS NULL AND name = ? "
        "ORDER BY id LIMIT 1",
        (user_id, hit.entity_type, hit.name),
    ).fetchone()


def _upsert_entity(conn, user_id: int, hit: EntityHit, now: str) -> int:
    current = _find_entity(conn, user_id, hit)
    incoming_meta = _entity_meta(hit)
    doc_increment = 1 if hit.mentions > 0 else 0
    if current is None:
        inserted = conn.execute(
            "INSERT OR IGNORE INTO knowledge_entity "
            "(user_id, entity_type, code, name, meta, doc_count, mention_total, "
            "first_seen, last_seen, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                user_id,
                hit.entity_type,
                hit.code,
                hit.name,
                json.dumps(incoming_meta, ensure_ascii=False, sort_keys=True),
                doc_increment,
                hit.mentions,
                now,
                now,
                now,
                now,
            ),
        )
        current = _find_entity(conn, user_id, hit)
        if current is None:
            raise RuntimeError(
                f"knowledge entity insert failed: {hit.entity_type}/{hit.name}"
            )
        if int(inserted.rowcount or 0) == 1:
            return int(current["id"])

    display_name = str(current["name"] or "")
    if hit.code is not None and (not display_name or display_name == hit.code):
        display_name = hit.name
    merged_meta = _merge_meta(current["meta"], incoming_meta)
    conn.execute(
        "UPDATE knowledge_entity SET name = ?, meta = ?, doc_count = doc_count + ?, "
        "mention_total = mention_total + ?, first_seen = COALESCE(first_seen, ?), "
        "last_seen = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (
            display_name or hit.name,
            json.dumps(merged_meta, ensure_ascii=False, sort_keys=True),
            doc_increment,
            hit.mentions,
            now,
            now,
            now,
            int(current["id"]),
            user_id,
        ),
    )
    return int(current["id"])


def _edge_row(
    conn,
    user_id: int,
    source_kind: str,
    source_id: int,
    target_kind: str,
    target_id: int,
    rel_type: str,
):
    return conn.execute(
        "SELECT id, weight, doc_ids FROM knowledge_edge WHERE user_id = ? "
        "AND source_kind = ? AND source_id = ? AND target_kind = ? "
        "AND target_id = ? AND rel_type = ?",
        (user_id, source_kind, source_id, target_kind, target_id, rel_type),
    ).fetchone()


def _upsert_edge(
    conn,
    user_id: int,
    source_kind: str,
    source_id: int,
    target_kind: str,
    target_id: int,
    rel_type: str,
    increment: int,
    doc_id: int,
    now: str,
) -> None:
    current = _edge_row(
        conn, user_id, source_kind, source_id, target_kind, target_id, rel_type
    )
    if current is None:
        inserted = conn.execute(
            "INSERT OR IGNORE INTO knowledge_edge "
            "(user_id, source_id, target_id, source_kind, target_kind, rel_type, "
            "weight, doc_ids, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                user_id,
                source_id,
                target_id,
                source_kind,
                target_kind,
                rel_type,
                increment,
                json.dumps([doc_id]),
                now,
            ),
        )
        current = _edge_row(
            conn, user_id, source_kind, source_id, target_kind, target_id, rel_type
        )
        if current is None:
            raise RuntimeError(f"knowledge edge insert failed: {rel_type}")
        if int(inserted.rowcount or 0) == 1:
            return
    doc_ids = {int(value) for value in _json_loads(current["doc_ids"], [])}
    if doc_id in doc_ids:
        return
    doc_ids.add(doc_id)
    conn.execute(
        "UPDATE knowledge_edge SET weight = weight + ?, doc_ids = ? "
        "WHERE id = ? AND user_id = ?",
        (
            increment,
            json.dumps(sorted(doc_ids)),
            int(current["id"]),
            user_id,
        ),
    )


def _remove_orphan_entities(
    conn,
    user_id: int,
    *,
    protected_entity_ids: Iterable[int] = (),
) -> None:
    protected = {int(entity_id) for entity_id in protected_entity_ids}
    orphan_rows = conn.execute(
        "SELECT e.id FROM knowledge_entity e "
        "WHERE e.user_id = ? AND e.doc_count <= 0 AND NOT EXISTS ("
        "SELECT 1 FROM knowledge_edge anchor WHERE anchor.user_id = e.user_id "
        "AND anchor.target_kind = 'entity' AND anchor.target_id = e.id "
        "AND anchor.rel_type = 'task_symbol')",
        (user_id,),
    ).fetchall()
    for row in orphan_rows:
        entity_id = int(row["id"])
        if entity_id in protected:
            continue
        conn.execute(
            "DELETE FROM knowledge_edge WHERE user_id = ? AND "
            "((source_kind = 'entity' AND source_id = ?) OR "
            "(target_kind = 'entity' AND target_id = ?))",
            (user_id, entity_id, entity_id),
        )
        conn.execute(
            "DELETE FROM knowledge_entity WHERE id = ? AND user_id = ?",
            (entity_id, user_id),
        )


def _remove_document_contributions(conn, user_id: int, doc_id: int) -> None:
    direct = conn.execute(
        "SELECT target_id, rel_type FROM knowledge_edge "
        "WHERE user_id = ? AND source_kind = 'doc' AND source_id = ? "
        "AND target_kind = 'entity' AND rel_type IN ('mentions', 'task_symbol')",
        (user_id, doc_id),
    ).fetchall()
    entity_ids = {int(row["target_id"]) for row in direct}
    task_symbol_entity_ids = {
        int(row["target_id"]) for row in direct if row["rel_type"] == "task_symbol"
    }
    conn.execute(
        "DELETE FROM knowledge_edge WHERE user_id = ? AND source_kind = 'doc' "
        "AND source_id = ?",
        (user_id, doc_id),
    )
    for entity_id in entity_ids:
        mention_stats = conn.execute(
            "SELECT COUNT(*) AS doc_count, COALESCE(SUM(weight), 0) AS mentions "
            "FROM knowledge_edge WHERE user_id = ? AND source_kind = 'doc' "
            "AND target_kind = 'entity' AND target_id = ? "
            "AND rel_type = 'mentions'",
            (user_id, entity_id),
        ).fetchone()
        conn.execute(
            "UPDATE knowledge_entity SET doc_count = ?, mention_total = ? "
            "WHERE id = ? AND user_id = ?",
            (
                int(mention_stats["doc_count"] or 0),
                int(mention_stats["mentions"] or 0),
                entity_id,
                user_id,
            ),
        )

    co_occurs = conn.execute(
        "SELECT id, weight, doc_ids FROM knowledge_edge "
        "WHERE user_id = ? AND rel_type = 'co_occur'",
        (user_id,),
    ).fetchall()
    for row in co_occurs:
        doc_ids = {int(value) for value in _json_loads(row["doc_ids"], [])}
        if doc_id not in doc_ids:
            continue
        doc_ids.remove(doc_id)
        next_weight = max(0, int(row["weight"] or 0) - 1)
        if not doc_ids or next_weight == 0:
            conn.execute(
                "DELETE FROM knowledge_edge WHERE id = ? AND user_id = ?",
                (int(row["id"]), user_id),
            )
        else:
            conn.execute(
                "UPDATE knowledge_edge SET weight = ?, doc_ids = ? "
                "WHERE id = ? AND user_id = ?",
                (
                    next_weight,
                    json.dumps(sorted(doc_ids)),
                    int(row["id"]),
                    user_id,
                ),
            )

    # Keep this document's task anchors alive until its replacement edges have
    # been rebuilt.  The final cleanup removes anchors dropped by the new task.
    _remove_orphan_entities(
        conn,
        user_id,
        protected_entity_ids=task_symbol_entity_ids,
    )


def extract_semantic_relations(_doc_text: str) -> list:
    """Reserved extension point for a later LLM semantic-relation phase."""
    return []


def _record_failed_document(
    user_id: int,
    rel_path: str,
    digest: str,
    kind: str,
    title: str,
    task_id: int | None,
    run_id: int | None,
    doc_date: str | None,
    error: str,
) -> None:
    now = _now_text()
    try:
        with _ingest_lock, get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO knowledge_doc "
                "(user_id, rel_path, kind, title, task_id, run_id, doc_date, sha256, "
                "status, error, entity_count, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'failed', ?, 0, ?, ?)",
                (
                    user_id,
                    rel_path,
                    kind,
                    title,
                    task_id,
                    run_id,
                    doc_date,
                    digest,
                    error[:4000],
                    now,
                    now,
                ),
            )
            conn.execute(
                "UPDATE knowledge_doc SET kind = ?, title = ?, task_id = ?, "
                "run_id = ?, "
                "doc_date = ?, sha256 = ?, status = 'failed', error = ?, "
                "entity_count = 0, updated_at = ? "
                "WHERE user_id = ? AND rel_path = ?",
                (
                    kind,
                    title,
                    task_id,
                    run_id,
                    doc_date,
                    digest,
                    error[:4000],
                    now,
                    user_id,
                    rel_path,
                ),
            )
    except Exception:
        logger.warning(
            "failed to persist knowledge ingestion error user_id=%s rel_path=%s",
            user_id,
            rel_path,
            exc_info=True,
        )


def ingest_markdown_doc(
    user_id,
    rel_path,
    abs_path,
    task_id=None,
    run_id=None,
) -> dict:
    """Idempotently extract one Markdown document into the personal graph.

    Every failure is converted to a ``status=failed`` result and, where the
    schema is available, recorded on ``knowledge_doc``.
    """
    try:
        uid = int(user_id)
        rel = _normalize_rel_path(str(rel_path or ""))
        path = Path(abs_path)
        resolved_task = int(task_id) if task_id is not None else None
        resolved_run = int(run_id) if run_id is not None else None
    except (TypeError, ValueError, OSError) as exc:
        error = f"{type(exc).__name__}: {exc}"
        logger.warning(
            "knowledge ingestion rejected invalid arguments user_id=%r rel_path=%r",
            user_id,
            rel_path,
        )
        return {"status": "failed", "skipped": False, "error": error}
    digest = hashlib.sha256(b"").hexdigest()
    kind = "analysis" if "/analyses/" in f"/{rel}" else "automation"
    title = path.stem or Path(rel).stem or "未命名文档"
    doc_date: str | None = None
    with _document_ingest_lock(uid, rel):
        try:
            content_bytes = path.read_bytes()
            digest = hashlib.sha256(content_bytes).hexdigest()
            text = content_bytes.decode("utf-8", errors="replace")
            kind, title, doc_date = _document_metadata(rel, text)

            # Snapshot all database-backed extraction inputs, then release the
            # connection before parsing and LLM judgment. The context contains
            # immutable SecurityRef values and per-ingest dictionaries.
            with get_conn() as conn:
                resolved_task, resolved_run = _resolve_task_run_ids(
                    conn, uid, rel, resolved_task, resolved_run
                )
                existing = conn.execute(
                    "SELECT * FROM knowledge_doc WHERE user_id = ? AND rel_path = ?",
                    (uid, rel),
                ).fetchone()
                if (
                    existing is not None
                    and existing["status"] == "done"
                    and existing["sha256"] == digest
                ):
                    return {
                        "status": "done",
                        "skipped": True,
                        "created": False,
                        "doc_id": int(existing["id"]),
                        "entity_count": int(existing["entity_count"] or 0),
                    }
                extraction_context = _load_entity_extraction_context(conn, uid)
                declared_symbols = _task_symbols(conn, uid, resolved_task)
                relation_mode = "semantic"
                backend_key = relation_backend_key()
                if relation_judging_off():
                    relation_mode = "fallback_off"
                elif not relation_backend_available(conn, backend_key):
                    relation_mode = "fallback_unavailable"

            blocks = _split_markdown_blocks(text)
            hits, entity_keys_by_block = _extract_eligible_entity_hits(
                blocks,
                extraction_context,
            )
            catalog = extraction_context.catalog
            watch_by_token = extraction_context.watch_by_token
            task_entity_keys: set[tuple[str, str]] = set()
            task_entity_tokens: dict[tuple[str, str], set[str]] = {}
            for symbol in declared_symbols:
                ref = _resolve_token(
                    symbol,
                    symbol,
                    catalog,
                    watch_by_token,
                    allow_declared=True,
                )
                if ref is not None:
                    key = _add_security_hit(hits, ref, symbol, mentions=0)
                    task_entity_keys.add(key)
                    task_entity_tokens.setdefault(key, set()).update(
                        {symbol, *_ref_aliases(ref)}
                    )

            co_occur_pairs: set[tuple[tuple[str, str], tuple[str, str]]] = set()
            evidence_by_pair: dict[
                tuple[tuple[str, str], tuple[str, str]], list[str]
            ] = {}
            for block, extracted_keys in zip(
                blocks,
                entity_keys_by_block,
                strict=True,
            ):
                if not block.co_occur_eligible:
                    continue
                block_keys = set(extracted_keys)
                for key, tokens in task_entity_tokens.items():
                    if any(_token_appears(block.text, token) for token in tokens):
                        block_keys.add(key)
                block_keys.intersection_update(hits)
                co_occur_pairs.update(combinations(sorted(block_keys), 2))

                aliases_by_key = {
                    key: _co_occur_aliases(
                        hits[key],
                        task_entity_tokens.get(key, ()),
                    )
                    for key in block_keys
                }
                for first_key, second_key, evidence in build_co_occur_evidence(
                    block.text,
                    aliases_by_key,
                ):
                    pair = tuple(sorted((first_key, second_key)))
                    snippets = evidence_by_pair.setdefault(pair, [])
                    if evidence not in snippets:
                        snippets.append(evidence)

            judgment_entity_ids = {
                key: index for index, key in enumerate(sorted(hits), start=1)
            }
            judgeable_pairs = [
                (
                    pair,
                    (
                        _co_occur_entity_info(
                            judgment_entity_ids[pair[0]], hits[pair[0]]
                        ),
                        _co_occur_entity_info(
                            judgment_entity_ids[pair[1]], hits[pair[1]]
                        ),
                        "\n---\n".join(evidence_by_pair[pair][:4]),
                    ),
                )
                for pair in sorted(co_occur_pairs)
                if evidence_by_pair.get(pair)
            ]
            missing_evidence = len(co_occur_pairs) - len(judgeable_pairs)
            if relation_mode == "semantic" and missing_evidence:
                logger.info(
                    "knowledge relation skipped pairs without evidence "
                    "user_id=%s rel_path=%s count=%s",
                    uid,
                    rel,
                    missing_evidence,
                )

            relation_pending = 0
            verdicts: list[dict[str, Any]] = []
            if relation_mode == "semantic" and judgeable_pairs:
                doc_context = "\n\n".join(
                    block.text for block in blocks if block.co_occur_eligible
                )
                try:
                    verdicts = judge_co_occur_pairs_sync(
                        backend_key,
                        doc_context,
                        [item[1] for item in judgeable_pairs],
                    )
                    if len(verdicts) != len(judgeable_pairs):
                        raise RelationJudgmentError("关系判定结果数量与候选对不一致")
                except Exception as exc:  # noqa: BLE001 - any judge failure is pending
                    relation_pending = 1
                    logger.warning(
                        "knowledge relation judgment pending user_id=%s "
                        "rel_path=%s backend=%s: %s",
                        uid,
                        rel,
                        backend_key,
                        exc,
                    )

            # Entity/edge counters and doc_ids are read-modify-write values.
            # Serialize only this short transaction; L3 calls above can overlap.
            now = _now_text()
            with _ingest_lock, get_conn() as conn:
                existing = conn.execute(
                    "SELECT * FROM knowledge_doc WHERE user_id = ? AND rel_path = ?",
                    (uid, rel),
                ).fetchone()
                created = existing is None
                if existing is None:
                    conn.execute(
                        "INSERT OR IGNORE INTO knowledge_doc "
                        "(user_id, rel_path, kind, title, task_id, run_id, "
                        "doc_date, sha256, "
                        "status, error, entity_count, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, 0, ?, ?)",
                        (
                            uid,
                            rel,
                            kind,
                            title,
                            resolved_task,
                            resolved_run,
                            doc_date,
                            digest,
                            now,
                            now,
                        ),
                    )
                    existing = conn.execute(
                        "SELECT * FROM knowledge_doc "
                        "WHERE user_id = ? AND rel_path = ?",
                        (uid, rel),
                    ).fetchone()
                    if existing is None:
                        raise RuntimeError("knowledge document insert failed")
                else:
                    _remove_document_contributions(conn, uid, int(existing["id"]))

                doc_id = int(existing["id"])
                conn.execute(
                    "UPDATE knowledge_doc SET kind = ?, title = ?, task_id = ?, "
                    "run_id = ?, "
                    "doc_date = ?, sha256 = ?, status = 'pending', error = NULL, "
                    "entity_count = 0, relation_pending = 0, updated_at = ? "
                    "WHERE id = ? AND user_id = ?",
                    (
                        kind,
                        title,
                        resolved_task,
                        resolved_run,
                        doc_date,
                        digest,
                        now,
                        doc_id,
                        uid,
                    ),
                )

                entity_ids: dict[tuple[str, str], int] = {}
                for key in sorted(hits):
                    entity_ids[key] = _upsert_entity(conn, uid, hits[key], now)

                for key, hit in hits.items():
                    entity_id = entity_ids[key]
                    if hit.mentions > 0:
                        _upsert_edge(
                            conn,
                            uid,
                            "doc",
                            doc_id,
                            "entity",
                            entity_id,
                            "mentions",
                            hit.mentions,
                            doc_id,
                            now,
                        )
                    if key in task_entity_keys:
                        _upsert_edge(
                            conn,
                            uid,
                            "doc",
                            doc_id,
                            "entity",
                            entity_id,
                            "task_symbol",
                            10,
                            doc_id,
                            now,
                        )

                if relation_mode != "semantic":
                    for first_key, second_key in sorted(co_occur_pairs):
                        source_id, target_id = sorted(
                            (entity_ids[first_key], entity_ids[second_key])
                        )
                        _upsert_edge(
                            conn,
                            uid,
                            "entity",
                            source_id,
                            "entity",
                            target_id,
                            "co_occur",
                            1,
                            doc_id,
                            now,
                        )
                        _set_co_occur_relation_metadata(
                            conn,
                            uid,
                            source_id,
                            target_id,
                            relation_note=None,
                            relation_type=None,
                            relation_checked=0,
                        )
                elif not relation_pending:
                    related_count = 0
                    for (first_key, second_key), verdict in zip(
                        (item[0] for item in judgeable_pairs),
                        verdicts,
                        strict=True,
                    ):
                        if not verdict.get("related"):
                            continue
                        source_id, target_id = sorted(
                            (entity_ids[first_key], entity_ids[second_key])
                        )
                        _upsert_edge(
                            conn,
                            uid,
                            "entity",
                            source_id,
                            "entity",
                            target_id,
                            "co_occur",
                            1,
                            doc_id,
                            now,
                        )
                        _set_co_occur_relation_metadata(
                            conn,
                            uid,
                            source_id,
                            target_id,
                            relation_note=str(verdict["reason"]),
                            relation_type=str(verdict["relation_type"]),
                            relation_checked=1,
                        )
                        related_count += 1
                    logger.info(
                        "knowledge relation judgment complete user_id=%s "
                        "doc_id=%s candidates=%s related=%s",
                        uid,
                        doc_id,
                        len(judgeable_pairs),
                        related_count,
                    )

                _remove_orphan_entities(conn, uid)
                conn.execute(
                    "UPDATE knowledge_doc SET status = 'done', error = NULL, "
                    "entity_count = ?, relation_pending = ?, updated_at = ? "
                    "WHERE id = ? AND user_id = ?",
                    (len(hits), relation_pending, now, doc_id, uid),
                )
            return {
                "status": "done",
                "skipped": False,
                "created": created,
                "doc_id": doc_id,
                "entity_count": len(hits),
                "relation_pending": bool(relation_pending),
            }
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "knowledge ingestion failed user_id=%s rel_path=%s: %s",
                uid,
                rel,
                error,
                exc_info=True,
            )
            _record_failed_document(
                uid,
                rel,
                digest,
                kind,
                title,
                resolved_task,
                resolved_run,
                doc_date,
                error,
            )
            return {"status": "failed", "skipped": False, "error": error}


def _user_markdown_files(user_id: int) -> list[tuple[str, Path]]:
    root = Path(config.ARTIFACTS_ROOT).expanduser().resolve()
    user_root = (root / str(int(user_id)) / "artifacts").resolve()
    if not user_root.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for path in user_root.rglob("*"):
        if (
            path.is_symlink()
            or not path.is_file()
            or path.suffix.lower() not in {".md", ".markdown"}
        ):
            continue
        try:
            resolved = path.resolve()
            resolved.relative_to(user_root)
            rel = resolved.relative_to(root).as_posix()
        except (OSError, ValueError):
            continue
        found.append((rel, resolved))
    return sorted(found, key=lambda item: item[0])


def reindex_user_documents(
    user_id: int,
    *,
    progress_callback: Callable[[dict[str, int]], None] | None = None,
) -> dict:
    summary = {
        "started": True,
        "scanned": 0,
        "added": 0,
        "updated": 0,
        "skipped": 0,
        "failed": 0,
    }
    files = _user_markdown_files(user_id)

    def record_result(result: dict) -> None:
        summary["scanned"] += 1
        if result.get("status") != "done":
            summary["failed"] += 1
        elif result.get("skipped"):
            summary["skipped"] += 1
        elif result.get("created"):
            summary["added"] += 1
        else:
            summary["updated"] += 1
        if progress_callback is not None:
            progress_callback(
                {key: int(summary[key]) for key in _REINDEX_PROGRESS_KEYS}
            )

    with ThreadPoolExecutor(
        max_workers=relation_concurrency(),
        thread_name_prefix=f"kg-reindex-{int(user_id)}",
    ) as executor:
        futures = {
            executor.submit(ingest_markdown_doc, user_id, rel_path, abs_path): rel_path
            for rel_path, abs_path in files
        }
        for future in as_completed(futures):
            try:
                result = future.result()
            except Exception as exc:  # pragma: no cover - ingest contains failures
                logger.exception(
                    "knowledge reindex worker escaped user_id=%s rel_path=%s",
                    user_id,
                    futures[future],
                )
                result = {"status": "failed", "error": str(exc)}
            record_result(result)
    return summary


def _reindex_progress(summary: Mapping[str, Any] | None = None) -> dict[str, int]:
    source = summary or {}
    return {key: int(source.get(key) or 0) for key in _REINDEX_PROGRESS_KEYS}


def _reindex_status_snapshot(state: Mapping[str, Any]) -> dict[str, Any]:
    snapshot = dict(state)
    snapshot["progress"] = dict(state.get("progress") or {})
    last_summary = state.get("last_summary")
    snapshot["last_summary"] = (
        dict(last_summary) if isinstance(last_summary, Mapping) else None
    )
    return snapshot


def get_reindex_status(user_id: int) -> dict[str, Any]:
    uid = int(user_id)
    with _reindex_status_lock:
        state = _reindex_status_by_user.get(uid)
        if state is None:
            state = {
                "status": "idle",
                "running": False,
                "busy": False,
                "progress": _reindex_progress(),
                "started_at": None,
                "finished_at": None,
                "last_summary": None,
                "error": None,
            }
        return _reindex_status_snapshot(state)


def _run_reindex_background(user_id: int) -> None:
    uid = int(user_id)

    def update_progress(progress: dict[str, int]) -> None:
        with _reindex_status_lock:
            state = _reindex_status_by_user.get(uid)
            if state is not None and state.get("running"):
                state["progress"] = _reindex_progress(progress)

    try:
        summary = reindex_user_documents(uid, progress_callback=update_progress)
    except Exception as exc:
        logger.exception("knowledge background reindex failed user_id=%s", uid)
        with _reindex_status_lock:
            state = _reindex_status_by_user[uid]
            state.update(
                {
                    "status": "failed",
                    "running": False,
                    "busy": False,
                    "finished_at": _now_text(),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
        return

    with _reindex_status_lock:
        state = _reindex_status_by_user[uid]
        state.update(
            {
                "status": "completed",
                "running": False,
                "busy": False,
                "progress": _reindex_progress(summary),
                "finished_at": _now_text(),
                "last_summary": dict(summary),
                "error": None,
            }
        )


def start_reindex_user_documents(user_id: int) -> tuple[bool, dict[str, Any]]:
    """Start one daemon reindex worker per user and return its initial state."""
    uid = int(user_id)
    with _reindex_status_lock:
        current = _reindex_status_by_user.get(uid)
        if current is not None and current.get("running"):
            return False, _reindex_status_snapshot(current)
        state = {
            "status": "running",
            "running": True,
            "busy": True,
            "progress": _reindex_progress(),
            "started_at": _now_text(),
            "finished_at": None,
            "last_summary": current.get("last_summary") if current else None,
            "error": None,
        }
        _reindex_status_by_user[uid] = state
        snapshot = _reindex_status_snapshot(state)

    worker = threading.Thread(
        target=_run_reindex_background,
        args=(uid,),
        name=f"kg-reindex-user-{uid}",
        daemon=True,
    )
    try:
        worker.start()
    except Exception as exc:
        with _reindex_status_lock:
            state.update(
                {
                    "status": "failed",
                    "running": False,
                    "busy": False,
                    "finished_at": _now_text(),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
        raise
    return True, snapshot


def _resolve_stored_document(user_id: int, rel_path: str) -> Path | None:
    root = Path(config.ARTIFACTS_ROOT).expanduser().resolve()
    user_root = (root / str(int(user_id))).resolve()
    normalized = _normalize_rel_path(rel_path)
    candidates = [(root / normalized).resolve()]
    if not normalized.startswith(f"{int(user_id)}/"):
        candidates.append((user_root / normalized).resolve())
    for candidate in candidates:
        try:
            candidate.relative_to(user_root)
        except ValueError:
            continue
        if candidate.is_file() and candidate.suffix.lower() in {".md", ".markdown"}:
            return candidate
    return None


def retry_failed_documents(user_id: int) -> dict:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT rel_path FROM knowledge_doc "
            "WHERE user_id = ? AND status = 'failed' "
            "ORDER BY id",
            (int(user_id),),
        ).fetchall()
    summary = {"retried": 0, "succeeded": 0, "failed": 0, "missing": 0}
    for row in rows:
        path = _resolve_stored_document(user_id, str(row["rel_path"]))
        if path is None:
            summary["missing"] += 1
            continue
        summary["retried"] += 1
        result = ingest_markdown_doc(user_id, row["rel_path"], path)
        if result.get("status") == "done":
            summary["succeeded"] += 1
        else:
            summary["failed"] += 1
    return summary


def retry_pending_relation_documents(user_id: int) -> dict:
    """Force-reingest documents whose co-occurrence judgment is pending."""
    uid = int(user_id)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, rel_path, task_id, run_id FROM knowledge_doc "
            "WHERE user_id = ? AND relation_pending = 1 ORDER BY id",
            (uid,),
        ).fetchall()

    summary = {
        "scanned": len(rows),
        "updated": 0,
        "failed": 0,
        "remaining_pending": 0,
    }
    for row in rows:
        doc_id = int(row["id"])
        rel_path = str(row["rel_path"])
        path = _resolve_stored_document(uid, rel_path)
        if path is None:
            summary["failed"] += 1
            continue
        with get_conn() as conn:
            conn.execute(
                "UPDATE knowledge_doc SET sha256 = '' "
                "WHERE id = ? AND user_id = ? AND relation_pending = 1",
                (doc_id, uid),
            )
        result = ingest_markdown_doc(
            uid,
            rel_path,
            path,
            task_id=row["task_id"],
            run_id=row["run_id"],
        )
        with get_conn() as conn:
            current = conn.execute(
                "SELECT status, relation_pending FROM knowledge_doc "
                "WHERE id = ? AND user_id = ?",
                (doc_id, uid),
            ).fetchone()
        if (
            result.get("status") == "done"
            and current is not None
            and not int(current["relation_pending"] or 0)
        ):
            summary["updated"] += 1
        else:
            summary["failed"] += 1

    with get_conn() as conn:
        remaining = conn.execute(
            "SELECT COUNT(*) AS n FROM knowledge_doc "
            "WHERE user_id = ? AND relation_pending = 1",
            (uid,),
        ).fetchone()
    summary["remaining_pending"] = int(remaining["n"] or 0)
    return summary
