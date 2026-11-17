"""Inbound webhook triggers for routines (bot-scoped automation tasks)."""

TABLES = ("routine_webhook_delivery", "routine_webhook")

_MYSQL_TAIL = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"


def schema(mysql=False):
    tail = _MYSQL_TAIL if mysql else ""

    def keys(*items):
        return "".join(f",\n    {kind} {name} ({cols})" for kind, name, cols in items) if mysql else ""

    ddl = f"""
CREATE TABLE IF NOT EXISTS routine_webhook (
    id {'BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY' if mysql else 'INTEGER PRIMARY KEY AUTOINCREMENT'},
    hook_id VARCHAR(64) NOT NULL,
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    task_id BIGINT NOT NULL,
    secret_enc TEXT NOT NULL,
    enabled TINYINT NOT NULL DEFAULT 1,
    created_at VARCHAR(32) NOT NULL,
    rotated_at VARCHAR(32) NOT NULL,
    last_delivery_at VARCHAR(32) NULL{keys(('UNIQUE KEY', 'uq_routine_webhook_hook', 'hook_id'), ('UNIQUE KEY', 'uq_routine_webhook_task', 'task_id'), ('KEY', 'idx_routine_webhook_bot', 'user_id, bot_id'))}
){tail};
CREATE TABLE IF NOT EXISTS routine_webhook_delivery (
    hook_id VARCHAR(64) NOT NULL,
    delivery_id VARCHAR(64) NOT NULL,
    received_at VARCHAR(32) NOT NULL,
    run_ref VARCHAR(64) NOT NULL DEFAULT '',
    PRIMARY KEY (hook_id, delivery_id){keys(('KEY', 'idx_routine_webhook_delivery_time', 'hook_id, received_at'))}
){tail};
"""
    if not mysql:
        ddl += "CREATE UNIQUE INDEX IF NOT EXISTS uq_routine_webhook_hook ON routine_webhook(hook_id);\n"
        ddl += "CREATE UNIQUE INDEX IF NOT EXISTS uq_routine_webhook_task ON routine_webhook(task_id);\n"
        ddl += "CREATE INDEX IF NOT EXISTS idx_routine_webhook_bot ON routine_webhook(user_id, bot_id);\n"
        ddl += (
            "CREATE INDEX IF NOT EXISTS idx_routine_webhook_delivery_time "
            "ON routine_webhook_delivery(hook_id, received_at);\n"
        )
    return ddl
