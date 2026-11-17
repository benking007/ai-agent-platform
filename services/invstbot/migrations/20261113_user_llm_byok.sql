-- InvstBot BYOK: user-supplied LLM providers, models, account default and per-bot override.
CREATE TABLE IF NOT EXISTS user_llm_provider (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT NOT NULL,
    name VARCHAR(64) NOT NULL,
    kind VARCHAR(32) NOT NULL,
    base_url VARCHAR(512) NOT NULL,
    api_key_enc TEXT NOT NULL,
    created_at VARCHAR(32) NOT NULL,
    updated_at VARCHAR(32) NOT NULL,
    KEY idx_user_llm_provider_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS user_llm_model (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT NOT NULL,
    provider_id BIGINT NOT NULL,
    label VARCHAR(64) NOT NULL,
    model_name VARCHAR(128) NOT NULL,
    max_tokens INT NOT NULL,
    context_tokens INT NOT NULL,
    timeout_sec INT NOT NULL,
    enabled TINYINT NOT NULL DEFAULT 1,
    created_at VARCHAR(32) NOT NULL,
    updated_at VARCHAR(32) NOT NULL,
    KEY idx_user_llm_model_user (user_id),
    KEY idx_user_llm_model_provider (provider_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS user_llm_pref (
    user_id BIGINT NOT NULL PRIMARY KEY,
    default_model_id BIGINT NULL,
    updated_at VARCHAR(32) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS bot_llm_model (
    bot_id BIGINT NOT NULL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    model_id BIGINT NOT NULL,
    updated_at VARCHAR(32) NOT NULL,
    KEY idx_bot_llm_model_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
