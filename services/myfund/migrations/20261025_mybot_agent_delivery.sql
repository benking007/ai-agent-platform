-- mybot 专家云子代理投递：agent 名录 + 消息 to/from 挂钩。
-- MySQL 8.0-safe: additive CREATE TABLE IF NOT EXISTS。
-- Startup ensure_mybot_delivery_schema 在空表时种入一行 麦复AI专家。
-- 不改 ExpertCall / Jev 路由语义；delivery 仅作展示与持久化。

CREATE TABLE IF NOT EXISTS mybot_agent (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    kind            VARCHAR(32) NOT NULL,
    display_name    VARCHAR(64) NOT NULL,
    icon_url        VARCHAR(512) NULL,
    open_url        VARCHAR(512) NOT NULL,
    enabled         TINYINT(1) NOT NULL DEFAULT 1,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mybot_agent_kind (kind)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mybot_message_delivery (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    message_id      BIGINT NOT NULL,
    direction       VARCHAR(8) NOT NULL,
    agent_id        BIGINT NOT NULL,
    expert_call_id  VARCHAR(64) NOT NULL,
    status          VARCHAR(32) NOT NULL DEFAULT 'sent',
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mybot_delivery_call_dir (expert_call_id, direction),
    KEY idx_mybot_delivery_message (message_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
