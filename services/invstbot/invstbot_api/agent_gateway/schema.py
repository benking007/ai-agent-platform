"""Explicit migration DDL, never called by the serving app."""
def gateway_schema(mysql=False):
    ident="VARCHAR(128) COLLATE utf8mb4_bin" if mysql else "TEXT COLLATE BINARY"
    text="MEDIUMTEXT" if mysql else "TEXT"
    blob="LONGBLOB" if mysql else "BLOB"
    tail=" ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci" if mysql else ""
    call_keys=",KEY gateway_call_expiry(status,lease_epoch),KEY gateway_call_run(run_id,kind,status)" if mysql else ""
    return f"""
CREATE TABLE IF NOT EXISTS invstbot_gateway_object (
 object_id {ident} PRIMARY KEY,user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,run_id BIGINT NOT NULL,
 kind VARCHAR(40) NOT NULL,revision BIGINT NOT NULL,sha256 CHAR(64) NOT NULL,bytes_count BIGINT NOT NULL,
 body {blob} NOT NULL,request_key {ident} NULL,created_at VARCHAR(32) NOT NULL,
 UNIQUE(user_id,run_id,kind,request_key)
){tail};
CREATE TABLE IF NOT EXISTS invstbot_gateway_model_price (
 model_binding_ref {ident} PRIMARY KEY,pricing_json {text} NOT NULL
){tail};
CREATE TABLE IF NOT EXISTS invstbot_gateway_grant (
 execution_id {ident} NOT NULL,object_id {ident} NOT NULL,created_at VARCHAR(32) NOT NULL,
 PRIMARY KEY(execution_id,object_id)
){tail};
CREATE TABLE IF NOT EXISTS invstbot_gateway_permit (
 permit_id {ident} PRIMARY KEY,execution_id {ident} NOT NULL,run_id BIGINT NOT NULL,fencing_token BIGINT NOT NULL,
 kind VARCHAR(16) NOT NULL,action_id {ident} NOT NULL,request_hash CHAR(64) NOT NULL,body_hash CHAR(64) NOT NULL,
 nonce_hash CHAR(64) NOT NULL,expires_epoch DOUBLE NOT NULL,request_key {ident} NOT NULL,response_json {text} NOT NULL,status VARCHAR(16) NOT NULL,
 UNIQUE(execution_id,request_key)
){tail};
CREATE TABLE IF NOT EXISTS invstbot_gateway_call (
 call_key VARCHAR(191) COLLATE BINARY PRIMARY KEY,kind VARCHAR(16) NOT NULL,action_id {ident} NOT NULL,
 user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,run_id BIGINT NOT NULL,execution_id {ident} NOT NULL,fencing_token BIGINT NOT NULL,
 request_hash CHAR(64) NOT NULL,descriptor_json {text} NOT NULL,status VARCHAR(24) NOT NULL,receipt_json {text} NULL,
 context_json {text} NOT NULL,worker_owner {ident} NOT NULL,lease_epoch DOUBLE NOT NULL,
 created_at VARCHAR(32) NOT NULL,updated_at VARCHAR(32) NOT NULL,UNIQUE(kind,run_id,action_id){call_keys}
){tail};
CREATE TABLE IF NOT EXISTS invstbot_gateway_stream (
 call_key VARCHAR(191) COLLATE BINARY NOT NULL,seq BIGINT NOT NULL,payload_json {text} NOT NULL,created_at VARCHAR(32) NOT NULL,
 PRIMARY KEY(call_key,seq)
){tail};
CREATE TABLE IF NOT EXISTS invstbot_gateway_command (
 execution_id {ident} NOT NULL,command_id {ident} NOT NULL,request_hash CHAR(64) NOT NULL,result_json {text} NOT NULL,
 PRIMARY KEY(execution_id,command_id)
){tail};
""".replace("COLLATE BINARY", "COLLATE utf8mb4_bin" if mysql else "COLLATE BINARY") + ("" if mysql else "CREATE INDEX IF NOT EXISTS gateway_call_expiry ON invstbot_gateway_call(status,lease_epoch);\nCREATE INDEX IF NOT EXISTS gateway_call_run ON invstbot_gateway_call(run_id,kind,status);\n")
