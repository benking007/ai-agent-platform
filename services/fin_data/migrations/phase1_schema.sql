-- Phase 1：core / market schema 建表（幂等）
-- 禁止 DROP/ALTER 任何老表；schema 已存在则只补缺表不重建。
-- MySQL：CREATE SCHEMA ≡ CREATE DATABASE


CREATE TABLE IF NOT EXISTS `core_instruments` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `symbol` VARCHAR(32) NOT NULL COMMENT '归一码 600000.SH / 00700.HK / AAPL.US',
  `code` VARCHAR(16) NOT NULL COMMENT '纯代码',
  `market` VARCHAR(8) NOT NULL COMMENT 'SH/SZ/BJ/HK/US',
  `exchange` VARCHAR(16) DEFAULT NULL COMMENT 'SSE/SZSE/BSE/HKEX/NYSE/NASDAQ/AMEX；美股缺省不是权威值',
  `name` VARCHAR(64) DEFAULT NULL,
  `name_en` VARCHAR(64) DEFAULT NULL,
  `industry_l1` VARCHAR(64) DEFAULT NULL,
  `industry_l2` VARCHAR(64) DEFAULT NULL,
  `industry_l3` VARCHAR(64) DEFAULT NULL,
  `list_status` VARCHAR(4) DEFAULT NULL COMMENT 'L上市/D退市/P暂停',
  `list_date` DATE DEFAULT NULL,
  `delist_date` DATE DEFAULT NULL,
  `currency` VARCHAR(8) DEFAULT NULL,
  `is_index` TINYINT NOT NULL DEFAULT 0,
  `asset_type` VARCHAR(16) DEFAULT NULL COMMENT '细类 EQUITY/ETF/LOF/REIT/SW_INDEX，可空',
  `instrument_type` VARCHAR(16) DEFAULT NULL COMMENT '粗类型 equity/etf/index/other；NULL=未分类',
  `governance_flag` VARCHAR(16) NOT NULL DEFAULT 'active' COMMENT 'active/unclassified/quarantine',
  `list_board` VARCHAR(32) DEFAULT NULL COMMENT '上市板块；空则留在 hk_basic 等卫星表',
  `source_priority` VARCHAR(16) DEFAULT NULL,
  `updated_at` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_instruments_code_market` (`code`, `market`),
  UNIQUE KEY `uk_instruments_symbol` (`symbol`),
  KEY `idx_instruments_name` (`name`),
  KEY `idx_instruments_list_status_market` (`list_status`, `market`),
  KEY `idx_instruments_market_type` (`market`, `instrument_type`),
  KEY `idx_instruments_governance` (`governance_flag`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `core_exchanges` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `code` VARCHAR(16) NOT NULL,
  `name` VARCHAR(64) DEFAULT NULL,
  `country` VARCHAR(8) DEFAULT NULL,
  `timezone` VARCHAR(64) DEFAULT NULL,
  `currency` VARCHAR(8) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_exchanges_code` (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `core_trade_calendar` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `market` VARCHAR(8) NOT NULL,
  `trade_date` DATE NOT NULL,
  `is_trade_day` TINYINT NOT NULL DEFAULT 0,
  `holiday_name` VARCHAR(64) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_trade_calendar_market_date` (`market`, `trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `core_industry_classification` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `standard` VARCHAR(8) NOT NULL COMMENT 'SW/CSI/GICS',
  `level` TINYINT NOT NULL COMMENT '1/2/3',
  `code` VARCHAR(16) NOT NULL,
  `name` VARCHAR(64) DEFAULT NULL,
  `parent_id` BIGINT DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_industry_std_level_code` (`standard`, `level`, `code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `core_instrument_industry_map` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `industry_id` BIGINT DEFAULT NULL,
  `standard` VARCHAR(8) NOT NULL,
  `level` TINYINT NOT NULL,
  `effective_date` DATE NOT NULL,
  `expire_date` DATE DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_inst_ind_map` (`instrument_id`, `standard`, `level`, `effective_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `market_daily_kline` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `trade_date` DATE NOT NULL,
  `open` DOUBLE DEFAULT NULL,
  `high` DOUBLE DEFAULT NULL,
  `low` DOUBLE DEFAULT NULL,
  `close` DOUBLE DEFAULT NULL,
  `pre_close` DOUBLE DEFAULT NULL,
  `change` DOUBLE DEFAULT NULL,
  `pct_chg` DOUBLE DEFAULT NULL,
  `vol` DOUBLE DEFAULT NULL,
  `amount` DOUBLE DEFAULT NULL,
  `vwap` DOUBLE DEFAULT NULL,
  `cached_at` TIMESTAMP NULL DEFAULT NULL,
  `source` VARCHAR(32) DEFAULT NULL COMMENT '写入来源，如 tushare',
  `fetched_at` DATETIME(6) DEFAULT NULL COMMENT '抓取时间',
  `ingest_run_id` CHAR(36) DEFAULT NULL COMMENT '本次写入 run id',
  `raw_hash` VARBINARY(32) DEFAULT NULL COMMENT '行内容 sha256（canonical sink digest）',
  `quality_status` VARCHAR(32) DEFAULT NULL COMMENT '质量状态，如 UNVERIFIED',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_daily_kline_inst_date` (`instrument_id`, `trade_date`),
  KEY `idx_daily_kline_trade_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `market_daily_basic` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `trade_date` DATE NOT NULL,
  `close` DOUBLE DEFAULT NULL,
  `pe` DOUBLE DEFAULT NULL,
  `pe_ttm` DOUBLE DEFAULT NULL,
  `pb` DOUBLE DEFAULT NULL,
  `ps` DOUBLE DEFAULT NULL,
  `ps_ttm` DOUBLE DEFAULT NULL,
  `dv_ratio` DOUBLE DEFAULT NULL,
  `dv_ttm` DOUBLE DEFAULT NULL,
  `total_share` DOUBLE DEFAULT NULL,
  `float_share` DOUBLE DEFAULT NULL,
  `free_share` DOUBLE DEFAULT NULL,
  `total_mv` DOUBLE DEFAULT NULL,
  `circ_mv` DOUBLE DEFAULT NULL,
  `turnover_rate` DOUBLE DEFAULT NULL,
  `turnover_rate_f` DOUBLE DEFAULT NULL,
  `volume_ratio` DOUBLE DEFAULT NULL,
  `source` VARCHAR(32) DEFAULT NULL COMMENT '写入来源，如 tushare',
  `fetched_at` DATETIME(6) DEFAULT NULL COMMENT '抓取时间',
  `ingest_run_id` CHAR(36) DEFAULT NULL COMMENT '本次写入 run id',
  `raw_hash` VARBINARY(32) DEFAULT NULL COMMENT '行内容 sha256（canonical sink digest）',
  `quality_status` VARCHAR(32) DEFAULT NULL COMMENT '质量状态，如 UNVERIFIED',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_daily_basic_inst_date` (`instrument_id`, `trade_date`),
  KEY `idx_daily_basic_trade_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `market_adj_factor` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `trade_date` DATE NOT NULL,
  `adj_factor` DOUBLE DEFAULT NULL,
  `source` VARCHAR(32) DEFAULT NULL COMMENT '写入来源，如 tushare',
  `fetched_at` DATETIME(6) DEFAULT NULL COMMENT '抓取时间',
  `ingest_run_id` CHAR(36) DEFAULT NULL COMMENT '本次写入 run id',
  `raw_hash` VARBINARY(32) DEFAULT NULL COMMENT '行内容 sha256（canonical sink digest）',
  `quality_status` VARCHAR(32) DEFAULT NULL COMMENT '质量状态，如 UNVERIFIED',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_adj_factor_inst_date` (`instrument_id`, `trade_date`),
  KEY `idx_adj_factor_trade_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
