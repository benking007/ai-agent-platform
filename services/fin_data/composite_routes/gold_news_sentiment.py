"""/api/v1/composite/gold-news-sentiment + gold-move-attribution

贵金属快讯规则打分（无 LLM）+ 价格异动归因。
关键词表与前端 page_precious.js 的 PM_NEWS_KEYS / PM_NEWS_EXCLUDE 对齐。
利多 / 利空词表可调（改下方常量即可）。
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Query

from ._fetchers import fetch_json

router = APIRouter()

BJ_TZ = timezone(timedelta(hours=8))

# 与前端 page_precious.js PM_NEWS_KEYS / PM_NEWS_EXCLUDE 保持一致（可调）
PM_NEWS_KEYS = (
    "黄金", "金价", "贵金属", "伦敦金", "白银", "银价", "铂金", "钯金",
    "央行", "美联储", "非农", "CPI", "通胀", "降息", "加息", "金条",
)
PM_NEWS_EXCLUDE = ("金融", "银行", "基金", "金银花")

# 利多词表：每词 +1~+2；标题命中 ×2、摘要命中 ×1（可调）
BULLISH_TERMS: dict[str, int] = {
    "降息": 2,
    "宽松": 2,
    "购金": 2,
    "买入": 1,
    "增持": 2,
    "避险": 2,
    "地缘": 1,
    "冲突": 1,
    "制裁": 1,
    "通胀超预期": 2,
    "抗通胀": 2,
    "ETF流入": 2,
    "央行买金": 2,
    "实物需求": 1,
    "弱势美元": 2,
    "美联储转鸽": 2,
    "领涨": 2,
    "利好": 2,
    "涨超": 1,
    "大涨": 2,
    "创新高": 2,
    "涨停": 2,
    "走强": 1,
    "需求强劲": 2,
    "流入": 2,
    "回升": 1,
    "涨幅居前": 1,
}

# 利空词表：每词 -1~-2；标题命中 ×2、摘要命中 ×1（可调）
BEARISH_TERMS: dict[str, int] = {
    "加息": 2,
    "缩表": 2,
    "鹰派": 2,
    "抛售": 2,
    "减持": 2,
    "流出": 2,
    "强势美元": 2,
    "收益率上行": 1,
    "需求疲软": 1,
    "库存增加": 1,
    "获利了结": 1,
    "美联储转鹰": 2,
    "降息推迟": 2,
    "领跌": 2,
    "大跌": 2,
    "跌超": 1,
    "走弱": 1,
    "回落": 1,
    "跌停": 2,
    "承压": 1,
    "涨幅收窄": 1,
    "回调": 1,
}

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


def _match_pm_news(title: str, summary: str) -> bool:
    text = f"{title}{summary}"
    if not any(k in text for k in PM_NEWS_KEYS):
        return False
    if any(k in text for k in PM_NEWS_EXCLUDE):
        return False
    return True


def _score_text(title: str, summary: str) -> tuple[int, list[str]]:
    """标题命中 ×2、摘要命中 ×1；同一词在同一字段只计一次。"""
    # 长词优先，避免「降息」吃掉「降息推迟」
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
    if not _match_pm_news(title, summary):
        return None
    score, terms = _score_text(title, summary)
    return {
        "title": title,
        "summary": summary,
        "time": raw.get("time") or "",
        "score": score,
        "verdict": _verdict(score),
        "matched_terms": terms,
    }


def _summarize(items: list[dict[str, Any]]) -> dict[str, Any]:
    bullish = sum(1 for it in items if it["verdict"] == "利多")
    bearish = sum(1 for it in items if it["verdict"] == "利空")
    neutral = sum(1 for it in items if it["verdict"] == "中性")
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


async def collect_gold_news_sentiment(
    limit: int = 20,
    min_abs_score: int = 0,
) -> dict[str, Any]:
    cache_key = f"{limit}:{min_abs_score}"
    ent = _cache.get(cache_key)
    if ent and time.time() - ent["ts"] <= _TTL_SEC:
        return ent["data"]

    try:
        raw = await fetch_json("/api/v1/aspd/news/global", {"limit": 50, "page_size": 50})
    except Exception:
        raw = {}
    records = (raw or {}).get("records") or []
    scored: list[dict[str, Any]] = []
    for rec in records:
        item = _score_item(rec if isinstance(rec, dict) else {})
        if item is None:
            continue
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
    }
    _cache[cache_key] = {"ts": time.time(), "data": payload}
    return payload


def _macro_drivers(ctx: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not ctx:
        return []
    out: list[dict[str, Any]] = []
    for key, title in (
        ("real_rate_tips_10y", "实际利率（TIPS 10Y）"),
        ("cftc_cot_gold", "CFTC COT 黄金"),
        ("price_percentile", "金价历史分位"),
    ):
        blk = ctx.get(key) or {}
        if not blk.get("available"):
            continue
        note = blk.get("note") or ""
        flag = blk.get("flag") or ""
        detail = " · ".join(x for x in (flag, note) if x)
        if not detail:
            continue
        out.append({
            "type": "macro",
            "evidence_type": "static_macro",
            "causal": False,
            "title": title,
            "detail": detail,
            "time": blk.get("as_of"),
            "score": None,
        })
    return out


async def _current_gold_observation() -> dict[str, Any]:
    """Return a truthful current/session observation, never label it as N-minute data."""
    try:
        data = await fetch_json(
            "/api/v1/realtime/precious-metals",
            {"products": "hf_XAU"},
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "available": False,
            "window_verified": False,
            "error": f"realtime_price_unavailable: {type(exc).__name__}",
        }
    item = next(
        (
            row
            for row in (data or {}).get("items") or []
            if isinstance(row, dict) and row.get("product_key") == "hf_XAU"
        ),
        None,
    )
    if not item or not isinstance(item.get("current_price"), (int, float)):
        return {
            "available": False,
            "window_verified": False,
            "error": "realtime_price_empty",
        }
    date = str(item.get("date") or "")
    update_time = str(item.get("update_time") or "")
    return {
        "available": True,
        "instrument": "hf_XAU",
        "current_price": float(item["current_price"]),
        "unit": item.get("unit") or "美元/盎司",
        "session_change_pct": item.get("change_percent"),
        "session_change_basis": "current_vs_open",
        "as_of": "T".join(part for part in (date, update_time) if part) or None,
        "source": "realtime/precious-metals",
        "window_verified": False,
        "reason": "minute_price_history_unavailable",
    }


@router.get("/gold-news-sentiment")
async def gold_news_sentiment(
    limit: int = Query(20, ge=1, le=50),
    min_abs_score: int = Query(0, ge=0, le=20),
) -> dict[str, Any]:
    """贵金属快讯关键词过滤 + 规则情绪打分。"""
    return await collect_gold_news_sentiment(limit=limit, min_abs_score=min_abs_score)


@router.get("/gold-move-attribution")
async def gold_move_attribution(
    move_pct: float = Query(0.5, description="触发异动的涨跌幅绝对值（%）"),
    direction: str = Query("up", description="up / down"),
    minutes: int = Query(60, ge=1, le=1440),
) -> dict[str, Any]:
    """价格异动归因：对应情绪 top3 快讯 + gold-context 关键论据。"""
    direction = (direction or "up").strip().lower()
    if direction not in {"up", "down"}:
        direction = "up"
    want = "利多" if direction == "up" else "利空"

    news_result, observation_result, ctx_result = await asyncio.gather(
        collect_gold_news_sentiment(limit=50, min_abs_score=0),
        _current_gold_observation(),
        fetch_json("/api/v1/composite/gold-context", {"window_years": 3}),
        return_exceptions=True,
    )
    news = news_result if isinstance(news_result, dict) else {"items": []}
    observation = (
        observation_result
        if isinstance(observation_result, dict)
        else {"available": False, "window_verified": False, "error": "price_check_failed"}
    )
    observation["requested_window_minutes"] = minutes
    items = [it for it in (news.get("items") or []) if it.get("verdict") == want]
    items.sort(key=lambda it: abs(int(it.get("score") or 0)), reverse=True)
    top = items[:3]

    drivers: list[dict[str, Any]] = []
    for it in top:
        drivers.append({
            "type": "news",
            "evidence_type": "matched_news",
            "causal": False,
            "title": it.get("title") or "",
            "detail": it.get("summary") or it.get("verdict") or "",
            "time": it.get("time"),
            "score": it.get("score"),
        })

    ctx = ctx_result if isinstance(ctx_result, dict) else None
    drivers.extend(_macro_drivers(ctx if isinstance(ctx, dict) else None))

    note = (
        f"未验证 hf_XAU 近 {minutes} 分钟达到 {abs(float(move_pct)):.2f}% 阈值；"
        + (f"发现方向相符快讯 {len(top)} 条，但不声明因果；" if top else "无方向相符新闻触发；")
        + "宏观论据仅作为静态背景"
    )
    return {
        "success": True,
        "triggered": False,
        "trigger_status": "unverified_price_window",
        "requested_move_pct": abs(float(move_pct)),
        "move_pct": None,
        "direction": direction,
        "minutes": minutes,
        "price_observation": observation,
        "news_triggered": bool(top),
        "drivers": drivers,
        "evidence": drivers,
        "as_of": _now_iso(),
        "sources": ["realtime/precious-metals", "aspd/news/global", "gold-context"],
        "note": note,
    }
