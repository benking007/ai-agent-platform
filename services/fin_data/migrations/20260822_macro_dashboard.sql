-- 宏观分析看板阶段 1：中美月度宏观长表（幂等 CREATE IF NOT EXISTS）
-- 2026-08-22：FRED / tushare / 问财汇聚；PK(indicator, obs_date)；修订覆盖 value 并保留 reported_at

CREATE TABLE IF NOT EXISTS `us_macro_monthly` (
  `indicator` VARCHAR(32) NOT NULL COMMENT 'gdp_qoq_ann/gdp_yoy/cpi_yoy/...',
  `obs_date` DATE NOT NULL COMMENT '观察期（月度取月初/月末；季度取季初）',
  `value` DECIMAL(14,4) DEFAULT NULL,
  `unit` VARCHAR(8) DEFAULT '' COMMENT '%/千人/百万美元/指数',
  `source` VARCHAR(32) NOT NULL DEFAULT 'FRED',
  `revision` VARCHAR(16) DEFAULT '初值' COMMENT '初值/修正值',
  `reported_at` DATETIME DEFAULT NULL COMMENT '首次收录时间；修订时更新',
  `collected_at` DATETIME NOT NULL,
  PRIMARY KEY (`indicator`, `obs_date`),
  KEY `idx_indicator_date` (`indicator`, `obs_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='美国宏观月度（FRED，修订覆盖）';

CREATE TABLE IF NOT EXISTS `cn_macro_monthly` (
  `indicator` VARCHAR(32) NOT NULL COMMENT 'gdp_yoy/iavg_yoy/cpi_yoy/m2_yoy/...',
  `obs_date` DATE NOT NULL COMMENT '观察期（月度 YYYY-MM-01；季度季初）',
  `value` DECIMAL(14,4) DEFAULT NULL,
  `unit` VARCHAR(8) DEFAULT '',
  `source` VARCHAR(32) DEFAULT 'tushare' COMMENT 'tushare/问财/统计局',
  `revision` VARCHAR(16) DEFAULT '初值' COMMENT '初值/修正值',
  `reported_at` DATETIME DEFAULT NULL COMMENT '首次收录时间；修订时更新',
  `collected_at` DATETIME NOT NULL,
  PRIMARY KEY (`indicator`, `obs_date`),
  KEY `idx_indicator_date` (`indicator`, `obs_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='中国宏观月度（tushare+问财汇聚）';
