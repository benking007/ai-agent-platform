-- P2-A6: immutable automation task definition/task.json snapshots.
-- MySQL 8 / MariaDB compatible and safe to re-run.

SET @has_definition_version := (
    SELECT COUNT(*)
    FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automation_task'
      AND COLUMN_NAME = 'definition_version'
);
SET @add_definition_version := IF(
    @has_definition_version = 0,
    'ALTER TABLE automation_task ADD COLUMN definition_version BIGINT NOT NULL DEFAULT 0',
    'SELECT 1'
);
PREPARE automation_definition_version_stmt FROM @add_definition_version;
EXECUTE automation_definition_version_stmt;
DEALLOCATE PREPARE automation_definition_version_stmt;

CREATE TABLE IF NOT EXISTS automation_task_version (
    id                   BIGINT NOT NULL AUTO_INCREMENT,
    task_id              BIGINT NOT NULL,
    user_id              BIGINT NOT NULL,
    version              BIGINT NOT NULL,
    content_json         LONGTEXT NOT NULL,
    content_hash         CHAR(64) NOT NULL,
    strategy_revision_id BIGINT NULL,
    created_by           VARCHAR(64) NOT NULL DEFAULT 'system',
    change_note          VARCHAR(2048) NOT NULL DEFAULT '',
    created_at           VARCHAR(32) NOT NULL DEFAULT (DATE_FORMAT(NOW(), '%Y-%m-%d %H:%i:%s')),
    PRIMARY KEY (id),
    UNIQUE KEY uq_automation_task_version (task_id, version),
    KEY idx_automation_task_version_user (user_id, task_id, version),
    CONSTRAINT fk_automation_task_version_task
        FOREIGN KEY (task_id) REFERENCES automation_task(id) ON DELETE CASCADE,
    CONSTRAINT fk_automation_task_version_user
        FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
