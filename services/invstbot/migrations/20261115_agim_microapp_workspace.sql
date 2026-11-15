-- Explicit Gateway micro-app workspace migration. No serving-time DDL.

CREATE TABLE IF NOT EXISTS invstbot_micro_workspace (
 root_run_id BIGINT PRIMARY KEY,user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,
 app_id VARCHAR(32) NOT NULL,micro_run_id VARCHAR(32) NOT NULL,domain_epoch BIGINT NOT NULL,revision BIGINT NOT NULL,
 files_json MEDIUMTEXT NOT NULL,state_json MEDIUMTEXT NOT NULL,reports_json MEDIUMTEXT NOT NULL,
 control_json MEDIUMTEXT NOT NULL,candidate_json MEDIUMTEXT NULL,updated_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS invstbot_micro_action (
 root_run_id BIGINT NOT NULL,action_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,request_hash CHAR(64) NOT NULL,
 result_json MEDIUMTEXT NOT NULL,revision BIGINT NOT NULL,created_at VARCHAR(40) NOT NULL,
 PRIMARY KEY(root_run_id,action_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
