-- L2 model transcript checkpoints. Append-only private source and summary;
-- does not rewrite mybot_run or original mybot_session_entry rows.
-- MySQL 8.0 create-only migration; startup ensure is also idempotent.

CREATE TABLE IF NOT EXISTS mybot_transcript_compaction (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    run_id BIGINT NOT NULL,
    session_id BIGINT NULL,
    scope VARCHAR(16) NOT NULL,
    source_digest VARCHAR(64) NOT NULL,
    summary LONGTEXT NOT NULL,
    first_kept_entry_id BIGINT NULL,
    cursor_exclusive BIGINT NULL,
    tokens_before BIGINT NOT NULL,
    reason VARCHAR(128) NOT NULL,
    source_json LONGTEXT NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_mybot_transcript_source(user_id,bot_id,run_id,scope,source_digest),
    KEY idx_mybot_transcript_session(session_id,id),
    KEY idx_mybot_transcript_run(run_id,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
