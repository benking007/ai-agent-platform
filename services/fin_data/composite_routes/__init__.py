"""Composite routes — fin-data 复合视图端点聚合（"dossier" 家族）。

设计目标：对标 mx_data "1 个 skill / 1 次调用 / 1 个综述返回" 的体验，
但走本地 fin-data 数据栈（免 API 配额、字段稳定）。

每个 dossier 端点 = 一类 subject（个股 / 大盘 / 行业 / 商品 ...）一次拉
4-8 个维度合一返回。各字段 fetcher 走 httpx.AsyncClient 内部反查 :8000
（复用已有路由 + cache + token 注入），asyncio.gather 并发，字段级超时
+ 降级，整体永远 200（除非参数 4xx）。

Phase 1 (2026-06-06)：
  /composite/stock-dossier   A 股个股综述
  /composite/market-dossier  A 股大盘综述

Phase 2 (按实战反馈)：industry-dossier, commodity-dossier
Phase 3 (按需)：hk-stock-dossier, us-stock-dossier, fund-dossier
"""

from __future__ import annotations

from fastapi import APIRouter

from . import market_dossier as _market
from . import stock_dossier as _stock

router = APIRouter(prefix="/api/v1/composite", tags=["composite"])
router.include_router(_stock.router)
router.include_router(_market.router)

stock_dossier = _stock.stock_dossier
market_dossier = _market.market_dossier

__all__ = ["router", "stock_dossier", "market_dossier"]
