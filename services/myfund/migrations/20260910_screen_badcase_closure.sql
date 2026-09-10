-- Close the screen_badcase review loop: category, owner, fix version,
-- regression sample, verified state, and call_id for _fin_get/handler dedupe.
-- MySQL 8 / MariaDB compatible. Skip any ADD COLUMN that already exists (1060).

ALTER TABLE screen_badcase
    ADD COLUMN fail_category VARCHAR(32) NOT NULL DEFAULT 'upstream';

ALTER TABLE screen_badcase
    ADD COLUMN call_id VARCHAR(64) NULL;

ALTER TABLE screen_badcase
    ADD COLUMN owner VARCHAR(64) NULL;

ALTER TABLE screen_badcase
    ADD COLUMN fix_version VARCHAR(128) NULL;

ALTER TABLE screen_badcase
    ADD COLUMN regression_sample TEXT NULL;

ALTER TABLE screen_badcase
    ADD COLUMN verified TINYINT(1) NOT NULL DEFAULT 0;

-- Expand fail_code enum with category aliases used as explicit codes.
ALTER TABLE screen_badcase DROP CHECK chk_screen_badcase_fail_code;
ALTER TABLE screen_badcase
    ADD CONSTRAINT chk_screen_badcase_fail_code CHECK (fail_code IN (
        'intent_unknown', 'field_unsupported', 'value_out_of_range',
        'composite_untranslatable', 'upstream_reject', 'empty_result',
        'policy_blocked', 'tool_exception', 'upstream_unreachable',
        'upstream_timeout', 'upstream_http_error',
        'validation', 'translation', 'semantic_mismatch'
    ));

ALTER TABLE screen_badcase
    ADD CONSTRAINT chk_screen_badcase_fail_category CHECK (fail_category IN (
        'validation', 'translation', 'upstream', 'semantic_mismatch'
    ));
