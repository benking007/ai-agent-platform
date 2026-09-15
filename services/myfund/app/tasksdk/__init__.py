"""myfund 任务脚本数据面 SDK（白名单）。

任务脚本只允许通过本包取数，禁止裸网络。底层只打本机 fin-data(:8000)
与 iFund(:8003)。公开方法字段契约固定，供调度框架另一 lane 依赖。
"""

from __future__ import annotations

from . import calc
from .api import (
    announcements,
    bond,
    factor_catalog,
    factor_readings,
    fund,
    fund_detail,
    fund_holdings,
    fund_portfolio,
    fundamentals,
    gold,
    index_sector,
    kline,
    money_flow,
    news,
    quote,
    research,
    screen_execute,
)
from .errors import DataError
from .fin_data_client import FinDataClient
from .ifund_client import IfundClient

__all__ = [
    "DataError",
    "FinDataClient",
    "IfundClient",
    "announcements",
    "bond",
    "calc",
    "factor_catalog",
    "factor_readings",
    "fund",
    "fund_detail",
    "fund_holdings",
    "fund_portfolio",
    "fundamentals",
    "gold",
    "index_sector",
    "kline",
    "money_flow",
    "news",
    "quote",
    "research",
    "screen_execute",
]
