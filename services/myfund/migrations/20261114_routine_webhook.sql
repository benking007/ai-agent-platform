-- InvstBot Routines: inbound HMAC webhook triggers and delivery replay ledger.
CREATE TABLE IF NOT EXISTS routine_webhook (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    hook_id VARCHAR(64) NOT NULL,
    user_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    task_id BIGINT NOT NULL,
    secret_enc TEXT NOT NULL,
    enabled TINYINT NOT NULL DEFAULT 1,
    created_at VARCHAR(32) NOT NULL,
    rotated_at VARCHAR(32) NOT NULL,
    last_delivery_at VARCHAR(32) NULL,
    UNIQUE KEY uq_routine_webhook_hook (hook_id),
    UNIQUE KEY uq_routine_webhook_task (task_id),
    KEY idx_routine_webhook_bot (user_id, bot_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS routine_webhook_delivery (
    hook_id VARCHAR(64) NOT NULL,
    delivery_id VARCHAR(64) NOT NULL,
    received_at VARCHAR(32) NOT NULL,
    run_ref VARCHAR(64) NOT NULL DEFAULT '',
    PRIMARY KEY (hook_id, delivery_id),
    KEY idx_routine_webhook_delivery_time (hook_id, received_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
