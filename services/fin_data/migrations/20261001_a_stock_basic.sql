-- A 股股票列表镜像（增量，可重复执行）
-- 范围：新建 a_stock_basic。不改 core_instruments 的列，不 DELETE 任何主数据行。
-- 不读写归档表 tushare_a_stock_basic（updated_at 停在 2026-05-03，没有日更任务）。
--
-- 每日 cron 只拉 list_status=L，回写上市插入和名称/状态/日期。
-- 不降级 core-only。降级只发生在手工 --backfill 拉齐 L+D+P 且上市行数达到门槛时。
-- industry 留在本表，不写入 core_instruments.industry_l1/l2/l3。

CREATE TABLE IF NOT EXISTS `a_stock_basic` (
  `ts_code` VARCHAR(32) NOT NULL COMMENT '600000.SH / 000001.SZ / 830000.BJ',
  `name` VARCHAR(255) NULL,
  `enname` VARCHAR(255) NULL,
  `exchange` VARCHAR(16) NULL COMMENT '上游交易所，通常 SSE/SZSE/BSE',
  `list_board` VARCHAR(32) NULL COMMENT '主板/创业板/科创板/北交所，来自 stock_basic.market',
  `industry` VARCHAR(64) NULL COMMENT '卫星行业，不折进主表三级行业',
  `list_status` VARCHAR(8) NULL COMMENT 'L/D/P',
  `list_date` VARCHAR(8) NULL COMMENT 'YYYYMMDD',
  `delist_date` VARCHAR(8) NULL COMMENT 'YYYYMMDD',
  `cached_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`),
  KEY `idx_a_stock_basic_list_status` (`list_status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='A股股票列表镜像（Tushare stock_basic）';
