"""InvstBot approvals: per-Bot approval profile and the tool-call approval ledger."""

TABLES = ("invstbot_tool_approval", "invstbot_approval_policy")

_MYSQL_TAIL = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"


def schema(mysql=False):
    tail = _MYSQL_TAIL if mysql else ""
    long_text = "MEDIUMTEXT" if mysql else "TEXT"

    def keys(*items):
        return "".join(f",\n    KEY {name} ({cols})" for name, cols in items) if mysql else ""

    ddl = f"""
CREATE TABLE IF NOT EXISTS invstbot_approval_policy (
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    mode VARCHAR(16) NOT NULL DEFAULT 'auto',
    allow_json TEXT NOT NULL,
    block_json TEXT NOT NULL,
    external_strict TINYINT NOT NULL DEFAULT 1,
    updated_at VARCHAR(32) NOT NULL,
    PRIMARY KEY (user_id, bot_id)
){tail};
CREATE TABLE IF NOT EXISTS invstbot_tool_approval (
    id {'BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY' if mysql else 'INTEGER PRIMARY KEY AUTOINCREMENT'},
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    run_id BIGINT NOT NULL,
    tool VARCHAR(160) NOT NULL,
    category VARCHAR(32) NOT NULL,
    origin VARCHAR(32) NOT NULL DEFAULT '',
    reason VARCHAR(64) NOT NULL DEFAULT '',
    arguments_json {long_text} NOT NULL,
    arguments_hash CHAR(64) NOT NULL,
    turn_json TEXT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending',
    result_text {long_text} NULL,
    actor VARCHAR(32) NULL,
    created_at VARCHAR(32) NOT NULL,
    decided_at VARCHAR(32) NULL,
    executed_at VARCHAR(32) NULL{keys(('idx_invstbot_tool_approval_run', 'run_id, status'), ('idx_invstbot_tool_approval_bot', 'user_id, bot_id, status'))}
){tail};
"""
    if not mysql:
        ddl += "CREATE INDEX IF NOT EXISTS idx_invstbot_tool_approval_run ON invstbot_tool_approval(run_id, status);\n"
        ddl += (
            "CREATE INDEX IF NOT EXISTS idx_invstbot_tool_approval_bot "
            "ON invstbot_tool_approval(user_id, bot_id, status);\n"
        )
    return ddl
