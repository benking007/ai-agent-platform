-- market_daily_kline 各市场/资产类型最新交易日覆盖统计
--
-- 用途：替换监控端或手工巡检中的相关子查询版本。原查询在每个
-- (market, asset_type) 分组内重复计算 MAX(trade_date)，生产曾耗时 1139s。
-- 本查询保持返回列和排序不变：
--   market, asset_type, max_date, latest_instruments
--
-- 生产验证（2026-09-04）：12 行，1.721s。EXPLAIN 显示第二阶段通过
-- idx_daily_kline_trade_date(trade_date) 以 ref 方式回查各分组最新日期。
-- 建议触发端直接替换为本 SQL；高频监控还可在调用层增加秒级结果缓存，
-- 或放入异步巡检任务，避免请求链路反复扫描历史数据。
--
-- 所需索引：
--   core_instruments.idx_market_asset_type(market, asset_type)
--   market_daily_kline.idx_daily_kline_trade_date(trade_date)
--
-- 不要新增 market_daily_kline(instrument_id)：现有唯一索引
-- uk_daily_kline_inst_date(instrument_id, trade_date) 的最左前缀已经覆盖该访问路径；
-- 重复单列索引只会增加写放大和存储开销。也不要创建 index_0/index_2 等同列副本。

WITH latest_dates AS (
    SELECT
        ci.market,
        ci.asset_type,
        MAX(k.trade_date) AS max_date
    FROM core_instruments AS ci
    JOIN market_daily_kline AS k
      ON k.instrument_id = ci.id
    GROUP BY ci.market, ci.asset_type
)
SELECT /*+ MAX_EXECUTION_TIME(30000) */
    ld.market,
    ld.asset_type,
    ld.max_date,
    COUNT(DISTINCT k.instrument_id) AS latest_instruments
FROM latest_dates AS ld
STRAIGHT_JOIN market_daily_kline AS k FORCE INDEX (idx_daily_kline_trade_date)
  ON k.trade_date = ld.max_date
STRAIGHT_JOIN core_instruments AS ci
  ON ci.id = k.instrument_id
 AND ci.market <=> ld.market
 AND ci.asset_type <=> ld.asset_type
GROUP BY ld.market, ld.asset_type, ld.max_date
ORDER BY ld.market, ld.asset_type;
