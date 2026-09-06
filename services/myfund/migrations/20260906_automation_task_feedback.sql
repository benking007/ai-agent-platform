-- P2-E2: per-run report feedback and task-scoped runtime preferences.
-- MySQL 8 / MariaDB compatible, additive, and safe to re-run.

CREATE TABLE IF NOT EXISTS automation_task_feedback (
    id         BIGINT NOT NULL AUTO_INCREMENT,
    task_id    BIGINT NOT NULL,
    run_id     BIGINT NOT NULL,
    user_id    BIGINT NOT NULL,
    helpful    TINYINT(1) NULL CHECK (helpful IN (0, 1)),
    comment    TEXT NOT NULL,
    created_at VARCHAR(32) NOT NULL DEFAULT (DATE_FORMAT(NOW(), '%Y-%m-%d %H:%i:%s')),
    PRIMARY KEY (id),
    UNIQUE KEY uq_automation_task_feedback_run_user (user_id, run_id),
    KEY idx_automation_task_feedback_task (user_id, task_id, id),
    CONSTRAINT fk_automation_task_feedback_task
        FOREIGN KEY (task_id) REFERENCES automation_task(id) ON DELETE CASCADE,
    CONSTRAINT fk_automation_task_feedback_run
        FOREIGN KEY (run_id) REFERENCES automation_run(id) ON DELETE CASCADE,
    CONSTRAINT fk_automation_task_feedback_user
        FOREIGN KEY (user_id) REFERENCES `user`(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
