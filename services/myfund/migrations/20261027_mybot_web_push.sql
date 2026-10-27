-- mybot 关页 Web Push：一台设备一行订阅，用户级「全部终态」偏好另表。
-- endpoint 用 sha256 做唯一键，避免长 URL 撑爆 utf8mb4 索引。
-- 只含 CREATE TABLE IF NOT EXISTS。不改 MYBOT_DECISION_ROUTING / CUTOVER。
-- 本变更不部署。密钥放 MYBOT_VAPID_*，不要写进本文件。

CREATE TABLE IF NOT EXISTS mybot_push_subscription (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    endpoint TEXT NOT NULL,
    endpoint_hash CHAR(64) NOT NULL,
    p256dh VARCHAR(255) NOT NULL,
    auth VARCHAR(255) NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mybot_push_endpoint (endpoint_hash),
    KEY idx_mybot_push_sub_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_push_pref (
    user_id BIGINT NOT NULL,
    all_finishes TINYINT(1) NOT NULL DEFAULT 0,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
