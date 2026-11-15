-- Additive engine ownership only. Apply explicitly before Agim admission.
-- No backfill of active runs and no startup DDL. Unpinned runs remain legacy.

CREATE TABLE IF NOT EXISTS invstbot_harness_run (
 run_id BIGINT PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 runtime_backend VARCHAR(24) NOT NULL, runtime_version VARCHAR(128) NOT NULL,
 protocol_version INTEGER NOT NULL, billing_owner VARCHAR(48) NOT NULL,
 created_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS invstbot_harness_binding (
 execution_id VARCHAR(128) PRIMARY KEY, run_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
 bot_id BIGINT NOT NULL, runtime_backend VARCHAR(24) NOT NULL,
 runtime_version VARCHAR(128) NOT NULL, protocol_version INTEGER NOT NULL,
 billing_owner VARCHAR(48) NOT NULL, execution_owner VARCHAR(64) NOT NULL,
 fencing_token BIGINT NOT NULL, session_id VARCHAR(128) NOT NULL,
 instance_id VARCHAR(128) NOT NULL, lease_until VARCHAR(40) NOT NULL,
 capabilities_ref VARCHAR(128) NOT NULL, policy_ref VARCHAR(128) NOT NULL,
 limits_ref VARCHAR(128) NOT NULL,
 status VARCHAR(24) NOT NULL, checkpoint_id VARCHAR(128) NULL, event_seq BIGINT NOT NULL,
 created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL,
 UNIQUE (run_id,fencing_token), KEY idx_harness_active(runtime_backend,status,run_id,fencing_token), KEY idx_harness_bot_active(user_id,bot_id,status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
