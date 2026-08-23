"""/api/v1/composite/bond-news-sentiment

债券快讯规则打分（无 LLM）。关键词表与前端 page_bond.js 的
BOND_NEWS_KEYS / BOND_NEWS_EXCLUDE 对齐。利多 / 利空词表可调（改下方常量即可）。
失败返回 {success:false, error}，不伪造。
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Query

from ._fetchers import fetch_json

router = APIRouter()

BJ_TZ = timezone(timedelta(hours=8))

# 与前端 page_bond.js BOND_NEWS_KEYS / BOND_NEWS_EXCLUDE 保持一致（可调）
BOND_NEWS_KEYS = (
    "国债", "利率债", "信用债", "央行", "MLF", "逆回购", "降准", "降息",
    "LPR", "美债", "收益率曲线", "地方债", "城投", "中票", "短融", "债券", "固收",
)
BOND_NEWS_EXCLUDE = ("金银花", "基金定投", "保险产品")

# 利多词表：每词 +1~+2；标题命中 ×2、摘要命中 ×1（可调）
BULLISH_TERMS: dict[str, int] = {
    "超预期宽松": 2,
    "流动性充裕": 2,
    "收益率下行": 2,
    "降准": 2,
    "降息": 2,
    "宽松": 2,
    "净投放": 2,
    "利多": 2,
    "呵护": 2,
    "加杠杆": 1,
    "买入": 1,
    "买盘": 1,
}

# 利空词表：每词 -1~-2；标题命中 ×2、摘要命中 ×1（可调）
BEARISH_TERMS: dict[str, int] = {
    "收益率上行": 2,
    "供给放量": 2,
    "评级下调": 2,
    "资金面紧张": 2,
    "加息": 2,
    "收紧": 2,
    "净回笼": 2,
    "违约": 2,
    "利空": 2,
    "抛售": 2,
    "卖盘": 1,
    "赎回": 1,
}

NEWS_SOURCE = "eastmoney.np-weblist"
_TTL_SEC = 60
_cache: dict[str, Any] = {}


def _now_iso() -> str:
    return datetime.now(BJ_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _verdict(score: int) -> str:
    if score > 0:
        return "利多"
    if score < 0:
        return "利空"
    return "中性"


def _sentiment(score: int) -> str:
    if score > 0:
        return "bullish"
    if score < 0:
        return "bearish"
    return "neutral"


def _match_bond_news(title: str, summary: str) -> bool:
    text = f"{title}{summary}"
    if not any(k in text for k in BOND_NEWS_KEYS):
        return False
    if any(k in text for k in BOND_NEWS_EXCLUDE):
        return False
    return True


def _score_text(title: str, summary: str) -> tuple[int, list[str]]:
    """标题命中 ×2、摘要命中 ×1；同一词在同一字段只计一次。"""
    bull = sorted(BULLISH_TERMS.items(), key=lambda x: len(x[0]), reverse=True)
    bear = sorted(BEARISH_TERMS.items(), key=lambda x: len(x[0]), reverse=True)
    score = 0
    matched: list[str] = []

    def _apply(field: str, weight: int) -> None:
        nonlocal score
        used_spans: list[tuple[int, int]] = []
        for term, pts in bull + [(t, -p) for t, p in bear]:
            start = 0
            while True:
                idx = field.find(term, start)
                if idx < 0:
                    break
                end = idx + len(term)
                if any(not (end <= a or idx >= b) for a, b in used_spans):
                    start = idx + 1
                    continue
                used_spans.append((idx, end))
                score += pts * weight
                if term not in matched:
                    matched.append(term)
                start = end

    _apply(title or "", 2)
    _apply(summary or "", 1)
    return score, matched


def _score_item(raw: dict[str, Any]) -> dict[str, Any] | None:
    title = str(raw.get("title") or "")
    summary = str(raw.get("summary") or "")
    if not _match_bond_news(title, summary):
        return None
    score, terms = _score_text(title, summary)
    return {
        "title": title,
        "summary": summary,
        "time": raw.get("time") or "",
        "source": raw.get("source") or NEWS_SOURCE,
        "score": score,
        "verdict": _verdict(score),
        "sentiment": _sentiment(score),
        "matched_terms": terms,
    }


def _summarize(items: list[dict[str, Any]]) -> dict[str, Any]:
    bullish = sum(1 for it in items if it["sentiment"] == "bullish")
    bearish = sum(1 for it in items if it["sentiment"] == "bearish")
    neutral = sum(1 for it in items if it["sentiment"] == "neutral")
    net = sum(int(it["score"]) for it in items)
    if net > 0:
        dominant = "利多"
    elif net < 0:
        dominant = "利空"
    else:
        dominant = "中性"
    return {
        "bullish": bullish,
        "bearish": bearish,
        "neutral": neutral,
        "net_score": net,
        "dominant": dominant,
    }


def _fail(error: str) -> dict[str, Any]:
    return {"success": False, "error": str(error)[:300], "items": [], "summary": {}}


async def collect_bond_news_sentiment(
    limit: int = 30,
    min_abs_score: int = 0,
) -> dict[str, Any]:
    cache_key = f"{limit}:{min_abs_score}"
    ent = _cache.get(cache_key)
    if ent and time.time() - ent["ts"] <= _TTL_SEC:
        return ent["data"]

    page_size = min(200, max(50, int(limit) * 3))
    try:
        raw = await fetch_json(
            "/api/v1/aspd/news/global",
            {"limit": page_size, "page_size": page_size},
        )
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)

    if not isinstance(raw, dict):
        return _fail("invalid_payload")
    if raw.get("success") is False or raw.get("error"):
        return _fail(raw.get("error") or raw.get("detail") or "upstream_unavailable")

    records = raw.get("records") or raw.get("items") or []
    if not isinstance(records, list):
        return _fail("invalid_records")

    scored: list[dict[str, Any]] = []
    keys_hit = 0
    for rec in records:
        item = _score_item(rec if isinstance(rec, dict) else {})
        if item is None:
            continue
        keys_hit += 1
        if abs(int(item["score"])) < min_abs_score:
            continue
        scored.append(item)
        if len(scored) >= limit:
            break

    payload = {
        "success": True,
        "generated_at": _now_iso(),
        "items": scored,
        "summary": _summarize(scored),
        "filter": {
            "raw_count": len(records),
            "keys_hit": keys_hit,
            "returned": len(scored),
            "keys": list(BOND_NEWS_KEYS),
        },
    }
    _cache[cache_key] = {"ts": time.time(), "data": payload}
    return payload


@router.get("/bond-news-sentiment")
async def bond_news_sentiment(
    limit: int = Query(30, ge=1, le=80),
    min_abs_score: int = Query(0, ge=0, le=20),
) -> dict[str, Any]:
    """债券快讯关键词过滤 + 规则情绪打分。"""
    return await collect_bond_news_sentiment(limit=limit, min_abs_score=min_abs_score)
