-- XTick 高频补充源（幂等）
-- 2026-08-23：分钟K / 竞价详情 / 涨跌停 / 打板情绪 / 多源新闻
-- 资金流复用已有 flow_money_flow，不在此建表

CREATE TABLE IF NOT EXISTS `market_minute_kline` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL COMMENT '标的 id（core_instruments.id）',
  `trade_date` DATE NOT NULL COMMENT '交易日',
  `ts` DATETIME NOT NULL COMMENT 'K线时间（北京时区）',
  `period` VARCHAR(4) NOT NULL COMMENT '1m/5m/15m/30m/1h',
  `open` DECIMAL(12,4) NULL,
  `high` DECIMAL(12,4) NULL,
  `low` DECIMAL(12,4) NULL,
  `close` DECIMAL(12,4) NULL,
  `vol` DOUBLE NULL COMMENT '成交量（手）',
  `amount` DOUBLE NULL COMMENT '成交额（元）',
  `fq` TINYINT NOT NULL DEFAULT 1 COMMENT '复权类型 1不复权 2前复权',
  `cached_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_min_kline` (`instrument_id`,`period`,`fq`,`ts`),
  KEY `idx_min_kline_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='分钟K线（XTick 补充源）';

CREATE TABLE IF NOT EXISTS `market_auction_detail` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `trade_date` DATE NOT NULL,
  `ts` DATETIME(3) NOT NULL COMMENT '竞价时间',
  `price` DECIMAL(12,4) NULL,
  `jjl` BIGINT NULL COMMENT '累计竞价量（股）',
  `jje` DOUBLE NULL COMMENT '累计竞价额（元）',
  `nol` BIGINT NULL COMMENT '未匹配量（股）',
  `noe` DOUBLE NULL COMMENT '未匹配额（元）',
  `trend` TINYINT NULL,
  `cached_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_auction` (`instrument_id`,`trade_date`,`ts`),
  KEY `idx_auction_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='集合竞价逐笔详情（XTick 补充源）';

CREATE TABLE IF NOT EXISTS `market_limit_board_daily` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `trade_date` DATE NOT NULL,
  `flag` TINYINT NOT NULL COMMENT '1涨停 2跌停 3炸板',
  `days` INT NULL COMMENT '连板数',
  `count` INT NULL COMMENT '当日涨停/炸板次数',
  `first_time` DATETIME NULL COMMENT '首次封板时间',
  `last_time` DATETIME NULL COMMENT '最后封板时间',
  `price` DECIMAL(12,4) NULL,
  `amount` DOUBLE NULL,
  `bv1` DOUBLE NULL,
  `sv1` DOUBLE NULL COMMENT '封单量/卖一量',
  `bp1` DECIMAL(12,4) NULL,
  `sp1` DECIMAL(12,4) NULL,
  `cached_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_limit` (`instrument_id`,`trade_date`,`flag`),
  KEY `idx_limit_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='涨跌停/炸板/连板天梯（XTick 补充源）';

CREATE TABLE IF NOT EXISTS `market_auction_emotion_daily` (
  `trade_date` DATE NOT NULL,
  `ztlbnum` INT NULL COMMENT '涨停梯队数量',
  `ztnum` INT NULL COMMENT '涨停家数',
  `dtnum` INT NULL COMMENT '跌停家数',
  `zbnum` INT NULL COMMENT '炸板家数',
  `mhigh` INT NULL COMMENT '最高板',
  `jjl` DECIMAL(8,2) NULL COMMENT '竞价量占比%',
  `zbl` DECIMAL(8,2) NULL COMMENT '炸板率%',
  `jj1t2` DECIMAL(8,2) NULL,
  `jj2t3` DECIMAL(8,2) NULL COMMENT '晋级率%',
  `jj3t4` DECIMAL(8,2) NULL,
  `jj4t5` DECIMAL(8,2) NULL,
  `jj5tn` DECIMAL(8,2) NULL,
  `zb1t2` DECIMAL(8,2) NULL,
  `zb2t3` DECIMAL(8,2) NULL,
  `zb3t4` DECIMAL(8,2) NULL,
  `zb4t5` DECIMAL(8,2) NULL,
  `zb5tn` DECIMAL(8,2) NULL,
  `updated_at` DATETIME NOT NULL,
  `cached_at` DATETIME NOT NULL,
  PRIMARY KEY (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='打板情绪/晋级率（XTick 补充源）';

CREATE TABLE IF NOT EXISTS `text_news_multi_source` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `plat_id` VARCHAR(16) NULL COMMENT '平台 id',
  `plat_name` VARCHAR(64) NOT NULL COMMENT '平台名（新浪财经-快讯/财联社/格隆汇…）',
  `news_id` VARCHAR(32) NOT NULL COMMENT '平台内新闻 id',
  `pub_time` DATETIME NOT NULL COMMENT '发布时间',
  `title` VARCHAR(512) NOT NULL,
  `info` TEXT NULL COMMENT '摘要',
  `url` VARCHAR(512) NULL,
  `cached_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_news` (`plat_id`,`news_id`),
  KEY `idx_news_time` (`pub_time`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='多源财经新闻（XTick 聚合：新浪/财联社/格隆汇/华尔街见闻/凤凰/同花顺/东财/雪球）';
