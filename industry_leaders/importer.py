# -*- coding: utf-8 -*-
"""
龙头自动归集器：从 fin-data 既有数据源识别"行业 → 龙头候选"并写入池子。

当前仅实现"骨架"，留出明确 TODO：
- import_from_yp_topic(date)        优品题材：板块 stocks[0:N] → 候选龙头
- import_from_org_trade(date, days) 机构买卖：连续多日净买 → 候选龙头
- import_from_kline_stats(date)     红K线统计：行业归类后 30日红K线 + 涨幅 top → 候选
- import_from_xuangubao(date)       涨停池：连板高度 + 行业 → 候选

每个 importer 共用 _upsert_candidate(...) 入口，统一打分、去重、写历史。
"""

from __future__ import annotations

from typing import Optional

from .store import (
    LeaderSource,
    LeaderTag,
    LeaderTier,
    add_industry,
    add_leader,
    update_leader,
    list_leaders,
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

    existing = list_leaders(
        industry_code=industry_code, active=True, limit=500, db_path=db_path,
    )
    hit = next((x for x in existing if x["stock_code"] == code), None)
    if hit:
        new_score = float(hit.get("score") or 0) + float(score_delta)
        new_tier = LeaderTier.SUB if new_score >= 120 else (
            LeaderTier.ABSOLUTE if new_score >= 200 else hit["tier"]
        )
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


# -------- 各数据源 importer（骨架，待实现） --------

def import_from_yp_topic(
    date_str: str,
    top_per_topic: int = 3,
    db_path: Optional[str] = None,
) -> dict:
    """
    TODO:
    1. from db import list_yp_topic_by_date
    2. 遍历 topics，industry_code = plate_code, industry_name = plate_name
    3. 取 stocks[0:top_per_topic]，按 rank 给分（第 1 名 +30，第 2 名 +20，第 3 名 +10）
    4. 调 _upsert_candidate(... source=LeaderSource.YP_TOPIC ...)
    """
    return {"date": date_str, "imported": 0, "todo": True, "source": "yp_topic"}


def import_from_org_trade(
    date_str: str,
    consecutive_days: int = 3,
    db_path: Optional[str] = None,
) -> dict:
    """
    TODO:
    1. 取近 N 日机构净买入，按 secucode 聚合，连续 >=consecutive_days 净买
    2. 行业归类暂时取自股票所在板块（可借优品题材或后续增量字段）
    3. _upsert_candidate(... source=LeaderSource.ORG_TRADE, score_delta=连续天数*10 ...)
    """
    return {"date": date_str, "imported": 0, "todo": True, "source": "eastmoney_org_trade"}


def import_from_kline_stats(
    date_str: str,
    top_per_industry: int = 5,
    db_path: Optional[str] = None,
) -> dict:
    """
    TODO:
    1. from db import list_kline_stats_by_date
    2. 按行业分组（行业字段需补充，可走第二张映射表 stock_industry_map）
    3. 取每行业 30日红K线天数 top + 30日涨幅 top
    4. _upsert_candidate(... source=LeaderSource.KLINE_STATS ...)
    """
    return {"date": date_str, "imported": 0, "todo": True, "source": "kline_stats"}


def import_from_xuangubao(
    date_str: str,
    pool_names: Optional[list[str]] = None,
    db_path: Optional[str] = None,
) -> dict:
    """
    TODO:
    1. from db import list_xuangubao_pool_by_date
    2. 取 limit_up / yesterday_limit_up 池，连板高度 limit_up_days >=2 优先
    3. 通过 surge_reason / 板块映射推断行业
    4. _upsert_candidate(... source=LeaderSource.XUANGUBAO, score_delta=连板天数*8 ...)
    """
    return {"date": date_str, "imported": 0, "todo": True, "source": "xuangubao_pool"}


def import_all(date_str: str, db_path: Optional[str] = None) -> dict:
    """一键执行全部数据源归集（骨架）。"""
    results = {
        "yp_topic":   import_from_yp_topic(date_str, db_path=db_path),
        "org_trade":  import_from_org_trade(date_str, db_path=db_path),
        "kline":      import_from_kline_stats(date_str, db_path=db_path),
        "xuangubao":  import_from_xuangubao(date_str, db_path=db_path),
    }
    return {"date": date_str, "results": results}
