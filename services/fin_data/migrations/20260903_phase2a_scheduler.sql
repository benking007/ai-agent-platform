-- Tushare localization Phase 2a: additive scheduler convergence schema.
-- Safe boundary: CREATE-only. No existing schedule is disabled or modified.

CREATE TABLE IF NOT EXISTS `ops_sync_definitions` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `definition_key` VARCHAR(128) NOT NULL,
  `version` INT NOT NULL,
  `dataset` VARCHAR(128) NOT NULL,
  `market` VARCHAR(16) NOT NULL,
  `handler` VARCHAR(64) NOT NULL,
  `cron_expr` VARCHAR(64) DEFAULT NULL,
  `concurrency_key` VARCHAR(128) NOT NULL,
  `source_policy` JSON NOT NULL,
  `watermark_spec` JSON NOT NULL,
  `retry_policy` JSON NOT NULL,
  `rate_limit` JSON NOT NULL,
  `sla` JSON NOT NULL,
  `params` JSON NOT NULL,
  `activation_state` VARCHAR(16) NOT NULL DEFAULT 'registered'
    COMMENT 'registered/shadow/active/retired',
  `enabled` TINYINT NOT NULL DEFAULT 0,
  `is_current` TINYINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
    ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_sync_definition_version` (`definition_key`, `version`),
  KEY `ix_sync_definition_active` (`is_current`, `enabled`, `activation_state`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Versioned persistent sync definitions - activation is operator controlled';

CREATE TABLE IF NOT EXISTS `ops_sync_runs` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `job_id` BIGINT NOT NULL,
  `definition_id` BIGINT NOT NULL,
  `definition_key` VARCHAR(128) NOT NULL,
  `definition_version` INT NOT NULL,
  `run_key` VARCHAR(191) NOT NULL,
  `dataset` VARCHAR(128) NOT NULL,
  `market` VARCHAR(16) NOT NULL,
  `concurrency_key` VARCHAR(128) NOT NULL,
  `trigger_kind` VARCHAR(16) NOT NULL,
  `status` VARCHAR(16) NOT NULL DEFAULT 'pending'
    COMMENT 'pending/running/success/failed/partial/skipped',
  `dry_run` TINYINT NOT NULL DEFAULT 0,
  `gap_count` BIGINT NOT NULL DEFAULT 0,
  `error_class` VARCHAR(32) DEFAULT NULL,
  `error_message` TEXT,
  `summary` JSON DEFAULT NULL,
  `started_at` DATETIME(6) DEFAULT NULL,
  `finished_at` DATETIME(6) DEFAULT NULL,
  `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
    ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_sync_run_job` (`job_id`),
  UNIQUE KEY `uk_sync_run_key` (`definition_key`, `definition_version`, `run_key`),
  KEY `ix_sync_run_status_finished` (`status`, `finished_at`),
  KEY `ix_sync_run_concurrency` (`concurrency_key`, `started_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Persistent Phase 2a run outcome linked one-to-one with ops_jobs';

CREATE TABLE IF NOT EXISTS `ops_job_leases` (
  `concurrency_key` VARCHAR(128) NOT NULL,
  `owner_token` CHAR(36) NOT NULL,
  `job_id` BIGINT NOT NULL,
  `acquired_at` DATETIME(6) NOT NULL,
  `heartbeat_at` DATETIME(6) NOT NULL,
  `expires_at` DATETIME(6) NOT NULL,
  PRIMARY KEY (`concurrency_key`),
  KEY `ix_job_lease_expires` (`expires_at`),
  KEY `ix_job_lease_job` (`job_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Distributed max_instances=1 lease by logical concurrency key';
