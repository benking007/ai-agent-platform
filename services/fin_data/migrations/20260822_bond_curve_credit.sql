-- 信用债曲线长表 + 宏观日表 + 中债 cn_* 口径注释（到期）
-- 2026-08-22：幂等 CREATE IF NOT EXISTS；ALTER MODIFY 只改 COMMENT，不动类型

CREATE TABLE IF NOT EXISTS `bond_curve_credit` (
  `trade_date` DATE NOT NULL,
  `curve_type` VARCHAR(16) NOT NULL COMMENT 'mtn_aaa/mtn_aaplus/mtn_aa/chengtou_aaa/cdb',
  `term` DECIMAL(4,2) NOT NULL COMMENT '期限年',
  `yield_val` DECIMAL(6,4) NOT NULL,
  `source` VARCHAR(32) DEFAULT '中债官网-到期',
  `collected_at` DATETIME NOT NULL,
  PRIMARY KEY (`trade_date`, `curve_type`, `term`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='信用债全期限曲线历史（长表）';

CREATE TABLE IF NOT EXISTS `bond_macro_daily` (
  `trade_date` DATE NOT NULL,
  `indicator` VARCHAR(32) NOT NULL COMMENT 'cpi/ppi/iavg/retail/fai/m1/loan',
  `value` DECIMAL(12,4) NULL,
  `unit` VARCHAR(8) DEFAULT '',
  `source` VARCHAR(32) DEFAULT '问财',
  `collected_at` DATETIME NOT NULL,
  PRIMARY KEY (`trade_date`, `indicator`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='债券宏观日表（问财成功值落库，读库优先）';

ALTER TABLE `bond_daily_snapshot`
  MODIFY COLUMN `cn_1y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债到期 1Y %',
  MODIFY COLUMN `cn_2y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债到期 2Y %',
  MODIFY COLUMN `cn_5y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债到期 5Y %',
  MODIFY COLUMN `cn_10y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债到期 10Y %',
  MODIFY COLUMN `cn_30y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债到期 30Y %';

ALTER TABLE `bond_curve_daily`
  MODIFY COLUMN `cn_1y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债到期 1Y %',
  MODIFY COLUMN `cn_2y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债到期 2Y %',
  MODIFY COLUMN `cn_5y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债到期 5Y %',
  MODIFY COLUMN `cn_10y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债到期 10Y %',
  MODIFY COLUMN `cn_30y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债到期 30Y %';

ALTER TABLE `bond_daily_snapshot` COMMENT='债券每日快照（中债到期/美债/资金/期货/DXY；cn_* 仅历史兼容）';
ALTER TABLE `bond_curve_daily` COMMENT='债券收益率曲线历史（中债到期+美债全期限+TIPS）';
