-- 可选清理，不会随部署自动执行。
-- 删除 market_kline_stats 中不属于沪深京个股的行
-- （ETF、基金、other、指数、隔离，以及误写入的非 SH/SZ/BJ）。
-- 条件与 core.symbol_utils.a_share_listed_equity_sql 一致。
-- 不修改 core_instruments，不回填名称。180402 空名称不在本脚本范围。
-- 对不上产品档案的孤立 instrument_id 不删。
--
-- 先预览，确认行数后再执行 DELETE。
-- 等价命令：
--   python3 scripts/cleanup_non_equity_kline_stats.py
--   python3 scripts/cleanup_non_equity_kline_stats.py --apply --confirm DELETE_NON_EQUITY

-- preview
SELECT i.market AS market,
       LOWER(TRIM(COALESCE(i.instrument_type, ''))) AS instrument_type,
       COUNT(*) AS n
  FROM `market_kline_stats` k
  INNER JOIN `core_instruments` i ON i.id = k.instrument_id
 WHERE NOT (i.market IN ('SH','SZ','BJ') AND (LOWER(TRIM(COALESCE(i.instrument_type, ''))) IN ('equity', 'stock', 'a_stock', 'ashare') OR ((i.instrument_type IS NULL OR TRIM(i.instrument_type) = '') AND UPPER(TRIM(COALESCE(i.asset_type, ''))) IN ('EQUITY', 'STOCK', 'A_STOCK', 'ASHARE'))) AND (LOWER(TRIM(COALESCE(i.governance_flag, 'active'))) <> 'quarantine' AND UPPER(TRIM(COALESCE(i.instrument_type, ''))) <> 'QUARANTINE') AND COALESCE(i.is_index, 0) = 0)
 GROUP BY i.market, LOWER(TRIM(COALESCE(i.instrument_type, '')))
 ORDER BY n DESC, i.market, instrument_type;

-- delete（审阅预览后再执行）
DELETE FROM `market_kline_stats`
 WHERE `instrument_id` IN (
       SELECT i.id
         FROM `core_instruments` i
        WHERE NOT (i.market IN ('SH','SZ','BJ') AND (LOWER(TRIM(COALESCE(i.instrument_type, ''))) IN ('equity', 'stock', 'a_stock', 'ashare') OR ((i.instrument_type IS NULL OR TRIM(i.instrument_type) = '') AND UPPER(TRIM(COALESCE(i.asset_type, ''))) IN ('EQUITY', 'STOCK', 'A_STOCK', 'ASHARE'))) AND (LOWER(TRIM(COALESCE(i.governance_flag, 'active'))) <> 'quarantine' AND UPPER(TRIM(COALESCE(i.instrument_type, ''))) <> 'QUARANTINE') AND COALESCE(i.is_index, 0) = 0)
 );
