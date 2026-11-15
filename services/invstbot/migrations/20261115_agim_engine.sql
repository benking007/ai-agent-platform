-- Explicit additive engine migration. No serving-process DDL.

CREATE TABLE IF NOT EXISTS invstbot_engine_session (
 session_id VARCHAR(128) COLLATE utf8mb4_bin PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 generation_key CHAR(64) NOT NULL, runtime_pin VARCHAR(128) NOT NULL,
 instance_id VARCHAR(128) NOT NULL, session_revision BIGINT NOT NULL DEFAULT 0,
 checkpoint_json LONGTEXT NULL, writer_execution_id VARCHAR(128) NULL,
 successor_generation_key CHAR(64) NULL, quarantine_execution_id VARCHAR(128) NULL,
 updated_at VARCHAR(40) NOT NULL, UNIQUE(user_id,bot_id,generation_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS invstbot_engine_delivery (
 message_id VARCHAR(128) COLLATE utf8mb4_bin PRIMARY KEY, run_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
 bot_id BIGINT NOT NULL, execution_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
 kind VARCHAR(32) NOT NULL, payload_json LONGTEXT NOT NULL, payload_sha256 CHAR(64) NOT NULL,
 status VARCHAR(24) NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at VARCHAR(40) NOT NULL,
 lease_owner VARCHAR(64) NULL, lease_until VARCHAR(40) NULL, last_error_code VARCHAR(64) NULL,
 created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL, KEY idx_engine_delivery_queue(status,next_attempt_at), KEY idx_engine_delivery_lease(status,lease_until)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS invstbot_engine_event (
 execution_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL, event_seq BIGINT NOT NULL,
 run_id BIGINT NOT NULL, payload_sha256 CHAR(64) NOT NULL, payload_json LONGTEXT NOT NULL,
 projected INTEGER NOT NULL, created_at VARCHAR(40) NOT NULL,
 PRIMARY KEY(execution_id,event_seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS invstbot_engine_public_head (
 run_id BIGINT PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 source_execution_id VARCHAR(128) NOT NULL,
 last_seq BIGINT NOT NULL DEFAULT 0, answer_revision BIGINT NOT NULL DEFAULT 0,
 draft_text LONGTEXT NOT NULL, published_text LONGTEXT NOT NULL,
 closed INTEGER NOT NULL DEFAULT 0, updated_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS invstbot_engine_public_event (
 run_id BIGINT NOT NULL, seq BIGINT NOT NULL, payload_json LONGTEXT NOT NULL,
 created_at VARCHAR(40) NOT NULL, PRIMARY KEY(run_id,seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
