-- 美股基础信息本地镜像（增量，可重复执行）
-- 范围：新建 us_basic。不改 core_instruments 的列，不 DELETE 任何主数据行。
-- 前置：migrations/20261001_instrument_type_governance.sql 已在目标库执行。
-- 权威键仍是 core_instruments 的 UNIQUE(symbol)、UNIQUE(code, market)。
--
-- Tushare us_basic 官方输出只有 ts_code / name / enname / classify / list_date / delist_date。
-- 没有 exchange，也没有 list_status（入参文档写成 list_stauts，本任务不依赖这个错拼参数）。
-- classify 文档枚举是 ADR/GDR/EQ/PF，样例里还有 EQT。ETF / INDEX 不在枚举里。
-- exchange、list_status 列先建好：上游真的带回时入库；没有则留空，list_status 由退市日推导。

CREATE TABLE IF NOT EXISTS `us_basic` (
  `ts_code` VARCHAR(32) NOT NULL COMMENT 'Tushare 美股代码，如 AAPL / BRK.B',
  `symbol` VARCHAR(32) NULL COMMENT '归一码 AAPL.US / BRK.B.US',
  `name` VARCHAR(255) NULL,
  `enname` VARCHAR(255) NULL,
  `classify` VARCHAR(32) NULL COMMENT '上游原值，不翻译',
  `exchange` VARCHAR(32) NULL COMMENT '上游交易所；官方输出通常没有，禁止写死 NASDAQ',
  `list_status` VARCHAR(8) NULL COMMENT 'L/D/P',
  `list_status_source` VARCHAR(24) NULL COMMENT 'upstream 或 derived_delist',
  `list_date` VARCHAR(8) NULL COMMENT 'YYYYMMDD',
  `delist_date` VARCHAR(8) NULL COMMENT 'YYYYMMDD',
  `instrument_type` VARCHAR(16) NULL COMMENT 'equity/etf/index/other',
  `classify_gap` VARCHAR(64) NULL COMMENT 'missing_classify / unknown_classify:* / NULL',
  `accepted` TINYINT NOT NULL DEFAULT 0 COMMENT '1=结构合格，可进入本批权威集',
  `ingest_batch` VARCHAR(32) NULL COMMENT '本轮分页批次',
  `ingest_complete` TINYINT NOT NULL DEFAULT 0 COMMENT '1=该行属于已完成且达到最小行数的快照',
  `cached_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`),
  KEY `idx_us_basic_symbol` (`symbol`),
  KEY `idx_us_basic_batch` (`ingest_batch`),
  KEY `idx_us_basic_complete` (`ingest_complete`, `accepted`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='美股基础信息本地镜像（Tushare us_basic）';
