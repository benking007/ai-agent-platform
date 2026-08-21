-- 债券曲线历史 + ETF 日线（幂等 CREATE IF NOT EXISTS）
-- 2026-08-21：bond-curve / bond-spreads / 资金面迷你图读库；美债可回填，中债仅每日积累

CREATE TABLE IF NOT EXISTS `bond_curve_daily` (
  `trade_date` DATE NOT NULL COMMENT '曲线日期',
  `cn_1y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债即期 1Y %',
  `cn_2y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债即期 2Y %',
  `cn_5y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债即期 5Y %',
  `cn_10y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债即期 10Y %',
  `cn_30y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债即期 30Y %',
  `us_m1` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 1M %',
  `us_m3` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 3M %',
  `us_m6` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 6M %',
  `us_y1` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 1Y %',
  `us_y2` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 2Y %',
  `us_y3` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 3Y %',
  `us_y5` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 5Y %',
  `us_y7` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 7Y %',
  `us_y10` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 10Y %',
  `us_y20` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 20Y %',
  `us_y30` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 30Y %',
  `us_tips_10y` DECIMAL(6,4) DEFAULT NULL COMMENT '美 10Y TIPS %',
  `collected_at` DATETIME NOT NULL,
  `source` VARCHAR(64) NOT NULL DEFAULT '',
  PRIMARY KEY (`trade_date`),
  KEY `idx_curve_trade_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='债券收益率曲线历史（中债即期+美债全期限+TIPS）';

CREATE TABLE IF NOT EXISTS `bond_etf_daily` (
  `trade_date` DATE NOT NULL COMMENT '交易日',
  `symbol` VARCHAR(16) NOT NULL COMMENT 'TLT/IEF/SHY/HYG/LQD',
  `close` DECIMAL(10,4) DEFAULT NULL COMMENT '收盘价',
  `change_pct` DECIMAL(8,4) DEFAULT NULL COMMENT '涨跌幅 %',
  PRIMARY KEY (`trade_date`, `symbol`),
  KEY `idx_etf_symbol_date` (`symbol`, `trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='债券 ETF 日线（TLT/IEF/SHY/HYG/LQD）';
