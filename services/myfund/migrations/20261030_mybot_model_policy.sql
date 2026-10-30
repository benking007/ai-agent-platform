-- MySQL: once-only conservative upgrade of the previous MyBot built-in seeds.
-- Run explicitly through the deployment migration process; startup never runs it.
-- The optional operator helper upgrade_mybot_model_policy uses this same name.
-- No MyFund row, credential, endpoint, selection, or custom parameter is changed.
-- Claim and updates are one transaction: do not split these statements.
CREATE TABLE IF NOT EXISTS schema_migrations (
    name VARCHAR(160) NOT NULL PRIMARY KEY,
    applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    applied_by VARCHAR(128) NULL,
    note TEXT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

START TRANSACTION;
INSERT IGNORE INTO schema_migrations (name, applied_by, note)
VALUES ('20261030_mybot_model_policy.sql', 'mybot-model-policy',
        'Conservative MyBot built-in parameter defaults v1');
SET @mybot_policy_claimed = ROW_COUNT();

UPDATE model SET backend = 'deepseek-flash', max_tokens = 65536,
    temperature = NULL, top_p = NULL, seed = NULL
WHERE @mybot_policy_claimed = 1 AND catalog = 'mybot' AND `key` = 'mybot_flash'
    AND provider = 'deepseek' AND backend = 'deepseek-v4-flash'
    AND thinking_level = 'high' AND max_tokens = 393216
    AND temperature = 0.2 AND top_p = 0.9 AND seed = 42
    AND COALESCE(TRIM(extra_config), '{}') IN ('', '{}')
    AND LOWER(TRIM(base_url)) IN ('https://api.deepseek.com', 'https://api.deepseek.com/',
                                'https://api.deepseek.com/v1', 'https://api.deepseek.com/v1/');

UPDATE model SET max_tokens = 65536, temperature = NULL, top_p = NULL, seed = NULL
WHERE @mybot_policy_claimed = 1 AND catalog = 'mybot' AND `key` = 'mybot_pro'
    AND provider = 'deepseek' AND backend = 'deepseek-v4-pro'
    AND thinking_level = 'high' AND max_tokens = 393216
    AND temperature = 0.3 AND top_p = 0.9 AND seed = 42
    AND COALESCE(TRIM(extra_config), '{}') IN ('', '{}')
    AND LOWER(TRIM(base_url)) IN ('https://api.deepseek.com', 'https://api.deepseek.com/',
                                'https://api.deepseek.com/v1', 'https://api.deepseek.com/v1/');
COMMIT;
