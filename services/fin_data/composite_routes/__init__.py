"""Composite routes — fin-data 复合视图端点聚合（"dossier" 家族）。

设计目标：对标 mx_data "1 个 skill / 1 次调用 / 1 个综述返回" 的体验，
但走本地 fin-data 数据栈（免 API 配额、字段稳定）。

每个 dossier 端点 = 一类 subject（个股 / 大盘 / 行业 / 商品 ...）一次拉
4-8 个维度合一返回。各字段 fetcher 走 httpx.AsyncClient 内部反查 :8000
（复用已有路由 + cache + token 注入），asyncio.gather 并发，字段级超时
+ 降级，整体永远 200（除非参数 4xx）。

Phase 1 (2026-06-06)：
  /composite/stock-dossier      A 股个股综述
  /composite/market-dossier     A 股大盘综述

Phase 2 (2026-06-06)：
  /composite/industry-dossier   A 股行业综述（申万 L1 keyword 解析）
  /composite/commodity-dossier  贵金属综述（gold/silver/platinum/palladium）

Phase 3 (2026-06-06)：
  /composite/hk-stock-dossier   港股个股综述
  /composite/us-stock-dossier   美股个股综述
  /composite/fund-dossier       ETF / 公募基金综述
"""

from __future__ import annotations

from fastapi import APIRouter

from . import commodity_dossier as _commodity
from . import fund_dossier as _fund
from . import fund_overlap as _fund_overlap
from . import gold_context as _gold_context
from . import gold_market_extra as _gold_market_extra
gold_market_extra = _gold_market_extra  # crawl: from composite_routes import gold_market_extra
from . import gold_news_sentiment as _gold_news_sentiment
from . import gold_cross_ratios as _gold_cross_ratios
from . import gold_vol_index as _gold_vol_index
from . import gold_miner_spread as _gold_miner
from . import gold_spread as _gold_spread
from . import gold_factors as _gold_factors
from . import silver_factors as _silver_factors
from . import metals_futures as _metals_futures
from . import metals_etf_flow as _metals_etf_flow
from . import metals_import_spread as _metals_import_spread
from . import bond_market as _bond_market
from . import bond_news_sentiment as _bond_news_sentiment
from . import macro_dashboard as _macro_dashboard
from . import macro_economy_flow as _macro_economy_flow
from . import fund_market_dashboard as _fund_market_dashboard
from . import a_share_market_dashboard as _a_share_market_dashboard
from . import hk_stock_dossier as _hk
from . import industry_dossier as _industry
from . import market_dossier as _market
from . import market_strategy_dossier as _market_strategy
from . import stock_dossier as _stock
from . import stock_signals_dossier as _signals
from . import us_stock_dossier as _us
from . import us_sentiment as _us_sentiment
from . import us_market_board as _us_market_board
from . import hk_market_board as _hk_market_board
from . import data_board as _data_board
try:
    from . import watchlist_calendar as _watchlist_calendar
    _HAS_WATCHLIST = True
except Exception:
    _HAS_WATCHLIST = False
try:
    from . import industry_valuation as _industry_valuation
    _HAS_INDUSTRY_VALUATION = True
except Exception:
    _industry_valuation = None
    _HAS_INDUSTRY_VALUATION = False

router = APIRouter(prefix="/api/v1/composite", tags=["composite"])
router.include_router(_stock.router)
router.include_router(_market.router)
router.include_router(_industry.router)
router.include_router(_commodity.router)
router.include_router(_hk.router)
router.include_router(_us.router)
router.include_router(_us_sentiment.router)
router.include_router(_us_market_board.router)
router.include_router(_hk_market_board.router)
router.include_router(_data_board.router)
router.include_router(_fund.router)
router.include_router(_fund_overlap.router)
router.include_router(_gold_spread.router)
router.include_router(_gold_factors.router)
router.include_router(_silver_factors.router)
router.include_router(_metals_futures.router)
router.include_router(_metals_etf_flow.router)
router.include_router(_metals_import_spread.router)
router.include_router(_gold_context.router)
router.include_router(_gold_market_extra.router)
router.include_router(_gold_news_sentiment.router)
router.include_router(_gold_cross_ratios.router)
router.include_router(_gold_vol_index.router)
router.include_router(_gold_miner.router)
router.include_router(_bond_market.router)
router.include_router(_bond_news_sentiment.router)
router.include_router(_macro_dashboard.router)
router.include_router(_macro_economy_flow.router)
router.include_router(_fund_market_dashboard.router)
router.include_router(_a_share_market_dashboard.router)
router.include_router(_signals.router)
router.include_router(_market_strategy.router)
if _HAS_WATCHLIST:
    router.include_router(_watchlist_calendar.router)
if _HAS_INDUSTRY_VALUATION:
    router.include_router(_industry_valuation.router)

stock_dossier = _stock.stock_dossier
market_dossier = _market.market_dossier
industry_dossier = _industry.industry_dossier
commodity_dossier = _commodity.commodity_dossier
hk_stock_dossier = _hk.hk_stock_dossier
us_stock_dossier = _us.us_stock_dossier
fund_dossier = _fund.fund_dossier
if _HAS_INDUSTRY_VALUATION:
    industry_valuation = _industry_valuation.industry_valuation
else:
    industry_valuation = None

__all__ = [
    "router",
    "stock_dossier",
    "market_dossier",
    "industry_dossier",
    "commodity_dossier",
    "hk_stock_dossier",
    "us_stock_dossier",
    "fund_dossier",
    "industry_valuation",
]
