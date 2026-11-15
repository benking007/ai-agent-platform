-- Explicit micro-app native authority migration. No serving-process DDL.

CREATE TABLE IF NOT EXISTS invstbot_microapp_actor (
 app_id VARCHAR(32) COLLATE utf8mb4_bin PRIMARY KEY,user_id BIGINT NOT NULL,source_bot_id BIGINT NULL,
 execution_bot_id BIGINT NOT NULL UNIQUE,created_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS invstbot_microapp_run (
 micro_run_id VARCHAR(32) COLLATE utf8mb4_bin PRIMARY KEY,root_run_id BIGINT NOT NULL UNIQUE,app_id VARCHAR(32) COLLATE utf8mb4_bin NOT NULL,
 user_id BIGINT NOT NULL,source_bot_id BIGINT NULL,execution_bot_id BIGINT NOT NULL,
 runtime_version VARCHAR(128) NOT NULL,instance_id VARCHAR(128) NOT NULL,
 mode VARCHAR(16) NOT NULL,base_run_id VARCHAR(32) COLLATE utf8mb4_bin NULL,base_version BIGINT NULL,base_hash CHAR(64) NULL,
 request_hash CHAR(64) NOT NULL,domain_epoch BIGINT NOT NULL DEFAULT 0,
 worker_token VARCHAR(64) NULL,workspace MEDIUMTEXT NOT NULL,status VARCHAR(24) NOT NULL,
 terminal_json MEDIUMTEXT NULL,error_code VARCHAR(64) NULL,
 created_at VARCHAR(40) NOT NULL,updated_at VARCHAR(40) NOT NULL,KEY idx_microapp_domain_active(status,root_run_id),KEY idx_microapp_domain_owner(user_id,app_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
