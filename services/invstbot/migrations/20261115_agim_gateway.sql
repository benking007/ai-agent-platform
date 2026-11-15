-- Explicit Gateway migration. No serving-process DDL.
-- object.body is ASCII base64; bytes_count and sha256 describe decoded bytes.

CREATE TABLE IF NOT EXISTS invstbot_gateway_object (
 object_id VARCHAR(128) COLLATE utf8mb4_bin PRIMARY KEY,user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,run_id BIGINT NOT NULL,
 kind VARCHAR(40) NOT NULL,revision BIGINT NOT NULL,sha256 CHAR(64) NOT NULL,bytes_count BIGINT NOT NULL,
 body LONGBLOB NOT NULL,request_key VARCHAR(128) COLLATE utf8mb4_bin NULL,created_at VARCHAR(32) NOT NULL,
 UNIQUE(user_id,run_id,kind,request_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS invstbot_gateway_model_price (
 model_binding_ref VARCHAR(128) COLLATE utf8mb4_bin PRIMARY KEY,pricing_json MEDIUMTEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS invstbot_gateway_grant (
 execution_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,object_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,created_at VARCHAR(32) NOT NULL,
 PRIMARY KEY(execution_id,object_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS invstbot_gateway_permit (
 permit_id VARCHAR(128) COLLATE utf8mb4_bin PRIMARY KEY,execution_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,run_id BIGINT NOT NULL,fencing_token BIGINT NOT NULL,
 kind VARCHAR(16) NOT NULL,action_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,request_hash CHAR(64) NOT NULL,body_hash CHAR(64) NOT NULL,
 nonce_hash CHAR(64) NOT NULL,expires_epoch DOUBLE NOT NULL,request_key VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,response_json MEDIUMTEXT NOT NULL,status VARCHAR(16) NOT NULL,
 UNIQUE(execution_id,request_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS invstbot_gateway_call (
 call_key VARCHAR(191) COLLATE utf8mb4_bin PRIMARY KEY,kind VARCHAR(16) NOT NULL,action_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
 user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,run_id BIGINT NOT NULL,execution_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,fencing_token BIGINT NOT NULL,
 request_hash CHAR(64) NOT NULL,descriptor_json MEDIUMTEXT NOT NULL,status VARCHAR(24) NOT NULL,receipt_json MEDIUMTEXT NULL,
 context_json MEDIUMTEXT NOT NULL,worker_owner VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,lease_epoch DOUBLE NOT NULL,
 created_at VARCHAR(32) NOT NULL,updated_at VARCHAR(32) NOT NULL,UNIQUE(kind,run_id,action_id),KEY gateway_call_expiry(status,lease_epoch),KEY gateway_call_run(run_id,kind,status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS invstbot_gateway_stream (
 call_key VARCHAR(191) COLLATE utf8mb4_bin NOT NULL,seq BIGINT NOT NULL,payload_json MEDIUMTEXT NOT NULL,created_at VARCHAR(32) NOT NULL,
 PRIMARY KEY(call_key,seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS invstbot_gateway_command (
 execution_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,command_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,request_hash CHAR(64) NOT NULL,result_json MEDIUMTEXT NOT NULL,
 PRIMARY KEY(execution_id,command_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
