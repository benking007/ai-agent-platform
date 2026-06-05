"""ASPD routes — A 股直连数据源（非 Tushare）的 FastAPI 子路由聚合。

ASPD = a-stock-direct。本包封装 fin-data 现有 Tushare/爬虫库**没有**的数据：
研报 + PDF / F10 / 分钟级资金流 / 巨潮公告 / 同花顺一致预期 / 全球资讯 /
mootdx 实时盘口 / 逐笔成交。未来 iwencai NL 搜索也在此扩展。

设计原则：
1. 各数据源走专属 client（aspd_em_client / aspd_cninfo_client / aspd_ths_client /
   aspd_mootdx_client），防封节流 + 健康面板上报
2. 路由 prefix `/api/v1/aspd/*` —— 和 `/api/v1/sources/*` (Tushare 入口) 区分
3. 失败模式：上游接口失效 → 503 + structured detail，不要 500
4. 大文件（研报 PDF / 公告 PDF）→ 落 fin-data data dir（LRU），DB 不存
5. 不和 agim 耦合：本模块只暴露 HTTP，调用方决定怎么用

模块布局：
  _common.py  — service_unavailable / validate_code / secid / parse_fflow_klines / log
  em.py       — eastmoney 5 个端点（research / pdf / news / moneyflow*2）
  cninfo.py   — 巨潮公告
  ths.py      — 同花顺一致预期 EPS
  mootdx.py   — 通达信 3 个端点（f10 / quote/realtime / transaction）
  health.py   — 上游健康面板

  __init__.py — 本文件：聚合主 router + 再导出端点函数（test_aspd_smoke.py 兼容）
"""

from __future__ import annotations

from fastapi import APIRouter

from . import cninfo as _cninfo
from . import em as _em
from . import health as _health
from . import mootdx as _mootdx
from . import sources as _sources
from . import ths as _ths

# 主路由：所有 ASPD 端点统一挂 /api/v1/aspd/* 前缀 + tags=["aspd"]
router = APIRouter(prefix="/api/v1/aspd", tags=["aspd"])
router.include_router(_em.router)
router.include_router(_cninfo.router)
router.include_router(_ths.router)
router.include_router(_mootdx.router)
router.include_router(_health.router)
router.include_router(_sources.router)


# ─── 端点函数再导出（兼容 test_aspd_smoke.py 老 import 路径）───────────────────
#
# 旧版本 `from aspd_routes import aspd_xxx`，拆包后这些函数散在子模块里，
# 通过这里重新导出维持向后兼容。新代码请从子模块直接 import。

# em 系列
aspd_research_reports = _em.aspd_research_reports
aspd_research_pdf = _em.aspd_research_pdf
aspd_news_global = _em.aspd_news_global
aspd_moneyflow_minute = _em.aspd_moneyflow_minute
aspd_moneyflow_daily120 = _em.aspd_moneyflow_daily120
# cninfo / ths
aspd_announcements = _cninfo.aspd_announcements
aspd_eps_forecast = _ths.aspd_eps_forecast
# mootdx
aspd_f10 = _mootdx.aspd_f10
aspd_quote_realtime = _mootdx.aspd_quote_realtime
aspd_transaction_recent = _mootdx.aspd_transaction_recent
# health / sources
aspd_health = _health.aspd_health
aspd_sources = _sources.aspd_sources

__all__ = [
    "router",
    "aspd_research_reports",
    "aspd_research_pdf",
    "aspd_news_global",
    "aspd_moneyflow_minute",
    "aspd_moneyflow_daily120",
    "aspd_announcements",
    "aspd_eps_forecast",
    "aspd_f10",
    "aspd_quote_realtime",
    "aspd_transaction_recent",
    "aspd_health",
    "aspd_sources",
]
