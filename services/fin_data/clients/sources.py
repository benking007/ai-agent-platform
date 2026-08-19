#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
数据源注册与抽象层：为多品类数据接入、查询、展示提供可扩展入口。

新增数据源步骤：
  1. 实现该数据源的查询能力（如 db 表 + 查询函数）
  2. 在 SOURCES 中注册 id、名称、描述、handlers
  3. 前端与 /api/v1/sources/{id} 自动支持新源，无需改路由
"""

import copy
import json
import os
import time
from typing import Any, Callable, Optional

# 数据源 ID 常量，便于引用
SOURCE_THS_FLASH = "ths_flash"
SOURCE_YP_TOPIC = "yp_topic"
SOURCE_XUANGUBAO_POOL = "xuangubao_pool"
SOURCE_EASTMONEY_ORG_TRADE = "eastmoney_org_trade"
SOURCE_EMO_MOVER_INTERPRET = "emo_mover_interpret"
SOURCE_SENTIMENT_POPULAR = "sentiment_popular"
SOURCE_JIN10 = "jin10"  # 金十数据
SOURCE_TUSHARE_FINANCE = "tushare_finance"  # Tushare 金融数据技能
SOURCE_SENTIMENT_CACHE = "sentiment_analysis"  # 情绪分析缓存
SOURCE_KLINE_STATS = "kline_stats"  # 红K线统计
SOURCE_INDUSTRY_LEADERS = "industry_leaders"  # 行业龙头股池（手工 + 自动归集）

# Handler 类型：无额外参数时用 None，有参数时由路由传入
# 每个 source 提供：list_dates, list_by_date, list_premarket, search, get_latest, (可选) get_by_id
SourceHandlers = dict[str, Any]

_YP_TOPIC_LATEST_CACHE: dict[tuple[str, str, int], tuple[float, list[dict]]] = {}


def _cache_ttl_seconds(env_name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(env_name, str(default))))
    except (TypeError, ValueError):
        return default


def _copy_items(items: list[dict]) -> list[dict]:
    return copy.deepcopy(items)


def _loads_json(value: Any, fallback: Any) -> Any:
    if value is None:
        return fallback
    if isinstance(value, (dict, list)):
        return value
    try:
        parsed = json.loads(str(value))
    except Exception:
        return fallback
    return parsed


def _yp_topic_item_from_row(row: Any, source_id: str, rank: int | None = None) -> dict:
    item = {
        "id": row["id"],
        "source_id": source_id,
        "date": row["date"],
        "theme_date": row["theme_date"],
        "plate_code": row["plate_code"],
        "plate_name": row["plate_name"],
        "parent_name": row["parent_name"],
        "drive_logic": row["drive_logic"],
        "level": row["level"],
        "cons_total": row["cons_total"],
        "market": row["market"],
    }
    if "score" in row.keys() and row["score"] is not None:
        item["score"] = round(float(row["score"] or 0.0), 6)
        factors = _loads_json(row["factors_json"], {})
        tags = _loads_json(row["tags_json"], [])
        item["factors"] = factors if isinstance(factors, dict) else {}
        item["tags"] = tags if isinstance(tags, list) else []
        item["decay_applied"] = []
        item["score_multiplier"] = None
        item["factor_sources"] = {
            "heat": "score_cache",
            "fund": "score_cache",
            "emotion": "score_cache",
            "persistence": "score_cache",
        }
    if rank is not None:
        item["rank"] = rank
    return item


def _ths_flash_handlers() -> SourceHandlers:
    """同花快讯：对接 db 模块。"""
    from core.db import (
        count_by_date,
        get_by_id,
        get_latest,
        list_by_date,
        list_by_date_range,
        list_dates,
        list_premarket,
        search,
    )

    def list_by_date_or_range(date: Optional[str] = None, start: Optional[str] = None, end: Optional[str] = None):
        if date:
            return list_by_date(date)
        if start and end:
            return list_by_date_range(start, end)
        return []

    return {
        "list_dates": list_dates,
        "list_by_date": list_by_date,
        "list_by_date_range": list_by_date_range,
        "list_by_date_or_range": list_by_date_or_range,
        "list_premarket": list_premarket,
        "search": search,
        "get_latest": get_latest,
        "get_by_id": get_by_id,
        "count_by_date": count_by_date,
    }


def _yp_topic_handlers() -> SourceHandlers:
    """优品题材：基于 yp_topic_daily / yp_topic_stocks。"""
    from core.db import (
        list_yp_topic_dates,
        list_yp_topic_by_date,
        search_yp_topic,
        get_yp_topic_detail,
    )

    def list_dates() -> list[str]:
        return list_yp_topic_dates(source_id=SOURCE_YP_TOPIC)

    def list_by_date(date: str, limit: Optional[int] = None) -> list[dict]:
        return list_yp_topic_by_date(
            date,
            source_id=SOURCE_YP_TOPIC,
            limit_topics=limit,
            ensure_schema=False,
        )

    def search(keyword: str, limit: int = 100) -> list[dict]:
        # limit_topics 控制题材数量，个股数量由 max_stocks_per_topic 控制
        return search_yp_topic(
            keyword,
            source_id=SOURCE_YP_TOPIC,
            limit_topics=min(limit, 100),
            max_stocks_per_topic=5,
        )

    def get_by_id(topic_id: int) -> Any:
        return get_yp_topic_detail(topic_id)

    def count_by_date(date: str) -> int:
        from core.db import get_connection
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT COUNT(*) FROM yp_topic_daily WHERE source_id=? AND date=?",
                (SOURCE_YP_TOPIC, date),
            )
            row = cur.fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()

    def get_latest(limit: int = 20, db_path: Optional[str] = None) -> list[dict]:
        """
        最新题材：首页热区只需要题材摘要，不应该在请求路径里做全量多因子重算。

        优先级：
          1) 进程内短 TTL 缓存；
          2) yp_topic_daily 已持久化的 score TopN；
          3) 没有 score 时按 cons_total 轻量兜底。

        完整多因子排序仍由离线任务或 list_by_date/detail 路径维护；latest
        只负责稳定快速返回，避免冷缓存时把首页卡到前端超时。
        """
        from core.db import get_connection

        safe_limit = int(max(1, min(limit, 200)))
        ttl = _cache_ttl_seconds("FIN_DATA_YP_TOPIC_LATEST_TTL_SECONDS", 60)
        cache_key = (SOURCE_YP_TOPIC, db_path or "__default__", safe_limit)
        now = time.time()
        cached = _YP_TOPIC_LATEST_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return _copy_items(cached[1])

        conn = get_connection(db_path)
        try:
            # 取最近日期
            cur = conn.execute(
                "SELECT date FROM yp_topic_daily WHERE source_id=? "
                "ORDER BY date DESC LIMIT 1",
                (SOURCE_YP_TOPIC,),
            )
            row = cur.fetchone()
            if not row:
                return []
            latest = row[0]

            # 快路径：已有 score 时直接用持久化结果取 TopN。
            cur = conn.execute(
                """
                SELECT id, plate_code, plate_name, parent_name, drive_logic,
                       level, cons_total, market, date, theme_date,
                       score, factors_json, tags_json
                  FROM yp_topic_daily
                 WHERE source_id=? AND date=?
                   AND score IS NOT NULL
                 ORDER BY score DESC, cons_total DESC, plate_name
                 LIMIT ?
                """,
                (SOURCE_YP_TOPIC, latest, safe_limit),
            )
            rows = cur.fetchall()
            if rows:
                out = [
                    _yp_topic_item_from_row(r, SOURCE_YP_TOPIC, idx + 1)
                    for idx, r in enumerate(rows)
                ]
                _YP_TOPIC_LATEST_CACHE[cache_key] = (now + ttl, _copy_items(out))
                return out

            # 兜底：新日期还没写 score 时，不做同步 rank_topics 重算。
            cur = conn.execute(
                """
                SELECT id, plate_code, plate_name, parent_name, drive_logic,
                       level, cons_total, market, date, theme_date
                  FROM yp_topic_daily
                 WHERE source_id=? AND date=?
                 ORDER BY cons_total DESC, plate_name
                 LIMIT ?
                """,
                (SOURCE_YP_TOPIC, latest, safe_limit),
            )
            rows = cur.fetchall()
            out = [
                _yp_topic_item_from_row(r, SOURCE_YP_TOPIC, idx + 1)
                for idx, r in enumerate(rows)
            ]
            _YP_TOPIC_LATEST_CACHE[cache_key] = (now + ttl, _copy_items(out))
            return out
        finally:
            conn.close()

    return {
        "list_dates": list_dates,
        "list_by_date": list_by_date,
        "search": search,
        # 以下接口在优品题材场景下做简单适配
        "list_by_date_range": lambda start, end, limit=None: (
            list_yp_topic_by_date(
                start,
                source_id=SOURCE_YP_TOPIC,
                limit_topics=limit,
                ensure_schema=False,
            )
            if start == end else []
        ),
        "list_by_date_or_range": lambda date=None, start=None, end=None, limit=None: (
            list_by_date(date, limit=limit) if date else []
        ),
        "list_premarket": lambda *args, **kwargs: [],
        "get_latest": get_latest,
        "get_by_id": get_by_id,
        "count_by_date": count_by_date,
    }


def _xuangubao_pool_handlers() -> SourceHandlers:
    """选股通全：选股宝池子，按日/按池/关键词检索。"""
    from core.db import (
        list_xuangubao_pool_by_date,
        list_xuangubao_pool_dates,
        search_xuangubao_pool,
        count_xuangubao_pool_by_date,
    )

    def list_dates() -> list[str]:
        return list_xuangubao_pool_dates()

    def list_by_date(date: str, pool_name: Optional[str] = None) -> Any:
        return list_xuangubao_pool_by_date(date, pool_name=pool_name)

    def list_by_date_or_range(
        date: Optional[str] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
        pool_name: Optional[str] = None,
    ) -> Any:
        if date:
            return list_xuangubao_pool_by_date(date, pool_name=pool_name)
        if start and end and start == end:
            return list_xuangubao_pool_by_date(start, pool_name=pool_name)
        return [] if date or (start and end) else {"date": "", "pools": {}}

    def search(keyword: str, limit: int = 100) -> list[dict]:
        return search_xuangubao_pool(keyword, limit=limit)

    def count_by_date(date: str) -> int:
        return count_xuangubao_pool_by_date(date)

    def get_latest(limit: int = 20) -> list[dict]:
        """最新池数据：取最近交易日所有池的股票，打平成数组。"""
        dates = list_xuangubao_pool_dates()
        if not dates:
            return []
        raw = list_xuangubao_pool_by_date(dates[0])
        # 可能返回 {pools: {...}} 结构或 list
        flat: list[dict] = []
        if isinstance(raw, dict) and isinstance(raw.get("pools"), dict):
            for pool_name, arr in raw["pools"].items():
                for it in (arr or []):
                    it = dict(it)
                    it.setdefault("_pool_name", pool_name)
                    flat.append(it)
        elif isinstance(raw, list):
            flat = raw
        return flat[: max(1, int(limit))]

    return {
        "list_dates": list_dates,
        "list_by_date": list_by_date,
        "list_by_date_or_range": list_by_date_or_range,
        "list_premarket": lambda *args, **kwargs: [],
        "get_latest": get_latest,
        "get_by_id": lambda x: None,
        "search": search,
        "count_by_date": count_by_date,
    }


def _eastmoney_org_trade_handlers() -> SourceHandlers:
    """机构买卖（东财）：按交易日的机构买卖明细。"""
    from core.db import (
        list_eastmoney_org_trade_dates,
        list_eastmoney_org_trade_by_date,
        search_eastmoney_org_trade,
        count_eastmoney_org_trade_by_date,
    )

    def list_dates() -> list[str]:
        return list_eastmoney_org_trade_dates()

    def list_by_date(date: str) -> list[dict]:
        return list_eastmoney_org_trade_by_date(date)

    def list_by_date_or_range(
        date: Optional[str] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
    ):
        if date:
            return list_eastmoney_org_trade_by_date(date)
        if start and end and start == end:
            return list_eastmoney_org_trade_by_date(start)
        return []

    def search(keyword: str, limit: int = 100) -> list[dict]:
        # 若 keyword 是日期（YYYY-MM-DD），则按日期查询；否则走关键词检索
        kw = (keyword or "").strip()
        if len(kw) == 10 and kw[4] == "-" and kw[7] == "-" and kw.replace("-", "").isdigit():
            return list_eastmoney_org_trade_by_date(kw)
        return search_eastmoney_org_trade(kw, limit=limit)

    def count_by_date(date: str) -> int:
        return count_eastmoney_org_trade_by_date(date)

    def get_latest(limit: int = 20) -> list[dict]:
        dates = list_eastmoney_org_trade_dates()
        if not dates:
            return []
        items = list_eastmoney_org_trade_by_date(dates[0])
        return items[: max(1, int(limit))]

    return {
        "list_dates": list_dates,
        "list_by_date": list_by_date,
        "list_by_date_or_range": list_by_date_or_range,
        "list_premarket": lambda *args, **kwargs: [],
        "get_latest": get_latest,
        "get_by_id": lambda x: None,
        "search": search,
        "count_by_date": count_by_date,
    }


def _emo_mover_interpret_handlers() -> SourceHandlers:
    """情绪异动解读：按时间的异动 + 文字解读。"""
    from core.db import (
        list_emo_mover_dates,
        list_emo_mover_by_date,
        list_emo_mover_by_range,
        search_emo_mover,
        count_emo_mover_by_date,
    )

    def list_dates() -> list[str]:
        return list_emo_mover_dates()

    def list_by_date(date: str, limit: Optional[int] = None) -> list[dict]:
        return list_emo_mover_by_date(date, limit=limit)

    def list_by_date_or_range(
        date: Optional[str] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
        limit: Optional[int] = None,
    ):
        if date:
            return list_emo_mover_by_date(date, limit=limit)
        if start and end:
            return list_emo_mover_by_range(start, end)
        return []

    def search(keyword: str, limit: int = 100) -> list[dict]:
        return search_emo_mover(keyword, limit=limit)

    def count_by_date(date: str) -> int:
        return count_emo_mover_by_date(date)

    def get_latest(limit: int = 20) -> list[dict]:
        dates = list_emo_mover_dates()
        if not dates:
            return []
        return list_emo_mover_by_date(dates[0], limit=max(1, int(limit)))

    return {
        "list_dates": list_dates,
        "list_by_date": list_by_date,
        "list_by_date_or_range": list_by_date_or_range,
        "list_premarket": lambda *args, **kwargs: [],
        "get_latest": get_latest,
        "get_by_id": lambda x: None,
        "search": search,
        "count_by_date": count_by_date,
    }


def _sentiment_popular_handlers() -> SourceHandlers:
    """人气股（同花顺人气榜）：按日期查询 TopN 人气股票。"""
    from core.db import (
        list_sentiment_popular_dates,
        list_sentiment_popular_by_date,
        search_sentiment_popular,
        count_sentiment_popular_by_date,
    )

    def list_dates() -> list[str]:
        return list_sentiment_popular_dates()

    def list_by_date(date: str) -> list[dict]:
        return list_sentiment_popular_by_date(date)

    def list_by_date_or_range(
        date: Optional[str] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
    ):
        if date:
            return list_sentiment_popular_by_date(date)
        if start and end and start == end:
            return list_sentiment_popular_by_date(start)
        return []

    def search(keyword: str, limit: int = 100) -> list[dict]:
        return search_sentiment_popular(keyword, limit=limit)

    def count_by_date(date: str) -> int:
        return count_sentiment_popular_by_date(date)

    def get_latest(limit: int = 20) -> list[dict]:
        dates = list_sentiment_popular_dates()
        if not dates:
            return []
        items = list_sentiment_popular_by_date(dates[0])
        return items[: max(1, int(limit))]

    return {
        "list_dates": list_dates,
        "list_by_date": list_by_date,
        "list_by_date_or_range": list_by_date_or_range,
        "list_premarket": lambda *args, **kwargs: [],
        "get_latest": get_latest,
        "get_by_id": lambda x: None,
        "search": search,
        "count_by_date": count_by_date,
    }


def _kline_stats_handlers() -> SourceHandlers:
    """红K线统计：全A股连续红K线、30日红K线天数、涨跌幅。"""
    from core.db import (
        list_kline_stats_dates,
        list_kline_stats_by_date,
        list_kline_stats_by_date_range,
        get_kline_stats_latest,
        search_kline_stats,
        count_kline_stats_by_date,
    )

    def list_by_date_or_range(date=None, start=None, end=None):
        if date:
            return list_kline_stats_by_date(date)
        if start and end:
            return list_kline_stats_by_date_range(start, end)
        return []

    return {
        "list_dates": list_kline_stats_dates,
        "list_by_date": list_kline_stats_by_date,
        "list_by_date_range": list_kline_stats_by_date_range,
        "list_by_date_or_range": list_by_date_or_range,
        "list_premarket": lambda *args, **kwargs: [],
        "get_latest": get_kline_stats_latest,
        "get_by_id": lambda x: None,
        "search": search_kline_stats,
        "count_by_date": count_kline_stats_by_date,
    }


def _industry_leaders_handlers() -> SourceHandlers:
    """行业龙头股池：把每个 industry 视作一个"日期"维度（用 updated_at 当日聚合）。

    为了适配统一数据源 list_dates / list_by_date 接口语义，做最小映射：
    - list_dates: 取 industry_leaders 表所有出现过的 start_date（去重，倒序），
                  外加一个 'all' 关键字作为"全量"伪日期。
    - list_by_date(date): date='all' 时返回当前在池龙头列表；否则返回该 start_date 入池的全部龙头。
    - search(keyword): 模糊匹配股票名/代码/行业名。
    - count_by_date: 同 list_by_date 的条数。
    - get_by_id: 按 leader_id 查单条。
    """
    from industry_leaders import store as il_store
    from industry_leaders.schema import get_connection as il_conn

    def list_dates() -> list[str]:
        conn = il_conn()
        try:
            rows = conn.execute(
                "SELECT DISTINCT start_date FROM industry_leaders "
                "WHERE end_date IS NULL ORDER BY start_date DESC"
            ).fetchall()
        finally:
            conn.close()
        return ["all"] + [r["start_date"] for r in rows if r["start_date"]]

    def _enrich(rows: list[dict]) -> list[dict]:
        if not rows:
            return rows
        ind_map = {x["code"]: x["name"] for x in il_store.list_industries()}
        for r in rows:
            r["industry_name"] = ind_map.get(r.get("industry_code"), "")
        return rows

    def list_by_date(date: str) -> list[dict]:
        if date == "all" or not date:
            rows = il_store.list_leaders(active=True, limit=10000)
            return _enrich(rows)
        conn = il_conn()
        try:
            cur = conn.execute(
                "SELECT * FROM industry_leaders WHERE start_date=? ORDER BY tier ASC, score DESC",
                (date,),
            )
            rows = [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()
        return _enrich(rows)

    def list_by_date_or_range(date=None, start=None, end=None):
        if date:
            return list_by_date(date)
        if start and end:
            conn = il_conn()
            try:
                cur = conn.execute(
                    "SELECT * FROM industry_leaders WHERE start_date BETWEEN ? AND ? "
                    "ORDER BY start_date DESC, tier ASC, score DESC",
                    (start, end),
                )
                rows = [dict(r) for r in cur.fetchall()]
            finally:
                conn.close()
            return _enrich(rows)
        return []

    def search(keyword: str, limit: int = 100) -> list[dict]:
        kw = (keyword or "").strip()
        if not kw:
            return []
        conn = il_conn()
        try:
            cur = conn.execute(
                """
                SELECT l.*, c.name AS industry_name
                FROM industry_leaders l
                LEFT JOIN industry_categories c ON c.code = l.industry_code
                WHERE l.end_date IS NULL AND (
                    l.stock_code LIKE ? OR l.stock_name LIKE ?
                    OR l.industry_code LIKE ? OR c.name LIKE ?
                )
                ORDER BY l.tier ASC, l.score DESC
                LIMIT ?
                """,
                (f"%{kw}%", f"%{kw}%", f"%{kw}%", f"%{kw}%", limit),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()

    def get_by_id(leader_id: int):
        try:
            return il_store.get_leader(int(leader_id))
        except Exception:
            return None

    def count_by_date(date: str) -> int:
        return len(list_by_date(date))

    return {
        "list_dates": list_dates,
        "list_by_date": list_by_date,
        "list_by_date_or_range": list_by_date_or_range,
        "list_premarket": lambda *a, **k: [],
        "get_latest": lambda limit=20: il_store.list_leaders(active=True, limit=limit),
        "get_by_id": get_by_id,
        "search": search,
        "count_by_date": count_by_date,
    }


def _sentiment_cache_handlers() -> SourceHandlers:
    """情绪分析缓存：五因子模型分析结果，定时更新。"""
    from core.db import (
        list_sentiment_cache_dates,
        list_sentiment_cache_by_date,
        get_sentiment_cache_latest,
        search_sentiment_cache,
        count_sentiment_cache_by_date,
    )

    def list_dates() -> list[str]:
        return list_sentiment_cache_dates()

    def list_by_date(date: str) -> list[dict]:
        return list_sentiment_cache_by_date(date)

    def list_by_date_or_range(
        date: Optional[str] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
    ):
        if date:
            return list_sentiment_cache_by_date(date)
        return []

    def get_latest(limit: int = 1) -> list[dict]:
        return get_sentiment_cache_latest(limit=limit)

    def search(keyword: str, limit: int = 50) -> list[dict]:
        return search_sentiment_cache(keyword, limit=limit)

    def count_by_date(date: str) -> int:
        return count_sentiment_cache_by_date(date)

    return {
        "list_dates": list_dates,
        "list_by_date": list_by_date,
        "list_by_date_or_range": list_by_date_or_range,
        "list_premarket": lambda *args, **kwargs: [],
        "get_latest": get_latest,
        "get_by_id": lambda x: None,
        "search": search,
        "count_by_date": count_by_date,
    }


# 数据源注册表：id -> { name, description, handlers }
SOURCES: dict[str, dict[str, Any]] = {
    SOURCE_THS_FLASH: {
        "id": SOURCE_THS_FLASH,
        "name": "同花快讯",
        "description": "同花顺财经快讯，支持按日、盘前、关键词检索",
        "handlers": None,  # 懒加载
    },
    SOURCE_YP_TOPIC: {
        "id": SOURCE_YP_TOPIC,
        "name": "优品题材",
        "description": "优品题材挖掘：按日题材 + 个股列表",
        "handlers": None,
    },
    SOURCE_XUANGUBAO_POOL: {
        "id": SOURCE_XUANGUBAO_POOL,
        "name": "选股通全",
        "description": "选股宝盘中涨跌池（涨停/炸板/昨涨停/强势股/跌停/新股/次新），按日按池检索",
        "handlers": None,
    },
    SOURCE_EASTMONEY_ORG_TRADE: {
        "id": SOURCE_EASTMONEY_ORG_TRADE,
        "name": "机构买卖（东财）",
        "description": "东方财富机构买卖明细，按交易日净买入排序，支持按日、关键词检索",
        "handlers": None,
    },
    SOURCE_EMO_MOVER_INTERPRET: {
        "id": SOURCE_EMO_MOVER_INTERPRET,
        "name": "情绪异动解读",
        "description": "盘中文字异动解读：异动类型+解读正文，支持按日与关键词检索",
        "handlers": None,
    },
    SOURCE_SENTIMENT_POPULAR: {
        "id": SOURCE_SENTIMENT_POPULAR,
        "name": "人气股（同花顺）",
        "description": "同花顺人气股 TopN，按日期+股票代码存储当日人气排名，支持按日/关键词检索",
        "handlers": None,
    },
    SOURCE_JIN10: {
        "id": SOURCE_JIN10,
        "name": "金十数据",
        "description": "金十数据平台实时行情、快讯和文章（通过MCP获取）",
        "handlers": None,
    },
    SOURCE_TUSHARE_FINANCE: {
        "id": SOURCE_TUSHARE_FINANCE,
        "name": "Tushare 金融数据",
        "description": "Tushare Pro 金融数据库技能，覆盖A股/港股/美股/基金/期货/债券/宏观经济等 220+ 接口",
        "handlers": None,
    },
    SOURCE_SENTIMENT_CACHE: {
        "id": SOURCE_SENTIMENT_CACHE,
        "name": "市场情绪分析",
        "description": "基于五因子模型的市场情绪分析（社区情绪+资金面+市场面+技术面+情绪强度），含操作建议",
        "handlers": None,
    },
    SOURCE_KLINE_STATS: {
        "id": SOURCE_KLINE_STATS,
        "name": "红K线统计",
        "description": "全A股连续红K线天数、30日红K线天数、30日涨跌幅统计",
        "handlers": None,
    },
    SOURCE_INDUSTRY_LEADERS: {
        "id": SOURCE_INDUSTRY_LEADERS,
        "name": "行业龙头股池",
        "description": "手工 + 自动归集的行业龙头档案（A 股 + 港股），按行业 / tier / score 组织",
        "handlers": None,
    },
}


def _get_handlers(source_id: str) -> SourceHandlers:
    if source_id == SOURCE_THS_FLASH:
        return _ths_flash_handlers()
    if source_id == SOURCE_YP_TOPIC:
        return _yp_topic_handlers()
    if source_id == SOURCE_XUANGUBAO_POOL:
        return _xuangubao_pool_handlers()
    if source_id == SOURCE_EASTMONEY_ORG_TRADE:
        return _eastmoney_org_trade_handlers()
    if source_id == SOURCE_EMO_MOVER_INTERPRET:
        return _emo_mover_interpret_handlers()
    if source_id == SOURCE_SENTIMENT_POPULAR:
        return _sentiment_popular_handlers()
    if source_id == SOURCE_JIN10:
        from clients.jin10_handler import jin10_handlers
        return jin10_handlers()
    if source_id == SOURCE_TUSHARE_FINANCE:
        from clients.tushare_handler import tushare_handlers
        return tushare_handlers()
    if source_id == SOURCE_SENTIMENT_CACHE:
        return _sentiment_cache_handlers()
    if source_id == SOURCE_KLINE_STATS:
        return _kline_stats_handlers()
    if source_id == SOURCE_INDUSTRY_LEADERS:
        return _industry_leaders_handlers()
    raise KeyError(f"unknown source: {source_id}")


def list_sources() -> list[dict]:
    """返回已注册数据源列表（不含 handlers）。"""
    out = []
    for sid, meta in SOURCES.items():
        out.append({
            "id": meta["id"],
            "name": meta["name"],
            "description": meta.get("description", ""),
        })
    return out


def get_source(source_id: str) -> dict:
    """获取单个数据源元信息 + handlers。"""
    if source_id not in SOURCES:
        raise KeyError(f"unknown source: {source_id}")
    meta = dict(SOURCES[source_id])
    if meta.get("handlers") is None:
        meta["handlers"] = _get_handlers(source_id)
    return meta


def get_source_handlers(source_id: str) -> SourceHandlers:
    """仅获取某数据源的 handlers，供 API 调用。"""
    return get_source(source_id)["handlers"]
