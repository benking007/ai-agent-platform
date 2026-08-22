-- 基金市场看板预聚合快照（幂等 CREATE IF NOT EXISTS）
-- 2026-08-22：冷启动读库优先；5 端点各一行，键 = (snap_date, endpoint)
-- UNIQUE(snap_date, endpoint) —— snap_date 单独唯一无法存 5 个 endpoint

CREATE TABLE IF NOT EXISTS `fund_market_snapshot` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `snap_date` DATE NOT NULL COMMENT '快照日（北京时间）',
  `endpoint` VARCHAR(32) NOT NULL COMMENT 'overview/types/performance/etf/flows',
  `payload` JSON NOT NULL COMMENT '该端点完整聚合 JSON',
  `fetched_at` DATETIME NOT NULL COMMENT '写入时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_snap_date_endpoint` (`snap_date`, `endpoint`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='基金市场看板预聚合快照';
