-- 美股 ETF 目录镜像（增量，可重复执行）
-- 范围：新建 us_etf_basic。不改 core_instruments 的列，不改 us_basic，不 DELETE 主数据。
-- 前置：migrations/20261001_instrument_type_governance.sql 已在目标库执行。
--
-- 来源是 Nasdaq Trader 的 nasdaqlisted.txt 与 otherlisted.txt，不是 Tushare us_basic。
-- 完整性记在本表的 ingest_complete，不写进 us_basic.ingest_complete。
-- ETF=Y 且 Test Issue=N 才 accepted=1。F/M 可以入库，但 exchange 留空。

CREATE TABLE IF NOT EXISTS `us_etf_basic` (
  `ts_code` VARCHAR(32) NOT NULL COMMENT '目录代码，如 QQQ / BRK.B',
  `symbol` VARCHAR(32) NULL COMMENT '归一码 QQQ.US',
  `name` VARCHAR(255) NULL,
  `enname` VARCHAR(255) NULL,
  `etf_flag` VARCHAR(4) NULL COMMENT '目录 ETF 原值，进入本表的是 Y',
  `test_issue` VARCHAR(4) NULL COMMENT 'Test Issue 原值，进入本表的是 N',
  `exchange` VARCHAR(32) NULL COMMENT '规范 venue。F/M 留空，禁止写 NASDAQ',
  `exchange_raw` VARCHAR(8) NULL COMMENT '目录短码 Q/G/S/A/N/P/Z/V/F/M',
  `exchange_source` VARCHAR(32) NULL COMMENT '有规范 venue 时为 nasdaq_trader',
  `list_status` VARCHAR(8) NULL COMMENT '当前挂牌记 L',
  `list_status_source` VARCHAR(24) NULL COMMENT 'nasdaq_trader',
  `instrument_type` VARCHAR(16) NULL COMMENT 'etf',
  `classify_gap` VARCHAR(64) NULL COMMENT 'unmapped_exchange:* 或空',
  `source_file` VARCHAR(32) NULL COMMENT 'nasdaqlisted 或 otherlisted',
  `accepted` TINYINT NOT NULL DEFAULT 0 COMMENT '1=结构合格，可进入本批权威集',
  `ingest_batch` VARCHAR(32) NULL,
  `ingest_complete` TINYINT NOT NULL DEFAULT 0 COMMENT '1=两份文件都有结尾时间戳且达到最小行数',
  `cached_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`),
  KEY `idx_us_etf_basic_symbol` (`symbol`),
  KEY `idx_us_etf_basic_batch` (`ingest_batch`),
  KEY `idx_us_etf_basic_complete` (`ingest_complete`, `accepted`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='美股 ETF 目录镜像（Nasdaq Trader）';
