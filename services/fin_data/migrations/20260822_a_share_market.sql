-- A 股市场看板（阶段 1）
-- 2026-08-22：6 端点快照 + 每日宽度 + 宽基估值日线
-- 幂等 CREATE IF NOT EXISTS

CREATE TABLE IF NOT EXISTS `a_share_market_snapshot` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `snap_date` VARCHAR(10) NOT NULL COMMENT '快照日 YYYY-MM-DD（北京时间）',
  `endpoint` VARCHAR(40) NOT NULL COMMENT 'overview/indices/sectors/flows/sentiment/news',
  `payload` JSON NOT NULL COMMENT '该端点完整聚合 JSON',
  `fetched_at` DATETIME NOT NULL COMMENT '写入时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_snap_date_endpoint` (`snap_date`, `endpoint`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='A股市场看板预聚合快照';

CREATE TABLE IF NOT EXISTS `a_share_breadth_daily` (
  `trade_date` VARCHAR(10) NOT NULL COMMENT '交易日 YYYY-MM-DD',
  `up_count` INT NULL COMMENT '上涨家数',
  `down_count` INT NULL COMMENT '下跌家数',
  `flat_count` INT NULL COMMENT '平盘家数',
  `limit_up` INT NULL COMMENT '涨停家数',
  `limit_down` INT NULL COMMENT '跌停家数',
  `amount_total` DECIMAL(16,4) NULL COMMENT '两市成交额（亿元）',
  `breadth20` DECIMAL(6,4) NULL COMMENT '收盘价站上20日均线比例 0-1',
  `new_high20` INT NULL COMMENT '20日新高家数（含当日）',
  `new_low20` INT NULL COMMENT '20日新低家数（含当日）',
  `new_high60` INT NULL COMMENT '60日新高家数',
  `new_low60` INT NULL COMMENT '60日新低家数',
  `new_high250` INT NULL COMMENT '250日新高家数',
  `new_low250` INT NULL COMMENT '250日新低家数',
  `updated_at` DATETIME NOT NULL COMMENT '最近写入时间',
  PRIMARY KEY (`trade_date`),
  UNIQUE KEY `uk_trade_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='A股每日宽度/涨跌家数/成交额/新高新低';

CREATE TABLE IF NOT EXISTS `index_valuation_daily` (
  `ts_code` VARCHAR(12) NOT NULL COMMENT '指数代码 000300.SH',
  `trade_date` VARCHAR(10) NOT NULL COMMENT '交易日 YYYY-MM-DD',
  `pe` DECIMAL(12,4) NULL COMMENT '市盈率',
  `pe_ttm` DECIMAL(12,4) NULL COMMENT '市盈率TTM',
  `pb` DECIMAL(12,4) NULL COMMENT '市净率',
  `total_mv` DECIMAL(20,4) NULL COMMENT '总市值（万元，tushare 原口径）',
  `turnover_rate` DECIMAL(10,4) NULL COMMENT '换手率%',
  `updated_at` DATETIME NOT NULL COMMENT '最近写入时间',
  PRIMARY KEY (`ts_code`, `trade_date`),
  UNIQUE KEY `uk_ts_code_trade_date` (`ts_code`, `trade_date`),
  KEY `idx_trade_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='8宽基指数估值日线（近3年，供分位）';
