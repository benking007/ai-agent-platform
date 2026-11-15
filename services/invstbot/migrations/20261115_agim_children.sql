-- Explicit W5 child authority/private transport migration. Never serving-process DDL.

CREATE TABLE IF NOT EXISTS invstbot_harness_child (
 execution_id VARCHAR(128) COLLATE utf8mb4_bin PRIMARY KEY, child_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,command_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
 user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,run_id BIGINT NOT NULL,parent_run_id BIGINT NOT NULL,
 parent_execution_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,parent_execution_owner VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,parent_fencing_token BIGINT NOT NULL,
 session_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,execution_owner VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,fencing_token BIGINT NOT NULL,issued_fencing_token BIGINT NOT NULL,
 runtime_version VARCHAR(191) NOT NULL,protocol_version INT NOT NULL,billing_owner VARCHAR(64) NOT NULL,instance_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
 goal_revision BIGINT NOT NULL,plan_version BIGINT NOT NULL,task_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,task_revision BIGINT NOT NULL,task_state_version BIGINT NOT NULL,
 root_budget_ref VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,task_slice_ref VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,depth INT NOT NULL,
 input_ref VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,plan_ref VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,capabilities_ref VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,policy_ref VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,limits_ref VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,model_binding_ref VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
 status VARCHAR(24) NOT NULL,lease_until VARCHAR(32) NOT NULL,absolute_expires_at VARCHAR(32) NOT NULL,active_deadline VARCHAR(32) NOT NULL,
 request_hash CHAR(64) NOT NULL,control_owner VARCHAR(128) COLLATE utf8mb4_bin NULL,control_lease_until VARCHAR(32) NULL,
 candidate_json MEDIUMTEXT NULL,candidate_live INT NOT NULL DEFAULT 0,result_json MEDIUMTEXT NULL,joined_at VARCHAR(32) NULL,error_code VARCHAR(128) NULL,
 created_at VARCHAR(32) NOT NULL,updated_at VARCHAR(32) NOT NULL,
 UNIQUE(parent_execution_id,child_id),UNIQUE(user_id,bot_id,run_id,command_id),KEY idx_harness_child_pending(status,control_lease_until),KEY idx_harness_child_parent(parent_execution_id,status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS invstbot_child_runtime (
 execution_id VARCHAR(128) COLLATE utf8mb4_bin PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,run_id BIGINT NOT NULL,
 descriptor_json LONGTEXT NOT NULL,descriptor_sha256 CHAR(64) NOT NULL,
 event_seq BIGINT NOT NULL DEFAULT 0,event_bytes BIGINT NOT NULL DEFAULT 0,
 checkpoint_json LONGTEXT NULL,snapshot_json LONGTEXT NULL,
 answer_revision BIGINT NOT NULL DEFAULT 0,answer_text LONGTEXT NOT NULL,
 native_status VARCHAR(24) NOT NULL,terminal_json LONGTEXT NULL,
 created_at VARCHAR(40) NOT NULL,updated_at VARCHAR(40) NOT NULL, KEY idx_child_runtime_active(native_status,execution_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS invstbot_child_delivery (
 message_id VARCHAR(128) COLLATE utf8mb4_bin PRIMARY KEY, execution_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
 user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,run_id BIGINT NOT NULL,
 kind VARCHAR(16) NOT NULL,payload_json LONGTEXT NOT NULL,payload_sha256 CHAR(64) NOT NULL,
 status VARCHAR(16) NOT NULL,attempts BIGINT NOT NULL DEFAULT 0,next_attempt_at VARCHAR(40) NOT NULL,
 lease_owner VARCHAR(64) NULL,lease_until VARCHAR(40) NULL,error_code VARCHAR(64) NULL,
 created_at VARCHAR(40) NOT NULL,updated_at VARCHAR(40) NOT NULL, KEY idx_child_delivery_queue(status,next_attempt_at), KEY idx_child_delivery_lease(status,lease_until), KEY idx_child_delivery_execution(execution_id,status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS invstbot_child_event (
 execution_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,event_seq BIGINT NOT NULL,
 payload_sha256 CHAR(64) NOT NULL,payload_json LONGTEXT NOT NULL,accepted_live INTEGER NOT NULL,
 created_at VARCHAR(40) NOT NULL,PRIMARY KEY(execution_id,event_seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
