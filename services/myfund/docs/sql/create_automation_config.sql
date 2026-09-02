-- myfund automation engine global configuration (singleton row, id = 1)
-- Run this as a DBA when the application account lacks CREATE permission.
CREATE TABLE IF NOT EXISTS automation_config (
    id TINYINT UNSIGNED NOT NULL,
    payload JSON NOT NULL,
    updated_by BIGINT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Optional least-privilege grants; replace 'myfund'@'%' if your account differs.
GRANT SELECT, INSERT, UPDATE ON myfund.automation_config TO 'myfund'@'%';
