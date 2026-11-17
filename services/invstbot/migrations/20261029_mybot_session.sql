-- 主会话 transcript：user×bot 一条元数据 + 追加条目。
-- 给模型续聊。mybot_run 仍是页面时间线。
-- MySQL 8.0：只 CREATE TABLE IF NOT EXISTS，不改已有行。
-- 不改 MYBOT_DECISION_ROUTING / CUTOVER。便签表不在这里。
-- 启动时 ensure_mybot_session_schema 也会建这两张表。

CREATE TABLE IF NOT EXISTS mybot_session (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    compact_summary MEDIUMTEXT NOT NULL,
    first_kept_entry_id BIGINT NOT NULL DEFAULT 0,
    compact_pending TINYINT NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mybot_session_owner (user_id, bot_id),
    KEY idx_mybot_session_bot (bot_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_session_entry (
    id BIGINT NOT NULL AUTO_INCREMENT,
    session_id BIGINT NOT NULL,
    run_id BIGINT NULL,
    role VARCHAR(16) NOT NULL,
    content MEDIUMTEXT NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mybot_session_entry_run_role (run_id, role),
    KEY idx_mybot_session_entry_tail (session_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
