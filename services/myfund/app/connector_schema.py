# -*- coding: utf-8 -*-
"""Connector market DDL. Leaf module so schema files can import it."""

CONNECTOR_TABLES = (
    "user_connection",
    "connector_catalog",
    "connector_oauth_state",
    "connector_oauth_client",
)

SQLITE_CONNECTOR_DDL = """
CREATE TABLE IF NOT EXISTS connector_catalog (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL,
    transport TEXT NOT NULL,
    auth TEXT NOT NULL,
    endpoint_url TEXT NOT NULL DEFAULT '',
    availability TEXT NOT NULL DEFAULT 'stub',
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS user_connection (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    slug TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'connected',
    credential_enc TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    tools_json TEXT NOT NULL DEFAULT '[]',
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    UNIQUE (user_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_user_connection_user ON user_connection(user_id);

CREATE TABLE IF NOT EXISTS connector_oauth_state (
    nonce TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    slug TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    consumed INTEGER NOT NULL DEFAULT 0,
    pkce_verifier TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_connector_oauth_user ON connector_oauth_state(user_id);

CREATE TABLE IF NOT EXISTS connector_oauth_client (
    slug TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    client_secret_enc TEXT NOT NULL DEFAULT '',
    redirect_uri TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);
"""

MYSQL_CONNECTOR_DDL = """
CREATE TABLE IF NOT EXISTS connector_catalog (
    slug VARCHAR(64) NOT NULL,
    name VARCHAR(128) NOT NULL,
    summary VARCHAR(1024) NOT NULL DEFAULT '',
    category VARCHAR(64) NOT NULL,
    transport VARCHAR(16) NOT NULL,
    auth VARCHAR(16) NOT NULL,
    endpoint_url VARCHAR(512) NOT NULL DEFAULT '',
    availability VARCHAR(16) NOT NULL DEFAULT 'stub',
    sort_order INT NOT NULL DEFAULT 0,
    PRIMARY KEY (slug)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS user_connection (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    slug VARCHAR(64) NOT NULL,
    enabled TINYINT(1) NOT NULL DEFAULT 1,
    status VARCHAR(16) NOT NULL DEFAULT 'connected',
    credential_enc TEXT NOT NULL,
    session_id VARCHAR(128) NOT NULL DEFAULT '',
    tools_json MEDIUMTEXT NOT NULL,
    last_error VARCHAR(512) NOT NULL DEFAULT '',
    created_at VARCHAR(32) NOT NULL DEFAULT '',
    updated_at VARCHAR(32) NOT NULL DEFAULT '',
    PRIMARY KEY (id),
    UNIQUE KEY uq_user_connection (user_id, slug),
    KEY idx_user_connection_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS connector_oauth_state (
    nonce VARCHAR(64) NOT NULL,
    user_id BIGINT NOT NULL,
    slug VARCHAR(64) NOT NULL,
    expires_at VARCHAR(32) NOT NULL,
    consumed TINYINT(1) NOT NULL DEFAULT 0,
    pkce_verifier VARCHAR(160) NOT NULL DEFAULT '',
    PRIMARY KEY (nonce),
    KEY idx_connector_oauth_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS connector_oauth_client (
    slug VARCHAR(64) NOT NULL,
    client_id VARCHAR(255) NOT NULL,
    client_secret_enc TEXT NOT NULL,
    redirect_uri VARCHAR(512) NOT NULL DEFAULT '',
    created_at VARCHAR(32) NOT NULL DEFAULT '',
    PRIMARY KEY (slug)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
"""
