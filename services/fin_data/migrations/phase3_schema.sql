-- Phase 3：text / ops schema 建表（幂等）
-- 禁止 DROP/ALTER 任何老表；schema 已存在则只补缺表不重建。
-- 本轮只建表 + 迁 ths_flash / emo_mover_interpret；不实现任务引擎 / 巡检逻辑。
-- MySQL：CREATE SCHEMA ≡ CREATE DATABASE

CREATE DATABASE IF NOT EXISTS `text` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS `ops` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------------
-- text（非结构化 / 文本层，6 表）
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS `text`.`news_flash` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `source` VARCHAR(24) NOT NULL,
  `seq` VARCHAR(64) NOT NULL,
  `title` VARCHAR(256) DEFAULT NULL,
  `summary` TEXT,
  `create_time` DATETIME DEFAULT NULL,
  `stocks_json` JSON DEFAULT NULL,
  `tags_json` JSON DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_news_flash_source_seq` (`source`, `seq`),
  KEY `idx_news_flash_create_time` (`create_time`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `text`.`opinion` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `source` VARCHAR(24) NOT NULL,
  `ts` DATETIME NOT NULL,
  `instrument_id` BIGINT NOT NULL,
  `content` TEXT,
  `sentiment_score` DOUBLE DEFAULT NULL,
  `mover_type` VARCHAR(32) DEFAULT NULL,
  `tags_json` JSON DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_opinion_source_ts_inst` (`source`, `ts`, `instrument_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `text`.`research_report` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `report_id` VARCHAR(64) NOT NULL,
  `title` VARCHAR(256) DEFAULT NULL,
  `institution` VARCHAR(64) DEFAULT NULL,
  `author` VARCHAR(64) DEFAULT NULL,
  `rating` VARCHAR(16) DEFAULT NULL,
  `publish_date` DATE DEFAULT NULL,
  `instrument_id` BIGINT DEFAULT NULL,
  `pdf_path` VARCHAR(256) DEFAULT NULL,
  `summary_json` JSON DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_research_report_id` (`report_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `text`.`announcement` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `ann_id` VARCHAR(64) NOT NULL,
  `title` VARCHAR(256) DEFAULT NULL,
  `publish_date` DATE DEFAULT NULL,
  `instrument_id` BIGINT DEFAULT NULL,
  `type` VARCHAR(32) DEFAULT NULL,
  `url` VARCHAR(256) DEFAULT NULL,
  `content_summary` TEXT,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_announcement_ann_id` (`ann_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `text`.`onepage_cache` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `page_type` VARCHAR(24) NOT NULL,
  `version` VARCHAR(16) NOT NULL,
  `score_json` JSON DEFAULT NULL,
  `cards_json` JSON DEFAULT NULL,
  `llm_raw` JSON DEFAULT NULL,
  `generated_at` DATETIME DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_onepage_cache` (`instrument_id`, `page_type`, `version`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `text`.`strategy_signal` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `strategy_id` VARCHAR(32) NOT NULL,
  `instrument_id` BIGINT NOT NULL,
  `signal_date` DATE NOT NULL,
  `signal_type` VARCHAR(24) DEFAULT NULL,
  `direction` VARCHAR(8) DEFAULT NULL,
  `score` DOUBLE DEFAULT NULL,
  `factors_json` JSON DEFAULT NULL,
  `raw_json` JSON DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_strategy_signal` (`strategy_id`, `instrument_id`, `signal_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------------------------
-- ops（任务 / 巡检表结构，6 表；本轮只建表，不写引擎）
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS `ops`.`jobs` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `type` VARCHAR(16) NOT NULL COMMENT 'full_build/incremental/backfill/refresh',
  `scope` VARCHAR(64) DEFAULT NULL,
  `status` VARCHAR(16) NOT NULL DEFAULT 'pending' COMMENT 'pending/running/paused/failed/done/cancelled',
  `progress` INT NOT NULL DEFAULT 0 COMMENT '0-100',
  `total` INT NOT NULL DEFAULT 0,
  `done` INT NOT NULL DEFAULT 0,
  `error` TEXT,
  `last_cursor` JSON DEFAULT NULL,
  `processed_key` VARCHAR(128) DEFAULT NULL,
  `retry_count` INT NOT NULL DEFAULT 0,
  `max_retry` INT NOT NULL DEFAULT 3,
  `priority` INT NOT NULL DEFAULT 0,
  `depends_on` JSON DEFAULT NULL,
  `cron_expr` VARCHAR(64) DEFAULT NULL,
  `params` JSON DEFAULT NULL,
  `started_at` DATETIME DEFAULT NULL,
  `finished_at` DATETIME DEFAULT NULL,
  `heartbeat_at` DATETIME DEFAULT NULL,
  `log` MEDIUMTEXT,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_jobs_status` (`status`),
  KEY `idx_jobs_type_status` (`type`, `status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `ops`.`job_steps` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `job_id` BIGINT NOT NULL,
  `step_name` VARCHAR(64) NOT NULL,
  `status` VARCHAR(16) DEFAULT NULL,
  `progress` INT NOT NULL DEFAULT 0,
  `details` JSON DEFAULT NULL,
  `started_at` DATETIME DEFAULT NULL,
  `finished_at` DATETIME DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_job_steps_job_name` (`job_id`, `step_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `ops`.`job_logs` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `job_id` BIGINT NOT NULL,
  `step_id` BIGINT DEFAULT NULL,
  `level` VARCHAR(8) DEFAULT NULL,
  `message` TEXT,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_job_logs_job_id` (`job_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `ops`.`quality_checks` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `scope` VARCHAR(64) NOT NULL,
  `name` VARCHAR(64) NOT NULL,
  `check_type` VARCHAR(32) NOT NULL COMMENT 'coverage/freshness/completeness/consistency/interruption',
  `rule` JSON DEFAULT NULL,
  `threshold` VARCHAR(64) DEFAULT NULL,
  `schedule` VARCHAR(64) DEFAULT NULL,
  `enabled` TINYINT NOT NULL DEFAULT 1,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_quality_checks_scope_name` (`scope`, `name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `ops`.`quality_results` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `check_id` BIGINT NOT NULL,
  `run_at` DATETIME NOT NULL,
  `scope` VARCHAR(64) DEFAULT NULL,
  `result` VARCHAR(8) NOT NULL COMMENT 'pass/fail/warn',
  `score` DOUBLE DEFAULT NULL,
  `details` JSON DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_quality_results_check_run` (`check_id`, `run_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `ops`.`quality_alerts` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `result_id` BIGINT NOT NULL,
  `level` VARCHAR(8) DEFAULT NULL,
  `message` VARCHAR(512) DEFAULT NULL,
  `channel` VARCHAR(32) DEFAULT NULL,
  `sent_at` DATETIME DEFAULT NULL,
  `status` VARCHAR(16) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_quality_alerts_result_id` (`result_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
