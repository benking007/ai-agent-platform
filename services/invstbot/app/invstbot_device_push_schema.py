"""Native (APNs/FCM via Expo) push devices of the InvstBot mobile app."""

TABLES = ("invstbot_push_device",)

_MYSQL_TAIL = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"


def schema(mysql=False):
    tail = _MYSQL_TAIL if mysql else ""

    def keys(*items):
        return "".join(f",\n    {kind} {name} ({cols})" for kind, name, cols in items) if mysql else ""

    ddl = f"""
CREATE TABLE IF NOT EXISTS invstbot_push_device (
    id {'BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY' if mysql else 'INTEGER PRIMARY KEY AUTOINCREMENT'},
    user_id BIGINT NOT NULL,
    token VARCHAR(255) NOT NULL,
    token_hash CHAR(64) NOT NULL,
    platform VARCHAR(16) NOT NULL DEFAULT '',
    created_at VARCHAR(32) NOT NULL,
    updated_at VARCHAR(32) NOT NULL{keys(('UNIQUE KEY', 'uq_invstbot_push_device_token', 'token_hash'), ('KEY', 'idx_invstbot_push_device_user', 'user_id'))}
){tail};
"""
    if not mysql:
        ddl += "CREATE UNIQUE INDEX IF NOT EXISTS uq_invstbot_push_device_token ON invstbot_push_device(token_hash);\n"
        ddl += "CREATE INDEX IF NOT EXISTS idx_invstbot_push_device_user ON invstbot_push_device(user_id);\n"
    return ddl
