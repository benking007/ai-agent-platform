-- P1 mybot route correction: gold samples + optional corrected flag on audit.
-- MySQL 8.0-safe: additive CREATE / ADD COLUMN. 可重复执行。
-- Startup also attempts CREATE when the service account can DDL.
-- 纠偏只写样例，不改关键词表或题库 criteria。请勿把 MYBOT_DECISION_ROUTING 改成 on。

CREATE TABLE IF NOT EXISTS route_example (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    text            TEXT NOT NULL,
    gold_route      VARCHAR(32) NOT NULL,
    source          VARCHAR(32) NOT NULL,
    status          VARCHAR(32) NOT NULL DEFAULT 'pending_review',
    bot_id          BIGINT NULL,
    user_id         BIGINT NULL,
    decision_id     BIGINT NULL,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_route_example_gold (gold_route, status),
    KEY idx_route_example_dedupe (gold_route, text(191))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

SET @route_example_corrected_exists := (
    SELECT COUNT(*)
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'mybot_route_decision'
      AND COLUMN_NAME = 'corrected'
);
SET @route_example_corrected_sql := IF(
    @route_example_corrected_exists = 0,
    'ALTER TABLE mybot_route_decision ADD COLUMN corrected TINYINT(1) NOT NULL DEFAULT 0',
    'SELECT 1'
);
PREPARE route_example_corrected_stmt FROM @route_example_corrected_sql;
EXECUTE route_example_corrected_stmt;
DEALLOCATE PREPARE route_example_corrected_stmt;
