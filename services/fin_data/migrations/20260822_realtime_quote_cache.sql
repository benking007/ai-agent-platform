-- 实时行情 DB 缓存（Yahoo / 腾讯成功后落库，失败时兜底）
-- 2026-08-22：贵金属相关 ETF / 现价三级降级（yahoo → tencent → db_cache）
-- 幂等：CREATE TABLE IF NOT EXISTS

CREATE TABLE IF NOT EXISTS `realtime_quote_cache` (
  `symbol` VARCHAR(24) NOT NULL COMMENT '如 GDX/GDXJ/SIL/SILJ/GLD/SLV',
  `price` DECIMAL(12,4) NULL,
  `change_pct` DECIMAL(8,4) NULL,
  `currency` VARCHAR(8) NOT NULL DEFAULT 'USD',
  `source` VARCHAR(32) DEFAULT NULL COMMENT 'yahoo/tencent/gold_snapshot',
  `fetched_at` DATETIME NOT NULL,
  `note` VARCHAR(128) NOT NULL DEFAULT '',
  PRIMARY KEY (`symbol`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='实时行情三级降级缓存';
