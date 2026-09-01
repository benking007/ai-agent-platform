-- ETF / 港股基础数据本地镜像（幂等建表脚本；由部署流程执行）

CREATE TABLE IF NOT EXISTS `etf_basic` (
  `ts_code` VARCHAR(32) NOT NULL,
  `name` VARCHAR(255) NULL,
  `track_index` VARCHAR(64) NULL,
  `fund_type` VARCHAR(64) NULL,
  `list_date` VARCHAR(8) NULL,
  `delist_date` VARCHAR(8) NULL,
  `unit` DOUBLE NULL,
  `status` VARCHAR(8) NULL,
  `cached_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='ETF 基础信息本地镜像';

CREATE TABLE IF NOT EXISTS `etf_daily` (
  `ts_code` VARCHAR(32) NOT NULL,
  `trade_date` VARCHAR(8) NOT NULL,
  `open` DOUBLE NULL,
  `high` DOUBLE NULL,
  `low` DOUBLE NULL,
  `close` DOUBLE NULL,
  `pre_close` DOUBLE NULL,
  `change` DOUBLE NULL,
  `pct_chg` DOUBLE NULL,
  `vol` DOUBLE NULL,
  `amount` DOUBLE NULL,
  `cached_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`, `trade_date`),
  KEY `idx_etf_daily_trade_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='ETF 日线行情本地镜像';

CREATE TABLE IF NOT EXISTS `hk_basic` (
  `ts_code` VARCHAR(32) NOT NULL,
  `name` VARCHAR(255) NULL,
  `enname` VARCHAR(255) NULL,
  `list_date` VARCHAR(8) NULL,
  `delist_date` VARCHAR(8) NULL,
  `list_status` VARCHAR(8) NULL,
  `list_board` VARCHAR(32) NULL,
  `market` VARCHAR(32) NULL,
  `cached_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`),
  KEY `idx_hk_basic_list_date` (`list_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='港股基础信息本地镜像';
