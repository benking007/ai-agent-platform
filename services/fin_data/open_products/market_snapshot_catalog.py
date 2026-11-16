"""Builtin cron for the 35 market-snapshot products. Import-safe."""
from __future__ import annotations

# Reads do not expire a watermark. Compaction removes only versions superseded
# by verified replacements, never the only copy of a business date.
# Long trade-date histories refresh a correction tail after initial backfill.
INCREMENTAL_MARKET_DAYS = 31
HISTORY_DAYS = 3660
PRUNE_SECONDS = 48 * 3600

# product ids that can legitimately publish an empty week
EMPTY_WEEK_PRODUCTS = (27, 28, 94, 111, 113, 116, 119, 122, 158, 171, 172, 173, 184)

CATALOG = (
    {"source_id": "mkt_industry_tree", "dataset": "industry_tree", "universe": "global", "lookback_days": None, "needs_token": True, "products": (25, 128, 131, 132, 133, 134, 141, 158), "cron_expr": "6 1 * * *", "label": "开放平台-申万行业树（每天 01:06）"},
    {"source_id": "mkt_market_margin", "dataset": "market_margin", "universe": "global", "lookback_days": INCREMENTAL_MARKET_DAYS, "needs_token": True, "products": (102,), "cron_expr": "12 1 * * *", "label": "开放平台-全市场融资融券（每天 01:12，近 31 天）"},
    {"source_id": "mkt_market_daily", "dataset": "market_daily", "universe": "global", "lookback_days": INCREMENTAL_MARKET_DAYS, "needs_token": True, "products": (26, 89, 141), "cron_expr": "18 1 * * *", "label": "开放平台-全市场日线（每天 01:18，近 31 天）"},
    {"source_id": "mkt_market_limits", "dataset": "market_limits", "universe": "global", "lookback_days": INCREMENTAL_MARKET_DAYS, "needs_token": True, "products": (26, 89, 141), "cron_expr": "24 1 * * *", "label": "开放平台-全市场涨跌停价（每天 01:24，近 31 天）"},
    {"source_id": "mkt_market_moneyflow", "dataset": "market_moneyflow", "universe": "global", "lookback_days": INCREMENTAL_MARKET_DAYS, "needs_token": True, "products": (89,), "cron_expr": "30 1 * * *", "label": "开放平台-全市场资金流（每天 01:30，近 31 天）"},
    {"source_id": "mkt_hk_dividends", "dataset": "hk_dividends", "universe": "hk", "lookback_days": None, "needs_token": False, "products": (184,), "cron_expr": "36 1 * * *", "label": "开放平台-港股现金分红（每天 01:36，全历史，某周可为 0 行）"},
    {"source_id": "mkt_stock_moneyflow", "dataset": "stock_moneyflow", "universe": "a", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (19,), "cron_expr": "4 7 * * *", "label": "开放平台-个股资金流（每天 07:04，十年窗口）"},
    {"source_id": "mkt_a_daily", "dataset": "a_daily", "universe": "a", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (25,), "cron_expr": "8 7 * * *", "label": "开放平台-A股日线（每天 07:08，十年窗口）"},
    {"source_id": "mkt_a_factor", "dataset": "a_factor", "universe": "a", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (25,), "cron_expr": "12 7 * * *", "label": "开放平台-A股复权因子（每天 07:12，十年窗口）"},
    {"source_id": "mkt_a_daily_basic", "dataset": "a_daily_basic", "universe": "a", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (131, 133), "cron_expr": "16 7 * * *", "label": "开放平台-A股每日指标（每天 07:16，十年窗口）"},
    {"source_id": "mkt_stock_margin", "dataset": "stock_margin", "universe": "a", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (101,), "cron_expr": "20 7 * * *", "label": "开放平台-个股融资融券明细（每天 07:20，十年窗口）"},
    {"source_id": "mkt_stock_top", "dataset": "stock_top", "universe": "a", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (27,), "cron_expr": "24 7 * * *", "label": "开放平台-龙虎榜明细（每天 07:24，某周可为 0 行）"},
    {"source_id": "mkt_stock_brokers", "dataset": "stock_brokers", "universe": "a", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (28,), "cron_expr": "28 7 * * *", "label": "开放平台-龙虎榜营业部（每天 07:28，某周可为 0 行）"},
    {"source_id": "mkt_stock_disclosure", "dataset": "stock_disclosure", "universe": "a", "lookback_days": None, "needs_token": True, "products": (94,), "cron_expr": "32 7 * * *", "label": "开放平台-业绩披露时间（每天 07:32，全历史，某周可为 0 行）"},
    {"source_id": "mkt_stock_executive_changes", "dataset": "stock_executive_changes", "universe": "a", "lookback_days": None, "needs_token": True, "products": (105,), "cron_expr": "36 7 * * *", "label": "开放平台-高管持股变动（每天 07:36，全历史）"},
    {"source_id": "mkt_stock_managers", "dataset": "stock_managers", "universe": "a", "lookback_days": None, "needs_token": True, "products": (106, 107), "cron_expr": "40 7 * * *", "label": "开放平台-公司管理层（每天 07:40，全历史）"},
    {"source_id": "mkt_stock_dividend", "dataset": "stock_dividend", "universe": "a", "lookback_days": None, "needs_token": True, "products": (110,), "cron_expr": "44 7 * * *", "label": "开放平台-A股分红（每天 07:44，全历史，某周可为 0 行）"},
    {"source_id": "mkt_stock_offerings", "dataset": "stock_offerings", "universe": "a", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (111, 113), "cron_expr": "48 7 * * *", "label": "开放平台-股票增发（每天 07:48，某周可为 0 行）"},
    {"source_id": "mkt_stock_pledges", "dataset": "stock_pledges", "universe": "a", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (116,), "cron_expr": "52 7 * * *", "label": "开放平台-股权质押（每天 07:52，某周可为 0 行）"},
    {"source_id": "mkt_stock_repurchase", "dataset": "stock_repurchase", "universe": "a", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (119,), "cron_expr": "56 7 * * *", "label": "开放平台-股份回购（每天 07:56，某周可为 0 行）"},
    {"source_id": "mkt_stock_float_holders", "dataset": "stock_float_holders", "universe": "a", "lookback_days": None, "needs_token": True, "products": (118,), "cron_expr": "6 12 * * *", "label": "开放平台-十大流通股东（每天 12:06，全历史）"},
    {"source_id": "mkt_stock_major_holders", "dataset": "stock_major_holders", "universe": "a", "lookback_days": None, "needs_token": True, "products": (118,), "cron_expr": "10 12 * * *", "label": "开放平台-十大股东（每天 12:10，全历史）"},
    {"source_id": "mkt_stock_research", "dataset": "stock_research", "universe": "a", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (122,), "cron_expr": "14 12 * * *", "label": "开放平台-机构调研（每天 12:14，某周可为 0 行）"},
    {"source_id": "mkt_index_daily", "dataset": "index_daily", "universe": "index", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (134, 149, 152), "cron_expr": "18 12 * * *", "label": "开放平台-指数日线（每天 12:18，十年窗口）"},
    {"source_id": "mkt_index_weights", "dataset": "index_weights", "universe": "index", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (158,), "cron_expr": "22 12 * * *", "label": "开放平台-指数权重（每天 12:22，某一天可为 0 行）"},
    {"source_id": "mkt_industry_daily", "dataset": "industry_daily", "universe": "industry", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (25, 128, 132, 134, 141), "cron_expr": "26 12 * * *", "label": "开放平台-申万行业日线（每天 12:26，十年窗口）"},
    {"source_id": "mkt_industry_members", "dataset": "industry_members", "universe": "industry", "lookback_days": None, "needs_token": True, "products": (25, 131, 133, 141, 158), "cron_expr": "30 12 * * *", "label": "开放平台-申万行业成分（每天 12:30）"},
    {"source_id": "mkt_hk_cashflow", "dataset": "hk_cashflow", "universe": "hk", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (171,), "cron_expr": "6 22 * * *", "label": "开放平台-港股现金流量表（每天 22:06，某周可为 0 行）"},
    {"source_id": "mkt_hk_balance", "dataset": "hk_balance", "universe": "hk", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (172,), "cron_expr": "10 22 * * *", "label": "开放平台-港股资产负债表（每天 22:10，某周可为 0 行）"},
    {"source_id": "mkt_hk_income", "dataset": "hk_income", "universe": "hk", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (173,), "cron_expr": "14 22 * * *", "label": "开放平台-港股利润表（每天 22:14，某周可为 0 行）"},
    {"source_id": "mkt_hk_daily", "dataset": "hk_daily", "universe": "hk", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (178,), "cron_expr": "18 22 * * *", "label": "开放平台-港股日线（每天 22:18，十年窗口）"},
    {"source_id": "mkt_hk_factor", "dataset": "hk_factor", "universe": "hk", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (178,), "cron_expr": "22 22 * * *", "label": "开放平台-港股复权因子（每天 22:22，十年窗口）"},
    {"source_id": "mkt_hk_metrics", "dataset": "hk_metrics", "universe": "hk", "lookback_days": HISTORY_DAYS, "needs_token": True, "products": (179, 180), "cron_expr": "26 22 * * *", "label": "开放平台-港股估值换手（每天 22:26，十年窗口）"},
)
