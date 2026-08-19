-- Phase 2：fundamental / flow schema 建表（幂等）
-- 禁止 DROP/ALTER 任何老表；schema 已存在则只补缺表不重建。
-- 本轮只建表，不迁老表大表数据。
-- MySQL：CREATE SCHEMA ≡ CREATE DATABASE

CREATE DATABASE IF NOT EXISTS `fundamental` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS `flow` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------------
-- fundamental（基本面层，6 表）
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS `fundamental`.`financial_statement` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `report_type` VARCHAR(8) NOT NULL COMMENT 'Q1/H1/Q3/年报',
  `end_date` DATE NOT NULL,
  `ann_date` DATE DEFAULT NULL,
  `statement_type` VARCHAR(8) NOT NULL COMMENT 'BS/IS/CF',
  `items_json` JSON DEFAULT NULL,
  `currency` VARCHAR(8) DEFAULT NULL,
  `cached_at` TIMESTAMP NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_fin_stmt` (`instrument_id`, `report_type`, `end_date`, `statement_type`),
  KEY `idx_fin_stmt_inst_end` (`instrument_id`, `end_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `fundamental`.`fina_indicator` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `end_date` DATE NOT NULL,
  `ann_date` DATE DEFAULT NULL,
  `roe` DOUBLE DEFAULT NULL,
  `roa` DOUBLE DEFAULT NULL,
  `roe_dt` DOUBLE DEFAULT NULL,
  `roe_waa` DOUBLE DEFAULT NULL,
  `grossprofit_margin` DOUBLE DEFAULT NULL,
  `netprofit_margin` DOUBLE DEFAULT NULL,
  `ebit_of_gr` DOUBLE DEFAULT NULL,
  `npta` DOUBLE DEFAULT NULL,
  `debt_to_assets` DOUBLE DEFAULT NULL,
  `current_ratio` DOUBLE DEFAULT NULL,
  `quick_ratio` DOUBLE DEFAULT NULL,
  `debt_to_eqt` DOUBLE DEFAULT NULL,
  `inventory_turnover` DOUBLE DEFAULT NULL,
  `ar_turnover` DOUBLE DEFAULT NULL,
  `assets_turn` DOUBLE DEFAULT NULL,
  `ca_turn` DOUBLE DEFAULT NULL,
  `cashflow_ratio` DOUBLE DEFAULT NULL,
  `ocfps` DOUBLE DEFAULT NULL,
  `cfps` DOUBLE DEFAULT NULL,
  `fcff` DOUBLE DEFAULT NULL,
  `yoy_netprofit` DOUBLE DEFAULT NULL,
  `yoy_revenue` DOUBLE DEFAULT NULL,
  `netprofit_yoy` DOUBLE DEFAULT NULL,
  `or_yoy` DOUBLE DEFAULT NULL,
  `op_yoy` DOUBLE DEFAULT NULL,
  `equity_yoy` DOUBLE DEFAULT NULL,
  `basic_eps` DOUBLE DEFAULT NULL,
  `dt_eps` DOUBLE DEFAULT NULL,
  `bps` DOUBLE DEFAULT NULL,
  `q_roe` DOUBLE DEFAULT NULL,
  `cached_at` TIMESTAMP NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_fina_ind_inst_end` (`instrument_id`, `end_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `fundamental`.`earnings_forecast` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `end_date` DATE NOT NULL,
  `report_type` VARCHAR(8) NOT NULL,
  `type` VARCHAR(16) DEFAULT NULL COMMENT '预增/预减/扭亏/首亏/续亏/续盈',
  `change_min` DOUBLE DEFAULT NULL,
  `change_max` DOUBLE DEFAULT NULL,
  `netprofit_min` DOUBLE DEFAULT NULL,
  `netprofit_max` DOUBLE DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_earn_fcst` (`instrument_id`, `end_date`, `report_type`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `fundamental`.`consensus_estimate` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `forecast_year` INT NOT NULL,
  `source` VARCHAR(32) NOT NULL,
  `eps` DOUBLE DEFAULT NULL,
  `pe` DOUBLE DEFAULT NULL,
  `pb` DOUBLE DEFAULT NULL,
  `target_price` DOUBLE DEFAULT NULL,
  `rating` VARCHAR(16) DEFAULT NULL,
  `analyst_count` INT DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_consensus` (`instrument_id`, `forecast_year`, `source`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `fundamental`.`f10_profile` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `company_info_json` JSON DEFAULT NULL,
  `main_business` TEXT,
  `holder_info_json` JSON DEFAULT NULL,
  `management_json` JSON DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_f10_profile_inst` (`instrument_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `fundamental`.`corporate_governance` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `event_type` VARCHAR(24) NOT NULL COMMENT 'holder_change/management/dividend/unlock/buyback/pledge',
  `event_date` DATE NOT NULL,
  `detail_json` JSON DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_corp_gov` (`instrument_id`, `event_type`, `event_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------------------------
-- flow（市场数据层，13 表）
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS `flow`.`money_flow` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `trade_date` DATE NOT NULL,
  `net_mf` DOUBLE DEFAULT NULL,
  `main_net` DOUBLE DEFAULT NULL,
  `super_net` DOUBLE DEFAULT NULL,
  `large_net` DOUBLE DEFAULT NULL,
  `mid_net` DOUBLE DEFAULT NULL,
  `small_net` DOUBLE DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_money_flow_inst_date` (`instrument_id`, `trade_date`),
  KEY `idx_money_flow_trade_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `flow`.`margin` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `trade_date` DATE NOT NULL,
  `rzye` DOUBLE DEFAULT NULL COMMENT '融资余额',
  `rzmre` DOUBLE DEFAULT NULL,
  `rqye` DOUBLE DEFAULT NULL COMMENT '融券余额',
  `rzche` DOUBLE DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_margin_inst_date` (`instrument_id`, `trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `flow`.`hsgt_flow` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `market` VARCHAR(8) NOT NULL,
  `trade_date` DATE NOT NULL,
  `direction` VARCHAR(16) NOT NULL COMMENT 'north/south/ccass',
  `net_buy` DOUBLE DEFAULT NULL,
  `buy` DOUBLE DEFAULT NULL,
  `sell` DOUBLE DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_hsgt_mkt_date_dir` (`market`, `trade_date`, `direction`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `flow`.`block_trade` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `trade_date` DATE NOT NULL,
  `seq` INT NOT NULL DEFAULT 0,
  `price` DOUBLE DEFAULT NULL,
  `vol` DOUBLE DEFAULT NULL,
  `amount` DOUBLE DEFAULT NULL,
  `premium` DOUBLE DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_block_trade` (`instrument_id`, `trade_date`, `seq`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `flow`.`dragon_tiger` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `trade_date` DATE NOT NULL,
  `seat_type` VARCHAR(24) NOT NULL,
  `seq` INT NOT NULL DEFAULT 0,
  `seat_name` VARCHAR(64) DEFAULT NULL,
  `buy_amt` DOUBLE DEFAULT NULL,
  `sell_amt` DOUBLE DEFAULT NULL,
  `net_buy` DOUBLE DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_dragon_tiger` (`instrument_id`, `trade_date`, `seat_type`, `seq`),
  KEY `idx_dragon_tiger_trade_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `flow`.`sector_daily` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `industry_id` BIGINT NOT NULL,
  `trade_date` DATE NOT NULL,
  `open` DOUBLE DEFAULT NULL,
  `high` DOUBLE DEFAULT NULL,
  `low` DOUBLE DEFAULT NULL,
  `close` DOUBLE DEFAULT NULL,
  `vol` DOUBLE DEFAULT NULL,
  `pe` DOUBLE DEFAULT NULL,
  `pb` DOUBLE DEFAULT NULL,
  `float_mv` DOUBLE DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_sector_daily` (`industry_id`, `trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `flow`.`concept_topic` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `source` VARCHAR(32) NOT NULL,
  `date` DATE NOT NULL,
  `plate_code` VARCHAR(24) NOT NULL,
  `plate_name` VARCHAR(64) DEFAULT NULL,
  `parent_name` VARCHAR(64) DEFAULT NULL,
  `drive_logic` TEXT,
  `level` VARCHAR(16) DEFAULT NULL,
  `cons_total` INT DEFAULT NULL,
  `score` DOUBLE DEFAULT NULL,
  `factors_json` JSON DEFAULT NULL,
  `tags_json` JSON DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_concept_topic` (`source`, `date`, `plate_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `flow`.`topic_stocks` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `topic_id` BIGINT NOT NULL,
  `instrument_id` BIGINT NOT NULL,
  `date` DATE NOT NULL,
  `trade_date` DATE DEFAULT NULL,
  `reason` VARCHAR(128) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_topic_stocks` (`topic_id`, `instrument_id`, `date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `flow`.`stock_pool` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `source` VARCHAR(32) NOT NULL,
  `date` DATE NOT NULL,
  `instrument_id` BIGINT NOT NULL,
  `pool_type` VARCHAR(24) NOT NULL,
  `reason` VARCHAR(128) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_stock_pool` (`source`, `date`, `instrument_id`, `pool_type`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `flow`.`popularity` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `date` DATE NOT NULL,
  `rank` INT DEFAULT NULL,
  `rank_diff` INT DEFAULT NULL,
  `last_pct` DOUBLE DEFAULT NULL,
  `circulation_value` DOUBLE DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_popularity` (`instrument_id`, `date`),
  KEY `idx_popularity_date` (`date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `flow`.`sentiment` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `date` DATE NOT NULL,
  `time` VARCHAR(16) NOT NULL,
  `composite_score` DOUBLE DEFAULT NULL,
  `level` VARCHAR(16) DEFAULT NULL,
  `action` VARCHAR(16) DEFAULT NULL,
  `direction` VARCHAR(16) DEFAULT NULL,
  `factors_json` JSON DEFAULT NULL,
  `advice_json` JSON DEFAULT NULL,
  `distribution_json` JSON DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_sentiment_date_time` (`date`, `time`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `flow`.`institutional_holdings` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `report_date` DATE NOT NULL,
  `holder_type` VARCHAR(32) NOT NULL,
  `holding_shares` DOUBLE DEFAULT NULL,
  `holding_ratio` DOUBLE DEFAULT NULL,
  `resonance_level` VARCHAR(16) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_inst_hold` (`instrument_id`, `report_date`, `holder_type`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `flow`.`macro_indicator` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `source` VARCHAR(32) NOT NULL,
  `indicator_code` VARCHAR(32) NOT NULL,
  `period` VARCHAR(24) NOT NULL,
  `value` DOUBLE DEFAULT NULL,
  `unit` VARCHAR(16) DEFAULT NULL,
  `country` VARCHAR(16) DEFAULT NULL,
  `frequency` VARCHAR(16) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_macro_ind` (`source`, `indicator_code`, `period`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
