-- job 181 / D 阶段：20 日平台突破的确定性跨服务复跑样本。
-- 请求日 2026-09-07 已在交易日历中，但 K 线只到 2026-09-04，模拟凌晨回退。

PRAGMA foreign_keys = ON;
BEGIN;

CREATE TABLE core_trade_calendar (
    market TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    is_trade_day INTEGER NOT NULL,
    PRIMARY KEY (market, trade_date)
);

CREATE TABLE core_instruments (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL UNIQUE,
    name TEXT,
    market TEXT NOT NULL,
    asset_type TEXT,
    is_index INTEGER DEFAULT 0,
    list_status TEXT,
    list_date TEXT,
    delist_date TEXT
);

CREATE TABLE market_daily_kline (
    instrument_id INTEGER NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    pre_close REAL,
    pct_chg REAL,
    vol REAL,
    amount REAL,
    PRIMARY KEY (instrument_id, trade_date),
    FOREIGN KEY (instrument_id) REFERENCES core_instruments (id)
);

CREATE TABLE market_adj_factor (
    instrument_id INTEGER NOT NULL,
    trade_date TEXT NOT NULL,
    adj_factor REAL NOT NULL,
    PRIMARY KEY (instrument_id, trade_date),
    FOREIGN KEY (instrument_id) REFERENCES core_instruments (id)
);

WITH
fixture_markets(market) AS (VALUES ('SH'), ('SZ')),
fixture_dates(trade_date) AS (
    VALUES
        ('2026-08-06'), ('2026-08-07'), ('2026-08-10'), ('2026-08-11'),
        ('2026-08-12'), ('2026-08-13'), ('2026-08-14'), ('2026-08-17'),
        ('2026-08-18'), ('2026-08-19'), ('2026-08-20'), ('2026-08-21'),
        ('2026-08-24'), ('2026-08-25'), ('2026-08-26'), ('2026-08-27'),
        ('2026-08-28'), ('2026-08-31'), ('2026-09-01'), ('2026-09-02'),
        ('2026-09-03'), ('2026-09-04'), ('2026-09-07')
)
INSERT INTO core_trade_calendar (market, trade_date, is_trade_day)
SELECT market, trade_date, 1
FROM fixture_markets CROSS JOIN fixture_dates;

INSERT INTO core_instruments
    (id, symbol, name, market, asset_type, is_index, list_status, list_date)
VALUES
    (10, '600010.SH', '边界突破', 'SH', 'EQUITY', 0, 'L', '2020-01-01'),
    (11, '000011.SZ', '宽幅突破', 'SZ', 'EQUITY', 0, 'L', '2020-01-01'),
    (12, '000012.SZ', '未突破平台', 'SZ', 'EQUITY', 0, 'L', '2020-01-01');

WITH
fixture_dates(position, trade_date) AS (
    VALUES
        (0, '2026-08-06'), (1, '2026-08-07'), (2, '2026-08-10'),
        (3, '2026-08-11'), (4, '2026-08-12'), (5, '2026-08-13'),
        (6, '2026-08-14'), (7, '2026-08-17'), (8, '2026-08-18'),
        (9, '2026-08-19'), (10, '2026-08-20'), (11, '2026-08-21'),
        (12, '2026-08-24'), (13, '2026-08-25'), (14, '2026-08-26'),
        (15, '2026-08-27'), (16, '2026-08-28'), (17, '2026-08-31'),
        (18, '2026-09-01'), (19, '2026-09-02'), (20, '2026-09-03'),
        (21, '2026-09-04')
),
fixture_cases(
    instrument_id,
    platform_high,
    platform_low,
    base_close,
    current_close,
    current_volume
) AS (
    VALUES
        (10, 105.0, 97.0, 80.0, 106.0, 160.0),
        (11, 112.0, 88.0, 100.0, 113.0, 200.0),
        (12, 105.0, 97.0, 100.0, 102.0, 150.0)
),
generated AS (
    SELECT
        fixture_cases.*,
        fixture_dates.position,
        fixture_dates.trade_date,
        CASE
            WHEN position = 21 THEN current_close
            WHEN position = 15 THEN base_close
            ELSE 100.0
        END AS close_value,
        CASE
            WHEN position = 0 THEN 100.0
            WHEN position = 16 THEN base_close
            ELSE 100.0
        END AS previous_close
    FROM fixture_cases CROSS JOIN fixture_dates
)
INSERT INTO market_daily_kline
    (instrument_id, trade_date, open, high, low, close, pre_close, pct_chg, vol, amount)
SELECT
    instrument_id,
    trade_date,
    close_value,
    CASE
        WHEN position IN (15, 21) THEN close_value + 1.0
        WHEN position BETWEEN 16 AND 20 THEN platform_high
        ELSE 101.0
    END,
    CASE
        WHEN position IN (15, 21) THEN close_value - 1.0
        WHEN position BETWEEN 16 AND 20 THEN platform_low
        ELSE 99.0
    END,
    close_value,
    previous_close,
    (close_value / previous_close - 1.0) * 100.0,
    CASE WHEN position = 21 THEN current_volume ELSE 100.0 END,
    1000.0
FROM generated;

-- 固定为 1.0：执行器仍走复权价格路径，但不会因外部复权历史变化而漂移。
INSERT INTO market_adj_factor (instrument_id, trade_date, adj_factor)
SELECT instrument_id, trade_date, 1.0
FROM market_daily_kline;

COMMIT;
