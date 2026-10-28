-- Notion OAuth：动态注册得到的 client 只进这张表，密钥列是密文。
-- pkce_verifier 由 ensure_connector_schema 在旧库上补列，不在这里 ALTER，避免重复执行失败。
-- 不改 MYBOT_DECISION_ROUTING / CUTOVER。不要把 client secret 写进本文件。

CREATE TABLE IF NOT EXISTS connector_oauth_client (
    slug VARCHAR(64) NOT NULL,
    client_id VARCHAR(255) NOT NULL,
    client_secret_enc TEXT NOT NULL,
    redirect_uri VARCHAR(512) NOT NULL DEFAULT '',
    created_at VARCHAR(32) NOT NULL DEFAULT '',
    PRIMARY KEY (slug)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
