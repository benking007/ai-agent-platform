-- Phase 1-5 additive-only audit/DLQ for mirror-first canonical dual writes.
CREATE TABLE IF NOT EXISTS shadow_write_audit (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  ingest_run_id CHAR(36) NOT NULL,
  source_key VARCHAR(64) NOT NULL,
  lineage_source VARCHAR(32) NOT NULL,
  mirror_table VARCHAR(64) NULL,
  canonical_table VARCHAR(64) NULL,
  status VARCHAR(16) NOT NULL,
  row_count INT UNSIGNED NOT NULL DEFAULT 0,
  mapped_count INT UNSIGNED NOT NULL DEFAULT 0,
  skipped_count INT UNSIGNED NOT NULL DEFAULT 0,
  error_class VARCHAR(128) NULL,
  error_message VARCHAR(512) NULL,
  payload_json LONGTEXT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  resolved_at DATETIME(6) NULL,
  PRIMARY KEY (id),
  KEY idx_shadow_write_status_created (status, created_at),
  KEY idx_shadow_write_run (ingest_run_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='Phase 1-5 canonical write failure/skip audit and replay payload';
