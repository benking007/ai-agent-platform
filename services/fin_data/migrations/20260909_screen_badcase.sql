-- 条件选股无法满足用户需求的结构化复盘记录。
-- 仅新增表；由 scripts/apply_screen_badcase.py 在人工确认后显式执行。

CREATE TABLE IF NOT EXISTS `screen_badcase` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  `user_id` INT NULL,
  `surface` VARCHAR(32) NOT NULL COMMENT 'chat|automation|dashboard',
  `trace_id` VARCHAR(64) NOT NULL,
  `raw_query` TEXT NOT NULL,
  `stage` VARCHAR(32) NOT NULL COMMENT 'intent_parse|executor_route|upstream_reject|empty_result',
  `fail_code` VARCHAR(48) NOT NULL COMMENT 'intent_unknown|field_unsupported|value_out_of_range|composite_untranslatable|upstream_reject|empty_result|policy_blocked',
  `reason` VARCHAR(512) NOT NULL,
  `parsed_contract` TEXT NULL,
  `upstream_response` TEXT NULL,
  `reviewed` TINYINT NOT NULL DEFAULT 0,
  `review_note` VARCHAR(1024) NULL,
  PRIMARY KEY (`id`),
  KEY `idx_screen_badcase_fail_code` (`fail_code`),
  KEY `idx_screen_badcase_reviewed_created_at` (`reviewed`, `created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='条件选股无法满足需求的结构化复盘记录';
