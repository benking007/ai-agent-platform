-- 产品档案结构治理（增量，可重复执行）
-- 范围：core_instruments 增加粗类型 / 治理标记 / 板块列，并给尚未分类的行打标。
-- 不做：美股重建、港股 ETF/指数入库、删除任何行、改 exchange 存量值。
--
-- 权威键保持 UNIQUE(symbol)、UNIQUE(code, market)。
-- instrument_type 允许值：equity / etf / index / other。NULL = 未分类。
-- 列默认必须是 NULL，不能是 'other'：读路径 COALESCE(instrument_type, asset_type)
-- 会让非空默认值盖住已有细类，选股宇宙会把股票滤掉。
-- governance_flag：active / unclassified / quarantine。隔离只打标，不删除。
--
-- 卫星表决定（本轮不折叠进主表）：
-- * etf_basic 继续做 ETF 属性卫星（track_index / fund_type / unit / status）。
--   现状是 A 股 ETF。主表只记 instrument_type='etf'，用 symbol 对齐 ts_code。
-- * index_basic 仍是 Tushare 在线接口，本地没有指数档案表。指数属性不进主表。
--   申万指数已经在 core_instruments（market='SI'，is_index=1）。
-- * list_board 主表可空。能从 hk_basic 对齐的才回填；对不齐留空。
-- * exchange 规范码见注释。本脚本不 UPDATE exchange。
--   美股旧写入默认 NASDAQ（exchange_for_market）不是权威值，留给后续重建。

SET @db := DATABASE();

-- asset_type（细类；生产代码已读，仓库 DDL 此前未落列）
SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'core_instruments' AND COLUMN_NAME = 'asset_type'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `core_instruments` ADD COLUMN `asset_type` VARCHAR(16) NULL COMMENT ''细类 EQUITY/ETF/LOF/REIT/SW_INDEX'' AFTER `is_index`',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- instrument_type（粗类型）
SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'core_instruments' AND COLUMN_NAME = 'instrument_type'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `core_instruments` ADD COLUMN `instrument_type` VARCHAR(16) NULL COMMENT ''equity/etf/index/other；NULL=未分类'' AFTER `asset_type`',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- governance_flag
SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'core_instruments' AND COLUMN_NAME = 'governance_flag'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `core_instruments` ADD COLUMN `governance_flag` VARCHAR(16) NOT NULL DEFAULT ''active'' COMMENT ''active/unclassified/quarantine'' AFTER `instrument_type`',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- list_board（可空；不从代码前缀臆造板块）
SET @exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'core_instruments' AND COLUMN_NAME = 'list_board'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `core_instruments` ADD COLUMN `list_board` VARCHAR(32) NULL COMMENT ''上市板块，卫星表对不齐则留空'' AFTER `governance_flag`',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.STATISTICS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'core_instruments' AND INDEX_NAME = 'idx_instruments_market_type'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `core_instruments` ADD INDEX `idx_instruments_market_type` (`market`, `instrument_type`)',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

SET @exists := (
  SELECT COUNT(*) FROM information_schema.STATISTICS
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'core_instruments' AND INDEX_NAME = 'idx_instruments_governance'
);
SET @sql := IF(
  @exists = 0,
  'ALTER TABLE `core_instruments` ADD INDEX `idx_instruments_governance` (`governance_flag`)',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 历史哨兵：instrument_type='QUARANTINE' 挪到 governance_flag，类型留给下面的分类。
UPDATE `core_instruments`
SET `governance_flag` = 'quarantine'
WHERE UPPER(`instrument_type`) = 'QUARANTINE'
  AND `governance_flag` <> 'quarantine';

-- 结构损坏（未知市场、空代码、代码里有空格、美股 symbol 对不齐）。只打标，不删行。
UPDATE `core_instruments`
SET `governance_flag` = 'quarantine'
WHERE `governance_flag` <> 'quarantine'
  AND (
    `market` NOT IN ('SH', 'SZ', 'BJ', 'HK', 'US', 'SI')
    OR `symbol` IS NULL OR `symbol` = ''
    OR `code` IS NULL OR `code` = ''
    OR `symbol` LIKE '% %' OR `code` LIKE '% %'
    OR (
      `market` = 'US' AND (
        `symbol` NOT LIKE '%.US'
        OR `symbol` <> CONCAT(`code`, '.US')
      )
    )
  );

-- 只改尚未分类的行（NULL 或 QUARANTINE）。已写成 equity/etf/index/other 的不覆盖。
-- 1) 指数：market=SI，或 is_index=1，或细类 SW_INDEX/INDEX。
--    今天 is_index=1 只出现在 SI；港股/美股指数还没入库，这里不会造出行。
UPDATE `core_instruments`
SET
  `instrument_type` = 'index',
  `governance_flag` = IF(`governance_flag` = 'quarantine', 'quarantine', 'active'),
  `asset_type` = IF(
    (`asset_type` IS NULL OR `asset_type` = '') AND `market` = 'SI',
    'SW_INDEX',
    `asset_type`
  )
WHERE (`instrument_type` IS NULL OR `instrument_type` = '' OR UPPER(`instrument_type`) = 'QUARANTINE')
  AND (
    `market` = 'SI'
    OR COALESCE(`is_index`, 0) = 1
    OR UPPER(COALESCE(`asset_type`, '')) IN ('SW_INDEX', 'INDEX')
  );

-- 2) A 股 ETF：etf_basic.ts_code = symbol。表不存在则跳过，不造港/美 ETF。
SET @has_etf := (
  SELECT COUNT(*) FROM information_schema.TABLES
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'etf_basic'
);
SET @sql := IF(
  @has_etf = 1,
  'UPDATE `core_instruments` ci
     JOIN `etf_basic` eb ON eb.ts_code = ci.symbol
     SET ci.instrument_type = ''etf'',
         ci.governance_flag = IF(ci.governance_flag = ''quarantine'', ''quarantine'',
                                 IF(ci.market = ''US'', ''unclassified'', ''active'')),
         ci.asset_type = IF(ci.asset_type IS NULL OR ci.asset_type = '''', ''ETF'', ci.asset_type)
   WHERE (ci.instrument_type IS NULL OR ci.instrument_type = '''' OR UPPER(ci.instrument_type) = ''QUARANTINE'')',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 细类已经是 ETF/LOF，但没进 etf_basic 的行同样标 etf。LOF 粗类归 etf，细类保持 LOF。
UPDATE `core_instruments`
SET
  `instrument_type` = 'etf',
  `governance_flag` = IF(
    `governance_flag` = 'quarantine',
    'quarantine',
    IF(`market` = 'US', 'unclassified', 'active')
  )
WHERE (`instrument_type` IS NULL OR `instrument_type` = '' OR UPPER(`instrument_type`) = 'QUARANTINE')
  AND UPPER(COALESCE(`asset_type`, '')) IN ('ETF', 'LOF');

-- REIT 不是 ETF。
UPDATE `core_instruments`
SET
  `instrument_type` = 'other',
  `governance_flag` = IF(
    `governance_flag` = 'quarantine',
    'quarantine',
    IF(`market` = 'US', 'unclassified', 'active')
  )
WHERE (`instrument_type` IS NULL OR `instrument_type` = '' OR UPPER(`instrument_type`) = 'QUARANTINE')
  AND UPPER(COALESCE(`asset_type`, '')) = 'REIT';

-- 3) 沪深京 + 港股：剩余行视为股票。港股 ETF/指数本轮不入库。
UPDATE `core_instruments`
SET
  `instrument_type` = 'equity',
  `governance_flag` = IF(`governance_flag` = 'quarantine', 'quarantine', 'active'),
  `asset_type` = IF(`asset_type` IS NULL OR `asset_type` = '', 'EQUITY', `asset_type`)
WHERE (`instrument_type` IS NULL OR `instrument_type` = '' OR UPPER(`instrument_type`) = 'QUARANTINE')
  AND `market` IN ('SH', 'SZ', 'BJ', 'HK')
  AND COALESCE(`is_index`, 0) = 0;

-- 4) 美股：不删、不改成 equity。结构正常的标 other + unclassified，垃圾行保持 quarantine。
UPDATE `core_instruments`
SET
  `instrument_type` = 'other',
  `governance_flag` = IF(`governance_flag` = 'quarantine', 'quarantine', 'unclassified')
WHERE (`instrument_type` IS NULL OR `instrument_type` = '' OR UPPER(`instrument_type`) = 'QUARANTINE')
  AND `market` = 'US';

-- 5) 其余未分类（含未知市场）→ other。quarantine 保持。
UPDATE `core_instruments`
SET
  `instrument_type` = 'other',
  `governance_flag` = IF(`governance_flag` = 'quarantine', 'quarantine', 'unclassified')
WHERE `instrument_type` IS NULL OR `instrument_type` = '' OR UPPER(`instrument_type`) = 'QUARANTINE';

-- list_board：只从 hk_basic 回填空列。
SET @has_hk := (
  SELECT COUNT(*) FROM information_schema.TABLES
  WHERE TABLE_SCHEMA = @db AND TABLE_NAME = 'hk_basic'
);
SET @sql := IF(
  @has_hk = 1,
  'UPDATE `core_instruments` ci
     JOIN `hk_basic` hb ON hb.ts_code = ci.symbol
     SET ci.list_board = hb.list_board
   WHERE ci.market = ''HK''
     AND (ci.list_board IS NULL OR ci.list_board = '''')
     AND hb.list_board IS NOT NULL
     AND hb.list_board <> ''''',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;
