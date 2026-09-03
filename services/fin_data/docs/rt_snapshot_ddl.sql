-- Tushare realtime quote snapshots.
-- Semantics: each table contains exactly one latest complete fetch round.
-- Apply manually after review; this file is not executed by application startup.

CREATE TABLE IF NOT EXISTS `rt_a_kline_snapshot` (
  `ts_code` VARCHAR(16) NOT NULL COMMENT 'Tushare security code',
  `name` VARCHAR(128) NULL COMMENT 'Security name',
  `pre_close` DECIMAL(20,6) NULL COMMENT 'Previous close',
  `high` DECIMAL(20,6) NULL COMMENT 'Session high',
  `open` DECIMAL(20,6) NULL COMMENT 'Session open',
  `low` DECIMAL(20,6) NULL COMMENT 'Session low',
  `close` DECIMAL(20,6) NULL COMMENT 'Latest price',
  `vol` DECIMAL(24,4) NULL COMMENT 'Volume in shares',
  `amount` DECIMAL(24,4) NULL COMMENT 'Turnover in CNY',
  `num` BIGINT NULL COMMENT 'Trades since open',
  `snapshot_id` CHAR(36) NOT NULL COMMENT 'One UUID shared by this fetch round',
  `session_date` DATE NOT NULL COMMENT 'Market session date, Asia/Shanghai',
  `as_of` DATETIME(6) NOT NULL COMMENT 'Upstream time or fetch time when absent',
  `fetched_at` DATETIME(6) NOT NULL COMMENT 'Fetch completion time, Asia/Shanghai',
  PRIMARY KEY (`ts_code`),
  KEY `idx_rt_a_kline_fetched_at` (`fetched_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Tushare rt_k latest full snapshot';

CREATE TABLE IF NOT EXISTS `rt_hk_kline_snapshot` (
  `ts_code` VARCHAR(16) NOT NULL COMMENT 'Tushare HK security code',
  `pre_close` DECIMAL(20,6) NULL COMMENT 'Previous close',
  `close` DECIMAL(20,6) NULL COMMENT 'Latest price',
  `high` DECIMAL(20,6) NULL COMMENT 'Session high',
  `open` DECIMAL(20,6) NULL COMMENT 'Session open',
  `low` DECIMAL(20,6) NULL COMMENT 'Session low',
  `vol` DECIMAL(24,4) NULL COMMENT 'Volume in shares',
  `amount` DECIMAL(24,4) NULL COMMENT 'Turnover',
  `snapshot_id` CHAR(36) NOT NULL COMMENT 'One UUID shared by this fetch round',
  `session_date` DATE NOT NULL COMMENT 'Market session date, Asia/Shanghai',
  `as_of` DATETIME(6) NOT NULL COMMENT 'Fetch time (endpoint has no trade_time)',
  `fetched_at` DATETIME(6) NOT NULL COMMENT 'Fetch completion time, Asia/Shanghai',
  PRIMARY KEY (`ts_code`),
  KEY `idx_rt_hk_kline_fetched_at` (`fetched_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Tushare rt_hk_k latest full snapshot';

CREATE TABLE IF NOT EXISTS `rt_etf_iopv_snapshot` (
  `ts_code` VARCHAR(16) NOT NULL COMMENT 'Tushare Shenzhen ETF code',
  `trade_time` DATETIME(6) NULL COMMENT 'Upstream trade time',
  `vol` DECIMAL(24,4) NULL COMMENT 'Volume in units',
  `num` BIGINT NULL COMMENT 'Trades since open',
  `amount` DECIMAL(24,4) NULL COMMENT 'Turnover in CNY',
  `price` DECIMAL(20,6) NULL COMMENT 'Latest price',
  `iopv` DECIMAL(20,6) NULL COMMENT 'Latest indicative NAV',
  `pre_iopv` DECIMAL(20,6) NULL COMMENT 'Previous-day indicative NAV',
  `buy_num` BIGINT NULL COMMENT 'Creation count',
  `buy_vol` DECIMAL(24,4) NULL COMMENT 'Creation volume',
  `sell_num` BIGINT NULL COMMENT 'Redemption count',
  `sell_vol` DECIMAL(24,4) NULL COMMENT 'Redemption volume',
  `snapshot_id` CHAR(36) NOT NULL COMMENT 'One UUID shared by this fetch round',
  `session_date` DATE NOT NULL COMMENT 'Market session date, Asia/Shanghai',
  `as_of` DATETIME(6) NOT NULL COMMENT 'Upstream trade_time, falling back to fetch time',
  `fetched_at` DATETIME(6) NOT NULL COMMENT 'Fetch completion time, Asia/Shanghai',
  PRIMARY KEY (`ts_code`),
  KEY `idx_rt_etf_iopv_fetched_at` (`fetched_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Tushare rt_etf_sz_iopv latest full snapshot';

CREATE TABLE IF NOT EXISTS `rt_sw_kline_snapshot` (
  `ts_code` VARCHAR(16) NOT NULL COMMENT 'Shenwan index code',
  `name` VARCHAR(128) NULL COMMENT 'Index name',
  `trade_time` DATETIME(6) NULL COMMENT 'Upstream trade time',
  `close` DECIMAL(20,6) NULL COMMENT 'Latest value',
  `pre_close` DECIMAL(20,6) NULL COMMENT 'Previous close',
  `high` DECIMAL(20,6) NULL COMMENT 'Session high',
  `open` DECIMAL(20,6) NULL COMMENT 'Session open',
  `low` DECIMAL(20,6) NULL COMMENT 'Session low',
  `vol` DECIMAL(24,4) NULL COMMENT 'Constituent volume in shares',
  `amount` DECIMAL(24,4) NULL COMMENT 'Constituent turnover in CNY',
  `pct_change` DECIMAL(12,6) NULL COMMENT 'Percentage change',
  `snapshot_id` CHAR(36) NOT NULL COMMENT 'One UUID shared by this fetch round',
  `session_date` DATE NOT NULL COMMENT 'Market session date, Asia/Shanghai',
  `as_of` DATETIME(6) NOT NULL COMMENT 'Upstream trade_time, falling back to fetch time',
  `fetched_at` DATETIME(6) NOT NULL COMMENT 'Fetch completion time, Asia/Shanghai',
  PRIMARY KEY (`ts_code`),
  KEY `idx_rt_sw_kline_fetched_at` (`fetched_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Tushare rt_sw_k latest full snapshot';
