# -*- coding: utf-8 -*-
"""
industry_leaders 子项目：fin-data 的行业龙头股池。

定位：维护"行业 → 龙头股"映射，作为投资策略的高优观察池数据源。
- 表前缀：industry_*（与主库共用 data/fin_data.db）
- 对外接口：/api/v1/industry-leaders（FastAPI 路由）
- 对内接口：strategy_adapter.get_leaders_by_industry / get_industries_by_stock

子模块：
- schema      建表 SQL 与 init_tables()
- store       CRUD 与查询
- importer    从既有数据源（优品题材/机构买卖/红K线/涨停池）自动归集
- exporter    JSON / CSV 导出
- routes      FastAPI 路由（在 query_api.py 中 include）
- strategy_adapter  暴露给 strategies/ 的便捷接口
- cli         命令行：add / list / import / export
"""

from .schema import init_tables
from .store import (
    LeaderTier,
    LeaderTag,
    LeaderSource,
    LISTING_CN,
    LISTING_HK,
    normalize_stock,
    add_industry,
    list_industries,
    get_industry,
    add_leader,
    update_leader,
    remove_leader,
    list_leaders,
    list_active_leaders_by_industry,
    list_industries_by_stock,
    diff_pool,
)

__all__ = [
    "init_tables",
    "LeaderTier",
    "LeaderTag",
    "LeaderSource",
    "LISTING_CN",
    "LISTING_HK",
    "normalize_stock",
    "add_industry",
    "list_industries",
    "get_industry",
    "add_leader",
    "update_leader",
    "remove_leader",
    "list_leaders",
    "list_active_leaders_by_industry",
    "list_industries_by_stock",
    "diff_pool",
]
