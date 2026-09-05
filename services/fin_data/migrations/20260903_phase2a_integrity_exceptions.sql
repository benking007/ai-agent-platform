-- Phase 2a: structured, expiring daily-key integrity exceptions.
-- Additive and idempotent. It does not mutate core instrument master data.

CREATE TABLE IF NOT EXISTS `ops_sync_integrity_exceptions` (
  `dataset` VARCHAR(64) NOT NULL,
  `market` VARCHAR(16) NOT NULL,
  `instrument_id` BIGINT NOT NULL,
  `symbol` VARCHAR(32) NOT NULL,
  `valid_from` DATE NOT NULL,
  `valid_to` DATE DEFAULT NULL,
  `reason_code` VARCHAR(64) NOT NULL,
  `evidence_source` VARCHAR(64) NOT NULL,
  `evidence_ref` VARCHAR(255) DEFAULT NULL,
  `note` VARCHAR(500) DEFAULT NULL,
  `active` TINYINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
    ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (`dataset`, `instrument_id`, `valid_from`),
  KEY `ix_sync_integrity_exception_lookup`
    (`dataset`, `market`, `active`, `valid_from`, `valid_to`),
  KEY `ix_sync_integrity_exception_symbol` (`symbol`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Auditable, time-bounded exclusions from daily expected-key integrity';

INSERT INTO `ops_sync_integrity_exceptions`
  (`dataset`,`market`,`instrument_id`,`symbol`,`valid_from`,`valid_to`,
   `reason_code`,`evidence_source`,`evidence_ref`,`note`,`active`)
SELECT
  d.dataset,
  'A',
  i.id,
  seed.symbol,
  seed.valid_from,
  seed.valid_to,
  seed.reason_code,
  seed.evidence_source,
  seed.evidence_ref,
  seed.note,
  1
FROM (
  SELECT 'a_daily' AS dataset
  UNION ALL SELECT 'a_daily_basic'
) d
CROSS JOIN (
  SELECT '000004.SZ' AS symbol, DATE('2026-07-15') AS valid_from,
         DATE('2026-09-30') AS valid_to,
         'UPSTREAM_DELISTED_CORE_STALE' AS reason_code,
         'TUSHARE_STOCK_BASIC' AS evidence_source,
         'list_status=D;delist_date=20260714' AS evidence_ref,
         'core list_status=L and delist_date=NULL; expire for master-data repair' AS note
  UNION ALL SELECT '000638.SZ','2026-06-04','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260603',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '002808.SZ','2026-07-15','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260714',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '002898.SZ','2026-07-18','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260717',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '300029.SZ','2026-07-11','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260710',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '600193.SH','2026-07-07','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260706',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '600421.SH','2026-06-27','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260626',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '600599.SH','2026-06-27','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260626',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '600608.SH','2026-07-04','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260703',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '600636.SH','2026-06-30','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260629',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '600696.SH','2026-06-30','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260629',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '605081.SH','2026-07-04','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260703',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '688287.SH','2026-06-11','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260610',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '920305.BJ','2026-07-31','2026-09-30',
         'UPSTREAM_DELISTED_CORE_STALE','TUSHARE_STOCK_BASIC',
         'list_status=D;delist_date=20260730',
         'core list_status=L and delist_date=NULL; expire for master-data repair'
  UNION ALL SELECT '002731.SZ','2026-09-03','2026-09-03',
         'UPSTREAM_SUSPENDED','TUSHARE_SUSPEND_D',
         'trade_date=20260903;suspend_type=S','full-day suspension'
  UNION ALL SELECT '002870.SZ','2026-09-03','2026-09-03',
         'UPSTREAM_SUSPENDED','TUSHARE_SUSPEND_D',
         'trade_date=20260903;suspend_type=S','full-day suspension'
  UNION ALL SELECT '301139.SZ','2026-09-03','2026-09-03',
         'UPSTREAM_SUSPENDED','TUSHARE_SUSPEND_D',
         'trade_date=20260903;suspend_type=S','full-day suspension'
  UNION ALL SELECT '301266.SZ','2026-09-03','2026-09-03',
         'UPSTREAM_SUSPENDED','TUSHARE_SUSPEND_D',
         'trade_date=20260903;suspend_type=S','full-day suspension'
  UNION ALL SELECT '600929.SH','2026-09-03','2026-09-03',
         'UPSTREAM_SUSPENDED','TUSHARE_SUSPEND_D',
         'trade_date=20260903;suspend_type=S','full-day suspension'
  UNION ALL SELECT '688432.SH','2026-09-03','2026-09-03',
         'UPSTREAM_SUSPENDED','TUSHARE_SUSPEND_D',
         'trade_date=20260903;suspend_type=S','full-day suspension'
) seed
JOIN `core_instruments` i ON i.symbol=seed.symbol
WHERE 1=1
ON DUPLICATE KEY UPDATE
  `market`=VALUES(`market`),
  `symbol`=VALUES(`symbol`),
  `valid_to`=VALUES(`valid_to`),
  `reason_code`=VALUES(`reason_code`),
  `evidence_source`=VALUES(`evidence_source`),
  `evidence_ref`=VALUES(`evidence_ref`),
  `note`=VALUES(`note`),
  `active`=VALUES(`active`);
