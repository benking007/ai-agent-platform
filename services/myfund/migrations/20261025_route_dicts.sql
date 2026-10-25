-- Bot 决策路由词表：关键词 / 纠偏触发词行级入库。
-- MySQL 8.0-safe: additive CREATE TABLE IF NOT EXISTS。
-- Startup ensure_* 在空表时种入一次前代码常量快照（不含口误「麦放」）。
-- 在线匹配只读本表；勿把 MYBOT_DECISION_ROUTING 改成 on。

CREATE TABLE IF NOT EXISTS route_keyword (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    group_name      VARCHAR(64) NOT NULL,
    pattern         VARCHAR(255) NOT NULL,
    match_type      VARCHAR(16) NOT NULL DEFAULT 'contains',
    destination     VARCHAR(16) NOT NULL,
    intent          VARCHAR(32) NOT NULL,
    reason          VARCHAR(64) NOT NULL,
    enabled         TINYINT(1) NOT NULL DEFAULT 1,
    priority        INT NOT NULL DEFAULT 0,
    source          VARCHAR(32) NOT NULL DEFAULT 'seed',
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_route_keyword_group_pattern (group_name, pattern),
    KEY idx_route_keyword_group (group_name, enabled, priority, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS route_trigger (
    id              BIGINT NOT NULL AUTO_INCREMENT,
    group_name      VARCHAR(64) NOT NULL,
    pattern         VARCHAR(255) NOT NULL,
    match_type      VARCHAR(16) NOT NULL DEFAULT 'contains',
    gold_route      VARCHAR(32) NOT NULL,
    source          VARCHAR(32) NOT NULL DEFAULT 'user_correct',
    enabled         TINYINT(1) NOT NULL DEFAULT 1,
    priority        INT NOT NULL DEFAULT 0,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_route_trigger_group_pattern (group_name, pattern),
    KEY idx_route_trigger_group (group_name, enabled, priority, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
