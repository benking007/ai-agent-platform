-- 计费失败待补扣：同一 ref_id 在充值后可重放 consume。
-- MySQL 8 / MariaDB compatible, additive, and safe to re-run.

CREATE TABLE IF NOT EXISTS pending_point_charge (
    ref_id     VARCHAR(191) NOT NULL,
    user_id    BIGINT NOT NULL,
    kind       VARCHAR(32) NOT NULL,
    run_id     BIGINT NULL,
    payload    LONGTEXT NOT NULL,
    created_at VARCHAR(32) NOT NULL DEFAULT (DATE_FORMAT(NOW(), '%Y-%m-%d %H:%i:%s')),
    PRIMARY KEY (ref_id),
    KEY idx_pending_point_charge_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
