-- InvstBot Approvals: per-Bot approval profile (never / auto / ask + allow / block)
-- and the ledger of tool calls paused for user approval inside a WorkTurn.
CREATE TABLE IF NOT EXISTS invstbot_approval_policy (
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    mode VARCHAR(16) NOT NULL DEFAULT 'auto',
    allow_json TEXT NOT NULL,
    block_json TEXT NOT NULL,
    external_strict TINYINT NOT NULL DEFAULT 1,
    updated_at VARCHAR(32) NOT NULL,
    PRIMARY KEY (user_id, bot_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS invstbot_tool_approval (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    run_id BIGINT NOT NULL,
    tool VARCHAR(160) NOT NULL,
    category VARCHAR(32) NOT NULL,
    origin VARCHAR(32) NOT NULL DEFAULT '',
    reason VARCHAR(64) NOT NULL DEFAULT '',
    arguments_json MEDIUMTEXT NOT NULL,
    arguments_hash CHAR(64) NOT NULL,
    turn_json TEXT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending',
    result_text MEDIUMTEXT NULL,
    actor VARCHAR(32) NULL,
    created_at VARCHAR(32) NOT NULL,
    decided_at VARCHAR(32) NULL,
    executed_at VARCHAR(32) NULL,
    KEY idx_invstbot_tool_approval_run (run_id, status),
    KEY idx_invstbot_tool_approval_bot (user_id, bot_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
