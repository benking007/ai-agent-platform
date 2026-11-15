-- Explicit additive migration. Runtime roles do not create this table.
CREATE TABLE IF NOT EXISTS invstbot_service_command (
 id VARCHAR(36) PRIMARY KEY, user_id BIGINT NOT NULL, token_version BIGINT NOT NULL,
 request_key VARCHAR(128) NOT NULL, request_hash VARCHAR(64) NOT NULL,
 kind VARCHAR(32) NOT NULL, payload_json MEDIUMTEXT NOT NULL,
 status VARCHAR(16) NOT NULL, owner VARCHAR(64) NULL, lease_until VARCHAR(40) NULL,
 result_json MEDIUMTEXT NULL, created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL,
 expires_at VARCHAR(40) NOT NULL, UNIQUE(user_id,request_key),
 KEY idx_service_command_queue(status,created_at,id),
 KEY idx_service_command_lease(status,lease_until),
 KEY idx_service_command_owner(user_id,status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Durable lightweight subscription events for split API replicas.
CREATE TABLE IF NOT EXISTS invstbot_user_event (
 seq BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL, run_id BIGINT NOT NULL,
 kind VARCHAR(24) NOT NULL, source VARCHAR(32) NOT NULL, status VARCHAR(24) NOT NULL,
 created_at VARCHAR(40) NOT NULL, title VARCHAR(128) NOT NULL,
 UNIQUE(user_id,run_id,kind), KEY idx_invstbot_user_event_cursor(user_id,seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
