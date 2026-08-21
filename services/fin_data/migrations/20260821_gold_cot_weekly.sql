-- COMEX 黄金 CFTC COT 周持仓历史（幂等）
-- 2026-08-21：恢复 gold-context 分位 / 周变所需的周序列

CREATE TABLE IF NOT EXISTS `gold_cot_weekly` (
  `report_date` DATE NOT NULL COMMENT 'CFTC 报告日期 YYYY-MM-DD',
  `noncomm_long` DECIMAL(14,2) NULL,
  `noncomm_short` DECIMAL(14,2) NULL,
  `noncomm_net` DECIMAL(14,2) NULL,
  `open_interest` DECIMAL(14,2) NULL,
  `net_pct_in_window` DECIMAL(6,2) NULL,
  `weekly_net_change` DECIMAL(14,2) NULL,
  `window_samples` INT NULL,
  `source` VARCHAR(64) NOT NULL DEFAULT 'socrata',
  `updated_at` DATETIME NOT NULL,
  PRIMARY KEY (`report_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='COMEX 黄金 CFTC COT 周持仓历史';
