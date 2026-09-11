-- 黄金六因子日频长表（幂等）
-- 2026-09-11：研究口径产品化到 fin-data，供 myfund 查询

CREATE TABLE IF NOT EXISTS `gold_factor_daily` (
  `date` DATE NOT NULL COMMENT '因子交易日',
  `factor_key` VARCHAR(32) NOT NULL COMMENT '因子键',
  `value` DOUBLE NULL COMMENT '原始读数',
  `percentile` DOUBLE NULL COMMENT '250日滚动分位 0-100；无则 NULL',
  `state` VARCHAR(32) NOT NULL COMMENT '状态标签',
  `note` TEXT COMMENT '一句话中文解读，含关键数字',
  `updated_at` DATETIME NOT NULL COMMENT '写入时间（北京）',
  PRIMARY KEY (`date`, `factor_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='黄金六因子日频长表';
