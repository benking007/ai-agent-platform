"""stock_screen 财务比率硬路由。

工具描述已经建议改走 factor_screen，但模型仍会把 ROE / 净利润同比 / 市现率 /
PB / 现金流交给海通实时条件选股，落到 not_executed。这里在打上游之前改写工具选择。

海通已有预设（低市净率低市盈率、市净率/市盈率数值区间、连续财务年数）和技术条件
仍留在 stock_screen，避免抢走实测可用的方言。
"""

from __future__ import annotations

import re

_FINANCIAL_RATIO_RE = re.compile(
    r"ROE|净资产收益率|净利润同比|净利同比|利润同比|市现率|"
    r"市净率|\bPB\b|市净|现金流|经营现金流|\bPCF\b|\bOCF\b",
    re.IGNORECASE | re.ASCII,
)

_HAITONG_KEEP_RE = re.compile(
    r"低市净率|低市盈率|低估值|估值低|"
    r"市盈率大于0|市盈率为正|正市盈率|"
    r"市净率\s*[\d.]|市盈率\s*[\d.]|"
    r"市净率\s*(?:大于|小于|超过|低于|介于|区间)|"
    r"市盈率\s*(?:大于|小于|超过|低于|介于|区间)|"
    r"净资产收益率连续|净利润增长率|净利增长|"
    r"销售毛利率连续|营收增长率连续|资产负债率连续|"
    r"箱体|老鸭头|MACD|BOLL|量比|换手|涨跌幅|新高|新低|均线|振幅|突破|放量|"
    r"ST|科创|北交",
    re.IGNORECASE,
)


def should_hard_route_stock_screen_to_factor(query: str) -> bool:
    """财务比率排序问法返回 True；海通预设、数值区间和混合技术条件返回 False。"""
    text = str(query or "").strip()
    if not text or not _FINANCIAL_RATIO_RE.search(text):
        return False
    return _HAITONG_KEEP_RE.search(text) is None
