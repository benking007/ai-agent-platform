#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Multi-factor ranking for yp_topic hot themes."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

logger = logging.getLogger("fin_data.topic_ranking")


BEIJING_TZ = timezone(timedelta(hours=8))
SOURCE_YP_TOPIC = "yp_topic"

WEIGHTS = {
    "heat": 0.35,
    "fund": 0.25,
    "emotion": 0.20,
    "persistence": 0.20,
}

TAG_NEW = "\U0001f195 \u65b0\u664b\u70ed\u95e8"
TAG_DOWN = "\U0001f4c9 \u9000\u6f6e"
TAG_WARM = "\U0001f525 \u56de\u6e29"

_LIMIT_CPT_TTL_SECONDS = 300
_SCORE_CACHE_TTL_SECONDS = 300
_LIMIT_CPT_CACHE: dict[str, tuple[float, Any]] = {}
_SCHEMA_READY_KEYS: set[str] = set()


def compute_topic_score(
    plate_code: str,
    date: str,
    topic_data: dict,
    limit_cpt_data: Any = None,
) -> dict:
    """Return score metadata for one topic.

    The public helper keeps the requested signature. For full-list ranking,
    use rank_topics() so shared daily context is loaded once.
    """
    topic = dict(topic_data or {})
    topic["plate_code"] = plate_code or topic.get("plate_code")
    limit_index = _normalize_limit_cpt_data(limit_cpt_data)
    context = _build_context([topic], date, db_path=None, source_id=SOURCE_YP_TOPIC)
    scored = _score_topic(topic, date, limit_index, context)
    return {
        "score": scored["score"],
        "factors": scored["factors"],
        "tags": scored["tags"],
        "decay_applied": scored["decay_applied"],
        "score_multiplier": scored["score_multiplier"],
        "factor_sources": scored["factor_sources"],
    }


def rank_topics(
    topics: list,
    date: str,
    limit_cpt_data: Any = None,
    db_path: str | None = None,
    source_id: str = SOURCE_YP_TOPIC,
) -> list:
    """Return topics sorted by multi-factor score with score fields attached."""
    if not topics:
        return []

    if limit_cpt_data is None:
        cached = _rank_topics_from_score_cache(topics, date, db_path=db_path, source_id=source_id)
        if cached is not None:
            return cached

    limit_index = _normalize_limit_cpt_data(
        _get_limit_cpt_data(date) if limit_cpt_data is None else limit_cpt_data
    )
    context = _build_context(topics, date, db_path=db_path, source_id=source_id)
    context["has_heat_data"] = bool(limit_index["by_code"] or limit_index["by_name"]) or context["has_pct_data"]
    if context["has_heat_data"]:
        context["has_meaningful_data"] = True

    first_pass = []
    for topic in topics:
        item = dict(topic)
        item.update(_score_topic(item, date, limit_index, context, include_rank_effects=False))
        first_pass.append(item)

    first_pass.sort(key=_sort_key)
    context["current_rank_map"] = {
        _topic_code(item): idx + 1 for idx, item in enumerate(first_pass) if _topic_code(item)
    }

    ranked = []
    for item in first_pass:
        out = dict(item)
        out.update(_score_topic(out, date, limit_index, context, include_rank_effects=True))
        ranked.append(out)

    if not context["has_meaningful_data"]:
        ranked.sort(key=_fallback_sort_key)
    else:
        ranked.sort(key=_sort_key)

    for idx, item in enumerate(ranked):
        code = _topic_code(item)
        final_rank = idx + 1
        prev_rank = _previous_rank(code, context)
        item["rank"] = final_rank
        item["rank_prev"] = prev_rank

        tags = list(item.get("tags") or [])
        if final_rank <= 10 and not _seen_previous_top10(code, context):
            tags = _add_tag(tags, TAG_NEW)
        elif TAG_NEW in tags:
            tags.remove(TAG_NEW)
        if prev_rank is not None and prev_rank - final_rank >= 5:
            tags = _add_tag(tags, TAG_WARM)
        item["tags"] = tags

    _persist_scores(ranked, date, db_path=db_path, source_id=source_id)
    return ranked


def _score_topic(
    topic: dict,
    date: str,
    limit_index: dict,
    context: dict,
    include_rank_effects: bool = True,
) -> dict:
    code = _topic_code(topic)
    limit_row = _match_limit_cpt(topic, limit_index)
    stats = context["topic_stats"].get(_topic_id(topic), {})

    heat, heat_source, known_up_nums, limit_days = _heat_factor(topic, stats, limit_row)
    fund, fund_source = _fund_factor(topic, stats, context)
    emotion, emotion_source = _emotion_factor(limit_row)
    persistence = _persistence_factor(code, context)

    factors = {
        "heat": heat,
        "fund": fund,
        "emotion": emotion,
        "persistence": persistence,
    }
    score = (
        factors["heat"] * WEIGHTS["heat"]
        + factors["fund"] * WEIGHTS["fund"]
        + factors["emotion"] * WEIGHTS["emotion"]
        + factors["persistence"] * WEIGHTS["persistence"]
    )

    tags: list[str] = []
    decay_applied: list[str] = []
    multiplier = 1.0

    if known_up_nums is not None and known_up_nums <= 0:
        multiplier *= 0.40
        decay_applied.append("zero_limit_up")

    if include_rank_effects:
        current_rank = context.get("current_rank_map", {}).get(code)
        if _is_three_day_down(code, current_rank, context):
            multiplier *= 0.70
            decay_applied.append("rank_down_3d")
            tags = _add_tag(tags, TAG_DOWN)
        if limit_days is not None and limit_days >= 5 and _rank_fell_vs_previous(code, current_rank, context):
            multiplier *= 0.50
            decay_applied.append("limit_5d_rank_down")
        if current_rank is not None and current_rank <= 10 and not _seen_previous_top10(code, context):
            multiplier *= 1.15
            tags = _add_tag(tags, TAG_NEW)

    score *= multiplier
    return {
        "score": round(_clamp(score), 6),
        "factors": {k: round(_clamp(v), 6) for k, v in factors.items()},
        "tags": tags,
        "decay_applied": decay_applied,
        "score_multiplier": round(multiplier, 6),
        "factor_sources": {
            "heat": heat_source,
            "fund": fund_source,
            "emotion": emotion_source,
            "persistence": "yp_topic_daily",
        },
    }


def _build_context(
    topics: list,
    date: str,
    db_path: str | None,
    source_id: str,
) -> dict:
    _ensure_ranking_columns(db_path)
    topic_stats, has_pct_data, has_amount_data, market_total = _load_topic_stock_stats(date, db_path)
    dates_desc, ranks_by_date, rank_history, previous_top10 = _load_rank_context(date, db_path, source_id)

    topic_ids = {_topic_id(t) for t in topics if _topic_id(t)}
    ratios = []
    for topic_id, stats in topic_stats.items():
        if topic_ids and topic_id not in topic_ids:
            continue
        amount = _as_float(stats.get("amount_sum"))
        if amount is not None and market_total and market_total > 0:
            ratio = max(0.0, amount / market_total)
            stats["fund_ratio"] = ratio
            ratios.append(ratio)

    max_ratio = max(ratios) if ratios else None
    for stats in topic_stats.values():
        ratio = _as_float(stats.get("fund_ratio"))
        if ratio is not None and max_ratio and max_ratio > 0:
            stats["fund_factor"] = _clamp(ratio / max_ratio)

    return {
        "date": date,
        "topic_stats": topic_stats,
        "dates_desc": dates_desc,
        "ranks_by_date": ranks_by_date,
        "rank_history": rank_history,
        "previous_top10": previous_top10,
        "market_total_amount": market_total,
        "has_pct_data": has_pct_data,
        "has_amount_data": has_amount_data,
        "has_meaningful_data": bool(has_pct_data or has_amount_data or len(dates_desc) > 1),
        "current_rank_map": {},
    }


def _load_topic_stock_stats(date: str, db_path: str | None) -> tuple[dict[int, dict], bool, bool, float | None]:
    stock_rows = _query_rows(
        """
        SELECT topic_id, stock_code, raw_json
          FROM yp_topic_stocks
         WHERE date=?
        """,
        (date,),
        db_path,
    )
    if not stock_rows:
        return {}, False, False, None

    kline_by_code, market_total = _load_daily_kline(date, db_path)
    stats: dict[int, dict] = defaultdict(lambda: {
        "stock_count": 0,
        "limit_up_count": 0,
        "amount_sum": 0.0,
        "pct_known_count": 0,
        "amount_known_count": 0,
        "pct_source": None,
        "amount_source": None,
    })
    seen_by_topic: dict[int, set[str]] = defaultdict(set)
    raw_market_amounts: dict[str, float] = {}

    for row in stock_rows:
        r = dict(row)
        topic_id = int(r.get("topic_id") or 0)
        stock_code = str(r.get("stock_code") or "")
        norm_code = _norm_stock_code(stock_code)
        if not topic_id or not norm_code or norm_code in seen_by_topic[topic_id]:
            continue
        seen_by_topic[topic_id].add(norm_code)

        raw = _loads_json(r.get("raw_json"))
        kline = _match_kline(stock_code, kline_by_code)
        pct = _as_float(kline.get("pct_chg")) if kline else None
        amount = _as_float(kline.get("amount")) if kline else None
        pct_source = "yp_topic_stocks_daily_kline" if pct is not None else None
        amount_source = "yp_topic_stocks_daily_kline" if amount is not None else None
        if pct is None:
            pct = _extract_pct(raw)
            pct_source = "yp_topic_stocks_raw_json" if pct is not None else None
        if amount is None:
            amount = _extract_amount(raw)
            amount_source = "yp_topic_stocks_raw_json" if amount is not None else None

        item_stats = stats[topic_id]
        item_stats["stock_count"] += 1
        if pct is not None:
            item_stats["pct_known_count"] += 1
            item_stats["pct_source"] = item_stats["pct_source"] or pct_source
            if pct > 9.5:
                item_stats["limit_up_count"] += 1
        if amount is not None and amount > 0:
            item_stats["amount_known_count"] += 1
            item_stats["amount_source"] = item_stats["amount_source"] or amount_source
            item_stats["amount_sum"] += amount
            raw_market_amounts.setdefault(norm_code, amount)

    has_pct_data = any(s["pct_known_count"] > 0 for s in stats.values())
    has_amount_data = any(s["amount_known_count"] > 0 for s in stats.values())
    if not market_total and raw_market_amounts:
        market_total = sum(raw_market_amounts.values())
    return dict(stats), has_pct_data, has_amount_data, market_total


def _load_daily_kline(date: str, db_path: str | None) -> tuple[dict[str, dict], float | None]:
    variants = _date_variants(date)
    # 优先读新库（ops incremental 已覆盖到当日）；空/失败再回退老 daily_kline
    rows = _query_rows(
        """
        SELECT i.symbol AS ts_code, i.code, k.pct_chg, k.amount
          FROM `market`.`daily_kline` k
          JOIN `core`.`instruments` i ON i.id = k.instrument_id
         WHERE k.trade_date = ?
           AND i.market IN ('SH', 'SZ', 'BJ')
        """,
        (variants[0],),
        db_path,
    )
    if not rows:
        rows = _query_rows(
            """
            SELECT ts_code, code, pct_chg, amount
              FROM daily_kline
             WHERE trade_date IN (?, ?)
            """,
            (variants[0], variants[1]),
            db_path,
        )
    by_code: dict[str, dict] = {}
    total = 0.0
    for row in rows:
        r = dict(row)
        amount = _as_float(r.get("amount"))
        if amount is not None and amount > 0:
            total += amount
        for key in (r.get("ts_code"), r.get("code")):
            if key:
                by_code[_norm_stock_code(str(key))] = r
                by_code[str(key).upper()] = r
    return by_code, total if total > 0 else None


def _load_rank_context(
    date: str,
    db_path: str | None,
    source_id: str,
) -> tuple[list[str], dict[str, dict[str, int]], dict[str, list[tuple[str, int]]], set[str]]:
    date_rows = _query_rows(
        """
        SELECT DISTINCT date
          FROM `flow`.`concept_topic`
         WHERE source=? AND date<=?
         ORDER BY date DESC
         LIMIT 60
        """,
        (source_id, date),
        db_path,
    )
    use_new = bool(date_rows)
    if not date_rows:
        date_rows = _query_rows(
            """
            SELECT DISTINCT date
              FROM yp_topic_daily
             WHERE source_id=? AND date<=?
             ORDER BY date DESC
             LIMIT 60
            """,
            (source_id, date),
            db_path,
        )
    dates_desc = [str(dict(r).get("date") or "")[:10] for r in date_rows if dict(r).get("date")]
    ranks_by_date: dict[str, dict[str, int]] = {}
    rank_history: dict[str, list[tuple[str, int]]] = defaultdict(list)
    previous_top10: set[str] = set()

    if not dates_desc:
        return [], {}, {}, set()

    placeholders = ", ".join("?" for _ in dates_desc)
    if use_new:
        rows = _query_rows(
            f"""
            SELECT date, plate_code, plate_name, cons_total, score
              FROM `flow`.`concept_topic`
             WHERE source=? AND date IN ({placeholders})
            """,
            (source_id, *dates_desc),
            db_path,
        )
    else:
        rows = _query_rows(
            f"""
            SELECT date, plate_code, plate_name, cons_total, score
              FROM yp_topic_daily
             WHERE source_id=? AND date IN ({placeholders})
            """,
            (source_id, *dates_desc),
            db_path,
        )
    rows_by_date: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        r = dict(row)
        rows_by_date[str(r.get("date") or "")].append(r)

    for d in dates_desc:
        data = rows_by_date.get(d, [])
        use_score = any(_as_float(r.get("score")) is not None for r in data)
        data.sort(
            key=lambda r: (
                -(_as_float(r.get("score")) if use_score and _as_float(r.get("score")) is not None else _as_float(r.get("cons_total")) or 0.0),
                str(r.get("plate_name") or ""),
            )
        )
        rank_map: dict[str, int] = {}
        for idx, row in enumerate(data):
            code = _norm_topic_code(row.get("plate_code"))
            if not code:
                continue
            rank = idx + 1
            rank_map[code] = rank
            rank_history[code].append((d, rank))
            if d < date and rank <= 10:
                previous_top10.add(code)
        ranks_by_date[d] = rank_map

    return dates_desc, ranks_by_date, dict(rank_history), previous_top10


def _heat_factor(topic: dict, stats: dict, limit_row: dict | None) -> tuple[float, str, int | None, int | None]:
    if limit_row:
        up_nums = _first_number(limit_row, ("up_nums", "up_num", "limit_up_nums", "limit_up_num"))
        cons_nums = _first_number(limit_row, ("cons_nums", "cons_num", "cons_total", "cons_nums_total"))
        if cons_nums is None or cons_nums <= 0:
            cons_nums = _as_float(topic.get("cons_total")) or _as_float(stats.get("stock_count")) or 0.0
        days = _as_int(_first_number(limit_row, ("days", "limit_days", "highest_days", "limit_up_days")))
        if up_nums is not None and cons_nums > 0:
            return _clamp(up_nums / cons_nums), "tushare_limit_cpt", int(up_nums), days
        if up_nums is not None:
            return 0.0, "tushare_limit_cpt", int(up_nums), days

    known = _as_int(stats.get("pct_known_count")) or 0
    if known > 0:
        limit_up_count = _as_int(stats.get("limit_up_count")) or 0
        denom = _as_float(topic.get("cons_total")) or _as_float(stats.get("stock_count")) or 0.0
        if denom > 0:
            return _clamp(limit_up_count / denom), stats.get("pct_source") or "yp_topic_stocks", limit_up_count, None
        return 0.0, stats.get("pct_source") or "yp_topic_stocks", limit_up_count, None

    return 0.0, "unavailable_default", None, None


def _fund_factor(topic: dict, stats: dict, context: dict) -> tuple[float, str]:
    factor = _as_float(stats.get("fund_factor"))
    if factor is not None:
        return _clamp(factor), stats.get("amount_source") or "yp_topic_stocks_amount"
    if context.get("has_amount_data") and context.get("market_total_amount"):
        return 0.0, "daily_kline_amount"
    return 0.5, "unavailable_default"


def _emotion_factor(limit_row: dict | None) -> tuple[float, str]:
    if limit_row:
        days = _first_number(limit_row, ("days", "limit_days", "highest_days", "limit_up_days"))
        if days is not None:
            return _clamp(days / 7.0), "tushare_limit_cpt"
    return 0.2, "unavailable_default"


def _persistence_factor(code: str, context: dict) -> float:
    if not code:
        return 0.0
    count = 0
    for d in context.get("dates_desc") or []:
        ranks = context.get("ranks_by_date", {}).get(d, {})
        if code in ranks:
            count += 1
        else:
            break
    return _clamp(count / 5.0)


def _normalize_limit_cpt_data(data: Any) -> dict:
    rows = []
    if isinstance(data, dict):
        if isinstance(data.get("items"), list):
            rows = data["items"]
        elif isinstance(data.get("data"), list):
            rows = data["data"]
        elif isinstance(data.get("result"), list):
            rows = data["result"]
    elif isinstance(data, list):
        rows = data

    by_code: dict[str, dict] = {}
    by_name: dict[str, dict] = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        code = _norm_topic_code(item.get("ts_code") or item.get("plate_code") or item.get("code"))
        name = _norm_topic_name(item.get("name") or item.get("plate_name") or item.get("concept_name"))
        if code:
            by_code[code] = item
        if name:
            by_name[name] = item
    return {"by_code": by_code, "by_name": by_name}


def _get_limit_cpt_data(date: str) -> Any:
    if os.getenv("FIN_DATA_TOPIC_RANKING_FETCH_TUSHARE", "1").strip() == "0":
        return []

    trade_date = _compact_date(date)
    base_url = os.getenv("FIN_DATA_BASE_URL", "http://localhost:8000").rstrip("/")
    cache_key = f"{base_url}|{trade_date}"
    now = time.time()
    cached = _LIMIT_CPT_CACHE.get(cache_key)
    if cached and cached[0] > now:
        return cached[1]

    params = urlencode({"trade_date": trade_date, "limit": 6000})
    url = f"{base_url}/api/v1/tushare/stock/limit/cpt?{params}"
    timeout = float(os.getenv("FIN_DATA_TOPIC_RANKING_HTTP_TIMEOUT", "2.0"))
    try:
        req = Request(url, headers={"User-Agent": "fin-data-topic-ranking/1.0"})
        with urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception:
        payload = []
    _LIMIT_CPT_CACHE[cache_key] = (now + _LIMIT_CPT_TTL_SECONDS, payload)
    return payload


def _rank_topics_from_score_cache(
    topics: list,
    date: str,
    db_path: str | None,
    source_id: str,
) -> list[dict] | None:
    if os.getenv("FIN_DATA_TOPIC_RANKING_DISABLE_SCORE_CACHE", "0").strip() == "1":
        return None
    # 生产写回已切 flow.concept_topic（无 ranked_at TTL）。跳过老表 cache，
    # 避免命中过期 yp_topic_daily.ranked_at 后不再写新表。
    if db_path is None:
        return None
    _ensure_ranking_columns(db_path)
    rows = _query_rows(
        """
        SELECT plate_code, score, factors_json, tags_json, ranked_at
          FROM yp_topic_daily
         WHERE source_id=? AND date=? AND score IS NOT NULL AND ranked_at IS NOT NULL
        """,
        (source_id, date),
        db_path,
    )
    if not rows:
        return None

    now = datetime.now(BEIJING_TZ)
    by_code: dict[str, dict] = {}
    for row in rows:
        r = dict(row)
        code = _norm_topic_code(r.get("plate_code"))
        ranked_at = _parse_dt(r.get("ranked_at"))
        if not code or ranked_at is None:
            continue
        if (now - ranked_at).total_seconds() > _SCORE_CACHE_TTL_SECONDS:
            continue
        by_code[code] = r

    ranked: list[dict] = []
    for topic in topics:
        code = _topic_code(topic)
        cached = by_code.get(code)
        if cached is None:
            return None
        item = dict(topic)
        item["score"] = round(_as_float(cached.get("score")) or 0.0, 6)
        factors = _loads_json(cached.get("factors_json"))
        item["factors"] = factors if isinstance(factors, dict) else {}
        tags = _loads_json(cached.get("tags_json"))
        item["tags"] = tags if isinstance(tags, list) else []
        item["decay_applied"] = []
        item["score_multiplier"] = None
        item["factor_sources"] = {
            "heat": "score_cache",
            "fund": "score_cache",
            "emotion": "score_cache",
            "persistence": "score_cache",
        }
        ranked.append(item)

    ranked.sort(key=_sort_key)
    for idx, item in enumerate(ranked):
        item["rank"] = idx + 1
    return ranked


def _persist_concept_topic_scores(items: list[dict], date: str, source_id: str) -> int:
    """按 (source, date, plate_code) 批量 UPDATE flow.concept_topic.score；score 为 None 时跳过保留旧值。"""
    from core.db import get_connection

    rows: list[tuple] = []
    for item in items:
        plate = item.get("plate_code")
        if not plate:
            continue
        if item.get("score") is None:
            continue
        rows.append((
            item.get("score"),
            json.dumps(item.get("factors") or {}, ensure_ascii=False),
            json.dumps(item.get("tags") or [], ensure_ascii=False),
            source_id,
            date,
            plate,
        ))

    if not rows:
        logger.info(
            "concept_topic score updated=0 date=%s source=%s (no writable rows)",
            date,
            source_id,
        )
        return 0

    conn = get_connection()
    updated = 0
    try:
        cur = conn.executemany(
            """
            UPDATE `flow`.`concept_topic`
               SET score=?, factors_json=?, tags_json=?
             WHERE source=? AND date=? AND plate_code=?
            """,
            rows,
        )
        updated = int(getattr(cur, "rowcount", 0) or 0)
        conn.commit()
    finally:
        conn.close()
    if updated <= 0:
        logger.warning(
            "concept_topic score skip: no matching rows source=%s date=%s attempted=%s",
            source_id,
            date,
            len(rows),
        )
    logger.info(
        "concept_topic score updated=%s attempted=%s date=%s source=%s",
        updated,
        len(rows),
        date,
        source_id,
    )
    return updated


def _persist_yp_topic_daily_scores(
    items: list[dict],
    date: str,
    db_path: str | None,
    source_id: str,
) -> None:
    _ensure_ranking_columns(db_path)
    ranked_at = datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    from core.db import get_connection

    conn = get_connection(db_path)
    try:
        rows = [
            (
                item.get("score"),
                json.dumps(item.get("factors") or {}, ensure_ascii=False),
                json.dumps(item.get("tags") or [], ensure_ascii=False),
                ranked_at,
                source_id,
                date,
                item.get("plate_code"),
            )
            for item in items
            if item.get("plate_code")
        ]
        if not rows:
            return
        conn.executemany(
            """
            UPDATE yp_topic_daily
               SET score=?, factors_json=?, tags_json=?, ranked_at=?
             WHERE source_id=? AND date=? AND plate_code=?
            """,
            rows,
        )
        conn.commit()
    finally:
        conn.close()


def _persist_scores(items: list[dict], date: str, db_path: str | None, source_id: str) -> None:
    if not items:
        return
    if db_path is None:
        try:
            _persist_concept_topic_scores(items, date, source_id)
            return
        except Exception:
            logger.exception(
                "concept_topic score write failed; ranking result unchanged date=%s source=%s",
                date,
                source_id,
            )
            return
    try:
        _persist_yp_topic_daily_scores(items, date, db_path, source_id)
    except Exception:
        logger.exception("yp_topic_daily score write failed (test/sqlite path)")


def _ensure_ranking_columns(db_path: str | None) -> None:
    key = db_path or "__default__"
    if key in _SCHEMA_READY_KEYS:
        return
    try:
        from core.db import get_connection

        conn = get_connection(db_path)
        try:
            for col, decl in (
                ("score", "REAL"),
                ("factors_json", "TEXT"),
                ("tags_json", "TEXT"),
                ("ranked_at", "TEXT"),
            ):
                try:
                    conn.execute(f"ALTER TABLE yp_topic_daily ADD COLUMN {col} {decl}")
                    conn.commit()
                except Exception:
                    pass
        finally:
            conn.close()
    except Exception:
        pass
    _SCHEMA_READY_KEYS.add(key)


def _query_rows(sql: str, params: tuple, db_path: str | None) -> list:
    try:
        from core.db import get_connection

        conn = get_connection(db_path)
        try:
            cur = conn.execute(sql, params)
            return list(cur.fetchall())
        finally:
            conn.close()
    except Exception:
        return []


def _match_limit_cpt(topic: dict, limit_index: dict) -> dict | None:
    code = _topic_code(topic)
    name = _norm_topic_name(topic.get("plate_name"))
    if code and code in limit_index.get("by_code", {}):
        return limit_index["by_code"][code]
    if name and name in limit_index.get("by_name", {}):
        return limit_index["by_name"][name]
    return None


def _sort_key(item: dict) -> tuple:
    return (
        -(_as_float(item.get("score")) or 0.0),
        -(_as_float((item.get("factors") or {}).get("heat")) or 0.0),
        -(_as_float((item.get("factors") or {}).get("fund")) or 0.0),
        -(_as_float(item.get("cons_total")) or 0.0),
        str(item.get("plate_name") or ""),
    )


def _fallback_sort_key(item: dict) -> tuple:
    return (
        -(_as_float(item.get("cons_total")) or 0.0),
        str(item.get("plate_name") or ""),
    )


def _topic_id(topic: dict) -> int:
    return int(_as_float(topic.get("id")) or 0)


def _topic_code(topic: dict) -> str:
    return _norm_topic_code(topic.get("plate_code"))


def _norm_topic_code(value: Any) -> str:
    return str(value or "").strip().upper()


def _norm_topic_name(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "").strip())


def _norm_stock_code(value: str) -> str:
    s = str(value or "").strip().upper()
    if "." in s:
        s = s.split(".", 1)[0]
    if len(s) == 8 and s[:2] in {"SH", "SZ", "BJ"} and s[2:].isdigit():
        s = s[2:]
    return s


def _match_kline(stock_code: str, by_code: dict[str, dict]) -> dict | None:
    keys = [str(stock_code or "").strip().upper(), _norm_stock_code(stock_code)]
    for key in keys:
        if key and key in by_code:
            return by_code[key]
    return None


def _previous_rank(code: str, context: dict) -> int | None:
    if not code:
        return None
    hist = context.get("rank_history", {}).get(code) or []
    for d, rank in hist:
        if d != context.get("date"):
            return rank
    return None


def _seen_previous_top10(code: str, context: dict) -> bool:
    return bool(code and code in context.get("previous_top10", set()))


def _is_three_day_down(code: str, current_rank: int | None, context: dict) -> bool:
    if current_rank is None or not code:
        return False
    ranks = [current_rank]
    for d, rank in context.get("rank_history", {}).get(code, []):
        if d != context.get("date"):
            ranks.append(rank)
        if len(ranks) >= 3:
            break
    return len(ranks) >= 3 and ranks[0] > ranks[1] > ranks[2]


def _rank_fell_vs_previous(code: str, current_rank: int | None, context: dict) -> bool:
    prev = _previous_rank(code, context)
    return current_rank is not None and prev is not None and current_rank > prev


def _add_tag(tags: list[str], tag: str) -> list[str]:
    if tag not in tags:
        tags.append(tag)
    return tags


def _date_variants(date: str) -> tuple[str, str]:
    s = str(date or "")
    compact = _compact_date(s)
    dashed = f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}" if len(compact) == 8 and compact.isdigit() else s
    return dashed, compact


def _compact_date(date: str) -> str:
    return str(date or "").replace("-", "")


def _loads_json(value: Any) -> Any:
    if not value:
        return {}
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(str(value))
    except Exception:
        return {}


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BEIJING_TZ)
    return dt.astimezone(BEIJING_TZ)


_PCT_KEYS = {
    "pct",
    "pct_chg",
    "change",
    "changerate",
    "change_rate",
    "changepercent",
    "change_percent",
    "zf",
    "zdf",
}
_AMOUNT_KEYS = {
    "amount",
    "turnover",
    "turnover_value",
    "turnovervalue",
    "trade_amount",
    "deal_amount",
    "cje",
}


def _extract_pct(obj: Any) -> float | None:
    parsed = _extract_numeric(obj, _PCT_KEYS)
    if parsed is not None:
        return parsed
    return _extract_m1_number(obj, ("60",))


def _extract_amount(obj: Any) -> float | None:
    parsed = _extract_numeric(obj, _AMOUNT_KEYS)
    if parsed is not None:
        return parsed
    return _extract_m1_number(obj, ("58",))


def _extract_m1_number(obj: Any, keys: tuple[str, ...]) -> float | None:
    if not isinstance(obj, dict):
        return None
    m1 = obj.get("m1")
    if not isinstance(m1, dict):
        return None
    for key in keys:
        parsed = _as_float(m1.get(key))
        if parsed is not None:
            return parsed
    return None


def _extract_numeric(obj: Any, keys: set[str]) -> float | None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            norm_key = str(key).strip().lower()
            if norm_key in keys:
                parsed = _as_float(value)
                if parsed is not None:
                    return parsed
        for value in obj.values():
            parsed = _extract_numeric(value, keys)
            if parsed is not None:
                return parsed
    elif isinstance(obj, list):
        for value in obj:
            parsed = _extract_numeric(value, keys)
            if parsed is not None:
                return parsed
    return None


def _first_number(row: dict, keys: tuple[str, ...]) -> float | None:
    for key in keys:
        if key in row:
            value = _as_float(row.get(key))
            if value is not None:
                return value
    return None


def _as_int(value: Any) -> int | None:
    parsed = _as_float(value)
    return int(parsed) if parsed is not None else None


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return float(int(value))
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    s = str(value).strip()
    if not s or s.lower() in {"nan", "none", "null", "--", "-"}:
        return None
    multiplier = 1.0
    if s.endswith("%"):
        s = s[:-1]
    if s.endswith("\u4ebf"):
        multiplier = 100000000.0
        s = s[:-1]
    elif s.endswith("\u4e07"):
        multiplier = 10000.0
        s = s[:-1]
    s = s.replace(",", "")
    try:
        f = float(s) * multiplier
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _clamp(value: float, lower: float = 0.0, upper: float = 1.0) -> float:
    return max(lower, min(upper, float(value)))
