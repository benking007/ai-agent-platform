-- P2/P3 mybot route review + criteria publish + model release.
-- MySQL 8.0-safe: additive CREATE TABLE IF NOT EXISTS.
-- Startup also attempts CREATE when the service account can DDL.
-- 代码支持 MYBOT_DECISION_ROUTING=on，但不要在本变更把生产改成 on。

CREATE TABLE IF NOT EXISTS route_question_bank (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    version         VARCHAR(32) NOT NULL,
    status          VARCHAR(32) NOT NULL,
    questions_json  MEDIUMTEXT NOT NULL,
    source          VARCHAR(32) NOT NULL DEFAULT 'builtin',
    created_by      BIGINT NULL,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_route_question_bank_version (version),
    KEY idx_route_question_bank_status (status, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS route_model_release (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    bank_version    VARCHAR(32) NOT NULL,
    backend         VARCHAR(32) NOT NULL,
    checkpoint      VARCHAR(255) NULL,
    metrics_json    TEXT NOT NULL,
    active          TINYINT(1) NOT NULL DEFAULT 0,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_route_model_release_active (active, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
