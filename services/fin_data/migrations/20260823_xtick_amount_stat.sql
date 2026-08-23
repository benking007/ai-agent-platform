-- XTick 成交统计（幂等）
-- 2026-08-23：/doc/order/amount 全市场成交额/涨跌家数，单日单行
-- 独立小表，不复用 a_share_breadth_daily（已有自己的采集链路）

CREATE TABLE IF NOT EXISTS `market_amount_stat` (
  `trade_date` DATE NOT NULL COMMENT '交易日',
  `szcje` DOUBLE NULL COMMENT '深市成交额（元）',
  `shcje` DOUBLE NULL COMMENT '沪市成交额（元）',
  `bjcje` DOUBLE NULL COMMENT '北证成交额（元）',
  `hscje` DOUBLE NULL COMMENT '沪深合计成交额（元）',
  `hsjcje` DOUBLE NULL COMMENT '沪深京合计成交额（元）',
  `cybcje` DOUBLE NULL COMMENT '创业板成交额（元）',
  `kcbcje` DOUBLE NULL COMMENT '科创板成交额（元）',
  `up` INT NULL COMMENT '上涨家数',
  `down` INT NULL COMMENT '下跌家数',
  `fair` INT NULL COMMENT '平盘家数',
  `source` VARCHAR(20) NOT NULL DEFAULT 'xtick' COMMENT '来源',
  `cached_at` DATETIME NOT NULL,
  PRIMARY KEY (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='全市场成交额统计（XTick 补充源）';
