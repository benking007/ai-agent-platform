-- MyBot 模型目录与本地回合流式事件。
-- catalog 把 MyBot 行和 MyFund is_default 分开；mybot_model_pref 记录
-- MyBot 当前使用的 key。stream_json 只存可重放的 SSE 事件，终态正文仍在 answer。
-- 不改 MYBOT_DECISION_ROUTING / CUTOVER。

SET @model_catalog_exists := (
    SELECT COUNT(*)
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'model'
      AND COLUMN_NAME = 'catalog'
);
SET @model_catalog_sql := IF(
    @model_catalog_exists = 0,
    'ALTER TABLE model ADD COLUMN catalog VARCHAR(16) NOT NULL DEFAULT ''myfund''',
    'SELECT 1'
);
PREPARE model_catalog_stmt FROM @model_catalog_sql;
EXECUTE model_catalog_stmt;
DEALLOCATE PREPARE model_catalog_stmt;

SET @model_catalog_idx := (
    SELECT COUNT(*)
    FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'model'
      AND INDEX_NAME = 'idx_model_catalog'
);
SET @model_catalog_idx_sql := IF(
    @model_catalog_idx = 0,
    'ALTER TABLE model ADD INDEX idx_model_catalog (catalog, enabled, is_default)',
    'SELECT 1'
);
PREPARE model_catalog_idx_stmt FROM @model_catalog_idx_sql;
EXECUTE model_catalog_idx_stmt;
DEALLOCATE PREPARE model_catalog_idx_stmt;

CREATE TABLE IF NOT EXISTS mybot_model_pref (
    id BIGINT NOT NULL,
    selected_key VARCHAR(64) NOT NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

SET @mybot_run_stream_json_exists := (
    SELECT COUNT(*)
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'mybot_run'
      AND COLUMN_NAME = 'stream_json'
);
SET @mybot_run_stream_json_sql := IF(
    @mybot_run_stream_json_exists = 0,
    'ALTER TABLE mybot_run ADD COLUMN stream_json MEDIUMTEXT NULL',
    'SELECT 1'
);
PREPARE mybot_run_stream_json_stmt FROM @mybot_run_stream_json_sql;
EXECUTE mybot_run_stream_json_stmt;
DEALLOCATE PREPARE mybot_run_stream_json_stmt;
