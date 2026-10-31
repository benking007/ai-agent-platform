"""Private, immutable research revisions; no executable content or credentials."""


def research_schema(mysql=False):
    text = "MEDIUMTEXT" if mysql else "TEXT"
    tail = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci" if mysql else ""
    return f"""
CREATE TABLE IF NOT EXISTS mybot_research_revision (
 id VARCHAR(36) PRIMARY KEY,
 user_id BIGINT NOT NULL,
 bot_id BIGINT NOT NULL,
 run_id BIGINT NOT NULL,
 topic_key VARCHAR(160) NOT NULL,
 version INTEGER NOT NULL,
 state_json {text} NOT NULL,
 content_hash VARCHAR(64) NOT NULL,
 created_at VARCHAR(40) NOT NULL,
 UNIQUE (user_id, bot_id, run_id),
 UNIQUE (user_id, bot_id, topic_key, version)
){tail};
"""
