# -*- coding: utf-8 -*-
"""
龙头自动归集器：从 fin-data 既有数据源识别"行业 → 龙头候选"并写入池子。

设计取舍：
- 因 fin-data 主库未维护"股票↔行业"主映射，importer 采用两条路线：
  1) yp_topic 走"题材 = 行业"路线，把 plate_code/plate_name 直接当作 IND_EXT_<plate_code>
     行业写入 industry_categories（source=yp_topic），并按 rank 给候选打分。
  2) org_trade / kline_stats / xuangubao 三类没有自带行业，采用"评分校准器"模式：
     仅对**已经在某些 industry_leaders 行业池里**（被任意 IND_* 收录）的标的，
     按其原行业逐一加分，不会无中生有。
- 所有写入统一走 _upsert_candidate，并通过 store.add_leader / update_leader 自动留痕。
"""

from __future__ import annotations

from typing import Optional

from .store import (
    LeaderSource,
    LeaderTag,
    LeaderTier,
    LISTING_CN,
    add_industry,
    add_leader,
    update_leader,
    list_leaders,
    list_industries_by_stock,
    _norm_code,
)


# 各数据源默认权重（可后续做成配置）
SOURCE_WEIGHTS = {
    LeaderSource.MANUAL: 100,
    LeaderSource.YP_TOPIC: 70,
    LeaderSource.ORG_TRADE: 60,
    LeaderSource.KLINE_STATS: 50,
    LeaderSource.XUANGUBAO: 40,
    LeaderSource.SENTIMENT: 30,
}


# ---------- 共用入口 ----------

def _upsert_candidate(
    industry_code: str,
    industry_name: str,
    stock_code: str,
    stock_name: str,
    source: str,
    reason: str,
    score_delta: float,
    db_path: Optional[str] = None,
) -> dict:
    """统一入口：保证行业存在 → 入池或累加评分。"""
    add_industry(industry_code, industry_name, source=source, db_path=db_path)
    code = _norm_code(stock_code)
    if not code:
        return {"skipped": True, "reason": "empty stock_code"}

    existing = list_leaders(
        industry_code=industry_code, active=True, limit=2000, db_path=db_path,
    )
    hit = next((x for x in existing if x["stock_code"] == code), None)
    if hit:
        new_score = float(hit.get("score") or 0) + float(score_delta)
        if new_score >= 200:
            new_tier = LeaderTier.ABSOLUTE
        elif new_score >= 120:
            new_tier = LeaderTier.SUB
        else:
            new_tier = hit["tier"]
        return update_leader(
            hit["id"], tier=new_tier, score=new_score,
            reason=f"{hit.get('reason') or ''} | {reason}".strip(" |"),
            db_path=db_path,
        )
    return add_leader(
        industry_code=industry_code,
        stock_code=code,
        stock_name=stock_name,
        tier=LeaderTier.CANDIDATE,
        tag=LeaderTag.CANDIDATE,
        source=source,
        reason=reason,
        score=float(score_delta),
        db_path=db_path,
    )


def _bump_score_for_existing(
    stock_code: str,
    stock_name: str,
    source: str,
    reason: str,
    score_delta: float,
    db_path: Optional[str] = None,
) -> list[dict]:
    """
    "评分校准器"模式：仅对该股票已被收录的 IND_* 行业逐一加分，不创建新行业。
    返回 [(industry_code, updated_leader)]。
    """
    rows = list_industries_by_stock(
        stock_code, active_only=True, listing=LISTING_CN, db_path=db_path,
    )
    out: list[dict] = []
    for r in rows:
        ind = r["industry_code"]
        ind_name = r.get("industry_name") or ind
        upd = _upsert_candidate(
            industry_code=ind, industry_name=ind_name,
            stock_code=stock_code, stock_name=stock_name,
            source=source, reason=reason, score_delta=score_delta,
            db_path=db_path,
        )
        if upd:
            out.append({"industry_code": ind, "leader": upd})
    return out


# ---------- 优品题材：题材即行业 ----------

def import_from_yp_topic(
    date_str: str,
    top_per_topic: int = 3,
    db_path: Optional[str] = None,
) -> dict:
    """
    优品题材：把每个 plate 当作一个外部行业 (IND_EXT_<plate_code>)，
    取 stocks[0:top_per_topic] 写入候选龙头，按 rank 给分。
    """
    from db import list_yp_topic_by_date

    topics = list_yp_topic_by_date(
        date_str, max_stocks_per_topic=top_per_topic, db_path=db_path,
    )
    rank_score = {1: 30.0, 2: 20.0, 3: 10.0}
    n_upsert = 0
    for t in topics or []:
        plate_code = (t.get("plate_code") or "").strip()
        plate_name = (t.get("plate_name") or "").strip()
        if not plate_code or not plate_name:
            continue
        ind_code = f"IND_EXT_YP_{plate_code}"
        for s in (t.get("stocks") or [])[:top_per_topic]:
            code = (s.get("code") or "").strip()
            name = (s.get("name") or "").strip()
            rank = int(s.get("rank") or 99)
            delta = rank_score.get(rank, 5.0)
            r = _upsert_candidate(
                industry_code=ind_code, industry_name=f"题材-{plate_name}",
                stock_code=code, stock_name=name,
                source=LeaderSource.YP_TOPIC,
                reason=f"yp_topic[{date_str}] {plate_name} rank={rank}",
                score_delta=delta, db_path=db_path,
            )
            if r:
                n_upsert += 1
    return {
        "date": date_str, "source": LeaderSource.YP_TOPIC,
        "topics": len(topics or []), "upserts": n_upsert,
    }


# ---------- 机构买卖：按净买排名给分 ----------

def import_from_org_trade(
    date_str: str,
    top_n: int = 100,
    db_path: Optional[str] = None,
) -> dict:
    """
    机构买卖（东财）：当日净买入 top N，对其已收录的行业池逐一加分。
    rank 1-10:+15；11-30:+10；其余:+5。
    """
    from db import list_eastmoney_org_trade_by_date

    rows = list_eastmoney_org_trade_by_date(date_str, db_path=db_path) or []
    rows = rows[:top_n]
    n_upsert = 0
    for r in rows:
        code = (r.get("secucode") or r.get("symbol") or "")
        name = (r.get("security_name_abbr") or r.get("name") or "")
        rank = int(r.get("rank") or 99)
        if rank <= 10:
            delta = 15.0
        elif rank <= 30:
            delta = 10.0
        else:
            delta = 5.0
        ups = _bump_score_for_existing(
            stock_code=code, stock_name=name,
            source=LeaderSource.ORG_TRADE,
            reason=f"org_trade[{date_str}] rank={rank} netBuy={r.get('net_buy_amt')}",
            score_delta=delta, db_path=db_path,
        )
        n_upsert += len(ups)
    return {
        "date": date_str, "source": LeaderSource.ORG_TRADE,
        "scanned": len(rows), "upserts": n_upsert,
    }


# ---------- 红K线统计：30 日红K线 / 涨幅 top ----------

def import_from_kline_stats(
    date_str: str,
    top_n: int = 100,
    db_path: Optional[str] = None,
) -> dict:
    """
    红K线统计：取当日 30日红K线天数 top + 30日涨幅 top，对池内标的加分。
    """
    from db import list_kline_stats_by_date

    rows_red = list_kline_stats_by_date(
        date_str, order_by="red_days_in_period", limit=top_n, db_path=db_path,
    ) or []
    rows_pct = list_kline_stats_by_date(
        date_str, order_by="period_change_pct", limit=top_n, db_path=db_path,
    ) or []
    n_upsert = 0
    for r in rows_red:
        code = r.get("stock_code") or r.get("symbol") or r.get("secucode") or ""
        name = r.get("stock_name") or r.get("name") or ""
        ups = _bump_score_for_existing(
            stock_code=code, stock_name=name,
            source=LeaderSource.KLINE_STATS,
            reason=f"kline[{date_str}] red30={r.get('red_days_in_period')}",
            score_delta=10.0, db_path=db_path,
        )
        n_upsert += len(ups)
    for r in rows_pct:
        code = r.get("stock_code") or r.get("symbol") or r.get("secucode") or ""
        name = r.get("stock_name") or r.get("name") or ""
        ups = _bump_score_for_existing(
            stock_code=code, stock_name=name,
            source=LeaderSource.KLINE_STATS,
            reason=f"kline[{date_str}] chgPct={r.get('period_change_pct')}",
            score_delta=8.0, db_path=db_path,
        )
        n_upsert += len(ups)
    return {
        "date": date_str, "source": LeaderSource.KLINE_STATS,
        "scanned_red": len(rows_red), "scanned_pct": len(rows_pct),
        "upserts": n_upsert,
    }


# ---------- 选股宝涨停池：连板高度 ----------

def import_from_xuangubao(
    date_str: str,
    pool_names: Optional[list[str]] = None,
    db_path: Optional[str] = None,
) -> dict:
    """
    选股宝涨停相关池：连板天数 × 8 加分，对池内标的执行。
    """
    from db import list_xuangubao_pool_by_date

    pool_names = pool_names or ["limit_up", "yesterday_limit_up"]
    pool_data = list_xuangubao_pool_by_date(date_str, db_path=db_path)
    pools = (pool_data.get("pools") or {}) if isinstance(pool_data, dict) else {}
    n_upsert = 0
    scanned = 0
    for pn in pool_names:
        for r in pools.get(pn) or []:
            scanned += 1
            code = r.get("symbol") or ""
            name = r.get("stock_chi_name") or ""
            days = int(r.get("limit_up_days") or 1)
            delta = max(8.0 * days, 8.0)
            ups = _bump_score_for_existing(
                stock_code=code, stock_name=name,
                source=LeaderSource.XUANGUBAO,
                reason=f"xuangubao[{date_str}] {pn} 连板{days}",
                score_delta=delta, db_path=db_path,
            )
            n_upsert += len(ups)
    return {
        "date": date_str, "source": LeaderSource.XUANGUBAO,
        "pools": pool_names, "scanned": scanned, "upserts": n_upsert,
    }


# ---------- 一键全跑 ----------

def import_all(date_str: str, db_path: Optional[str] = None) -> dict:
    results = {
        "yp_topic":   import_from_yp_topic(date_str, db_path=db_path),
        "org_trade":  import_from_org_trade(date_str, db_path=db_path),
        "kline":      import_from_kline_stats(date_str, db_path=db_path),
        "xuangubao":  import_from_xuangubao(date_str, db_path=db_path),
    }
    return {"date": date_str, "results": results}
