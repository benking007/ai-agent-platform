-- 旧 phase1 库补上生产已有的可空列，使空库 / 落后 warehouse 与 canonical sink 一致。
-- 2026-10-01 生产 market_daily_kline、market_daily_basic、market_adj_factor 已经有这些列。
-- 按列幂等：列已存在则跳过。不要把它当成今晚对生产的变更窗口，也不要假设生产还缺列。
-- 只 ADD 可空列。不回填历史 source，不 DROP，不改唯一键。
-- 列清单对齐 sync/canonical_sink.py 的 _LINEAGE_COLUMNS 与 _DAILY_BASIC_COLUMNS。

SET @db := DATABASE();

-- market_daily_kline lineage
SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_kline' AND COLUMN_NAME = 'source'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_kline` ADD COLUMN `source` VARCHAR(32) DEFAULT NULL COMMENT ''写入来源，如 tushare'' AFTER `cached_at`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_kline' AND COLUMN_NAME = 'fetched_at'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_kline` ADD COLUMN `fetched_at` DATETIME(6) DEFAULT NULL COMMENT ''抓取时间'' AFTER `source`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_kline' AND COLUMN_NAME = 'ingest_run_id'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_kline` ADD COLUMN `ingest_run_id` CHAR(36) DEFAULT NULL COMMENT ''本次写入 run id'' AFTER `fetched_at`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_kline' AND COLUMN_NAME = 'raw_hash'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_kline` ADD COLUMN `raw_hash` VARBINARY(32) DEFAULT NULL COMMENT ''行内容 sha256（canonical sink digest）'' AFTER `ingest_run_id`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_kline' AND COLUMN_NAME = 'quality_status'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_kline` ADD COLUMN `quality_status` VARCHAR(32) DEFAULT NULL COMMENT ''质量状态，如 UNVERIFIED'' AFTER `raw_hash`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- market_daily_basic 业务列（sink 已写、旧 phase1 没有）
SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = 'close'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_basic` ADD COLUMN `close` DOUBLE DEFAULT NULL AFTER `trade_date`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = 'ps_ttm'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_basic` ADD COLUMN `ps_ttm` DOUBLE DEFAULT NULL AFTER `ps`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = 'dv_ttm'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_basic` ADD COLUMN `dv_ttm` DOUBLE DEFAULT NULL AFTER `dv_ratio`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = 'total_share'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_basic` ADD COLUMN `total_share` DOUBLE DEFAULT NULL AFTER `dv_ttm`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = 'float_share'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_basic` ADD COLUMN `float_share` DOUBLE DEFAULT NULL AFTER `total_share`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = 'free_share'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_basic` ADD COLUMN `free_share` DOUBLE DEFAULT NULL AFTER `float_share`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = 'turnover_rate_f'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_basic` ADD COLUMN `turnover_rate_f` DOUBLE DEFAULT NULL AFTER `turnover_rate`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- market_daily_basic lineage
SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = 'source'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_basic` ADD COLUMN `source` VARCHAR(32) DEFAULT NULL COMMENT ''写入来源，如 tushare'' AFTER `volume_ratio`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = 'fetched_at'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_basic` ADD COLUMN `fetched_at` DATETIME(6) DEFAULT NULL COMMENT ''抓取时间'' AFTER `source`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = 'ingest_run_id'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_basic` ADD COLUMN `ingest_run_id` CHAR(36) DEFAULT NULL COMMENT ''本次写入 run id'' AFTER `fetched_at`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = 'raw_hash'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_basic` ADD COLUMN `raw_hash` VARBINARY(32) DEFAULT NULL COMMENT ''行内容 sha256（canonical sink digest）'' AFTER `ingest_run_id`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = 'quality_status'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_daily_basic` ADD COLUMN `quality_status` VARCHAR(32) DEFAULT NULL COMMENT ''质量状态，如 UNVERIFIED'' AFTER `raw_hash`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- market_adj_factor lineage
SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_adj_factor' AND COLUMN_NAME = 'source'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_adj_factor` ADD COLUMN `source` VARCHAR(32) DEFAULT NULL COMMENT ''写入来源，如 tushare'' AFTER `adj_factor`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_adj_factor' AND COLUMN_NAME = 'fetched_at'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_adj_factor` ADD COLUMN `fetched_at` DATETIME(6) DEFAULT NULL COMMENT ''抓取时间'' AFTER `source`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_adj_factor' AND COLUMN_NAME = 'ingest_run_id'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_adj_factor` ADD COLUMN `ingest_run_id` CHAR(36) DEFAULT NULL COMMENT ''本次写入 run id'' AFTER `fetched_at`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_adj_factor' AND COLUMN_NAME = 'raw_hash'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_adj_factor` ADD COLUMN `raw_hash` VARBINARY(32) DEFAULT NULL COMMENT ''行内容 sha256（canonical sink digest）'' AFTER `ingest_run_id`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'market_adj_factor' AND COLUMN_NAME = 'quality_status'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `market_adj_factor` ADD COLUMN `quality_status` VARCHAR(32) DEFAULT NULL COMMENT ''质量状态，如 UNVERIFIED'' AFTER `raw_hash`',
  'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;
