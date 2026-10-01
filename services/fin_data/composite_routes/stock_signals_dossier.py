"""/api/v1/composite/stock-signals — 单股多策略信号雷达。

设计哲学：
  fin-data 不做决策建议（不写"打分加权"），只产出"事实信号矩阵"。
  Agent / LLM 拿到这只股最近 N 天被哪些观察池命中过 → 自己综合判断。

涵盖的信号源（当前 6 个，按需扩展）：
  - kline_red          连续红 K 信号（kline_stats）
  - popular_org        人气+资金共振（strategies/popular_org）
  - org_consensus      机构共识（strategies/org_consensus）
  - topic_leaders      题材龙头（strategies/topic_leaders）
  - emo_strength       情绪强度（strategies/emo_strength）
  - industry_leader_consensus  行业龙头多源共振

输入：
  ?code=600519           6 位 A 股代码（自动 .SH/.SZ/.BJ）
  ?ts_code=600519.SH     完整代码
  ?days=5                往回看几个交易日（默认 5）

返回：
  {ts_code, name, as_of_date, lookback_days, total_signals, sources_hit, signals:[...], _meta}
"""

from __future__ import annotations

import functools
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core.dossier_identity import enrich_subject

from ._fetchers import fetch_json, gather_fields

router = APIRouter()

VALID_SOURCES = {
    "kline_red", "popular_org", "org_consensus",
    "topic_leaders", "emo_strength", "industry_leader_consensus",
}


def _ts_code(raw: str) -> str:
    raw = (raw or "").strip().upper()
    if not raw:
        return ""
    if "." in raw:
        return raw
    # 6 → ts_code 简单规则
    if raw.startswith(("60", "68")):
        return f"{raw}.SH"
    if raw.startswith(("4", "8", "9")):
        return f"{raw}.BJ"
    if raw.startswith(("0", "30")):
        return f"{raw}.SZ"
    return f"{raw}.SH"


def _six(ts_code: str) -> str:
    return ts_code.split(".", 1)[0] if "." in ts_code else ts_code


def _recent_dates(days: int) -> list[str]:
    """最近 N 个工作日 YYYY-MM-DD（倒序，最近的在前）。"""
    out: list[str] = []
    d = datetime.now()
    while len(out) < days:
        if d.weekday() < 5:
            out.append(d.strftime("%Y-%m-%d"))
        d -= timedelta(days=1)
    return out


# ─── 信号 fetcher：每个返回 list[signal_dict] ──────────────────────────────


async def _fetch_kline_red(ts_code: str, dates: list[str]) -> list[dict]:
    """连续红 K / 30 日强势：kline/stock/{code} 返回该股最近 N 期 stats。"""
    code = _six(ts_code)
    data = await fetch_json(f"/api/v1/kline/stock/{code}", {})
    items = (data or {}).get("items") or []
    signals = []
    for it in items[:len(dates)]:
        cr = it.get("consecutive_red_days") or 0
        rd = it.get("red_days_in_period") or 0
        pct = it.get("period_change_pct") or 0
        if cr >= 5 or rd >= 15 or pct >= 20:
            strength = "high" if (cr >= 8 or pct >= 40) else "mid"
            signals.append({
                "source": "kline_red",
                "signal_type": "红 K 趋势",
                "date": it.get("date"),
                "strength": strength,
                "evidence": {
                    "consecutive_red_days": cr,
                    "red_days_in_period": rd,
                    "period_change_pct": pct,
                    "latest_close": it.get("latest_close"),
                },
            })
    return signals


async def _fetch_strategy_signals(strategy_id: str, signal_type: str,
                                   ts_code: str, dates: list[str]) -> list[dict]:
    """通用 fetcher：跑 strategies/<id>?date=... 然后过滤 ts_code 命中。"""
    code = _six(ts_code)
    signals: list[dict] = []
    for d in dates:
        try:
            data = await fetch_json(f"/api/v1/strategies/{strategy_id}",
                                    {"date": d, "limit": 100})
            items = (data or {}).get("items") or []
        except Exception:
            continue
        for it in items:
            sym = (it.get("symbol") or it.get("ts_code") or "").upper()
            if _six(sym) != code:
                continue
            signals.append({
                "source": strategy_id,
                "signal_type": signal_type,
                "date": d,
                "strength": "mid",
                "evidence": {k: v for k, v in it.items()
                             if k not in ("symbol", "name", "ts_code")},
            })
            break  # 一只股在某 strategy 同日只算一条
    return signals


async def _fetch_popular_org(ts_code: str, dates: list[str]) -> list[dict]:
    return await _fetch_strategy_signals("popular_org", "人气+资金共振", ts_code, dates)


async def _fetch_org_consensus(ts_code: str, dates: list[str]) -> list[dict]:
    return await _fetch_strategy_signals("org_consensus", "机构共识", ts_code, dates)


async def _fetch_topic_leaders(ts_code: str, dates: list[str]) -> list[dict]:
    return await _fetch_strategy_signals("topic_leaders", "题材龙头", ts_code, dates)


async def _fetch_emo_strength(ts_code: str, dates: list[str]) -> list[dict]:
    return await _fetch_strategy_signals("emo_strength", "情绪强度", ts_code, dates)


async def _fetch_industry_leader(ts_code: str, dates: list[str]) -> list[dict]:
    return await _fetch_strategy_signals(
        "industry_leader_consensus", "行业龙头多源共振", ts_code, dates)


_FETCHER_MAP: dict[str, tuple[Any, str]] = {
    "kline_red":                  (_fetch_kline_red,        "kline/stock"),
    "popular_org":                (_fetch_popular_org,      "strategies/popular_org"),
    "org_consensus":              (_fetch_org_consensus,    "strategies/org_consensus"),
    "topic_leaders":              (_fetch_topic_leaders,    "strategies/topic_leaders"),
    "emo_strength":               (_fetch_emo_strength,     "strategies/emo_strength"),
    "industry_leader_consensus":  (_fetch_industry_leader,  "strategies/industry_leader_consensus"),
}


@router.get("/stock-signals")
async def stock_signals(
    code: str = Query("", description="6 位代码（自动猜后缀）"),
    ts_code: str = Query("", description="完整代码（如 600519.SH）"),
    days: int = Query(5, ge=1, le=30, description="往回看 N 个工作日"),
    sources: str = Query("", description="逗号分隔信号源；空 = 全部 6 个"),
):
    """单股多策略信号雷达 — 该股最近 N 天被哪些策略池命中过 + 强度 + 证据。

    用法：
        GET /api/v1/composite/stock-signals?code=600519
        GET /api/v1/composite/stock-signals?ts_code=600519.SH&days=10
        GET /api/v1/composite/stock-signals?code=600519&sources=popular_org,kline_red
    """
    ts = ts_code.strip().upper() if ts_code else _ts_code(code)
    if not ts:
        return JSONResponse(status_code=400, content={
            "error": "missing_subject",
            "detail": "需提供 ?code=<6位> 或 ?ts_code=<完整代码>",
        })

    if sources:
        src_list = [s.strip() for s in sources.split(",") if s.strip()]
        bad = [s for s in src_list if s not in VALID_SOURCES]
        if bad:
            return JSONResponse(status_code=400, content={
                "error": "bad_sources",
                "detail": f"未知信号源: {bad}",
                "valid": sorted(VALID_SOURCES),
            })
    else:
        src_list = sorted(VALID_SOURCES)

    dates = _recent_dates(days)
    plan = {
        s: (functools.partial(_FETCHER_MAP[s][0], ts, dates), _FETCHER_MAP[s][1])
        for s in src_list
    }
    results, meta = await gather_fields(plan, timeout=10.0)

    # 聚合所有 signals 成一个列表
    all_signals: list[dict] = []
    sources_hit: list[str] = []
    for src, val in results.items():
        if isinstance(val, dict) and "error" in val and "source" in val:
            # 降级失败的 source 不计
            continue
        if isinstance(val, list) and val:
            sources_hit.append(src)
            all_signals.extend(val)

    # 按日期降序排
    all_signals.sort(key=lambda s: s.get("date", ""), reverse=True)

    return enrich_subject({
        "scope": "A 股个股信号雷达",
        "ts_code": ts,
        "as_of_date": dates[0] if dates else None,
        "lookback_days": days,
        "total_signals": len(all_signals),
        "sources_hit": sources_hit,
        "sources_queried": src_list,
        "signals": all_signals,
        "_meta": meta,
        "_hint": "fin-data 只给事实信号，不打分；LLM 自行综合（多 source 同时命中 = 高置信）",
    }, symbol=ts, market="A")
