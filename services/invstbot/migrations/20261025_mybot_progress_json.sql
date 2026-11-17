-- Jev UX: short LLM-polished progress bubbles around ExpertCall dispatch
-- and delivery. Side channel on mybot_run; does not change answer / cards /
-- HistoryPack H0/H1 / compose_dispatch_brief / MYBOT_DECISION_ROUTING.
-- MySQL 8.0-safe: ADD COLUMN only when missing. Startup also ALTER via
-- _ensure_mybot_run_progress_column / extras. Default UX flag MYBOT_PROGRESS_ACK=1.

SET @mybot_run_progress_json_exists := (
    SELECT COUNT(*)
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'mybot_run'
      AND COLUMN_NAME = 'progress_json'
);
SET @mybot_run_progress_json_sql := IF(
    @mybot_run_progress_json_exists = 0,
    'ALTER TABLE mybot_run ADD COLUMN progress_json TEXT NULL',
    'SELECT 1'
);
PREPARE mybot_run_progress_json_stmt FROM @mybot_run_progress_json_sql;
EXECUTE mybot_run_progress_json_stmt;
DEALLOCATE PREPARE mybot_run_progress_json_stmt;
