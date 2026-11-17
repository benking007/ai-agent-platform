-- P0 mybot Jev-style shadow audit: persist bank answers without changing live route.
-- MySQL 8.0-safe: additive CREATE TABLE IF NOT EXISTS, no CHECK.
-- Startup also attempts this when the service account can CREATE.

CREATE TABLE IF NOT EXISTS mybot_route_decision (
    id                  BIGINT NOT NULL AUTO_INCREMENT,
    run_id              BIGINT NOT NULL,
    bank_version        VARCHAR(32) NOT NULL,
    answers_json        TEXT NOT NULL,
    confidence          DOUBLE NOT NULL,
    shadow_destination  VARCHAR(32) NOT NULL,
    live_destination    VARCHAR(16) NOT NULL,
    fallback            TINYINT(1) NOT NULL DEFAULT 0,
    created_at          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_mybot_route_decision_run (run_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
