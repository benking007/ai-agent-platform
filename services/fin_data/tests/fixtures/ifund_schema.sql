-- ifund 只读查询对照表。
-- 来源：benking007/ifund backend/schema_sqlite.sql（看板实际查询的表）。
-- MySQL 迁移 scripts/migrate_sqlite_to_mysql.py 按列原样复制，不改列名。
-- 生产 fund_nav：id, fund_code, trade_date, nav, acc_nav, daily_return,
-- adj_nav, adj_src, fetch_time。没有 nav_date，也没有 unit_nav。
-- funds 的代码列是 code，不是 fund_code。
-- 去掉 SQLite 部分索引（WHERE nav IS NULL OR nav <= 0）；列与 MySQL 一致。

CREATE TABLE IF NOT EXISTS funds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    type TEXT DEFAULT '',
    fund_type TEXT DEFAULT '',
    pinyin_abbr TEXT DEFAULT '',
    pinyin_full TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS fund_details (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fund_code TEXT NOT NULL UNIQUE,
    detail_json TEXT DEFAULT '{}',
    fetch_time TEXT,
    trade_date TEXT,
    fund_name TEXT,
    fund_full_name TEXT,
    establish_date TEXT,
    scale REAL,
    fund_company TEXT,
    fund_manager TEXT,
    custodian_bank TEXT,
    fund_type TEXT,
    rating_agency TEXT,
    fund_rating TEXT,
    invest_strategy TEXT,
    invest_target TEXT,
    benchmark TEXT,
    position_stock REAL, position_bond REAL, position_cash REAL, position_other REAL,
    risk_return_ratio_1y REAL, anti_risk_ratio_1y REAL, volatility_1y REAL, sharpe_1y REAL, max_drawdown_1y REAL,
    risk_return_ratio_3y REAL, anti_risk_ratio_3y REAL, volatility_3y REAL, sharpe_3y REAL, max_drawdown_3y REAL,
    risk_return_ratio_5y REAL, anti_risk_ratio_5y REAL, volatility_5y REAL, sharpe_5y REAL, max_drawdown_5y REAL,
    return_since_inception REAL, drawdown_since_inception REAL, rank_since_inception TEXT,
    return_ytd REAL, drawdown_ytd REAL, rank_ytd TEXT,
    return_1m REAL, rank_1m TEXT,
    return_3m REAL, drawdown_3m REAL, rank_3m TEXT,
    return_6m REAL, drawdown_6m REAL, rank_6m TEXT,
    return_1y REAL, drawdown_1y REAL, rank_1y TEXT,
    return_3y REAL, drawdown_3y REAL, rank_3y TEXT,
    return_5y REAL, drawdown_5y REAL, rank_5y TEXT,
    return_2015 REAL, drawdown_2015 REAL, rank_2015 TEXT,
    return_2016 REAL, drawdown_2016 REAL, rank_2016 TEXT,
    return_2017 REAL, drawdown_2017 REAL, rank_2017 TEXT,
    return_2018 REAL, drawdown_2018 REAL, rank_2018 TEXT,
    return_2019 REAL, drawdown_2019 REAL, rank_2019 TEXT,
    return_2020 REAL, drawdown_2020 REAL, rank_2020 TEXT,
    return_2021 REAL, drawdown_2021 REAL, rank_2021 TEXT,
    return_2022 REAL, drawdown_2022 REAL, rank_2022 TEXT,
    return_2023 REAL, drawdown_2023 REAL, rank_2023 TEXT,
    return_2024 REAL, drawdown_2024 REAL, rank_2024 TEXT,
    return_2025 REAL, drawdown_2025 REAL, rank_2025 TEXT
);

CREATE TABLE IF NOT EXISTS trade_dates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS fund_holdings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fund_code TEXT NOT NULL,
    quarter TEXT NOT NULL,
    holding_type TEXT NOT NULL DEFAULT 'stock',
    asset_code TEXT NOT NULL,
    asset_name TEXT NOT NULL DEFAULT '',
    hold_ratio REAL,
    hold_amount REAL,
    hold_market_value REAL,
    raw_data TEXT DEFAULT '{}',
    fetch_time TEXT,
    UNIQUE (fund_code, quarter, holding_type, asset_code)
);

CREATE TABLE IF NOT EXISTS fund_nav (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fund_code VARCHAR(10) NOT NULL,
    trade_date VARCHAR(10) NOT NULL,
    nav FLOAT,
    acc_nav FLOAT,
    daily_return FLOAT,
    adj_nav FLOAT,
    adj_src TEXT,
    fetch_time TEXT,
    UNIQUE (fund_code, trade_date)
);

CREATE TABLE IF NOT EXISTS fund_manager_tenure (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fund_code TEXT NOT NULL,
    seq INTEGER NOT NULL,
    start_date TEXT,
    end_date TEXT,
    is_current INTEGER DEFAULT 0,
    managers TEXT NOT NULL,
    tenure_text TEXT,
    tenure_days INTEGER,
    tenure_return REAL,
    fetch_time TEXT,
    UNIQUE (fund_code, seq)
);

CREATE TABLE IF NOT EXISTS stock_industry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stock_code  TEXT NOT NULL UNIQUE,
    stock_name  TEXT DEFAULT '',
    market      TEXT DEFAULT 'A',
    sw_l1       TEXT DEFAULT '',
    sw_l2       TEXT DEFAULT '',
    sw_l3       TEXT DEFAULT '',
    em_industry TEXT DEFAULT '',
    source      TEXT DEFAULT '',
    manual      INTEGER DEFAULT 0,
    updated_at  TEXT DEFAULT (datetime('now'))
);
