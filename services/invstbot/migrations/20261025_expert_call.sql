-- L2 expert call façade: per-bot mount switch + idempotent call ledger.
-- MySQL 8.0.30-safe: additive ADD COLUMN / CREATE TABLE, no CHECK, no IF NOT EXISTS on ALTER.
-- Startup also attempts these when the service account can ALTER/CREATE.
-- Existing bots default to mounted so current mybot messages stay available.

ALTER TABLE mybot ADD COLUMN expert_mounted TINYINT(1) NOT NULL DEFAULT 1;

CREATE TABLE IF NOT EXISTS expert_call (
    id               VARCHAR(64) NOT NULL,
    user_id          BIGINT NOT NULL,
    bot_id           BIGINT NOT NULL,
    session_id       VARCHAR(128) NULL,
    idempotency_key  VARCHAR(128) NOT NULL,
    request_hash     CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    status           VARCHAR(32) NOT NULL,
    answer_json      MEDIUMTEXT NULL,
    error_json       TEXT NULL,
    billing_json     TEXT NULL,
    tool_trace_json  TEXT NULL,
    created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_expert_call_user_key (user_id, idempotency_key),
    KEY idx_expert_call_bot (bot_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
