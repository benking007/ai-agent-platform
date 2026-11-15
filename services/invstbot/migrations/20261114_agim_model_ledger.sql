-- Apply once with the migration account before enabling the Model Proxy.
-- Additive only. No balance reset, account clone or runtime startup DDL.
CREATE TABLE IF NOT EXISTS invstbot_model_root_hold (
 run_id BIGINT NOT NULL, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 final_model_key VARCHAR(64) NOT NULL, prices_json MEDIUMTEXT NOT NULL,
 held_points BIGINT NOT NULL CHECK(held_points >= 0),
 required_points BIGINT NOT NULL CHECK(required_points >= 0),
 status VARCHAR(16) NOT NULL CHECK(status IN ('held','deficit','consumed','released')),
 updated_at VARCHAR(32) NOT NULL,
 PRIMARY KEY(run_id), KEY idx_invstbot_root_hold_account(user_id),
 KEY idx_invstbot_root_hold_active(status,run_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS invstbot_model_attempt (
 http_attempt_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
 user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL, run_id BIGINT NOT NULL,
 execution_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
 fencing_token BIGINT NOT NULL,
 model_step_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
 model_call_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
 request_sha256 CHAR(64) COLLATE utf8mb4_bin NOT NULL,
 model_key VARCHAR(128) NOT NULL, budget_phase VARCHAR(16) NOT NULL,
 stage VARCHAR(32) NOT NULL,
 requested_input BIGINT NOT NULL, requested_output BIGINT NOT NULL,
 final_projection_input BIGINT NOT NULL,
 budget_attempt_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
 reserved_input BIGINT NOT NULL, reserved_output BIGINT NOT NULL,
 held_points BIGINT NOT NULL CHECK(held_points >= 0),
 pricing_json MEDIUMTEXT NOT NULL, price_version VARCHAR(80) NOT NULL,
 status VARCHAR(16) NOT NULL CHECK(status IN ('reserved','sending','unknown','settled','released')),
 actual_input BIGINT NULL, actual_output BIGINT NULL, cached_input BIGINT NULL,
 total_points BIGINT NOT NULL DEFAULT 0,
 settlement_revision BIGINT NOT NULL DEFAULT 0,
 provider_request_id VARCHAR(128) NOT NULL DEFAULT '',
 provider_outcome VARCHAR(16) NULL,
 created_at VARCHAR(32) NOT NULL, updated_at VARCHAR(32) NOT NULL,
 PRIMARY KEY(http_attempt_id),
 KEY idx_invstbot_attempt_account(user_id,status),
 KEY idx_invstbot_attempt_run(run_id,http_attempt_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS invstbot_model_settlement (
 http_attempt_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
 revision BIGINT NOT NULL,
 receipt_sha256 CHAR(64) COLLATE utf8mb4_bin NOT NULL,
 usage_json TEXT NOT NULL, total_points BIGINT NOT NULL,
 posted_delta BIGINT NOT NULL,
 provider_request_id VARCHAR(128) NOT NULL,
 provider_outcome VARCHAR(16) NOT NULL,
 created_at VARCHAR(32) NOT NULL,
 PRIMARY KEY(http_attempt_id,revision),
 CONSTRAINT fk_invstbot_model_receipt_attempt FOREIGN KEY(http_attempt_id)
   REFERENCES invstbot_model_attempt(http_attempt_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
