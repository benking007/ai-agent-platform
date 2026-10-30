-- MySQL 8: nullable request IDs preserve old clients, execution leases permit
-- orphan recovery without failing work in another live worker.
ALTER TABLE mybot_run
    ADD COLUMN client_request_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL,
    ADD COLUMN request_fingerprint CHAR(64) NULL,
    ADD COLUMN execution_owner VARCHAR(64) NULL,
    ADD COLUMN execution_lease_until DATETIME NULL,
    ADD UNIQUE KEY uq_mybot_message_request (user_id, bot_id, client_request_id),
    ADD KEY idx_mybot_run_recovery (status, execution_lease_until, created_at);
