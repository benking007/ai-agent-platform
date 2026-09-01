-- 2026-09-01 本地化 DDL 补执行（findata 账号无 ALTER 权限，空表 DROP 重建）
-- 覆盖：flow_hsgt_flow / flow_block_trade / fundamental_financial_statement 重建
--       + rate_shibor/rate_lpr/rate_yc + fina_dividend/fina_repurchase/fina_share_float 新建
-- 三张老表均为空表（已验证 COUNT=0），DROP 无数据损失。

DROP TABLE IF EXISTS `flow_hsgt_flow`;
CREATE TABLE `flow_hsgt_flow` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `market` VARCHAR(8) NOT NULL,
  `trade_date` DATE NOT NULL,
  `direction` VARCHAR(16) NOT NULL COMMENT 'north/south/ccass',
  `net_buy` DOUBLE DEFAULT NULL,
  `buy` DOUBLE DEFAULT NULL,
  `sell` DOUBLE DEFAULT NULL,
  `record_type` VARCHAR(16) NOT NULL DEFAULT 'daily' COMMENT 'daily=每日汇总，top10=十大成交股',
  `type` VARCHAR(32) NOT NULL DEFAULT 'southbound' COMMENT '南向资金类型',
  `code` VARCHAR(32) NOT NULL DEFAULT '' COMMENT 'ggt_top10.ts_code；daily 为空',
  `name` VARCHAR(128) DEFAULT NULL,
  `close` DOUBLE DEFAULT NULL,
  `close_pct` DOUBLE DEFAULT NULL,
  `amount` DOUBLE DEFAULT NULL,
  `net_amount` DOUBLE DEFAULT NULL,
  `buy_amount` DOUBLE DEFAULT NULL,
  `sell_amount` DOUBLE DEFAULT NULL,
  `volume` DOUBLE DEFAULT NULL,
  `net_volume` DOUBLE DEFAULT NULL,
  `buy_volume` DOUBLE DEFAULT NULL,
  `sell_volume` DOUBLE DEFAULT NULL,
  `market_type` VARCHAR(8) NOT NULL DEFAULT '' COMMENT '2 沪港通，4 深港通；daily 为空',
  `rank` INT DEFAULT NULL,
  `sh_amount` DOUBLE DEFAULT NULL,
  `sh_net_amount` DOUBLE DEFAULT NULL,
  `sh_buy` DOUBLE DEFAULT NULL,
  `sh_sell` DOUBLE DEFAULT NULL,
  `sz_amount` DOUBLE DEFAULT NULL,
  `sz_net_amount` DOUBLE DEFAULT NULL,
  `sz_buy` DOUBLE DEFAULT NULL,
  `sz_sell` DOUBLE DEFAULT NULL,
  `raw_json` LONGTEXT DEFAULT NULL,
  `source` VARCHAR(32) NOT NULL DEFAULT 'tushare',
  `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_hsgt_flow_key` (`record_type`, `trade_date`, `type`, `code`, `market_type`),
  KEY `idx_hsgt_flow_trade_date` (`trade_date`),
  KEY `idx_hsgt_flow_code_date` (`code`, `trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

DROP TABLE IF EXISTS `flow_block_trade`;
CREATE TABLE `flow_block_trade` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NULL,
  `trade_date` DATE NOT NULL,
  `seq` INT NOT NULL DEFAULT 0,
  `price` DOUBLE DEFAULT NULL,
  `vol` DOUBLE DEFAULT NULL,
  `amount` DOUBLE DEFAULT NULL,
  `premium` DOUBLE DEFAULT NULL,
  `ts_code` VARCHAR(16) NOT NULL DEFAULT '' COMMENT 'Tushare 股票代码',
  `name` VARCHAR(128) DEFAULT NULL,
  `buy_rate` DOUBLE DEFAULT NULL,
  `sell_rate` DOUBLE DEFAULT NULL,
  `buyer` VARCHAR(128) DEFAULT NULL,
  `seller` VARCHAR(128) DEFAULT NULL,
  `pre_close` DOUBLE DEFAULT NULL,
  `pct_change` DOUBLE DEFAULT NULL,
  `raw_json` LONGTEXT DEFAULT NULL,
  `source` VARCHAR(32) NOT NULL DEFAULT 'tushare',
  `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_block_trade_ts_code` (`ts_code`, `trade_date`, `seq`),
  KEY `idx_block_trade_trade_date` (`trade_date`),
  KEY `idx_block_trade_ts_code_date` (`ts_code`, `trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

DROP TABLE IF EXISTS `fundamental_financial_statement`;
CREATE TABLE `fundamental_financial_statement` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `report_type` VARCHAR(8) NOT NULL COMMENT 'Q1/H1/Q3/年报',
  `end_date` DATE NOT NULL,
  `ann_date` DATE DEFAULT NULL,
  `statement_type` VARCHAR(16) NOT NULL COMMENT 'income=利润表，bs=资产负债表，cf=现金流量表',
  `comp_type` VARCHAR(8) DEFAULT NULL COMMENT '1工商业/2银行/3保险/4证券',
  `basic_eps` DECIMAL(24,8) DEFAULT NULL,
  `diluted_eps` DECIMAL(24,8) DEFAULT NULL,
  `revenue` DECIMAL(24,4) DEFAULT NULL COMMENT '营业总收入/营业收入',
  `total_revenue` DECIMAL(24,4) DEFAULT NULL,
  `operate_profit` DECIMAL(24,4) DEFAULT NULL,
  `n_income` DECIMAL(24,4) DEFAULT NULL COMMENT '净利润',
  `net_income` DECIMAL(24,4) DEFAULT NULL,
  `net_income_attr` DECIMAL(24,4) DEFAULT NULL COMMENT '归属于母公司股东的净利润',
  `total_assets` DECIMAL(24,4) DEFAULT NULL COMMENT '资产负债表核心字段',
  `total_liab` DECIMAL(24,4) DEFAULT NULL,
  `total_hldr_eqy_exc_min_int` DECIMAL(24,4) DEFAULT NULL,
  `n_cashflow_act` DECIMAL(24,4) DEFAULT NULL COMMENT '经营活动产生的现金流量净额',
  `n_cashflow_inv_act` DECIMAL(24,4) DEFAULT NULL COMMENT '投资活动产生的现金流量净额',
  `n_cash_flows_fnc_act` DECIMAL(24,4) DEFAULT NULL COMMENT '筹资活动产生的现金流量净额',
  `items_json` JSON DEFAULT NULL,
  `currency` VARCHAR(8) DEFAULT NULL,
  `cached_at` TIMESTAMP NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_fin_stmt` (`instrument_id`, `report_type`, `end_date`, `statement_type`),
  KEY `idx_fin_stmt_inst_end` (`instrument_id`, `end_date`),
  KEY `idx_fin_stmt_ann_date` (`ann_date`),
  KEY `idx_fin_stmt_type_ann` (`statement_type`, `ann_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `rate_shibor` (
  `date` DATE NOT NULL,
  `rate_type` VARCHAR(16) NOT NULL DEFAULT 'shibor',
  `on` DECIMAL(10,6) DEFAULT NULL,
  `1w` DECIMAL(10,6) DEFAULT NULL,
  `2w` DECIMAL(10,6) DEFAULT NULL,
  `1m` DECIMAL(10,6) DEFAULT NULL,
  `3m` DECIMAL(10,6) DEFAULT NULL,
  `6m` DECIMAL(10,6) DEFAULT NULL,
  `9m` DECIMAL(10,6) DEFAULT NULL,
  `1y` DECIMAL(10,6) DEFAULT NULL,
  `raw_json` LONGTEXT DEFAULT NULL,
  `source` VARCHAR(32) NOT NULL DEFAULT 'tushare',
  `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`date`, `rate_type`),
  KEY `idx_rate_shibor_date` (`date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `rate_lpr` (
  `date` DATE NOT NULL,
  `1y` DECIMAL(10,6) DEFAULT NULL,
  `5y` DECIMAL(10,6) DEFAULT NULL,
  `raw_json` LONGTEXT DEFAULT NULL,
  `source` VARCHAR(32) NOT NULL DEFAULT 'tushare',
  `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `rate_yc` (
  `date` DATE NOT NULL,
  `ts_code` VARCHAR(16) NOT NULL DEFAULT '1001.CB',
  `curve_type` VARCHAR(8) NOT NULL DEFAULT '0',
  `m1` DECIMAL(10,6) DEFAULT NULL,
  `m3` DECIMAL(10,6) DEFAULT NULL,
  `m6` DECIMAL(10,6) DEFAULT NULL,
  `y1` DECIMAL(10,6) DEFAULT NULL,
  `y2` DECIMAL(10,6) DEFAULT NULL,
  `y3` DECIMAL(10,6) DEFAULT NULL,
  `y5` DECIMAL(10,6) DEFAULT NULL,
  `y7` DECIMAL(10,6) DEFAULT NULL,
  `y10` DECIMAL(10,6) DEFAULT NULL,
  `y20` DECIMAL(10,6) DEFAULT NULL,
  `y30` DECIMAL(10,6) DEFAULT NULL,
  `raw_json` LONGTEXT DEFAULT NULL,
  `source` VARCHAR(32) NOT NULL DEFAULT 'tushare',
  `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`date`),
  KEY `idx_rate_yc_trade_code` (`ts_code`, `date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `fina_dividend` (
  `ts_code` VARCHAR(16) NOT NULL,
  `end_date` DATE NOT NULL,
  `ann_date` DATE NOT NULL,
  `record_date` DATE DEFAULT NULL,
  `ex_date` DATE DEFAULT NULL,
  `imp_ann_date` DATE DEFAULT NULL,
  `pay_date` DATE DEFAULT NULL,
  `div_proc` VARCHAR(32) DEFAULT NULL,
  `cash_div` DECIMAL(24,8) DEFAULT NULL,
  `cash_div_tax` DECIMAL(24,8) DEFAULT NULL,
  `stk_div` DECIMAL(24,8) DEFAULT NULL,
  `div_listdate` DATE DEFAULT NULL,
  `base_share` DECIMAL(24,4) DEFAULT NULL,
  `raw_json` LONGTEXT DEFAULT NULL,
  `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`, `end_date`, `ann_date`),
  KEY `idx_fina_dividend_ann_date` (`ann_date`),
  KEY `idx_fina_dividend_record_date` (`record_date`),
  KEY `idx_fina_dividend_ex_date` (`ex_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `fina_repurchase` (
  `ts_code` VARCHAR(16) NOT NULL,
  `ann_date` DATE NOT NULL,
  `end_date` DATE DEFAULT NULL,
  `exp_date` DATE DEFAULT NULL,
  `proc` VARCHAR(32) DEFAULT NULL,
  `progress` VARCHAR(64) DEFAULT NULL,
  `vol` DECIMAL(24,4) DEFAULT NULL,
  `amount` DECIMAL(24,4) DEFAULT NULL,
  `price` DECIMAL(24,8) DEFAULT NULL,
  `high_limit` DECIMAL(24,8) DEFAULT NULL,
  `low_limit` DECIMAL(24,8) DEFAULT NULL,
  `completion_date` DATE DEFAULT NULL,
  `raw_json` LONGTEXT DEFAULT NULL,
  `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`, `ann_date`),
  KEY `idx_fina_repurchase_ann_date` (`ann_date`),
  KEY `idx_fina_repurchase_end_date` (`end_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `fina_share_float` (
  `ts_code` VARCHAR(16) NOT NULL,
  `float_date` DATE NOT NULL,
  `ann_date` DATE DEFAULT NULL,
  `float_share` DECIMAL(24,4) DEFAULT NULL,
  `float_ratio` DECIMAL(24,8) DEFAULT NULL,
  `holder_name` VARCHAR(255) DEFAULT NULL,
  `share_type` VARCHAR(64) DEFAULT NULL,
  `raw_json` LONGTEXT DEFAULT NULL,
  `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`, `float_date`),
  KEY `idx_fina_share_float_date` (`float_date`),
  KEY `idx_fina_share_float_ann_date` (`ann_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
