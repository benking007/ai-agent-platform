"""Durable one-time codes shared by the portal SSO workers."""


def schema(mysql=False):
    indexes = ", KEY idx_data_platform_code_user (user_id,expires_at), KEY idx_data_platform_code_expiry (expires_at)" if mysql else ""
    ddl = """
CREATE TABLE IF NOT EXISTS data_platform_authorization_code (
    code_hash VARCHAR(64) PRIMARY KEY,
    user_id BIGINT NOT NULL,
    token_version BIGINT NOT NULL,
    code_challenge VARCHAR(43) NOT NULL,
    expires_at BIGINT NOT NULL,
    consumed_at BIGINT NULL
""" + indexes + ")" + (" ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci" if mysql else "") + ";\n"
    if not mysql:
        ddl += "CREATE INDEX IF NOT EXISTS idx_data_platform_code_user ON data_platform_authorization_code(user_id,expires_at);\n"
        ddl += "CREATE INDEX IF NOT EXISTS idx_data_platform_code_expiry ON data_platform_authorization_code(expires_at);\n"
    return ddl
