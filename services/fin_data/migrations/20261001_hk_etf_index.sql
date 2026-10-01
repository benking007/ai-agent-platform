-- 港股 ETF / 指数本地镜像（增量，可重复执行）
-- 范围：新建 hk_etf_basic、hk_index_basic。不改 core_instruments 的列，不 DELETE 任何主数据行。
-- 前置：migrations/20261001_instrument_type_governance.sql 已在目标库执行。
-- 权威键仍是 core_instruments 的 UNIQUE(symbol)、UNIQUE(code, market)。
--
-- 不写入 etf_basic。那张表是 A 股 ETF 镜像，crawl/crawl_etf.py 仍按原口径维护。
--
-- Tushare 没有港股 ETF 列表接口。etf_basic（doc 385）只覆盖沪深，exchange 只有 SH/SZ。
-- fund_basic（doc 19）是境内公募。hk_basic（doc 191）是港股列表，输出没有产品类型枚举；
-- market 是市场类别（主板/创业板），不是 ETF/指数。本任务只收显式类型令牌，不从名称猜测。
--
-- index_basic（doc 94）文档市场是 MSCI/CSI/SSE/SZSE/CICC/SW/OTH，没有 HK。
-- 采集会探测 market=HK/HKEX/HI；过滤被忽略或返回 A 股后缀时整批丢弃。
-- index_global（doc 211）是行情接口，不是列表。文档代码表里的港股指数只有
-- HSI / HKTECH / HKAH。这三只作为 doc seed 写入，ingest_complete=0，不能触发全量对账。

CREATE TABLE IF NOT EXISTS `hk_etf_basic` (
  `ts_code` VARCHAR(32) NOT NULL COMMENT '归一后的 5 位代码，如 02800',
  `symbol` VARCHAR(32) NULL COMMENT '02800.HK',
  `name` VARCHAR(255) NULL,
  `enname` VARCHAR(255) NULL,
  `fullname` VARCHAR(255) NULL,
  `classify` VARCHAR(64) NULL COMMENT '上游类型原值，不翻译',
  `exchange` VARCHAR(32) NULL COMMENT '仅 HKEX；没有上游 venue 时来自 hk_basic 端点',
  `exchange_source` VARCHAR(32) NULL COMMENT 'upstream 或 hk_basic_endpoint',
  `list_status` VARCHAR(8) NULL COMMENT 'L/D/P',
  `list_status_source` VARCHAR(24) NULL COMMENT 'upstream 或 derived_delist',
  `list_date` VARCHAR(8) NULL COMMENT 'YYYYMMDD',
  `delist_date` VARCHAR(8) NULL COMMENT 'YYYYMMDD',
  `curr_type` VARCHAR(8) NULL,
  `instrument_type` VARCHAR(16) NULL COMMENT 'etf/other',
  `classify_gap` VARCHAR(64) NULL,
  `source_api` VARCHAR(32) NULL COMMENT 'hk_basic',
  `accepted` TINYINT NOT NULL DEFAULT 0 COMMENT '1=结构合格，可进入本批权威集',
  `ingest_batch` VARCHAR(32) NULL,
  `ingest_complete` TINYINT NOT NULL DEFAULT 0 COMMENT '1=该行属于已完成且达到最小行数的快照',
  `cached_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`),
  KEY `idx_hk_etf_basic_symbol` (`symbol`),
  KEY `idx_hk_etf_basic_batch` (`ingest_batch`),
  KEY `idx_hk_etf_basic_complete` (`ingest_complete`, `accepted`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='港股 ETF 基础信息本地镜像';

CREATE TABLE IF NOT EXISTS `hk_index_basic` (
  `symbol` VARCHAR(32) NOT NULL COMMENT '归一码 HSI.HK',
  `ts_code` VARCHAR(32) NULL COMMENT '上游原码 HSI / HSI.HI',
  `name` VARCHAR(255) NULL,
  `fullname` VARCHAR(255) NULL,
  `market_raw` VARCHAR(32) NULL COMMENT 'index_basic.market 原值，不是上市 venue',
  `publisher` VARCHAR(128) NULL,
  `category` VARCHAR(64) NULL,
  `exchange` VARCHAR(32) NULL COMMENT '仅当上游 market/exchange 明确是 HKEX',
  `exchange_source` VARCHAR(32) NULL COMMENT 'upstream；缺省不写 HKEX',
  `list_status` VARCHAR(8) NULL COMMENT 'L/D/P',
  `list_status_source` VARCHAR(24) NULL,
  `list_date` VARCHAR(8) NULL COMMENT 'YYYYMMDD',
  `delist_date` VARCHAR(8) NULL COMMENT '来自 exp_date',
  `instrument_type` VARCHAR(16) NULL COMMENT 'index/other',
  `classify_gap` VARCHAR(64) NULL COMMENT 'index_global_doc_seed 或空',
  `source_api` VARCHAR(32) NULL COMMENT 'index_basic / index_global_doc / hk_basic',
  `coverage` VARCHAR(24) NULL COMMENT 'full_list / doc_seed / hk_listing',
  `accepted` TINYINT NOT NULL DEFAULT 0,
  `ingest_batch` VARCHAR(32) NULL,
  `ingest_complete` TINYINT NOT NULL DEFAULT 0 COMMENT '1=index_basic 港股探测完整且达到最小行数',
  `cached_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`symbol`),
  KEY `idx_hk_index_basic_batch` (`ingest_batch`),
  KEY `idx_hk_index_basic_complete` (`ingest_complete`, `accepted`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='港股指数基础信息本地镜像';
