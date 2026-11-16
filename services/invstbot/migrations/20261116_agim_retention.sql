
CREATE TABLE IF NOT EXISTS invstbot_retention_tombstone (
 target_type VARCHAR(24) COLLATE utf8mb4_bin NOT NULL,target_id VARCHAR(191) COLLATE utf8mb4_bin NOT NULL,
 user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,run_id BIGINT NOT NULL,
 sha256 CHAR(64) NOT NULL,bytes_count BIGINT NOT NULL,metadata_json MEDIUMTEXT NOT NULL,
 retired_at VARCHAR(40) NOT NULL,PRIMARY KEY(target_type,target_id),KEY idx_retention_root(user_id,bot_id,run_id,target_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS invstbot_retention_cursor (
 scope VARCHAR(64) COLLATE utf8mb4_bin PRIMARY KEY,last_run_id BIGINT NOT NULL,last_item_id VARCHAR(191) COLLATE utf8mb4_bin NOT NULL DEFAULT '',updated_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS invstbot_retention_session (
 session_id VARCHAR(128) COLLATE utf8mb4_bin PRIMARY KEY,user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,
 generation_key CHAR(64) NOT NULL,session_revision BIGINT NOT NULL,checkpoint_json MEDIUMTEXT NULL,
 anchor_json MEDIUMTEXT NOT NULL,control_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,status VARCHAR(24) NOT NULL,
 lease_owner VARCHAR(128) COLLATE utf8mb4_bin NULL,lease_until VARCHAR(40) NULL,attempts BIGINT NOT NULL DEFAULT 0,
 next_attempt_at VARCHAR(40) NOT NULL,accepted_json MEDIUMTEXT NULL,created_at VARCHAR(40) NOT NULL,updated_at VARCHAR(40) NOT NULL,KEY idx_retention_session_queue(status,next_attempt_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE INDEX idx_gateway_grant_object ON invstbot_gateway_grant(object_id,execution_id);
CREATE INDEX idx_retention_child_session ON invstbot_harness_child(session_id,parent_execution_id);
CREATE INDEX idx_retention_binding_session ON invstbot_harness_binding(session_id,run_id);
CREATE INDEX idx_retention_child_run ON invstbot_harness_child(run_id,execution_id);
CREATE INDEX idx_retention_delivery_execution ON invstbot_engine_delivery(execution_id,status,kind);
