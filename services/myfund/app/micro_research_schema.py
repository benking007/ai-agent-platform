"""DDL shared by service startup and DBA-first migration scripts."""
TABLES = ("micro_research_app", "micro_research_run", "micro_research_version", "micro_research_candidate", "micro_research_session", "micro_research_audit", "micro_research_rate", "micro_research_chat_card")


def statements(mysql=False):
    text = "MEDIUMTEXT" if mysql else "TEXT"
    token_type = "VARCHAR(43) CHARACTER SET ascii COLLATE ascii_bin" if mysql else "VARCHAR(43)"
    suffix = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci" if mysql else ""
    columns = {
        "micro_research_app": f"""id VARCHAR(32) PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT,
            title VARCHAR(160) NOT NULL, prompt {text} NOT NULL, summary TEXT NOT NULL,
            latest_version INTEGER NOT NULL DEFAULT 0, published_version INTEGER NOT NULL DEFAULT -1, latest_run_id VARCHAR(32),
            share_token {token_type} UNIQUE, deleted_at VARCHAR(32),
            created_at VARCHAR(32) NOT NULL, updated_at VARCHAR(32) NOT NULL""",
        "micro_research_run": f"""id VARCHAR(32) PRIMARY KEY, app_id VARCHAR(32) NOT NULL, user_id BIGINT NOT NULL,
            bot_id BIGINT, prompt {text} NOT NULL, workspace TEXT NOT NULL,
            status VARCHAR(16) NOT NULL, progress {text} NOT NULL, `usage` TEXT NOT NULL,
            billing TEXT NOT NULL, self_test {text} NOT NULL, error TEXT,
            artifact_hash VARCHAR(64), created_at VARCHAR(32) NOT NULL,
            updated_at VARCHAR(32) NOT NULL, lease_expires_at VARCHAR(32) NOT NULL""",
        "micro_research_version": f"""id VARCHAR(32) PRIMARY KEY, app_id VARCHAR(32) NOT NULL, version INTEGER NOT NULL,
            run_id VARCHAR(32) NOT NULL UNIQUE, html {text} NOT NULL, manifest {text} NOT NULL,
            artifact_hash VARCHAR(64) NOT NULL, created_at VARCHAR(32) NOT NULL, UNIQUE(app_id, version)""",
        "micro_research_candidate": f"""run_id VARCHAR(32) PRIMARY KEY, app_id VARCHAR(32) NOT NULL,
            user_id BIGINT NOT NULL, html {text} NOT NULL, manifest {text} NOT NULL,
            artifact_hash VARCHAR(64) NOT NULL, created_at VARCHAR(32) NOT NULL""",
        "micro_research_session": f"""run_id VARCHAR(32) PRIMARY KEY, app_id VARCHAR(32) NOT NULL,
            user_id BIGINT NOT NULL, state {text} NOT NULL, files {text} NOT NULL,
            public_info VARCHAR(2000) NOT NULL DEFAULT '{{}}',
            revision INTEGER NOT NULL DEFAULT 0, worker_token VARCHAR(64), epoch INTEGER NOT NULL DEFAULT 0,
            workspace TEXT NOT NULL, lease_expires_at VARCHAR(32) NOT NULL,
            deadline VARCHAR(32) NOT NULL, created_at VARCHAR(32) NOT NULL, updated_at VARCHAR(32) NOT NULL""",
        "micro_research_audit": f"""id VARCHAR(32) PRIMARY KEY, app_id VARCHAR(32) NOT NULL, user_id BIGINT NOT NULL,
            run_id VARCHAR(32), event VARCHAR(64) NOT NULL, details {text} NOT NULL, created_at VARCHAR(32) NOT NULL""",
        "micro_research_rate": "id VARCHAR(64) PRIMARY KEY, window_start BIGINT NOT NULL, request_count INTEGER NOT NULL",
        "micro_research_chat_card": f"""id VARCHAR(32) PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
            chat_run_id BIGINT NOT NULL, app_id VARCHAR(32), intent VARCHAR(16) NOT NULL, prompt {text} NOT NULL,
            created_at VARCHAR(32) NOT NULL""",
    }
    result = []
    for name, fields in columns.items():
        index = name in {"micro_research_app", "micro_research_run", "micro_research_audit"}
        if index and mysql:
            fields += f", KEY idx_{name}_owner (user_id, created_at)"
        if name == "micro_research_run" and mysql:
            fields += ", KEY idx_micro_research_run_app (app_id, created_at), KEY idx_micro_research_run_lease (status, lease_expires_at)"
        if name == "micro_research_chat_card" and mysql:
            fields += ", KEY idx_micro_research_chat_card_run (user_id, chat_run_id)"
        result.append(f"CREATE TABLE IF NOT EXISTS {name} ({fields}){suffix}")
        if index and not mysql:
            result.append(f"CREATE INDEX IF NOT EXISTS idx_{name}_owner ON {name}(user_id, created_at)")
        if name == "micro_research_run" and not mysql:
            result.append("CREATE INDEX IF NOT EXISTS idx_micro_research_run_app ON micro_research_run(app_id, created_at)")
            result.append("CREATE INDEX IF NOT EXISTS idx_micro_research_run_lease ON micro_research_run(status, lease_expires_at)")
        if name == "micro_research_chat_card" and not mysql:
            result.append("CREATE INDEX IF NOT EXISTS idx_micro_research_chat_card_run ON micro_research_chat_card(user_id, chat_run_id)")
    return result


def schema(mysql=False):
    return ";\n".join(statements(mysql)) + ";\n"
