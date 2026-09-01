-- 2026-09-01：南向资金、大宗交易、利率本地镜像。
--
-- 约束：本文件只提供 DDL，不在服务启动或测试中自动执行。
-- 执行前先在目标库核对：
--   SHOW COLUMNS FROM flow_hsgt_flow;
--   SHOW COLUMNS FROM flow_block_trade;
-- 两张 flow 表是 phase2 创建的空表，下面的 ALTER 按当前空表结构补齐缺列，
-- 并替换无法容纳明细行的旧唯一键。若 SHOW COLUMNS 显示已有某列，请从 ALTER
-- 中删去对应 ADD COLUMN 后再执行。

-- ------------------------------------------------------------------------
-- 1. flow_hsgt_flow：ggt_daily 汇总 + ggt_top10 明细
-- ------------------------------------------------------------------------

ALTER TABLE `flow_hsgt_flow`
  ADD COLUMN `record_type` VARCHAR(16) NOT NULL DEFAULT 'daily'
    COMMENT 'daily=每日汇总，top10=十大成交股',
  ADD COLUMN `type` VARCHAR(32) NOT NULL DEFAULT 'southbound'
    COMMENT '南向资金类型',
  ADD COLUMN `code` VARCHAR(32) NOT NULL DEFAULT ''
    COMMENT 'ggt_top10.ts_code；daily 为空',
  ADD COLUMN `name` VARCHAR(128) DEFAULT NULL,
  ADD COLUMN `close` DOUBLE DEFAULT NULL,
  ADD COLUMN `close_pct` DOUBLE DEFAULT NULL,
  ADD COLUMN `amount` DOUBLE DEFAULT NULL,
  ADD COLUMN `net_amount` DOUBLE DEFAULT NULL,
  ADD COLUMN `buy_amount` DOUBLE DEFAULT NULL,
  ADD COLUMN `sell_amount` DOUBLE DEFAULT NULL,
  ADD COLUMN `volume` DOUBLE DEFAULT NULL,
  ADD COLUMN `net_volume` DOUBLE DEFAULT NULL,
  ADD COLUMN `buy_volume` DOUBLE DEFAULT NULL,
  ADD COLUMN `sell_volume` DOUBLE DEFAULT NULL,
  ADD COLUMN `market_type` VARCHAR(8) NOT NULL DEFAULT ''
    COMMENT '2 沪港通，4 深港通；daily 为空',
  ADD COLUMN `rank` INT DEFAULT NULL,
  ADD COLUMN `sh_amount` DOUBLE DEFAULT NULL,
  ADD COLUMN `sh_net_amount` DOUBLE DEFAULT NULL,
  ADD COLUMN `sh_buy` DOUBLE DEFAULT NULL,
  ADD COLUMN `sh_sell` DOUBLE DEFAULT NULL,
  ADD COLUMN `sz_amount` DOUBLE DEFAULT NULL,
  ADD COLUMN `sz_net_amount` DOUBLE DEFAULT NULL,
  ADD COLUMN `sz_buy` DOUBLE DEFAULT NULL,
  ADD COLUMN `sz_sell` DOUBLE DEFAULT NULL,
  ADD COLUMN `raw_json` LONGTEXT DEFAULT NULL,
  ADD COLUMN `source` VARCHAR(32) NOT NULL DEFAULT 'tushare',
  ADD COLUMN `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  DROP INDEX `uk_hsgt_mkt_date_dir`,
  ADD UNIQUE KEY `uk_hsgt_flow_key`
    (`record_type`, `trade_date`, `type`, `code`, `market_type`),
  ADD KEY `idx_hsgt_flow_trade_date` (`trade_date`),
  ADD KEY `idx_hsgt_flow_code_date` (`code`, `trade_date`);

-- ------------------------------------------------------------------------
-- 2. flow_block_trade：Tushare block_trade 明细
-- ------------------------------------------------------------------------

ALTER TABLE `flow_block_trade`
  MODIFY COLUMN `instrument_id` BIGINT NULL,
  ADD COLUMN `ts_code` VARCHAR(16) NOT NULL DEFAULT ''
    COMMENT 'Tushare 股票代码',
  ADD COLUMN `name` VARCHAR(128) DEFAULT NULL,
  ADD COLUMN `buy_rate` DOUBLE DEFAULT NULL,
  ADD COLUMN `sell_rate` DOUBLE DEFAULT NULL,
  ADD COLUMN `buyer` VARCHAR(128) DEFAULT NULL,
  ADD COLUMN `seller` VARCHAR(128) DEFAULT NULL,
  ADD COLUMN `pre_close` DOUBLE DEFAULT NULL,
  ADD COLUMN `pct_change` DOUBLE DEFAULT NULL,
  ADD COLUMN `raw_json` LONGTEXT DEFAULT NULL,
  ADD COLUMN `source` VARCHAR(32) NOT NULL DEFAULT 'tushare',
  ADD COLUMN `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  DROP INDEX `uk_block_trade`,
  ADD UNIQUE KEY `uk_block_trade_ts_code`
    (`ts_code`, `trade_date`, `seq`),
  ADD KEY `idx_block_trade_trade_date` (`trade_date`),
  ADD KEY `idx_block_trade_ts_code_date` (`ts_code`, `trade_date`);

-- ------------------------------------------------------------------------
-- 3. rate_shibor：Shibor 宽表
-- ------------------------------------------------------------------------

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

-- ------------------------------------------------------------------------
-- 4. rate_lpr：LPR 宽表
-- ------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS `rate_lpr` (
  `date` DATE NOT NULL,
  `1y` DECIMAL(10,6) DEFAULT NULL,
  `5y` DECIMAL(10,6) DEFAULT NULL,
  `raw_json` LONGTEXT DEFAULT NULL,
  `source` VARCHAR(32) NOT NULL DEFAULT 'tushare',
  `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ------------------------------------------------------------------------
-- 5. rate_yc：yc_cb 国债收益率曲线宽表
--    date 为主键；当前镜像口径固定为 ts_code=1001.CB、curve_type=0。
--    路由仍支持传入这两个过滤条件，非镜像口径会回退 Tushare。
-- ------------------------------------------------------------------------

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
