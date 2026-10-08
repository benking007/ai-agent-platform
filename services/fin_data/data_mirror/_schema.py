"""data_mirror — 3 张日线镜像表的 DDL。

字段对齐 Tushare 接口返回 schema：
  - mirror_a_daily            Tushare daily
  - mirror_a_daily_basic      Tushare daily_basic
  - mirror_hk_daily           Tushare hk_daily

通用列：
  - PRIMARY KEY (ts_code, trade_date) 保证 upsert 幂等
  - cached_at DATETIME 记录该行入库时间，便于 cron 校验/重洗
  - INDEX (trade_date) 支持按交易日批量查询（"某天哪些股涨停"等）

DDL 兼容 SQLite + MySQL，走 db_connection.execute_schema 自动适配。
"""

from __future__ import annotations

# A 股日线（不复权）—— Tushare daily 接口字段
MIRROR_A_DAILY_DDL = """
CREATE TABLE IF NOT EXISTS mirror_a_daily (
    ts_code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    pre_close REAL,
    change REAL,
    pct_chg REAL,
    vol REAL,
    amount REAL,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_mirror_a_daily_trade_date ON mirror_a_daily(trade_date);
"""

# A 股每日指标 —— Tushare daily_basic 接口字段
MIRROR_A_DAILY_BASIC_DDL = """
CREATE TABLE IF NOT EXISTS mirror_a_daily_basic (
    ts_code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    close REAL,
    turnover_rate REAL,
    turnover_rate_f REAL,
    volume_ratio REAL,
    pe REAL,
    pe_ttm REAL,
    pb REAL,
    ps REAL,
    ps_ttm REAL,
    dv_ratio REAL,
    dv_ttm REAL,
    total_share REAL,
    float_share REAL,
    free_share REAL,
    total_mv REAL,
    circ_mv REAL,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_mirror_a_daily_basic_trade_date ON mirror_a_daily_basic(trade_date);
"""

# 港股日线（不复权）—— Tushare hk_daily 接口字段（与 A 股 daily 同 schema）
# source：备用源 eastmoney / tencent。Tushare 路径不写这一列，NULL 表示 Tushare。
MIRROR_HK_DAILY_DDL = """
CREATE TABLE IF NOT EXISTS mirror_hk_daily (
    ts_code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    pre_close REAL,
    change REAL,
    pct_chg REAL,
    vol REAL,
    amount REAL,
    source TEXT,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_mirror_hk_daily_trade_date ON mirror_hk_daily(trade_date);
"""

# A 股复权因子 —— Tushare adj_factor 接口字段（极简：3 列）
MIRROR_ADJ_FACTOR_DDL = """
CREATE TABLE IF NOT EXISTS mirror_adj_factor (
    ts_code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    adj_factor REAL,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_mirror_adj_factor_trade_date ON mirror_adj_factor(trade_date);
"""

# 美股日线（不复权）—— Tushare us_daily 接口字段（与 A 股略不同：pct_change 而非 pct_chg，多 vwap）
MIRROR_US_DAILY_DDL = """
CREATE TABLE IF NOT EXISTS mirror_us_daily (
    ts_code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    close REAL,
    open REAL,
    high REAL,
    low REAL,
    pre_close REAL,
    pct_change REAL,
    vol REAL,
    amount REAL,
    vwap REAL,
    source TEXT,
    fetched_at TEXT,
    as_of TEXT,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_mirror_us_daily_trade_date ON mirror_us_daily(trade_date);
"""

# 公募基金净值 —— Tushare fund_nav 接口字段（按 nav_date 主键，不是 trade_date）
MIRROR_FUND_NAV_DDL = """
CREATE TABLE IF NOT EXISTS mirror_fund_nav (
    ts_code TEXT NOT NULL,
    nav_date TEXT NOT NULL,
    ann_date TEXT,
    unit_nav REAL,
    accum_nav REAL,
    accum_div REAL,
    net_asset REAL,
    total_netasset REAL,
    adj_nav REAL,
    update_flag TEXT,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, nav_date)
);
CREATE INDEX IF NOT EXISTS idx_mirror_fund_nav_nav_date ON mirror_fund_nav(nav_date);
"""

# A 股财务指标（精简 30 个高频字段；季度数据，end_date 主键）
MIRROR_A_FINA_INDICATOR_DDL = """
CREATE TABLE IF NOT EXISTS mirror_a_fina_indicator (
    ts_code TEXT NOT NULL,
    end_date TEXT NOT NULL,
    ann_date TEXT,
    eps REAL,
    dt_eps REAL,
    basic_eps_yoy REAL,
    bps REAL,
    ocfps REAL,
    cfps REAL,
    gross_margin REAL,
    grossprofit_margin REAL,
    netprofit_margin REAL,
    roe REAL,
    roe_dt REAL,
    roe_waa REAL,
    roe_yearly REAL,
    roe_yoy REAL,
    roa REAL,
    roa_yearly REAL,
    ar_turn REAL,
    assets_turn REAL,
    debt_to_assets REAL,
    current_ratio REAL,
    quick_ratio REAL,
    op_yoy REAL,
    or_yoy REAL,
    tr_yoy REAL,
    netprofit_yoy REAL,
    dt_netprofit_yoy REAL,
    assets_yoy REAL,
    eqt_yoy REAL,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, end_date)
);
CREATE INDEX IF NOT EXISTS idx_mirror_a_fina_end_date ON mirror_a_fina_indicator(end_date);
"""

# 申万行业日线（sw_daily）—— industry-dossier / market-dossier 热路径
MIRROR_SW_SECTOR_DAILY_DDL = """
CREATE TABLE IF NOT EXISTS mirror_sw_sector_daily (
    ts_code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    name TEXT,
    open REAL,
    low REAL,
    high REAL,
    close REAL,
    change REAL,
    pct_change REAL,
    vol REAL,
    amount REAL,
    pe REAL,
    pb REAL,
    float_mv REAL,
    total_mv REAL,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_mirror_sw_sector_trade_date ON mirror_sw_sector_daily(trade_date);
"""

# 港股财务指标（精简 16 字段）
MIRROR_HK_FINA_INDICATOR_DDL = """
CREATE TABLE IF NOT EXISTS mirror_hk_fina_indicator (
    ts_code TEXT NOT NULL,
    end_date TEXT NOT NULL,
    name TEXT,
    report_type TEXT,
    std_report_date TEXT,
    operate_income REAL,
    operate_income_yoy REAL,
    operate_income_qoq REAL,
    gross_profit REAL,
    gross_profit_yoy REAL,
    gross_profit_ratio REAL,
    holder_profit REAL,
    holder_profit_yoy REAL,
    basic_eps REAL,
    diluted_eps REAL,
    eps_ttm REAL,
    bps REAL,
    per_oi REAL,
    per_netcash_operate REAL,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, end_date)
);
CREATE INDEX IF NOT EXISTS idx_mirror_hk_fina_end_date ON mirror_hk_fina_indicator(end_date);
"""

# 美股财务指标（精简 18 字段；report_type 用 Q1/Q2/Q3/Q4）
MIRROR_US_FINA_INDICATOR_DDL = """
CREATE TABLE IF NOT EXISTS mirror_us_fina_indicator (
    ts_code TEXT NOT NULL,
    end_date TEXT NOT NULL,
    security_name_abbr TEXT,
    report_type TEXT,
    ind_type TEXT,
    date_type TEXT,
    currency TEXT,
    notice_date TEXT,
    operate_income REAL,
    operate_income_yoy REAL,
    gross_profit REAL,
    gross_profit_yoy REAL,
    parent_holder_netprofit REAL,
    parent_holder_netprofit_yoy REAL,
    basic_eps REAL,
    diluted_eps REAL,
    gross_profit_ratio REAL,
    net_profit_ratio REAL,
    roe_avg REAL,
    roa REAL,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, end_date)
);
CREATE INDEX IF NOT EXISTS idx_mirror_us_fina_end_date ON mirror_us_fina_indicator(end_date);
"""

ALL_DDL = [
    MIRROR_A_DAILY_DDL,
    MIRROR_A_DAILY_BASIC_DDL,
    MIRROR_HK_DAILY_DDL,
    MIRROR_ADJ_FACTOR_DDL,
    MIRROR_US_DAILY_DDL,
    MIRROR_FUND_NAV_DDL,
    MIRROR_A_FINA_INDICATOR_DDL,
    MIRROR_SW_SECTOR_DAILY_DDL,
    MIRROR_HK_FINA_INDICATOR_DDL,
    MIRROR_US_FINA_INDICATOR_DDL,
]

# 字段列表（用于 upsert 与查询时构造 SQL；顺序与上面 DDL 列定义保持一致）
A_DAILY_COLS = ["ts_code", "trade_date", "open", "high", "low", "close",
                "pre_close", "change", "pct_chg", "vol", "amount"]

A_DAILY_BASIC_COLS = ["ts_code", "trade_date", "close", "turnover_rate",
                      "turnover_rate_f", "volume_ratio", "pe", "pe_ttm",
                      "pb", "ps", "ps_ttm", "dv_ratio", "dv_ttm",
                      "total_share", "float_share", "free_share",
                      "total_mv", "circ_mv"]

HK_DAILY_COLS = A_DAILY_COLS  # 同 schema

ADJ_FACTOR_COLS = ["ts_code", "trade_date", "adj_factor"]

US_DAILY_COLS = ["ts_code", "trade_date", "close", "open", "high", "low",
                 "pre_close", "pct_change", "vol", "amount", "vwap"]

FUND_NAV_COLS = ["ts_code", "nav_date", "ann_date", "unit_nav", "accum_nav",
                 "accum_div", "net_asset", "total_netasset", "adj_nav",
                 "update_flag"]

A_FINA_INDICATOR_COLS = [
    "ts_code", "end_date", "ann_date",
    "eps", "dt_eps", "basic_eps_yoy", "bps", "ocfps", "cfps",
    "gross_margin", "grossprofit_margin", "netprofit_margin",
    "roe", "roe_dt", "roe_waa", "roe_yearly", "roe_yoy",
    "roa", "roa_yearly",
    "ar_turn", "assets_turn",
    "debt_to_assets", "current_ratio", "quick_ratio",
    "op_yoy", "or_yoy", "tr_yoy",
    "netprofit_yoy", "dt_netprofit_yoy",
    "assets_yoy", "eqt_yoy",
]

SW_SECTOR_DAILY_COLS = [
    "ts_code", "trade_date", "name",
    "open", "low", "high", "close", "change", "pct_change",
    "vol", "amount", "pe", "pb", "float_mv", "total_mv",
]

HK_FINA_INDICATOR_COLS = [
    "ts_code", "end_date", "name", "report_type", "std_report_date",
    "operate_income", "operate_income_yoy", "operate_income_qoq",
    "gross_profit", "gross_profit_yoy", "gross_profit_ratio",
    "holder_profit", "holder_profit_yoy",
    "basic_eps", "diluted_eps", "eps_ttm",
    "bps", "per_oi", "per_netcash_operate",
]

US_FINA_INDICATOR_COLS = [
    "ts_code", "end_date", "security_name_abbr", "report_type", "ind_type",
    "date_type", "currency", "notice_date",
    "operate_income", "operate_income_yoy",
    "gross_profit", "gross_profit_yoy",
    "parent_holder_netprofit", "parent_holder_netprofit_yoy",
    "basic_eps", "diluted_eps",
    "gross_profit_ratio", "net_profit_ratio",
    "roe_avg", "roa",
]

TABLE_COLS = {
    "a_daily": ("mirror_a_daily", A_DAILY_COLS),
    "a_daily_basic": ("mirror_a_daily_basic", A_DAILY_BASIC_COLS),
    "hk_daily": ("mirror_hk_daily", HK_DAILY_COLS),
    "adj_factor": ("mirror_adj_factor", ADJ_FACTOR_COLS),
    "us_daily": ("mirror_us_daily", US_DAILY_COLS),
    "fund_nav": ("mirror_fund_nav", FUND_NAV_COLS),
    "a_fina_indicator": ("mirror_a_fina_indicator", A_FINA_INDICATOR_COLS),
    "sw_sector_daily": ("mirror_sw_sector_daily", SW_SECTOR_DAILY_COLS),
    "hk_fina_indicator": ("mirror_hk_fina_indicator", HK_FINA_INDICATOR_COLS),
    "us_fina_indicator": ("mirror_us_fina_indicator", US_FINA_INDICATOR_COLS),
}

# 各 source 的"日期主键列名"。绝大多数是 trade_date，季度财务用 end_date，fund_nav 用 nav_date。
TABLE_DATE_COL = {
    "a_daily": "trade_date",
    "a_daily_basic": "trade_date",
    "hk_daily": "trade_date",
    "adj_factor": "trade_date",
    "us_daily": "trade_date",
    "fund_nav": "nav_date",
    "a_fina_indicator": "end_date",
    "sw_sector_daily": "trade_date",
    "hk_fina_indicator": "end_date",
    "us_fina_indicator": "end_date",
}

# Tushare API 名 — 用于 _cache.py 中调用上游
TUSHARE_API = {
    "a_daily": "daily",
    "a_daily_basic": "daily_basic",
    "hk_daily": "hk_daily",
    "adj_factor": "adj_factor",
    "us_daily": "us_daily",
    "fund_nav": "fund_nav",
    "a_fina_indicator": "fina_indicator",
    "sw_sector_daily": "sw_daily",
    "hk_fina_indicator": "hk_fina_indicator",
    "us_fina_indicator": "us_fina_indicator",
}
