"""Tables for user-supplied (BYOK) LLM providers and model choices."""

TABLES = ("bot_llm_model", "user_llm_pref", "user_llm_model", "user_llm_provider")

# Columns added after 20261113_user_llm_byok.sql; that migration's CREATE stays as shipped.
EXTRA_COLUMNS = {
    "user_llm_model": {"supports_vision": "TINYINT NOT NULL DEFAULT 0"},
}


def ensure_sqlite_columns(conn) -> None:
    for table, columns in EXTRA_COLUMNS.items():
        actual = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if not actual:
            continue
        for name, declaration in columns.items():
            if name not in actual:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")

_MYSQL_TAIL = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"


def schema(mysql=False):
    tail = _MYSQL_TAIL if mysql else ""

    def keys(*items):
        return "".join(f",\n    KEY {name} ({cols})" for name, cols in items) if mysql else ""

    ddl = f"""
CREATE TABLE IF NOT EXISTS user_llm_provider (
    id {'BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY' if mysql else 'INTEGER PRIMARY KEY AUTOINCREMENT'},
    user_id BIGINT NOT NULL,
    name VARCHAR(64) NOT NULL,
    kind VARCHAR(32) NOT NULL,
    base_url VARCHAR(512) NOT NULL,
    api_key_enc TEXT NOT NULL,
    created_at VARCHAR(32) NOT NULL,
    updated_at VARCHAR(32) NOT NULL{keys(('idx_user_llm_provider_user', 'user_id'))}
){tail};
CREATE TABLE IF NOT EXISTS user_llm_model (
    id {'BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY' if mysql else 'INTEGER PRIMARY KEY AUTOINCREMENT'},
    user_id BIGINT NOT NULL,
    provider_id BIGINT NOT NULL,
    label VARCHAR(64) NOT NULL,
    model_name VARCHAR(128) NOT NULL,
    max_tokens INT NOT NULL,
    context_tokens INT NOT NULL,
    timeout_sec INT NOT NULL,
    enabled TINYINT NOT NULL DEFAULT 1,
    created_at VARCHAR(32) NOT NULL,
    updated_at VARCHAR(32) NOT NULL{keys(('idx_user_llm_model_user', 'user_id'), ('idx_user_llm_model_provider', 'provider_id'))}
){tail};
CREATE TABLE IF NOT EXISTS user_llm_pref (
    user_id BIGINT NOT NULL PRIMARY KEY,
    default_model_id BIGINT NULL,
    updated_at VARCHAR(32) NOT NULL
){tail};
CREATE TABLE IF NOT EXISTS bot_llm_model (
    bot_id BIGINT NOT NULL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    model_id BIGINT NOT NULL,
    updated_at VARCHAR(32) NOT NULL{keys(('idx_bot_llm_model_user', 'user_id'))}
){tail};
"""
    if not mysql:
        ddl += "CREATE INDEX IF NOT EXISTS idx_user_llm_provider_user ON user_llm_provider(user_id);\n"
        ddl += "CREATE INDEX IF NOT EXISTS idx_user_llm_model_user ON user_llm_model(user_id);\n"
        ddl += "CREATE INDEX IF NOT EXISTS idx_user_llm_model_provider ON user_llm_model(provider_id);\n"
        ddl += "CREATE INDEX IF NOT EXISTS idx_bot_llm_model_user ON bot_llm_model(user_id);\n"
    return ddl
