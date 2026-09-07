-- Tushare 量化因子 L1 缓存。
-- factor_cache 保存规范化长表；factor_cache_requests 记录一次完整请求的覆盖范围，
-- 防止局部股票缓存被误判成全市场快照。幂等：CREATE TABLE IF NOT EXISTS。

CREATE TABLE IF NOT EXISTS `factor_cache` (
  `trade_date` CHAR(8) NOT NULL COMMENT '实际因子交易日 YYYYMMDD',
  `factor_name` VARCHAR(128) NOT NULL COMMENT 'Tushare factor_list 白名单名称',
  `ts_code` VARCHAR(16) NOT NULL COMMENT 'Tushare 股票代码',
  `factor_value` DOUBLE NULL COMMENT '因子值；缺失保持 NULL，禁止填 0',
  `fetched_at` DATETIME(6) NOT NULL COMMENT '北京时间抓取时间',
  PRIMARY KEY (`trade_date`, `factor_name`, `ts_code`),
  KEY `idx_factor_cache_factor_date` (`factor_name`, `trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Tushare 因子值长表缓存';

CREATE TABLE IF NOT EXISTS `factor_cache_requests` (
  `query_key` CHAR(64) NOT NULL COMMENT '规范化查询参数 SHA-256',
  `params_json` JSON NOT NULL COMMENT '不含 with_pct 的原始查询参数',
  `as_of` CHAR(8) NULL COMMENT '实际返回日期；当日未更新时可早于请求日',
  `row_count` INT UNSIGNED NOT NULL COMMENT '完整响应行数，含 0 行负缓存',
  `fetched_at` DATETIME(6) NOT NULL COMMENT '北京时间抓取时间',
  PRIMARY KEY (`query_key`),
  KEY `idx_factor_cache_requests_fetched_at` (`fetched_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Tushare 因子缓存请求覆盖标记';
