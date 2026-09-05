-- Phase 1-4 additive-only audit table for mirror -> canonical shadow reads.
CREATE TABLE IF NOT EXISTS shadow_read_audit (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  route_path VARCHAR(191) NOT NULL,
  source_key VARCHAR(64) NOT NULL,
  read_mode VARCHAR(16) NOT NULL,
  ts_code VARCHAR(64) NULL,
  window_start VARCHAR(16) NULL,
  window_end VARCHAR(16) NULL,
  mirror_count INT UNSIGNED NOT NULL DEFAULT 0,
  canonical_count INT UNSIGNED NOT NULL DEFAULT 0,
  matched INT UNSIGNED NOT NULL DEFAULT 0,
  missing_in_canonical INT UNSIGNED NOT NULL DEFAULT 0,
  canonical_only INT UNSIGNED NOT NULL DEFAULT 0 COMMENT 'improvement; not a value_diff',
  value_diff INT UNSIGNED NOT NULL DEFAULT 0,
  status VARCHAR(32) NOT NULL,
  samples_json JSON NULL,
  error_message VARCHAR(512) NULL,
  duration_ms INT UNSIGNED NOT NULL DEFAULT 0,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id),
  KEY idx_shadow_audit_created (created_at),
  KEY idx_shadow_audit_source_created (source_key, created_at),
  KEY idx_shadow_audit_path_created (route_path, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='Phase 1-4 mirror/canonical shadow read aggregate audit';
