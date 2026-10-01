-- 只读。不会随部署自动执行，也不要手写 INSERT 回补。
-- 上市个股键差：mirror（ts_code + trade_date YYYYMMDD）对主表（instrument_id + DATE）。
-- 宇宙与 core.symbol_utils.a_share_listed_equity_sql 一致。
-- 收口：目标日 mirror_only_n = 0。market_only_n 只看，不挡收口。
-- outside_n 是 ETF / 未映射 / 非个股，不回补。
-- 写入只走脚本，复用 write_canonical_rows：
--   python3 scripts/reconcile_a_share_daily_gap.py --dates 20260929,20260924
--   python3 scripts/reconcile_a_share_daily_gap.py --dates 20260929,20260924 --apply --confirm BACKFILL_LISTED_EQUITY
-- 默认数据集是 a_daily。basic / adj 加上 --datasets a_daily,a_daily_basic,adj_factor。
-- 不推进 ALL 水位，不修改 core_instruments。

SET @d_iso = '2026-09-29';
SET @d_compact = '20260929';

-- a_daily: `mirror_a_daily` ↔ `market_daily_kline`
SELECT COALESCE(SUM(CASE WHEN k.instrument_id IS NOT NULL THEN 1 ELSE 0 END), 0) AS matched_n,
       COALESCE(SUM(CASE WHEN k.instrument_id IS NULL THEN 1 ELSE 0 END), 0) AS mirror_only_n
  FROM `mirror_a_daily` m
  INNER JOIN `core_instruments` i ON i.symbol = m.ts_code
  LEFT JOIN `market_daily_kline` k
    ON k.instrument_id = i.id AND k.trade_date = @d_iso
 WHERE m.trade_date = @d_compact
   AND i.market IN ('SH','SZ','BJ') AND (LOWER(TRIM(COALESCE(i.instrument_type, ''))) IN ('equity', 'stock', 'a_stock', 'ashare') OR ((i.instrument_type IS NULL OR TRIM(i.instrument_type) = '') AND UPPER(TRIM(COALESCE(i.asset_type, ''))) IN ('EQUITY', 'STOCK', 'A_STOCK', 'ASHARE'))) AND (LOWER(TRIM(COALESCE(i.governance_flag, 'active'))) <> 'quarantine' AND UPPER(TRIM(COALESCE(i.instrument_type, ''))) <> 'QUARANTINE') AND COALESCE(i.is_index, 0) = 0;

SELECT COUNT(*) AS market_only_n
  FROM `market_daily_kline` k
  INNER JOIN `core_instruments` i ON i.id = k.instrument_id
  LEFT JOIN `mirror_a_daily` m
    ON m.ts_code = i.symbol AND m.trade_date = @d_compact
 WHERE k.trade_date = @d_iso
   AND i.market IN ('SH','SZ','BJ') AND (LOWER(TRIM(COALESCE(i.instrument_type, ''))) IN ('equity', 'stock', 'a_stock', 'ashare') OR ((i.instrument_type IS NULL OR TRIM(i.instrument_type) = '') AND UPPER(TRIM(COALESCE(i.asset_type, ''))) IN ('EQUITY', 'STOCK', 'A_STOCK', 'ASHARE'))) AND (LOWER(TRIM(COALESCE(i.governance_flag, 'active'))) <> 'quarantine' AND UPPER(TRIM(COALESCE(i.instrument_type, ''))) <> 'QUARANTINE') AND COALESCE(i.is_index, 0) = 0
   AND m.ts_code IS NULL;

SELECT COUNT(*) AS outside_n
  FROM `mirror_a_daily` m
  LEFT JOIN `core_instruments` i
    ON i.symbol = m.ts_code AND i.market IN ('SH','SZ','BJ') AND (LOWER(TRIM(COALESCE(i.instrument_type, ''))) IN ('equity', 'stock', 'a_stock', 'ashare') OR ((i.instrument_type IS NULL OR TRIM(i.instrument_type) = '') AND UPPER(TRIM(COALESCE(i.asset_type, ''))) IN ('EQUITY', 'STOCK', 'A_STOCK', 'ASHARE'))) AND (LOWER(TRIM(COALESCE(i.governance_flag, 'active'))) <> 'quarantine' AND UPPER(TRIM(COALESCE(i.instrument_type, ''))) <> 'QUARANTINE') AND COALESCE(i.is_index, 0) = 0
 WHERE m.trade_date = @d_compact
   AND i.id IS NULL;

-- a_daily_basic: `mirror_a_daily_basic` ↔ `market_daily_basic`
SELECT COALESCE(SUM(CASE WHEN k.instrument_id IS NOT NULL THEN 1 ELSE 0 END), 0) AS matched_n,
       COALESCE(SUM(CASE WHEN k.instrument_id IS NULL THEN 1 ELSE 0 END), 0) AS mirror_only_n
  FROM `mirror_a_daily_basic` m
  INNER JOIN `core_instruments` i ON i.symbol = m.ts_code
  LEFT JOIN `market_daily_basic` k
    ON k.instrument_id = i.id AND k.trade_date = @d_iso
 WHERE m.trade_date = @d_compact
   AND i.market IN ('SH','SZ','BJ') AND (LOWER(TRIM(COALESCE(i.instrument_type, ''))) IN ('equity', 'stock', 'a_stock', 'ashare') OR ((i.instrument_type IS NULL OR TRIM(i.instrument_type) = '') AND UPPER(TRIM(COALESCE(i.asset_type, ''))) IN ('EQUITY', 'STOCK', 'A_STOCK', 'ASHARE'))) AND (LOWER(TRIM(COALESCE(i.governance_flag, 'active'))) <> 'quarantine' AND UPPER(TRIM(COALESCE(i.instrument_type, ''))) <> 'QUARANTINE') AND COALESCE(i.is_index, 0) = 0;

SELECT COUNT(*) AS market_only_n
  FROM `market_daily_basic` k
  INNER JOIN `core_instruments` i ON i.id = k.instrument_id
  LEFT JOIN `mirror_a_daily_basic` m
    ON m.ts_code = i.symbol AND m.trade_date = @d_compact
 WHERE k.trade_date = @d_iso
   AND i.market IN ('SH','SZ','BJ') AND (LOWER(TRIM(COALESCE(i.instrument_type, ''))) IN ('equity', 'stock', 'a_stock', 'ashare') OR ((i.instrument_type IS NULL OR TRIM(i.instrument_type) = '') AND UPPER(TRIM(COALESCE(i.asset_type, ''))) IN ('EQUITY', 'STOCK', 'A_STOCK', 'ASHARE'))) AND (LOWER(TRIM(COALESCE(i.governance_flag, 'active'))) <> 'quarantine' AND UPPER(TRIM(COALESCE(i.instrument_type, ''))) <> 'QUARANTINE') AND COALESCE(i.is_index, 0) = 0
   AND m.ts_code IS NULL;

SELECT COUNT(*) AS outside_n
  FROM `mirror_a_daily_basic` m
  LEFT JOIN `core_instruments` i
    ON i.symbol = m.ts_code AND i.market IN ('SH','SZ','BJ') AND (LOWER(TRIM(COALESCE(i.instrument_type, ''))) IN ('equity', 'stock', 'a_stock', 'ashare') OR ((i.instrument_type IS NULL OR TRIM(i.instrument_type) = '') AND UPPER(TRIM(COALESCE(i.asset_type, ''))) IN ('EQUITY', 'STOCK', 'A_STOCK', 'ASHARE'))) AND (LOWER(TRIM(COALESCE(i.governance_flag, 'active'))) <> 'quarantine' AND UPPER(TRIM(COALESCE(i.instrument_type, ''))) <> 'QUARANTINE') AND COALESCE(i.is_index, 0) = 0
 WHERE m.trade_date = @d_compact
   AND i.id IS NULL;

-- adj_factor: `mirror_adj_factor` ↔ `market_adj_factor`
SELECT COALESCE(SUM(CASE WHEN k.instrument_id IS NOT NULL THEN 1 ELSE 0 END), 0) AS matched_n,
       COALESCE(SUM(CASE WHEN k.instrument_id IS NULL THEN 1 ELSE 0 END), 0) AS mirror_only_n
  FROM `mirror_adj_factor` m
  INNER JOIN `core_instruments` i ON i.symbol = m.ts_code
  LEFT JOIN `market_adj_factor` k
    ON k.instrument_id = i.id AND k.trade_date = @d_iso
 WHERE m.trade_date = @d_compact
   AND i.market IN ('SH','SZ','BJ') AND (LOWER(TRIM(COALESCE(i.instrument_type, ''))) IN ('equity', 'stock', 'a_stock', 'ashare') OR ((i.instrument_type IS NULL OR TRIM(i.instrument_type) = '') AND UPPER(TRIM(COALESCE(i.asset_type, ''))) IN ('EQUITY', 'STOCK', 'A_STOCK', 'ASHARE'))) AND (LOWER(TRIM(COALESCE(i.governance_flag, 'active'))) <> 'quarantine' AND UPPER(TRIM(COALESCE(i.instrument_type, ''))) <> 'QUARANTINE') AND COALESCE(i.is_index, 0) = 0;

SELECT COUNT(*) AS market_only_n
  FROM `market_adj_factor` k
  INNER JOIN `core_instruments` i ON i.id = k.instrument_id
  LEFT JOIN `mirror_adj_factor` m
    ON m.ts_code = i.symbol AND m.trade_date = @d_compact
 WHERE k.trade_date = @d_iso
   AND i.market IN ('SH','SZ','BJ') AND (LOWER(TRIM(COALESCE(i.instrument_type, ''))) IN ('equity', 'stock', 'a_stock', 'ashare') OR ((i.instrument_type IS NULL OR TRIM(i.instrument_type) = '') AND UPPER(TRIM(COALESCE(i.asset_type, ''))) IN ('EQUITY', 'STOCK', 'A_STOCK', 'ASHARE'))) AND (LOWER(TRIM(COALESCE(i.governance_flag, 'active'))) <> 'quarantine' AND UPPER(TRIM(COALESCE(i.instrument_type, ''))) <> 'QUARANTINE') AND COALESCE(i.is_index, 0) = 0
   AND m.ts_code IS NULL;

SELECT COUNT(*) AS outside_n
  FROM `mirror_adj_factor` m
  LEFT JOIN `core_instruments` i
    ON i.symbol = m.ts_code AND i.market IN ('SH','SZ','BJ') AND (LOWER(TRIM(COALESCE(i.instrument_type, ''))) IN ('equity', 'stock', 'a_stock', 'ashare') OR ((i.instrument_type IS NULL OR TRIM(i.instrument_type) = '') AND UPPER(TRIM(COALESCE(i.asset_type, ''))) IN ('EQUITY', 'STOCK', 'A_STOCK', 'ASHARE'))) AND (LOWER(TRIM(COALESCE(i.governance_flag, 'active'))) <> 'quarantine' AND UPPER(TRIM(COALESCE(i.instrument_type, ''))) <> 'QUARANTINE') AND COALESCE(i.is_index, 0) = 0
 WHERE m.trade_date = @d_compact
   AND i.id IS NULL;
