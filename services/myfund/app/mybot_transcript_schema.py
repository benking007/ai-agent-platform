"""Create-only transcript checkpoint schema shared by startup and migrations."""

SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS mybot_transcript_compaction (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    bot_id INTEGER NOT NULL,
    run_id INTEGER NOT NULL,
    session_id INTEGER,
    scope TEXT NOT NULL CHECK(scope IN ('session','run')),
    source_digest TEXT NOT NULL,
    summary TEXT NOT NULL,
    first_kept_entry_id INTEGER,
    cursor_exclusive INTEGER,
    tokens_before INTEGER NOT NULL,
    reason TEXT NOT NULL,
    source_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id,bot_id,run_id,scope,source_digest)
)
"""
SQLITE_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_mybot_transcript_session ON mybot_transcript_compaction(session_id,id)",
    "CREATE INDEX IF NOT EXISTS idx_mybot_transcript_run ON mybot_transcript_compaction(run_id,id)",
)
MYSQL_DDL = """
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""
