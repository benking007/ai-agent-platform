-- 贵金属每日快照 + ETF 持仓逐日历史（幂等）
-- 2026-08-21：采集与查询解耦，外部抓取持久化到 fin-data

CREATE TABLE IF NOT EXISTS `gold_pm_daily_snapshot` (
  `trade_date` DATE NOT NULL COMMENT '数据日期（GLD/仓单等自身日期，非采集日）',
  `gld_tons` DECIMAL(12,2) DEFAULT NULL,
  `gld_tons_chg` DECIMAL(10,2) DEFAULT NULL,
  `slv_tons` DECIMAL(12,2) DEFAULT NULL,
  `slv_tons_chg` DECIMAL(10,2) DEFAULT NULL,
  `dxy` DECIMAL(8,3) DEFAULT NULL,
  `dxy_pct_chg` DECIMAL(8,3) DEFAULT NULL,
  `au_wh_kg` DECIMAL(14,2) DEFAULT NULL,
  `au_wh_chg_kg` DECIMAL(12,2) DEFAULT NULL,
  `ag_wh_kg` DECIMAL(14,2) DEFAULT NULL,
  `ag_wh_chg_kg` DECIMAL(12,2) DEFAULT NULL,
  `cftc_gold_net` DECIMAL(14,2) DEFAULT NULL,
  `cftc_as_of` DATE DEFAULT NULL,
  `collected_at` DATETIME NOT NULL,
  `source` VARCHAR(64) NOT NULL DEFAULT '',
  PRIMARY KEY (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='贵金属每日快照（GLD/SLV/DXY/仓单/CFTC）';

CREATE TABLE IF NOT EXISTS `gold_etf_holdings_history` (
  `trade_date` DATE NOT NULL,
  `product` VARCHAR(8) NOT NULL COMMENT 'GLD / SLV',
  `tons` DECIMAL(12,2) NOT NULL,
  `change_tons` DECIMAL(10,2) DEFAULT NULL,
  `ounces` DECIMAL(20,2) DEFAULT NULL,
  `nav_usd` DECIMAL(20,2) DEFAULT NULL,
  `source` VARCHAR(64) NOT NULL,
  PRIMARY KEY (`trade_date`, `product`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='黄金/白银 ETF 持仓逐日历史';
