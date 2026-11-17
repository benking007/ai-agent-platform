"""Skill metadata and immutable package versions, shared SQLite/MySQL shape."""


def skill_schema(mysql=False):
    text = "MEDIUMTEXT" if mysql else "TEXT"
    tail = (
        " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
        if mysql
        else ""
    )
    return f"""
CREATE TABLE IF NOT EXISTS skill_package (
 id VARCHAR(36) PRIMARY KEY, scope VARCHAR(16) NOT NULL, user_id BIGINT NOT NULL DEFAULT 0,
 bot_id BIGINT NOT NULL DEFAULT 0, name VARCHAR(64) NOT NULL, description TEXT NOT NULL,
 source VARCHAR(16) NOT NULL, active_version VARCHAR(36), enabled INTEGER NOT NULL DEFAULT 0,
 targets_json TEXT NOT NULL, created_at VARCHAR(32) NOT NULL
 {", KEY idx_skill_owner (scope,user_id,bot_id)" if mysql else ""}
){tail};
CREATE TABLE IF NOT EXISTS skill_version (
 id VARCHAR(36) PRIMARY KEY, skill_id VARCHAR(36) NOT NULL, files_json {text} NOT NULL,
 tools_json TEXT NOT NULL, content_hash VARCHAR(64) NOT NULL, status VARCHAR(24) NOT NULL,
 report_json {text} NOT NULL, created_at VARCHAR(32) NOT NULL, reviewed_at VARCHAR(32),
 lease_until VARCHAR(32), review_token VARCHAR(36)
 {", KEY idx_skill_versions_package (skill_id,created_at), KEY idx_skill_queue (status,lease_until)" if mysql else ""}
){tail};
CREATE TABLE IF NOT EXISTS skill_bot_policy (
 bot_id BIGINT PRIMARY KEY, user_id BIGINT NOT NULL, tools_json {text} NOT NULL, updated_at VARCHAR(32) NOT NULL
){tail};
CREATE TABLE IF NOT EXISTS skill_audit (
 id VARCHAR(36) PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL, skill_id VARCHAR(36),
 version_id VARCHAR(36), action VARCHAR(48) NOT NULL, detail TEXT NOT NULL, created_at VARCHAR(32) NOT NULL
){tail};
"""


# Created as part of the same idempotent initialization as the base tables.
def skill_indexes(mysql=False):
    if mysql:
        return ""  # MySQL keys are embedded in CREATE TABLE below.
    return "CREATE INDEX IF NOT EXISTS idx_skill_versions_package ON skill_version(skill_id, created_at); CREATE INDEX IF NOT EXISTS idx_skill_queue ON skill_version(status, lease_until); CREATE INDEX IF NOT EXISTS idx_skill_owner ON skill_package(scope,user_id,bot_id);"
