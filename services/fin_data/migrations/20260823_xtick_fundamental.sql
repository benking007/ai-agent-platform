-- XTick 基本面补充（幂等）
-- 2026-08-23：股东数 / 十大股东 / 十大流通股东 / 股本表（都是低频披露型，季度更新）
-- 独立建表，不复用 fundamental_corporate_governance（事件型占位）

CREATE TABLE IF NOT EXISTS `fundamental_shareholder_count` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL COMMENT '标的 id（core_instruments.id）',
  `report_date` DATE NOT NULL COMMENT '报告期',
  `public_date` DATE NULL COMMENT '披露日',
  `holder` DOUBLE NULL COMMENT '股东总户数',
  `holder_a` DOUBLE NULL COMMENT 'A股户数',
  `holder_b` DOUBLE NULL COMMENT 'B股户数',
  `holder_h` DOUBLE NULL COMMENT 'H股户数',
  `holder_flow` DOUBLE NULL COMMENT '流通股股东户数',
  `holder_other` DOUBLE NULL COMMENT '其他',
  `source` VARCHAR(20) NOT NULL DEFAULT 'xtick',
  `cached_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_holder_count` (`instrument_id`,`report_date`),
  KEY `idx_holder_count_date` (`report_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='股东户数（XTick 补充源）';

CREATE TABLE IF NOT EXISTS `fundamental_top_holder` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `report_date` DATE NOT NULL COMMENT '报告期',
  `public_date` DATE NULL COMMENT '披露日',
  `rank` INT NULL COMMENT '排名',
  `holder_name` VARCHAR(128) NOT NULL COMMENT '股东名称',
  `hold_num` DOUBLE NULL COMMENT '持股数（股）',
  `hold_ratio` DOUBLE NULL COMMENT '持股比例（%）',
  `nature` VARCHAR(32) NULL COMMENT '股份性质',
  `reason` VARCHAR(32) NULL COMMENT '变动原因',
  `source` VARCHAR(20) NOT NULL DEFAULT 'xtick',
  `cached_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_top_holder` (`instrument_id`,`report_date`,`rank`),
  KEY `idx_top_holder_date` (`report_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='十大股东（XTick 补充源）';

CREATE TABLE IF NOT EXISTS `fundamental_top_flow_holder` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `report_date` DATE NOT NULL COMMENT '报告期',
  `public_date` DATE NULL COMMENT '披露日',
  `rank` INT NULL COMMENT '排名',
  `holder_name` VARCHAR(128) NOT NULL COMMENT '股东名称',
  `hold_num` DOUBLE NULL COMMENT '持股数（股）',
  `hold_ratio` DOUBLE NULL COMMENT '持股比例（%）',
  `nature` VARCHAR(32) NULL COMMENT '股份性质',
  `reason` VARCHAR(32) NULL COMMENT '变动原因',
  `source` VARCHAR(20) NOT NULL DEFAULT 'xtick',
  `cached_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_top_flow_holder` (`instrument_id`,`report_date`,`rank`),
  KEY `idx_top_flow_holder_date` (`report_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='十大流通股东（XTick 补充源）';

CREATE TABLE IF NOT EXISTS `fundamental_share_capital` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `report_date` DATE NOT NULL COMMENT '报告期',
  `public_date` DATE NULL COMMENT '披露日',
  `total_capital` DOUBLE NULL COMMENT '总股本（股）',
  `flow_capital` DOUBLE NULL COMMENT '流通股本（股）',
  `restrict_capital` DOUBLE NULL COMMENT '限售股本（股）',
  `source` VARCHAR(20) NOT NULL DEFAULT 'xtick',
  `cached_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_share_capital` (`instrument_id`,`report_date`),
  KEY `idx_share_capital_date` (`report_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='股本表（XTick 补充源）';
