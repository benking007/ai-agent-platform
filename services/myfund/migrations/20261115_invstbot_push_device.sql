-- InvstBot mobile: native push devices (Expo push tokens for APNs/FCM).
CREATE TABLE IF NOT EXISTS invstbot_push_device (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT NOT NULL,
    token VARCHAR(255) NOT NULL,
    token_hash CHAR(64) NOT NULL,
    platform VARCHAR(16) NOT NULL DEFAULT '',
    created_at VARCHAR(32) NOT NULL,
    updated_at VARCHAR(32) NOT NULL,
    UNIQUE KEY uq_invstbot_push_device_token (token_hash),
    KEY idx_invstbot_push_device_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
