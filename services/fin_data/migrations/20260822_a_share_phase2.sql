-- A 股市场看板（阶段 2）
-- 2026-08-22：a_share_breadth_daily 增加破净 / 低价股统计列
-- 可重复 apply：先查 information_schema，缺列再 ALTER

-- pb_below1
SET @db := DATABASE();
SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'a_share_breadth_daily' AND COLUMN_NAME = 'pb_below1'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `a_share_breadth_daily` ADD COLUMN `pb_below1` INT NULL COMMENT ''破净家数 PB<1'' AFTER `new_low250`',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- low_price3
SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'a_share_breadth_daily' AND COLUMN_NAME = 'low_price3'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `a_share_breadth_daily` ADD COLUMN `low_price3` INT NULL COMMENT ''收盘价<3元家数'' AFTER `pb_below1`',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- low_price5
SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'a_share_breadth_daily' AND COLUMN_NAME = 'low_price5'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `a_share_breadth_daily` ADD COLUMN `low_price5` INT NULL COMMENT ''收盘价<5元家数'' AFTER `low_price3`',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;
