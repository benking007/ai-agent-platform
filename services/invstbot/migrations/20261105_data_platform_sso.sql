CREATE TABLE IF NOT EXISTS data_platform_authorization_code (
    code_hash VARCHAR(64) PRIMARY KEY,
    user_id BIGINT NOT NULL,
    token_version BIGINT NOT NULL,
    code_challenge VARCHAR(43) NOT NULL,
    expires_at BIGINT NOT NULL,
    consumed_at BIGINT NULL,
    KEY idx_data_platform_code_user (user_id, expires_at),
    KEY idx_data_platform_code_expiry (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
