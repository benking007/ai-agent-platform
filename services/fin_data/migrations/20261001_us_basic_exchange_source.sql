-- us_basic 记录 venue 来自哪一次查询。可重复执行。
-- 不改 core_instruments，不 DELETE。
-- exchange 仍只在上游或 us_daily_adj 入参给出时有值。本列解释那个值，不补默认 NASDAQ。

SET @db := DATABASE();
SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'us_basic' AND COLUMN_NAME = 'exchange_source'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `us_basic` ADD COLUMN `exchange_source` VARCHAR(24) NULL COMMENT ''us_basic 或 us_daily_adj'' AFTER `exchange`',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;
