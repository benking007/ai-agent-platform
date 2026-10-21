"""DDL for workflow signals; callable by init_db and the DBA migration script."""

import re


def signal_ddl(mysql: bool) -> str:
    identity = (
        "BIGINT PRIMARY KEY AUTO_INCREMENT"
        if mysql
        else "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    options = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4" if mysql else ""
    return f"""
CREATE TABLE IF NOT EXISTS signal_state (
    task_id BIGINT NOT NULL,
    node_id VARCHAR(128) NOT NULL,
    signal_key VARCHAR(64) NOT NULL,
    last_fired_at DOUBLE NULL,
    last_reason TEXT NULL,
    fire_count BIGINT NOT NULL DEFAULT 0,
    last_checked_at DOUBLE NULL,
    PRIMARY KEY (task_id, node_id, signal_key)
){options};
CREATE TABLE IF NOT EXISTS signal_history (
    id {identity},
    task_id BIGINT NOT NULL,
    node_id VARCHAR(128) NOT NULL,
    signal_key VARCHAR(64) NOT NULL,
    fired_at DOUBLE NOT NULL,
    reason TEXT NOT NULL,
    result TEXT NULL,
    action VARCHAR(32) NOT NULL
){options};
"""


def migrate_mysql(conn) -> None:
    from .db import table_columns
    from .schema_mysql import AUTOMATION_RUN_STATUS_VALUES_SQL

    columns = table_columns(conn, "automation_run")
    if "sentinel_results" not in columns:
        conn.execute(
            "ALTER TABLE automation_run ADD COLUMN sentinel_results LONGTEXT NULL"
        )
    version = str(conn.execute("SELECT VERSION() AS v").fetchone()["v"])
    mariadb = "MariaDB" in version
    if mariadb:
        rows = conn.execute(
            "SELECT CONSTRAINT_NAME AS name, CHECK_CLAUSE AS clause "
            "FROM INFORMATION_SCHEMA.CHECK_CONSTRAINTS "
            "WHERE CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME = 'automation_run'"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT tc.CONSTRAINT_NAME AS name, cc.CHECK_CLAUSE AS clause "
            "FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc "
            "JOIN INFORMATION_SCHEMA.CHECK_CONSTRAINTS cc "
            "ON cc.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA AND cc.CONSTRAINT_NAME = tc.CONSTRAINT_NAME "
            "WHERE tc.TABLE_SCHEMA = DATABASE() AND tc.TABLE_NAME = 'automation_run' AND tc.CONSTRAINT_TYPE = 'CHECK'"
        ).fetchall()
    for row in rows:
        clause = str(row["clause"])
        # Older production checks predate silent, no_hit, and insufficient_points.
        # Only inspect the run status check; outcome_status is a separate enum.
        # 已经有 no_hit 的生产库仍要放宽到 insufficient_points，不能看到 no_hit 就跳过。
        if not re.search(r'\bstatus[`"]?\s+IN\s*\(', clause, re.IGNORECASE):
            continue
        if "insufficient_points" in clause:
            continue
        name = str(row["name"]).replace("`", "``")
        replacement = f"status IN ({AUTOMATION_RUN_STATUS_VALUES_SQL})"
        if mariadb and name == "status":
            conn.execute(
                "ALTER TABLE automation_run MODIFY COLUMN status VARCHAR(32) NOT NULL "
                f"CHECK ({replacement})"
            )
        else:
            drop = "DROP CONSTRAINT" if mariadb else "DROP CHECK"
            conn.execute(
                f"ALTER TABLE automation_run {drop} `{name}`, ADD CONSTRAINT `{name}` CHECK ({replacement})"
            )
