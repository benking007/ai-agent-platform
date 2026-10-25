-- P1 mybot dispatch brief: additive request_json on expert_call.
-- Stores user_text / brief_version / brief_fallback for audit.
-- input_text (the brief) remains the hashed prompt; this column is a side channel.
-- MySQL 8.0-safe: ADD COLUMN only when missing. Startup also ALTER via
-- ensure_expert_call_schema. Do not change MYBOT_DECISION_ROUTING.

SET @expert_call_request_json_exists := (
    SELECT COUNT(*)
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'expert_call'
      AND COLUMN_NAME = 'request_json'
);
SET @expert_call_request_json_sql := IF(
    @expert_call_request_json_exists = 0,
    'ALTER TABLE expert_call ADD COLUMN request_json MEDIUMTEXT NULL',
    'SELECT 1'
);
PREPARE expert_call_request_json_stmt FROM @expert_call_request_json_sql;
EXECUTE expert_call_request_json_stmt;
DEALLOCATE PREPARE expert_call_request_json_stmt;
