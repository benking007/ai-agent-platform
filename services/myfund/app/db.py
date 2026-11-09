"""存储层：建表 + 连接工具。默认 MySQL，DB_ENGINE=sqlite 可回滚。"""

import json
import logging
import os
import sqlite3
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_TRANSACTION_CONNECTION = ContextVar("myfund_transaction_connection", default=None)


class _BorrowedTransactionConnection:
    """A nested get_conn() borrows, but cannot commit/close, the outer transaction."""

    def __init__(self, connection):
        self.connection = connection
        self.rollback_only = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            self.rollback_only = True

    def execute(self, sql, *args, **kwargs):
        # MySQL DDL implicitly commits even CREATE TABLE IF NOT EXISTS. Never
        # silently release the approval row lock partway through an operation.
        command = str(sql).lstrip().split(None, 1)[0].upper()
        if command in {"CREATE", "ALTER", "DROP", "TRUNCATE", "COMMIT", "ROLLBACK"}:
            raise RuntimeError("DDL/transaction control is not allowed inside transaction_scope")
        return self.connection.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        value = getattr(self.connection, name)
        if name in {"commit", "rollback", "close", "executescript", "executescript_native"}:
            def refuse(*args, **kwargs):
                raise RuntimeError("Only transaction_scope may complete its transaction")
            return refuse
        return value


@contextmanager
def transaction_scope():
    """Opt-in synchronous unit of work, including helpers using with get_conn().

    Schema must be ensured before entering. MySQL row locks and all nested
    writes remain on this connection until the outer commit; failures (including
    process loss) roll back instead of leaving a durable processing claim.
    """
    borrowed = _TRANSACTION_CONNECTION.get()
    if borrowed is not None:
        yield borrowed
        return
    with get_conn() as connection:
        connection.execute("START TRANSACTION" if _is_mysql_conn(connection) else "BEGIN IMMEDIATE")
        borrowed = _BorrowedTransactionConnection(connection)
        token = _TRANSACTION_CONNECTION.set(borrowed)
        try:
            yield borrowed
            if borrowed.rollback_only:
                raise RuntimeError("Nested database operation aborted the transaction")
        finally:
            _TRANSACTION_CONNECTION.reset(token)

from . import config
from .db_engine import (
    IntegrityError,
    OperationalError,
    get_mysql_conn,
    mysql_exec_multi,
)
from .schema_mysql import CHAT_JOB_MYSQL_DDL, MYSQL_SCHEMA, MYSQL_TABLES
from .schema_sqlite import (
    _AUTOMATION_RUN_CONFIRM_COLUMNS,
    _AUTOMATION_RUN_STATUSES_SQL,
    _AUTOMATION_TASK_STATUSES_SQL,
    _AUTOMATION_TASK_TYPES_SQL,
    _CHAT_JOB_SQLITE_DDL,
    _FUND_CACHE_DDL,
    _NOTIFICATION_DDL,
    _USER_MEMORY_DDL,
    SCHEMA,
)


def _ensure_data_dir() -> None:
    Path(config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)


def is_mysql() -> bool:
    engine = (getattr(config, "DB_ENGINE", None) or "mysql").strip().lower()
    return engine == "mysql"


class _ClosingSqliteConnection(sqlite3.Connection):
    """Commit/rollback and close when used as a context manager.

    ``sqlite3.Connection.__exit__`` only completes the transaction; it does not
    close the file descriptor.  The application consistently uses
    ``with get_conn()`` as an ownership boundary, so mirror the MySQL wrapper's
    close-on-exit behaviour for SQLite as well.
    """

    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def _is_mysql_conn(conn) -> bool:
    """当前连接是否 MySQL 包装。内存 sqlite 回归在 DB_ENGINE=mysql 下仍走 SQLite DDL。"""
    return hasattr(conn, "executescript_native")


def get_conn():
    """返回 sqlite3 兼容连接；``with`` 退出时提交/回滚并释放连接。"""
    borrowed = _TRANSACTION_CONNECTION.get()
    if borrowed is not None:
        return borrowed
    if is_mysql():
        return get_mysql_conn(config)
    _ensure_data_dir()
    conn = sqlite3.connect(
        config.DB_PATH,
        timeout=10,
        factory=_ClosingSqliteConnection,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def table_columns(conn, table: str) -> set[str]:
    """跨引擎列名集合（information_schema / PRAGMA table_info）。"""
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {r[1] for r in rows}


def _migrate_security_profile_columns(conn) -> None:
    """旧库补上产品主档粗类。可空，不改 type CHECK。MySQL 走 _migrate_mysql。"""
    if _is_mysql_conn(conn):
        return
    for table in ("security_master", "security_catalog"):
        cols = table_columns(conn, table)
        if not cols:
            continue
        if "instrument_type" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN instrument_type VARCHAR(16)")
        if "governance_flag" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN governance_flag VARCHAR(16)")


_EXPECTED_COLUMNS = {
    "automation_task": {
        "id",
        "user_id",
        "name",
        "description",
        "task_type",
        "schedule_type",
        "schedule_value",
        "symbols",
        "enabled",
        "created_at",
        "status",
        "proposal",
        "clarification",
        "timezone",
        "approved_at",
        "rejected_reason",
    },
    "message_channel": {
        "id",
        "user_id",
        "channel_type",
        "config_json",
        "enabled",
        "created_at",
    },
}

# chat_session 有 chat_message 外键，缺列用 ALTER 补，避免 DROP 级联删消息。
_CHAT_SESSION_EXTRA_COLUMNS = {
    "name": "TEXT",
    "is_pinned": "INTEGER NOT NULL DEFAULT 0",
    "is_archived": "INTEGER NOT NULL DEFAULT 0",
    "updated_at": "TEXT",
    "automation_id": "INTEGER",
}

# 模型连接配置：旧库逐列补齐，避免重建 model 表丢失已有模型与计费配置。
_MODEL_EXTRA_COLUMNS = {
    "base_url": "TEXT NOT NULL DEFAULT ''",
    "api_key": "TEXT NOT NULL DEFAULT ''",
    "timeout_sec": "REAL NOT NULL DEFAULT 60",
    "max_tokens": "INTEGER NULL",
    "temperature": "REAL NULL",
    "top_p": "REAL NULL",
    "seed": "INTEGER NULL",
    "extra_config": "TEXT NOT NULL DEFAULT '{}'",
    "catalog": "TEXT NOT NULL DEFAULT 'myfund'",
}


def _migrate_chat_session_columns(conn: sqlite3.Connection) -> None:
    """为已有 chat_session 补会话管理列；新库由 SCHEMA 直接建齐。"""
    rows = conn.execute("PRAGMA table_info(chat_session)").fetchall()
    if not rows:
        return
    actual = {r[1] for r in rows}
    for col, decl in _CHAT_SESSION_EXTRA_COLUMNS.items():
        if col not in actual:
            conn.execute(f"ALTER TABLE chat_session ADD COLUMN {col} {decl}")
    # 先 LIMIT 1 探测再回填：无需回填时不做会加行锁的全表 UPDATE。
    stale = conn.execute(
        "SELECT 1 FROM chat_session WHERE updated_at IS NULL OR updated_at = '' LIMIT 1"
    ).fetchone()
    if stale is not None:
        conn.execute(
            "UPDATE chat_session SET updated_at = "
            "COALESCE(updated_at, created_at, datetime('now')) "
            "WHERE updated_at IS NULL OR updated_at = ''"
        )
    ensure_chat_session_uuid_column(conn)


def _migrate_user_columns(conn: sqlite3.Connection) -> None:
    """为已有 user 表补充角色、资料与启用状态列；新库由 SCHEMA 直接建齐。"""
    rows = conn.execute("PRAGMA table_info(user)").fetchall()
    if not rows:
        return
    cols = {r[1] for r in rows}
    if "role" not in cols:
        conn.execute("ALTER TABLE user ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")
    if "enabled" not in cols:
        conn.execute("ALTER TABLE user ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
    extra_columns = {
        "display_name": "TEXT",
        "avatar_type": "TEXT NOT NULL DEFAULT 'text'",
        "avatar_text": "TEXT",
        "avatar_color": "TEXT",
        "avatar_url": "TEXT",
        "preferences": "TEXT NOT NULL DEFAULT '{}'",
        "token_version": "INTEGER NOT NULL DEFAULT 0",
    }
    for name, declaration in extra_columns.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE user ADD COLUMN {name} {declaration}")
            cols.add(name)


def _migrate_model_columns(conn: sqlite3.Connection) -> None:
    """为已有 model 表补充真实 API 连接配置列；新库由 SCHEMA 直接建齐。"""
    rows = conn.execute("PRAGMA table_info(model)").fetchall()
    if not rows:
        return
    actual = {r[1] for r in rows}
    for col, decl in _MODEL_EXTRA_COLUMNS.items():
        if col not in actual:
            conn.execute(f"ALTER TABLE model ADD COLUMN {col} {decl}")


def _migrate_knowledge_relation_columns(conn: sqlite3.Connection) -> None:
    """为旧 SQLite 知识图谱表补齐 L3 关系判定列。"""
    extras = {
        "knowledge_doc": {
            "relation_pending": "INTEGER NOT NULL DEFAULT 0",
        },
        "knowledge_edge": {
            "relation_note": "TEXT",
            "relation_type": "VARCHAR(32)",
            "relation_checked": "INTEGER NOT NULL DEFAULT 0",
        },
    }
    for table, columns in extras.items():
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        if not rows:
            continue
        actual = {row[1] for row in rows}
        for name, declaration in columns.items():
            if name not in actual:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
                actual.add(name)


def _migrate(conn: sqlite3.Connection) -> None:
    """三期迁移：旧版占位表（config_json/status/channel 等列）与新 schema 不符，
    无生产数据，直接 DROP 后由 SCHEMA 重建。已符合新 schema 的表保留数据。"""
    for table, expected in _EXPECTED_COLUMNS.items():
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        if not rows:
            continue  # 表不存在，由 SCHEMA 创建
        actual = {r[1] for r in rows}
        if not expected.issubset(actual):
            conn.execute(f"DROP TABLE IF EXISTS {table}")
    _migrate_chat_session_columns(conn)
    _migrate_knowledge_relation_columns(conn)


def _watchlist_item_needs_rebuild(conn: sqlite3.Connection) -> bool:
    """老库 watchlist_item 缺 group_id/exchange，或 type/唯一约束仍是一期定义。"""
    rows = conn.execute("PRAGMA table_info(watchlist_item)").fetchall()
    if not rows:
        return False
    cols = {r[1] for r in rows}
    if "group_id" not in cols or "exchange" not in cols:
        return True
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='watchlist_item'"
    ).fetchone()
    sql = (sql_row[0] if sql_row else "") or ""
    if "hk" not in sql or "UNIQUE (user_id, type, symbol)" in sql:  # noqa: SIM103 - legacy schema predicate
        return True
    return False


def _rebuild_watchlist_item(conn: sqlite3.Connection) -> None:
    """重建 watchlist_item：扩 type、加 group_id/exchange、唯一约束改为 (user_id, symbol)。"""
    if is_mysql():
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(watchlist_item)").fetchall()}
    select_exchange = "exchange" if "exchange" in cols else "NULL"
    select_group = "group_id" if "group_id" in cols else "NULL"
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        """
        CREATE TABLE watchlist_item_new (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
            type       TEXT NOT NULL CHECK (type IN ('stock', 'hk', 'us', 'fund')),
            symbol     TEXT NOT NULL,
            name       TEXT NOT NULL DEFAULT '',
            market     TEXT,
            exchange   TEXT,
            group_id   INTEGER REFERENCES watchlist_group(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (user_id, symbol)
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO watchlist_item_new
            (id, user_id, type, symbol, name, market, exchange, group_id, created_at)
        SELECT id, user_id, type, symbol, name, market, {select_exchange}, {select_group}, created_at
        FROM watchlist_item
        """
    )
    conn.execute("DROP TABLE watchlist_item")
    conn.execute("ALTER TABLE watchlist_item_new RENAME TO watchlist_item")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_watchlist_item_user_type ON watchlist_item(user_id, type)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_watchlist_item_group ON watchlist_item(group_id)"
    )
    conn.execute("PRAGMA foreign_keys = ON")


def _backfill_watchlist_groups(conn: sqlite3.Connection) -> None:
    """老数据：每用户建默认组，把 group_id 为空的条目归入默认组。"""
    user_ids = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT user_id FROM watchlist_item WHERE group_id IS NULL"
        ).fetchall()
    ]
    orphans = [
        r[0]
        for r in conn.execute(
            "SELECT id FROM user WHERE id NOT IN (SELECT user_id FROM watchlist_group)"
            " AND id IN (SELECT DISTINCT user_id FROM watchlist_item)"
        ).fetchall()
    ]
    for uid in sorted(set(user_ids + orphans)):
        row = conn.execute(
            "SELECT id FROM watchlist_group WHERE user_id = ? AND is_default = 1",
            (uid,),
        ).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO watchlist_group (user_id, name, is_default, sort) "
                "VALUES (?, '默认', 1, 0)",
                (uid,),
            )
            gid = cur.lastrowid
        else:
            gid = row[0]
        conn.execute(
            "UPDATE watchlist_item SET group_id = ? WHERE user_id = ? AND group_id IS NULL",
            (gid, uid),
        )


def _migrate_watchlist(conn: sqlite3.Connection) -> None:
    """自选分组改造：新库走 SCHEMA；老库 ALTER/重建 + 默认组回填。"""
    if _watchlist_item_needs_rebuild(conn):
        _rebuild_watchlist_item(conn)
    else:
        cols = {
            r[1] for r in conn.execute("PRAGMA table_info(watchlist_item)").fetchall()
        }
        if cols and "group_id" not in cols:
            conn.execute("ALTER TABLE watchlist_item ADD COLUMN group_id INTEGER")
        if cols and "exchange" not in cols:
            conn.execute("ALTER TABLE watchlist_item ADD COLUMN exchange TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_watchlist_item_group ON watchlist_item(group_id)"
        )
    _backfill_watchlist_groups(conn)


def _mysql_drop_all(conn) -> None:
    conn.execute("SET FOREIGN_KEY_CHECKS = 0")
    for table in MYSQL_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS `{table}`")
    conn.execute("SET FOREIGN_KEY_CHECKS = 1")


def _mysql_table_names(conn) -> set[str]:
    return {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }


def _mysql_tables_ready(conn) -> bool:
    return set(MYSQL_TABLES).issubset(_mysql_table_names(conn))


def _mysql_legacy_core_ready(conn) -> bool:
    """Whether an old deployment is complete enough for read/write compatibility mode.

    Missing strategy-platform tables are expected during a DBA-first rolling migration.
    Missing the old core tables instead means a wrong/blank database and must remain a
    startup error; swallowing CREATE permission failures in that case would only defer
    the failure to an arbitrary request.
    """
    return {
        "user",
        "model",
        "task_template",
        "automation_task",
        "automation_run",
    }.issubset(_mysql_table_names(conn))


def _mysql_truncate_all(conn) -> None:
    """清数据、保留 schema，并重置 AUTO_INCREMENT。

    默认走一次性 MULTI_STATEMENTS 连接（不进池），把当前表清单 TRUNCATE
    打成一条，避开逐表 RDS RTT；失败则回退到当前连接逐表执行。
    """
    parts = ["SET FOREIGN_KEY_CHECKS=0"]
    parts.extend(f"TRUNCATE TABLE `{t}`" for t in MYSQL_TABLES)
    parts.append("SET FOREIGN_KEY_CHECKS=1")
    # TRUNCATE 走另一条连接。本连接若还开着 RR 事务，读视图早于 MySQL 8 重建后的表定义，
    # 之后再读这些表报 1412；持有的元数据锁还会让那条连接的 TRUNCATE 等锁。先结束事务。
    conn.commit()
    try:
        mysql_exec_multi(config, ";".join(parts) + ";")
        return
    except Exception:  # noqa: BLE001 - preserve the legacy failure boundary
        conn.execute("SET FOREIGN_KEY_CHECKS = 0")
        for table in MYSQL_TABLES:
            conn.execute(f"TRUNCATE TABLE `{table}`")
        conn.execute("SET FOREIGN_KEY_CHECKS = 1")


_TEST_RESET_DONE = False
_MYSQL_POST_DONE = False

_chat_job_ensured = False
_chat_job_columns_cache: set[str] | None = None


def _mysql_add_column_if_missing(conn, table: str, column: str, decl: str) -> None:
    cols = table_columns(conn, table)
    if cols and column not in cols:
        try:
            conn.execute(f"ALTER TABLE `{table}` ADD COLUMN `{column}` {decl}")
        except OperationalError as exc:
            # 权限隔离（myfund@% 无 ALTER）：自动补列被 DB 引擎拒绝。
            # 不崩溃（服务自愈优先），提示用 scripts/migrate_schema.py 以 DBA 账号执行。
            code = str(exc)
            if "denied" in code or "1142" in code or "1044" in code:
                logger.warning(
                    "ALTER TABLE %s ADD COLUMN %s 被拒绝（无 DDL 权限），"
                    "schema 变更请用 scripts/migrate_schema.py 以 DBA 账号执行",
                    table,
                    column,
                )
                return
            raise


def _mysql_add_index_if_missing(
    conn,
    table: str,
    index_name: str,
    columns: tuple[str, ...],
    *,
    unique: bool = False,
) -> None:
    available_columns = table_columns(conn, table)
    if not available_columns or not set(columns).issubset(available_columns):
        return
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM INFORMATION_SCHEMA.STATISTICS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? AND INDEX_NAME = ?",
        (table, index_name),
    ).fetchone()
    count = (
        row["n"] if row is not None and "n" in row.keys() else (row[0] if row else 0)  # noqa: SIM118 - sqlite Row membership requires keys()
    )
    if int(count or 0) > 0:
        return
    safe_columns = ", ".join(f"`{name}`" for name in columns)
    kind = "UNIQUE INDEX" if unique else "INDEX"
    try:
        conn.execute(
            f"ALTER TABLE `{table}` ADD {kind} `{index_name}` ({safe_columns})"
        )
    except OperationalError as exc:
        code = str(exc)
        if "denied" in code or "1142" in code or "1044" in code:
            logger.warning(
                "ADD INDEX %s.%s 被拒绝（无 DDL 权限）；请走 DBA schema 迁移",
                table,
                index_name,
            )
            return
        raise


def _mysql_drop_automation_task_type_checks(conn) -> None:
    """移除旧 MySQL task_type 枚举 CHECK；常见标签仍由应用层作为建议提供。"""
    if not table_columns(conn, "automation_task"):
        return
    try:
        rows = conn.execute(
            "SELECT tc.CONSTRAINT_NAME AS constraint_name, "
            "cc.CHECK_CLAUSE AS check_clause "
            "FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc "
            "JOIN INFORMATION_SCHEMA.CHECK_CONSTRAINTS cc "
            "ON cc.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA "
            "AND cc.CONSTRAINT_NAME = tc.CONSTRAINT_NAME "
            "WHERE tc.TABLE_SCHEMA = DATABASE() "
            "AND tc.TABLE_NAME = 'automation_task' "
            "AND tc.CONSTRAINT_TYPE = 'CHECK'"
        ).fetchall()
    except Exception:
        logger.warning(
            "读取 automation_task CHECK 约束失败，跳过自动迁移", exc_info=True
        )
        return
    task_type_checks = []
    for row in rows:
        keys = row.keys() if hasattr(row, "keys") else []
        name = row["constraint_name"] if "constraint_name" in keys else row[0]
        clause = row["check_clause"] if "check_clause" in keys else row[1]
        if "task_type" in str(clause or "").lower():
            task_type_checks.append(str(name or ""))
    if not task_type_checks:
        return

    # MariaDB 把列内联 CHECK 命名为列名，但不支持 DROP CHECK；重新声明列会
    # 原子删除该列的旧内联 CHECK。MySQL 也接受 MODIFY COLUMN。
    try:
        conn.execute(
            "ALTER TABLE `automation_task` "
            "MODIFY COLUMN `task_type` VARCHAR(64) NOT NULL"
        )
        return
    except Exception:
        logger.warning(
            "通过 MODIFY COLUMN 移除 automation_task task_type CHECK 失败，"
            "尝试按约束名删除",
            exc_info=True,
        )

    # MySQL 8 的显式命名 CHECK 使用 DROP CHECK；兼容少数旧 MariaDB 版本的
    # DROP CONSTRAINT。两种都失败时保留启动能力并提示 DBA 手工迁移。
    for name in task_type_checks:
        safe_name = name.replace("`", "``")
        if not safe_name:
            continue
        try:
            conn.execute(f"ALTER TABLE `automation_task` DROP CHECK `{safe_name}`")
            continue
        except Exception:  # noqa: S110, BLE001 - legacy migration supports older engines
            pass
        try:
            conn.execute(f"ALTER TABLE `automation_task` DROP CONSTRAINT `{safe_name}`")
        except Exception:
            logger.warning(
                "移除 automation_task task_type CHECK 失败 constraint=%s；"
                "请用 DBA 账号执行 schema 迁移",
                safe_name,
                exc_info=True,
            )


def _migrate_mysql(conn) -> None:
    """幂等：information_schema 判断列，只 ADD COLUMN，不再重建表。"""
    if not table_columns(conn, "chat_session"):
        return
    extras = {
        "chat_session": {
            "name": "TEXT",
            "is_pinned": "TINYINT(1) NOT NULL DEFAULT 0",
            "is_archived": "TINYINT(1) NOT NULL DEFAULT 0",
            "updated_at": "VARCHAR(32) NULL",
            "automation_id": "BIGINT NULL",
        },
        "user": {
            "role": "VARCHAR(32) NOT NULL DEFAULT 'user'",
            "enabled": "TINYINT(1) NOT NULL DEFAULT 1",
            "display_name": "TEXT",
            "avatar_type": "VARCHAR(32) NOT NULL DEFAULT 'text'",
            "avatar_text": "TEXT",
            "avatar_color": "TEXT",
            "avatar_url": "TEXT",
            "preferences": "VARCHAR(8192) NOT NULL DEFAULT '{}'",
            "token_version": "INT NOT NULL DEFAULT 0",
        },
        "model": {
            "base_url": "TEXT NOT NULL",
            "api_key": "TEXT NOT NULL",
            "timeout_sec": "DOUBLE NOT NULL DEFAULT 60",
            "max_tokens": "INT NULL",
            "temperature": "DOUBLE NULL",
            "top_p": "DOUBLE NULL",
            "seed": "BIGINT NULL",
            "extra_config": "VARCHAR(8192) NOT NULL DEFAULT '{}'",
            "catalog": "VARCHAR(16) NOT NULL DEFAULT 'myfund'",
        },
        "task_template": {
            "card_config": "VARCHAR(8192) NOT NULL DEFAULT '{}'",
        },
        "automation_task": {
            "prompt": "TEXT",
            "notify_channel": "TEXT",
            "build_started_at": "VARCHAR(32) NULL",
            "exec_lease_until": "DATETIME NULL",
            "schedule_requeue_pending": "TINYINT NOT NULL DEFAULT 0",
            "definition": "LONGTEXT NULL",
            "source": "VARCHAR(64) NOT NULL DEFAULT 'custom'",
            "template_id": "VARCHAR(64) NULL",
            "plugin": "VARCHAR(128) NULL",
            "strategy_id": "BIGINT NULL",
            "strategy_revision_id": "BIGINT NULL",
            "portfolio_id": "BIGINT NULL",
            "definition_version": "BIGINT NOT NULL DEFAULT 0",
        },
        "automation_run": {
            "task_name": "TEXT",
            "pending_question": "TEXT",
            "pending_choices": "TEXT",
            "confirm_answer": "TEXT",
            "confirmed_at": "VARCHAR(32) NULL",
            "pending_proposal": "TEXT",
            "proposal_status": "TEXT",
            "warning": "TEXT NULL",
            "outcome_status": "VARCHAR(16) NULL",
            "report_quality_score": "DOUBLE NULL",
            "report_quality_band": "VARCHAR(16) NULL",
            "strategy_id": "BIGINT NULL",
            "strategy_revision_id": "BIGINT NULL",
            "portfolio_snapshot_id": "BIGINT NULL",
            "strategy_hash": "CHAR(64) NULL",
            "schedule_requeue": "TINYINT NOT NULL DEFAULT 0",
        },
        "notification_channel": {
            "is_default": "TINYINT(1) NOT NULL DEFAULT 0",
        },
        "notification_outbox": {
            "next_attempt_at": "DATETIME NULL",
            "max_attempts": "INT NOT NULL DEFAULT 3",
            "backoff_seconds": "DOUBLE NOT NULL DEFAULT 3",
            "idempotency_key": "VARCHAR(128) NULL",
            "automation_run_id": "BIGINT NULL",
        },
        "fund_estimate_cache": {
            "bias": "DOUBLE NULL",
            "bias_n": "INT NULL",
        },
        "watchlist_item": {
            "group_id": "BIGINT NULL",
            "exchange": "VARCHAR(32) NULL",
        },
        "user_point_account": {
            "reserved": "BIGINT NOT NULL DEFAULT 0",
        },
        "chat_job": {
            "user_id": "BIGINT NULL",
        },
        "knowledge_doc": {
            "relation_pending": "INT NOT NULL DEFAULT 0",
        },
        "knowledge_edge": {
            "relation_note": "TEXT NULL",
            "relation_type": "VARCHAR(32) NULL",
            "relation_checked": "INT NOT NULL DEFAULT 0",
        },
        "screen_badcase": {
            "fail_category": "VARCHAR(32) NOT NULL DEFAULT 'upstream'",
            "call_id": "VARCHAR(64) NULL",
            "owner": "VARCHAR(64) NULL",
            "fix_version": "VARCHAR(128) NULL",
            "regression_sample": "TEXT NULL",
            "verified": "TINYINT(1) NOT NULL DEFAULT 0",
        },
        "security_master": {
            "instrument_type": "VARCHAR(16) NULL",
            "governance_flag": "VARCHAR(16) NULL",
        },
        "security_catalog": {
            "instrument_type": "VARCHAR(16) NULL",
            "governance_flag": "VARCHAR(16) NULL",
        },
        "mybot": {
            "work_agreement_json": "TEXT NULL",
            "expert_mounted": "TINYINT(1) NOT NULL DEFAULT 1",
            "delivery_peer_bot_id": "BIGINT NULL",
        },
        "mybot_agent": {
            "owner_user_id": "BIGINT NULL",
            "ref_bot_id": "BIGINT NULL",
        },
        "mybot_run": {
            "proposal_id": "BIGINT NULL",
            "progress_json": "TEXT NULL",
            "stream_json": "MEDIUMTEXT NULL",
            "origin": "VARCHAR(16) NOT NULL DEFAULT 'message'",
            "schedule_task_id": "BIGINT NULL",
        },
        "expert_call": {
            "request_json": "MEDIUMTEXT NULL",
        },
    }
    for table, cols in extras.items():
        if not table_columns(conn, table):
            continue
        for name, decl in cols.items():
            _mysql_add_column_if_missing(conn, table, name, decl)
    _mysql_add_index_if_missing(
        conn,
        "automation_task",
        "idx_automation_task_strategy",
        ("strategy_id", "strategy_revision_id"),
    )
    ensure_automation_task_bot_id(conn)
    _mysql_add_index_if_missing(
        conn,
        "automation_run",
        "idx_automation_run_strategy",
        ("strategy_id", "strategy_revision_id"),
    )
    if "idempotency_key" in table_columns(conn, "notification_outbox"):
        conn.execute(
            "UPDATE notification_outbox "
            "SET idempotency_key = CONCAT('legacy-', id) "
            "WHERE idempotency_key IS NULL OR idempotency_key = ''"
        )
        _mysql_add_index_if_missing(
            conn,
            "notification_outbox",
            "uq_notification_outbox_idempotency",
            ("idempotency_key",),
            unique=True,
        )
    _mysql_drop_automation_task_type_checks(conn)
    ensure_automation_run_warning_column(conn)
    from .workflow_signal_schema import migrate_mysql

    migrate_mysql(conn)
    _ensure_notification_outbox_delivery_status(conn)
    conn.execute(
        "UPDATE chat_session SET updated_at = COALESCE(updated_at, created_at, NOW()) "
        "WHERE updated_at IS NULL OR updated_at = ''"
    )
    ensure_chat_session_uuid_column(conn)


# TRUNCATE/DROP 只允许作用在测试库上（P0 事故防护：2026-08-31 cursor 裸跑
# pytest 直连生产库 myfund 被清空）。生产库名（myfund / fin-data 等）一律拒绝。
_TEST_DB_NAMES = {"myfund_test", "myfund_test_local"}


def _assert_reset_target_is_test_db() -> None:
    """MYFUND_TEST_RESET=1 触发 TRUNCATE/DROP 前校验目标库是测试库。

    防止测试套件经环境变量串扰直连生产库时把 24 表清空。
    允许：白名单测试库名，或以 _test / test_ 结尾/开头的库名。
    拒绝：生产库名（myfund 等）。
    """
    db_name = (getattr(config, "MYFUND_DB_NAME", "") or "").strip().lower()
    if not db_name:
        raise RuntimeError("MYFUND_TEST_RESET=1 但无法解析目标库名，拒绝 TRUNCATE/DROP")
    if db_name in _TEST_DB_NAMES:
        return
    if db_name.endswith("_test") or db_name.startswith("test_"):
        return
    raise RuntimeError(
        f"MYFUND_TEST_RESET=1 的目标库 {db_name!r} 不是测试库，"
        "拒绝 TRUNCATE/DROP（防止误清生产库）"
    )


def _ensure_connector_market(conn) -> None:
    try:
        from .connector_market import ensure_connector_schema

        ensure_connector_schema(conn)
    except Exception:
        logger.warning(
            "connector market schema unavailable; /api/connectors will fail closed",
            exc_info=True,
        )


def init_db() -> None:
    """首次启动自动建表（幂等，可重复调用）。

    MySQL：CREATE TABLE IF NOT EXISTS + information_schema 补列。
    MYFUND_TEST_RESET=1：缺表才建；已存在则只 TRUNCATE 清数据（不 DROP）。
    SQLite：保留原 SCHEMA / 重建表迁移，供回滚。
    """
    if is_mysql():
        global \
            _TEST_RESET_DONE, \
            _MYSQL_POST_DONE, \
            _chat_job_ensured, \
            _chat_job_columns_cache
        with get_conn() as conn:
            reset = os.getenv("MYFUND_TEST_RESET", "").strip().lower() in {
                "1",
                "true",
                "yes",
            }
            if reset and not _TEST_RESET_DONE:
                _assert_reset_target_is_test_db()
                if _mysql_tables_ready(conn):
                    _mysql_truncate_all(conn)
                else:
                    _mysql_drop_all(conn)
                    if hasattr(conn, "executescript_native"):
                        conn.executescript_native(MYSQL_SCHEMA)
                    else:
                        conn.executescript(MYSQL_SCHEMA)
                _TEST_RESET_DONE = True
                _MYSQL_POST_DONE = False
                _chat_job_ensured = False
                _chat_job_columns_cache = None
            elif not _mysql_tables_ready(conn):
                try:
                    if hasattr(conn, "executescript_native"):
                        conn.executescript_native(MYSQL_SCHEMA)
                    else:
                        conn.executescript(MYSQL_SCHEMA)
                    _MYSQL_POST_DONE = False
                    _chat_job_ensured = False
                    _chat_job_columns_cache = None
                except OperationalError as exc:
                    code = str(exc).lower()
                    if (
                        "denied" not in code
                        and "1142" not in code
                        and "1044" not in code
                    ):
                        raise
                    if not _mysql_legacy_core_ready(conn):
                        raise
                    # 生产服务账号按设计没有 CREATE/ALTER 权限。允许旧 API 在
                    # DBA-first 滚动迁移前继续启动；新领域 API 会明确返回 503。
                    logger.warning(
                        "MySQL schema 不完整且服务账号无 DDL 权限；"
                        "请先运行 scripts/migrate_schema.py，旧功能保持可用",
                        exc_info=True,
                    )
            # 测试重置：schema 已是当前 DDL，跳过 information_schema 补列；
            # 同进程后续 init_db 不再 migrate/seed（模块间由子进程隔离）。
            if not _MYSQL_POST_DONE:
                # _migrate_mysql 幂等补列（information_schema 判断）；reset 时也跑，
                # 兼容「常驻旧测试库 IF NOT EXISTS 未重建」导致的新列缺失。
                _migrate_mysql(conn)
                if not reset:
                    _backfill_watchlist_groups(conn)
                    _ensure_point_tx_unique(conn)
                from .templates import seed_default_templates

                seed_default_templates(conn)
                from .models import seed_default_models

                seed_default_models(conn)
                _encrypt_stored_secrets(conn)
                _check_schema_migrations_ledger(conn, warn=not reset)
                try:
                    from .agent_prompt_templates import (
                        seed_default_agent_prompt_templates,
                    )

                    seed_default_agent_prompt_templates(conn)
                except Exception:
                    logger.warning(
                        "agent prompt template table unavailable; legacy prompts remain active",
                        exc_info=True,
                    )
                try:
                    from .subagent_registry import seed_builtin_subagents

                    seed_builtin_subagents(conn)
                except Exception:
                    logger.warning(
                        "subagent registry unavailable; runtime will use builtin fallback",
                        exc_info=True,
                    )
                _MYSQL_POST_DONE = True
            ensure_chat_job_table(conn, _force=True)
            ensure_chat_session_uuid_column(conn)
            from .maintenance import ensure_app_settings_table

            ensure_app_settings_table(conn)
            try:
                from .pending_charges import ensure_pending_point_charge_table

                ensure_pending_point_charge_table(conn)
            except Exception:
                logger.warning(
                    "pending_point_charge table unavailable; replay after top-up is skipped",
                    exc_info=True,
                )
            try:
                from .expert import ensure_expert_call_schema

                ensure_expert_call_schema(conn)
            except Exception:
                logger.warning(
                    "expert_call schema unavailable; POST /api/v1/expert/calls will fail closed",
                    exc_info=True,
                )
            _ensure_connector_market(conn)
            try:
                from .mybot_decision import ensure_route_decision_schema

                ensure_route_decision_schema(conn)
            except Exception:
                logger.warning(
                    "mybot_route_decision schema unavailable; shadow audit is skipped",
                    exc_info=True,
                )
            try:
                from .mybot_route_correction import ensure_route_example_schema

                ensure_route_example_schema(conn)
            except Exception:
                logger.warning(
                    "route_example schema unavailable; correction samples are skipped",
                    exc_info=True,
                )
            try:
                from .mybot_route_bank import ensure_route_bank_schema

                ensure_route_bank_schema(conn)
            except Exception:
                logger.warning(
                    "route_question_bank schema unavailable; online load fail-closed",
                    exc_info=True,
                )
            try:
                from .mybot_route_dicts import ensure_route_dicts_schema

                ensure_route_dicts_schema(conn)
            except Exception:
                logger.warning(
                    "route keyword/trigger schema unavailable; classify fail-closed",
                    exc_info=True,
                )
            try:
                from .mybot_route_calibrate import ensure_route_model_release_schema

                ensure_route_model_release_schema(conn)
            except Exception:
                logger.warning(
                    "route_model_release schema unavailable; light decision uses stub",
                    exc_info=True,
                )
            try:
                from .mybot_delivery import ensure_mybot_delivery_schema

                ensure_mybot_delivery_schema(conn)
            except Exception:
                logger.warning(
                    "mybot agent/delivery schema unavailable; expert pills are skipped",
                    exc_info=True,
                )
            try:
                from .mybot_history import ensure_history_pack_schema

                ensure_history_pack_schema(conn)
            except Exception:
                logger.warning(
                    "mybot history schema unavailable; HistoryPack stays H0",
                    exc_info=True,
                )
            try:
                from .mybot_session import ensure_mybot_session_schema

                ensure_mybot_session_schema(conn)
            except Exception:
                logger.warning(
                    "mybot session schema unavailable; transcript inject falls back",
                    exc_info=True,
                )
            from .mybot_transcript_store import ensure_mybot_transcript_compaction_schema

            ensure_mybot_transcript_compaction_schema(conn)
            try:
                ensure_mybot_p2_schema(conn)
            except Exception:
                logger.warning(
                    "mybot library/wake schema unavailable; P2 routes will fail closed",
                    exc_info=True,
                )
            try:
                from .mybot_memo import ensure_mybot_memo_schema

                ensure_mybot_memo_schema(conn)
            except Exception:
                logger.warning(
                    "mybot_memo schema unavailable; memo tools will fail closed",
                    exc_info=True,
                )
            try:
                from .points import ensure_user_point_reserved_column

                ensure_user_point_reserved_column(conn)
            except Exception:
                logger.warning(
                    "user_point_account.reserved unavailable; estimates fall back to raw balance",
                    exc_info=True,
                )
            try:
                from .automation_config import ensure_automation_config_table

                ensure_automation_config_table(conn)
            except Exception:
                logger.warning(
                    "automation_config table unavailable; DB defaults remain optional",
                    exc_info=True,
                )
            try:
                from .chat_gate_config import ensure_chat_gate_config_tables

                ensure_chat_gate_config_tables(conn)
            except Exception:
                logger.warning(
                    "chat gate config tables unavailable; runtime will use env/defaults",
                    exc_info=True,
                )
        return

    _ensure_data_dir()
    with get_conn() as conn:
        _migrate(conn)
        _migrate_watchlist_item_columns(conn)
        _migrate_user_columns(conn)
        _migrate_model_columns(conn)
        conn.executescript(SCHEMA)
        _ensure_mybot_run_proposal_column(conn)
        _ensure_mybot_run_progress_column(conn)
        ensure_mybot_p2_schema(conn)
        try:
            from .mybot_memo import ensure_mybot_memo_schema

            ensure_mybot_memo_schema(conn)
        except Exception:
            logger.warning(
                "mybot_memo schema unavailable; memo tools will fail closed",
                exc_info=True,
            )
        _migrate_security_profile_columns(conn)
        _ensure_user_memory_table(conn)
        ensure_chat_job_table(conn, _force=True)
        ensure_chat_session_uuid_column(conn)
        from .maintenance import ensure_app_settings_table

        ensure_app_settings_table(conn)
        try:
            from .pending_charges import ensure_pending_point_charge_table

            ensure_pending_point_charge_table(conn)
        except Exception:
            logger.warning(
                "pending_point_charge table unavailable; replay after top-up is skipped",
                exc_info=True,
            )
        try:
            from .expert import ensure_expert_call_schema

            ensure_expert_call_schema(conn)
        except Exception:
            logger.warning(
                "expert_call schema unavailable; POST /api/v1/expert/calls will fail closed",
                exc_info=True,
            )
        _ensure_connector_market(conn)
        try:
            from .mybot_decision import ensure_route_decision_schema

            ensure_route_decision_schema(conn)
        except Exception:
            logger.warning(
                "mybot_route_decision schema unavailable; shadow audit is skipped",
                exc_info=True,
            )
        try:
            from .mybot_route_correction import ensure_route_example_schema

            ensure_route_example_schema(conn)
        except Exception:
            logger.warning(
                "route_example schema unavailable; correction samples are skipped",
                exc_info=True,
            )
        try:
            from .mybot_route_bank import ensure_route_bank_schema

            ensure_route_bank_schema(conn)
        except Exception:
            logger.warning(
                "route_question_bank schema unavailable; online load fail-closed",
                exc_info=True,
            )
        try:
            from .mybot_route_dicts import ensure_route_dicts_schema

            ensure_route_dicts_schema(conn)
        except Exception:
            logger.warning(
                "route keyword/trigger schema unavailable; classify fail-closed",
                exc_info=True,
            )
        try:
            from .mybot_route_calibrate import ensure_route_model_release_schema

            ensure_route_model_release_schema(conn)
        except Exception:
            logger.warning(
                "route_model_release schema unavailable; light decision uses stub",
                exc_info=True,
            )
        try:
            from .mybot_delivery import ensure_mybot_delivery_schema

            ensure_mybot_delivery_schema(conn)
        except Exception:
            logger.warning(
                "mybot agent/delivery schema unavailable; expert pills are skipped",
                exc_info=True,
            )
        try:
            from .mybot_history import ensure_history_pack_schema

            ensure_history_pack_schema(conn)
        except Exception:
            logger.warning(
                "mybot history schema unavailable; HistoryPack stays H0",
                exc_info=True,
            )
        try:
            from .mybot_session import ensure_mybot_session_schema

            ensure_mybot_session_schema(conn)
        except Exception:
            logger.warning(
                "mybot session schema unavailable; transcript inject falls back",
                exc_info=True,
            )
        from .mybot_transcript_store import ensure_mybot_transcript_compaction_schema

        ensure_mybot_transcript_compaction_schema(conn)
        try:
            from .mybot_push import ensure_mybot_push_schema

            ensure_mybot_push_schema(conn)
        except Exception:
            logger.warning(
                "mybot push schema unavailable; offline web push stays off",
                exc_info=True,
            )
        try:
            from .points import ensure_user_point_reserved_column

            ensure_user_point_reserved_column(conn)
        except Exception:
            logger.warning(
                "user_point_account.reserved unavailable; estimates fall back to raw balance",
                exc_info=True,
            )
        try:
            from .automation_config import ensure_automation_config_table

            ensure_automation_config_table(conn)
        except Exception:
            logger.warning(
                "automation_config table unavailable; DB defaults remain optional",
                exc_info=True,
            )
        try:
            from .chat_gate_config import ensure_chat_gate_config_tables

            ensure_chat_gate_config_tables(conn)
        except Exception:
            logger.warning(
                "chat gate config tables unavailable; runtime will use env/defaults",
                exc_info=True,
            )
        _ensure_fund_cache_tables(conn)
        _migrate_fund_estimate_columns(conn)
        _backfill_watchlist_groups(conn)
        _migrate_automation_runtime(conn)
        if "sentinel_results" not in table_columns(conn, "automation_run"):
            conn.execute("ALTER TABLE automation_run ADD COLUMN sentinel_results TEXT")
        _migrate_notification_tables(conn)
        _migrate_task_template_card_config(conn)
        _rebuild_automation_task_if_type_stale(conn)
        # 类型 CHECK 重建会丢掉重建 SQL 里没有的列；bot_id 在重建后再补一次。
        ensure_automation_task_bot_id(conn)
        _ensure_point_tx_unique(conn)
        from .templates import seed_default_templates

        seed_default_templates(conn)
        from .models import seed_default_models

        seed_default_models(conn)
        _encrypt_stored_secrets(conn)
        _check_schema_migrations_ledger(conn, warn=False)
        from .agent_prompt_templates import seed_default_agent_prompt_templates

        seed_default_agent_prompt_templates(conn)
        from .subagent_registry import seed_builtin_subagents

        seed_builtin_subagents(conn)


def _check_schema_migrations_ledger(conn, *, warn: bool) -> None:
    """建 schema_migrations 台账表；MySQL 生产启动时列出未登记的迁移文件打 WARNING。

    只提醒不执行。生产服务账号按设计没有 CREATE 权限：台账表建不出来时只提示由 DBA
    用 scripts/migrate_schema.py 建表，任何异常都不得阻断启动。
    """
    from .schema_migrations import (
        ensure_schema_migrations_table,
        is_permission_error,
        warn_pending_migrations,
    )

    try:
        ensure_schema_migrations_table(conn)
    except Exception as exc:  # noqa: BLE001 - 台账是运维辅助
        if is_permission_error(exc):
            logger.warning(
                "schema_migrations 台账表不存在且服务账号无 CREATE 权限；"
                "请 DBA 运行 scripts/migrate_schema.py 建表，"
                "再用 --mark-applied 登记已执行迁移"
            )
        else:
            logger.warning("schema_migrations ledger table unavailable", exc_info=True)
        return
    if not warn:
        return
    try:
        warn_pending_migrations(conn)
    except Exception:  # noqa: BLE001
        logger.warning("schema_migrations pending check skipped", exc_info=True)


def _encrypt_stored_secrets(conn) -> None:
    """MYFUND_KEY_ENC_KEY 已配置时把存量明文密钥转密文；失败只告警，不阻断启动。"""
    try:
        from .secret_store import migrate_plaintext_secrets

        migrate_plaintext_secrets(conn)
    except Exception:  # noqa: BLE001 - 读侧对明文透明，下次启动再试
        logger.warning("stored secret encryption skipped", exc_info=True)


def _rebuild_automation_task_if_status_stale(conn: sqlite3.Connection) -> None:
    """SQLite 无法 ALTER CHECK：老库缺 building / failed 时重建 automation_task。"""
    if _is_mysql_conn(conn):
        return
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='automation_task'"
    ).fetchone()
    sql = (sql_row[0] if sql_row else "") or ""
    if "building" in sql and "'failed'" in sql:
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()}
    if not cols or "status" not in cols:
        return

    def src(name: str, fallback: str = "NULL") -> str:
        return name if name in cols else fallback

    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        f"""
        CREATE TABLE automation_task_new (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
            name          TEXT NOT NULL,
            description   TEXT NOT NULL DEFAULT '',
            {_AUTOMATION_TASK_TYPES_SQL},
            schedule_type TEXT NOT NULL,
            schedule_value TEXT NOT NULL,
            symbols       TEXT NOT NULL DEFAULT '[]',
            enabled       INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            {_AUTOMATION_TASK_STATUSES_SQL},
            proposal      TEXT NOT NULL DEFAULT '{{}}',
            clarification TEXT NOT NULL DEFAULT '[]',
            timezone      TEXT NOT NULL DEFAULT 'Asia/Shanghai',
            approved_at   TEXT,
            rejected_reason TEXT NOT NULL DEFAULT '',
            prompt        TEXT,
            notify_channel TEXT,
            build_started_at TEXT,
            exec_lease_until TEXT,
            definition    TEXT NOT NULL DEFAULT '{{}}',
            source        TEXT NOT NULL DEFAULT 'custom',
            template_id   TEXT,
            plugin        TEXT,
            strategy_id   INTEGER,
            strategy_revision_id INTEGER,
            portfolio_id  INTEGER,
            definition_version INTEGER NOT NULL DEFAULT 0,
            created_at    TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO automation_task_new (
            id, user_id, name, description, task_type, schedule_type,
            schedule_value, symbols, enabled, status, proposal, clarification,
            timezone, approved_at, rejected_reason, prompt, notify_channel,
            build_started_at, exec_lease_until, definition, source,
            template_id, plugin, strategy_id, strategy_revision_id,
            portfolio_id, definition_version, created_at
        )
        SELECT
            id, {src("user_id")}, {src("name")}, {src("description", "''")},
            {src("task_type")}, {src("schedule_type")}, {src("schedule_value")},
            {src("symbols", "'[]'")}, {src("enabled", "1")},
            status, {src("proposal", "'{{}}'")}, {src("clarification", "'[]'")},
            COALESCE({src("timezone", "'Asia/Shanghai'")}, 'Asia/Shanghai'),
            {src("approved_at")},
            COALESCE({src("rejected_reason", "''")}, ''),
            {src("prompt")}, {src("notify_channel")},
            {src("build_started_at")}, {src("exec_lease_until")},
            COALESCE({src("definition", "'{{}}'")}, '{{}}'),
            COALESCE({src("source", "'custom'")}, 'custom'),
            {src("template_id")}, {src("plugin")},
            {src("strategy_id")}, {src("strategy_revision_id")},
            {src("portfolio_id")},
            COALESCE({src("definition_version", "0")}, 0),
            COALESCE({src("created_at", "datetime('now')")}, datetime('now'))
        FROM automation_task
        """
    )
    conn.execute("DROP TABLE automation_task")
    conn.execute("ALTER TABLE automation_task_new RENAME TO automation_task")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_task_user ON automation_task(user_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_task_strategy "
        "ON automation_task(strategy_id, strategy_revision_id)"
    )
    conn.execute("PRAGMA foreign_keys = ON")


def _migrate_task_template_card_config(conn: sqlite3.Connection) -> None:
    """幂等：老库 task_template 补 card_config JSON 列。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(task_template)").fetchall()}
    if cols and "card_config" not in cols:
        conn.execute(
            "ALTER TABLE task_template ADD COLUMN card_config TEXT NOT NULL DEFAULT '{}'"
        )


def _rebuild_automation_task_if_type_stale(conn: sqlite3.Connection) -> None:
    """SQLite 无法 ALTER CHECK：老库仍限制 task_type 枚举时重建。"""
    if _is_mysql_conn(conn):
        return
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='automation_task'"
    ).fetchone()
    sql = (sql_row[0] if sql_row else "") or ""
    if "task_type in" not in sql.lower():
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()}
    if not cols or "task_type" not in cols:
        return

    def src(name: str, fallback: str = "NULL") -> str:
        return name if name in cols else fallback

    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        f"""
        CREATE TABLE automation_task_new (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
            name          TEXT NOT NULL,
            description   TEXT NOT NULL DEFAULT '',
            {_AUTOMATION_TASK_TYPES_SQL},
            schedule_type TEXT NOT NULL,
            schedule_value TEXT NOT NULL,
            symbols       TEXT NOT NULL DEFAULT '[]',
            enabled       INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            {_AUTOMATION_TASK_STATUSES_SQL},
            proposal      TEXT NOT NULL DEFAULT '{{}}',
            clarification TEXT NOT NULL DEFAULT '[]',
            timezone      TEXT NOT NULL DEFAULT 'Asia/Shanghai',
            approved_at   TEXT,
            rejected_reason TEXT NOT NULL DEFAULT '',
            prompt        TEXT,
            notify_channel TEXT,
            build_started_at TEXT,
            exec_lease_until TEXT,
            definition    TEXT NOT NULL DEFAULT '{{}}',
            source        TEXT NOT NULL DEFAULT 'custom',
            template_id   TEXT,
            plugin        TEXT,
            strategy_id   INTEGER,
            strategy_revision_id INTEGER,
            portfolio_id  INTEGER,
            definition_version INTEGER NOT NULL DEFAULT 0,
            created_at    TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO automation_task_new (
            id, user_id, name, description, task_type, schedule_type,
            schedule_value, symbols, enabled, status, proposal, clarification,
            timezone, approved_at, rejected_reason, prompt, notify_channel,
            build_started_at, exec_lease_until, definition, source,
            template_id, plugin, strategy_id, strategy_revision_id,
            portfolio_id, definition_version, created_at
        )
        SELECT
            id, {src("user_id")}, {src("name")}, {src("description", "''")},
            {src("task_type")}, {src("schedule_type")}, {src("schedule_value")},
            {src("symbols", "'[]'")}, {src("enabled", "1")},
            status, {src("proposal", "'{{}}'")}, {src("clarification", "'[]'")},
            COALESCE({src("timezone", "'Asia/Shanghai'")}, 'Asia/Shanghai'),
            {src("approved_at")},
            COALESCE({src("rejected_reason", "''")}, ''),
            {src("prompt")}, {src("notify_channel")},
            {src("build_started_at")}, {src("exec_lease_until")},
            COALESCE({src("definition", "'{{}}'")}, '{{}}'),
            COALESCE({src("source", "'custom'")}, 'custom'),
            {src("template_id")}, {src("plugin")},
            {src("strategy_id")}, {src("strategy_revision_id")},
            {src("portfolio_id")},
            COALESCE({src("definition_version", "0")}, 0),
            COALESCE({src("created_at", "datetime('now')")}, datetime('now'))
        FROM automation_task
        """
    )
    conn.execute("DROP TABLE automation_task")
    conn.execute("ALTER TABLE automation_task_new RENAME TO automation_task")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_task_user ON automation_task(user_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_task_strategy "
        "ON automation_task(strategy_id, strategy_revision_id)"
    )
    conn.execute("PRAGMA foreign_keys = ON")


def _ensure_mybot_run_proposal_column(conn) -> None:
    """旧库 mybot_run 补 proposal_id，把对话提案挂到已落库的 automation_task。"""
    if _is_mysql_conn(conn):
        _mysql_add_column_if_missing(conn, "mybot_run", "proposal_id", "BIGINT NULL")
        return
    cols = table_columns(conn, "mybot_run")
    if cols and "proposal_id" not in cols:
        conn.execute("ALTER TABLE mybot_run ADD COLUMN proposal_id INTEGER")


def _ensure_mybot_run_progress_column(conn) -> None:
    """旧库 mybot_run 补 progress_json，存派发/完成进度气泡，不进专家正文。"""
    if _is_mysql_conn(conn):
        _mysql_add_column_if_missing(conn, "mybot_run", "progress_json", "TEXT NULL")
        return
    cols = table_columns(conn, "mybot_run")
    if cols and "progress_json" not in cols:
        conn.execute("ALTER TABLE mybot_run ADD COLUMN progress_json TEXT")
    if cols and "stream_json" not in cols:
        conn.execute("ALTER TABLE mybot_run ADD COLUMN stream_json TEXT")


def ensure_mybot_message_request_schema(conn) -> None:
    """Old clients use NULL keys; retried messages have one durable request identity."""
    cols = table_columns(conn, "mybot_run")
    if not cols:
        return
    if _is_mysql_conn(conn):
        _mysql_add_column_if_missing(
            conn, "mybot_run", "client_request_id",
            "VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL",
        )
        _mysql_add_column_if_missing(conn, "mybot_run", "request_fingerprint", "CHAR(64) NULL")
        _mysql_add_column_if_missing(conn, "mybot_run", "execution_owner", "VARCHAR(64) NULL")
        _mysql_add_column_if_missing(conn, "mybot_run", "execution_lease_until", "DATETIME NULL")
        _mysql_add_index_if_missing(
            conn, "mybot_run", "uq_mybot_message_request",
            ("user_id", "bot_id", "client_request_id"), unique=True,
        )
        _mysql_add_index_if_missing(
            conn, "mybot_run", "idx_mybot_run_recovery",
            ("status", "execution_lease_until", "created_at"),
        )
        return
    if "client_request_id" not in cols:
        conn.execute("ALTER TABLE mybot_run ADD COLUMN client_request_id TEXT")
    if "request_fingerprint" not in cols:
        conn.execute("ALTER TABLE mybot_run ADD COLUMN request_fingerprint TEXT")
    if "execution_owner" not in cols:
        conn.execute("ALTER TABLE mybot_run ADD COLUMN execution_owner TEXT")
    if "execution_lease_until" not in cols:
        conn.execute("ALTER TABLE mybot_run ADD COLUMN execution_lease_until TEXT")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_mybot_message_request "
        "ON mybot_run(user_id, bot_id, client_request_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_mybot_run_recovery "
        "ON mybot_run(status, execution_lease_until, created_at)"
    )


def ensure_mybot_p2_schema(conn) -> None:
    """资料库表，以及唤醒来源列。旧库 CREATE IF NOT EXISTS / ALTER，幂等。"""
    from .mybot_page_shares import ensure_mybot_page_share_schema

    ensure_mybot_page_share_schema(conn)
    ensure_mybot_message_request_schema(conn)
    if _is_mysql_conn(conn):
        _mysql_add_column_if_missing(conn, "mybot", "work_agreement_json", "TEXT NULL")
    else:
        bot_columns = table_columns(conn, "mybot")
        if bot_columns and "work_agreement_json" not in bot_columns:
            conn.execute("ALTER TABLE mybot ADD COLUMN work_agreement_json TEXT")
    if _is_mysql_conn(conn):
        if not table_columns(conn, "mybot_run"):
            return
        _mysql_add_column_if_missing(
            conn, "mybot_run", "origin", "VARCHAR(16) NOT NULL DEFAULT 'message'"
        )
        _mysql_add_column_if_missing(
            conn, "mybot_run", "schedule_task_id", "BIGINT NULL"
        )
        _mysql_add_column_if_missing(
            conn, "mybot_run", "peer_call_id", "VARCHAR(64) NULL"
        )
        _mysql_add_column_if_missing(
            conn, "mybot_run", "peer_bot_id", "BIGINT NULL"
        )
        _mysql_add_index_if_missing(
            conn,
            "mybot_run",
            "idx_mybot_run_schedule",
            ("schedule_task_id", "id"),
        )
        _mysql_add_index_if_missing(
            conn,
            "mybot_run",
            "idx_mybot_run_peer",
            ("peer_call_id",),
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS library_item ("
            "id BIGINT NOT NULL AUTO_INCREMENT, "
            "user_id BIGINT NOT NULL, "
            "bot_id BIGINT NOT NULL, "
            "kind VARCHAR(16) NOT NULL, "
            "title VARCHAR(191) NOT NULL, "
            "summary TEXT NULL, "
            "url TEXT NULL, "
            "storage_key VARCHAR(255) NULL, "
            "mime VARCHAR(128) NULL, "
            "size_bytes BIGINT NULL, "
            "source VARCHAR(32) NOT NULL, "
            "source_ref VARCHAR(64) NOT NULL, "
            "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
            "PRIMARY KEY (id), "
            "UNIQUE KEY uq_library_item_ref (user_id, bot_id, source, source_ref), "
            "KEY idx_library_item_bot (user_id, bot_id, id)"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
        )
        from .mybot_task_gate import ensure_mybot_task_approval_table

        ensure_mybot_task_approval_table(conn)
        return
    cols = table_columns(conn, "mybot_run")
    if cols and "origin" not in cols:
        conn.execute(
            "ALTER TABLE mybot_run ADD COLUMN origin TEXT NOT NULL DEFAULT 'message'"
        )
    if cols and "schedule_task_id" not in cols:
        conn.execute("ALTER TABLE mybot_run ADD COLUMN schedule_task_id INTEGER")
    if cols and "peer_call_id" not in cols:
        conn.execute("ALTER TABLE mybot_run ADD COLUMN peer_call_id TEXT")
    if cols and "peer_bot_id" not in cols:
        conn.execute("ALTER TABLE mybot_run ADD COLUMN peer_bot_id INTEGER")
    if cols:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mybot_run_schedule "
            "ON mybot_run(schedule_task_id, id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mybot_run_peer ON mybot_run(peer_call_id)"
        )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS library_item ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "user_id INTEGER NOT NULL, "
        "bot_id INTEGER NOT NULL, "
        "kind TEXT NOT NULL, "
        "title TEXT NOT NULL, "
        "summary TEXT, "
        "url TEXT, "
        "storage_key TEXT, "
        "mime TEXT, "
        "size_bytes INTEGER, "
        "source TEXT NOT NULL, "
        "source_ref TEXT NOT NULL, "
        "created_at TEXT NOT NULL DEFAULT (datetime('now')), "
        "UNIQUE (user_id, bot_id, source, source_ref)"
        ")"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_library_item_bot "
        "ON library_item(user_id, bot_id, id)"
    )
    from .mybot_task_gate import ensure_mybot_task_approval_table

    ensure_mybot_task_approval_table(conn)


def ensure_automation_run_warning_column(conn) -> bool:
    """幂等：automation_run 补 warning TEXT NULL。

    MySQL 查 INFORMATION_SCHEMA.COLUMNS 后 ALTER；SQLite 用 PRAGMA table_info。
    已存在返回 False，新加返回 True。表不存在则跳过。
    """
    if _is_mysql_conn(conn):
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = 'automation_run' AND COLUMN_NAME = 'warning'"
        ).fetchone()
        n = 0
        if row is not None:
            n = row["n"] if hasattr(row, "keys") and "n" in row.keys() else row[0]  # noqa: SIM118 - sqlite Row membership requires keys()
        if int(n or 0) > 0:
            return False
        tables = conn.execute(
            "SELECT COUNT(*) AS n FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'automation_run'"
        ).fetchone()
        tn = 0
        if tables is not None:
            tn = (
                tables["n"]
                if hasattr(tables, "keys") and "n" in tables.keys()  # noqa: SIM118 - sqlite Row membership requires keys()
                else tables[0]
            )
        if int(tn or 0) == 0:
            return False
        conn.execute("ALTER TABLE automation_run ADD COLUMN warning TEXT NULL")
        return True
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()}
    if not cols or "warning" in cols:
        return False
    conn.execute("ALTER TABLE automation_run ADD COLUMN warning TEXT")
    return True


def _migrate_automation_runtime(conn: sqlite3.Connection) -> None:
    """幂等：老库 automation_task 补 prompt / notify_channel；扩 status CHECK
    （building / failed）；automation_run 补 task_name / 确认列 / warning；建 automation_confirm。

    不把这些列放进 _EXPECTED_COLUMNS，避免缺列时 DROP 整表丢数据。
    """
    rows = conn.execute("PRAGMA table_info(automation_task)").fetchall()
    cols = {r[1] for r in rows}
    if cols and "prompt" not in cols:
        conn.execute("ALTER TABLE automation_task ADD COLUMN prompt TEXT")
    if cols and "notify_channel" not in cols:
        conn.execute("ALTER TABLE automation_task ADD COLUMN notify_channel TEXT")
    if cols:
        _rebuild_automation_task_if_status_stale(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()}
    if cols and "build_started_at" not in cols:
        conn.execute("ALTER TABLE automation_task ADD COLUMN build_started_at TEXT")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()}
    if cols and "exec_lease_until" not in cols:
        conn.execute("ALTER TABLE automation_task ADD COLUMN exec_lease_until TEXT")
    task_draft_columns = {
        "definition": "TEXT NOT NULL DEFAULT '{}'",
        "source": "TEXT NOT NULL DEFAULT 'custom'",
        "template_id": "TEXT",
        "plugin": "TEXT",
        "strategy_id": "INTEGER",
        "strategy_revision_id": "INTEGER",
        "portfolio_id": "INTEGER",
        "definition_version": "INTEGER NOT NULL DEFAULT 0",
    }
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()}
    for name, declaration in task_draft_columns.items():
        if cols and name not in cols:
            conn.execute(f"ALTER TABLE automation_task ADD COLUMN {name} {declaration}")
            cols.add(name)
    run_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()
    }
    if run_cols and "task_name" not in run_cols:
        conn.execute("ALTER TABLE automation_run ADD COLUMN task_name TEXT")
        run_cols.add("task_name")
    for col, decl in _AUTOMATION_RUN_CONFIRM_COLUMNS.items():
        if run_cols and col not in run_cols:
            conn.execute(f"ALTER TABLE automation_run ADD COLUMN {col} {decl}")
            run_cols.add(col)
    run_identity_columns = {
        "strategy_id": "INTEGER",
        "strategy_revision_id": "INTEGER",
        "portfolio_snapshot_id": "INTEGER",
        "strategy_hash": "TEXT",
    }
    for col, decl in run_identity_columns.items():
        if run_cols and col not in run_cols:
            conn.execute(f"ALTER TABLE automation_run ADD COLUMN {col} {decl}")
            run_cols.add(col)
    run_outcome_columns = {
        "outcome_status": "TEXT",
        "report_quality_score": "REAL",
        "report_quality_band": "TEXT",
    }
    for col, decl in run_outcome_columns.items():
        if run_cols and col not in run_cols:
            conn.execute(f"ALTER TABLE automation_run ADD COLUMN {col} {decl}")
            run_cols.add(col)
    if ensure_automation_run_warning_column(conn):
        run_cols.add("warning")
    if run_cols:
        _rebuild_automation_run_if_status_stale(conn)
    run_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()
    }
    if run_cols and "schedule_requeue" not in run_cols:
        conn.execute(
            "ALTER TABLE automation_run ADD COLUMN schedule_requeue "
            "INTEGER NOT NULL DEFAULT 0"
        )
    task_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()
    }
    if task_cols and "schedule_requeue_pending" not in task_cols:
        conn.execute(
            "ALTER TABLE automation_task ADD COLUMN schedule_requeue_pending "
            "INTEGER NOT NULL DEFAULT 0"
        )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS automation_confirm ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "task_id INTEGER, run_id INTEGER, question TEXT, answer TEXT, created_at TEXT)"
    )
    _relax_automation_confirm_run_id(conn)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_run_task ON automation_run(task_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_run_user ON automation_run(user_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_task_strategy "
        "ON automation_task(strategy_id, strategy_revision_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_run_strategy "
        "ON automation_run(strategy_id, strategy_revision_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_confirm_task ON automation_confirm(task_id)"
    )
    ensure_automation_task_bot_id(conn)


def ensure_automation_task_bot_id(conn) -> None:
    """幂等：automation_task.bot_id 可空，并建 (user_id, bot_id) 索引。

    定时任务按 bot 区分。空值表示尚未从 mybot 上下文打标的历史任务，列表不收录。
    不加外键，避免打乱既有 TRUNCATE 顺序。
    """
    if _is_mysql_conn(conn):
        if not table_columns(conn, "automation_task"):
            return
        _mysql_add_column_if_missing(conn, "automation_task", "bot_id", "BIGINT NULL")
        _mysql_add_index_if_missing(
            conn,
            "automation_task",
            "idx_automation_task_user_bot",
            ("user_id", "bot_id"),
        )
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()}
    if not cols:
        return
    if "bot_id" not in cols:
        conn.execute("ALTER TABLE automation_task ADD COLUMN bot_id INTEGER")
        cols.add("bot_id")
    if "user_id" not in cols:
        return
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_task_user_bot "
        "ON automation_task(user_id, bot_id)"
    )


def _relax_automation_confirm_run_id(conn: sqlite3.Connection) -> None:
    """幂等：若旧库 automation_confirm.run_id 为 NOT NULL，重建为可空（补充信息无 run）。"""
    if _is_mysql_conn(conn):
        return
    info = conn.execute("PRAGMA table_info(automation_confirm)").fetchall()
    if not info:
        return
    run_col = next((r for r in info if r[1] == "run_id"), None)
    if run_col is None or int(run_col[3] or 0) == 0:
        return
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        "CREATE TABLE automation_confirm_new ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "task_id INTEGER, run_id INTEGER, question TEXT, answer TEXT, created_at TEXT)"
    )
    conn.execute(
        "INSERT INTO automation_confirm_new "
        "(id, task_id, run_id, question, answer, created_at) "
        "SELECT id, task_id, run_id, question, answer, created_at FROM automation_confirm"
    )
    conn.execute("DROP TABLE automation_confirm")
    conn.execute("ALTER TABLE automation_confirm_new RENAME TO automation_confirm")
    conn.execute("PRAGMA foreign_keys = ON")


def _rebuild_automation_run_if_status_stale(conn: sqlite3.Connection) -> None:
    """SQLite 无法 ALTER CHECK：老库缺运行终态时重建。"""
    if _is_mysql_conn(conn):
        return
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='automation_run'"
    ).fetchone()
    sql = (sql_row[0] if sql_row else "") or ""
    if (
        "waiting_user" in sql
        and "waiting_proposal" in sql
        and "silent" in sql
        and "no_hit" in sql
        and "insufficient_points" in sql
        and "'partial'" in sql
    ):
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()}
    if not cols:
        return

    def src(name: str, fallback: str = "NULL") -> str:
        return name if name in cols else fallback

    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        f"""
        CREATE TABLE automation_run_new (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id      INTEGER,
            user_id      INTEGER,
            task_name    TEXT,
            {_AUTOMATION_RUN_STATUSES_SQL},
            trigger      TEXT NOT NULL DEFAULT 'schedule',
            started_at   TEXT,
            finished_at  TEXT,
            output_path  TEXT,
            output_name  TEXT,
            error        TEXT,
            warning      TEXT,
            sentinel_results TEXT,
            outcome_status TEXT CHECK (outcome_status IN ('success', 'partial', 'emergency')),
            report_quality_score REAL,
            report_quality_band TEXT,
            pending_question TEXT,
            pending_choices  TEXT,
            confirm_answer   TEXT,
            confirmed_at     TEXT,
            pending_proposal TEXT,
            proposal_status  TEXT,
            strategy_id      INTEGER,
            strategy_revision_id INTEGER,
            portfolio_snapshot_id INTEGER,
            strategy_hash    TEXT,
            created_at   TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO automation_run_new (
            id, task_id, user_id, task_name, status, trigger,
            started_at, finished_at, output_path, output_name, error, warning,
            sentinel_results, outcome_status, report_quality_score, report_quality_band,
            pending_question, pending_choices, confirm_answer, confirmed_at,
            pending_proposal, proposal_status, strategy_id,
            strategy_revision_id, portfolio_snapshot_id, strategy_hash, created_at
        )
        SELECT
            id, {src("task_id")}, {src("user_id")}, {src("task_name")},
            status, {src("trigger", "'schedule'")},
            {src("started_at")}, {src("finished_at")},
            {src("output_path")}, {src("output_name")}, {src("error")},
            {src("warning")}, {src("sentinel_results")},
            {src("outcome_status")}, {src("report_quality_score")},
            {src("report_quality_band")},
            {src("pending_question")}, {src("pending_choices")},
            {src("confirm_answer")}, {src("confirmed_at")},
            {src("pending_proposal")}, {src("proposal_status")},
            {src("strategy_id")}, {src("strategy_revision_id")},
            {src("portfolio_snapshot_id")}, {src("strategy_hash")},
            {src("created_at", "datetime('now')")}
        FROM automation_run
        """
    )
    conn.execute("DROP TABLE automation_run")
    conn.execute("ALTER TABLE automation_run_new RENAME TO automation_run")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_run_task ON automation_run(task_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_run_user ON automation_run(user_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_automation_run_strategy "
        "ON automation_run(strategy_id, strategy_revision_id)"
    )
    conn.execute("PRAGMA foreign_keys = ON")


def _migrate_notification_tables(conn: sqlite3.Connection) -> None:
    """幂等：建 notification tables，并补齐默认渠道与 outbox 重试字段。"""
    conn.executescript(_NOTIFICATION_DDL)
    cols = {
        r[1] for r in conn.execute("PRAGMA table_info(notification_channel)").fetchall()
    }
    if cols and "is_default" not in cols:
        conn.execute(
            "ALTER TABLE notification_channel "
            "ADD COLUMN is_default INTEGER NOT NULL DEFAULT 0"
        )
    outbox_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(notification_outbox)").fetchall()
    }
    outbox_extras = {
        "next_attempt_at": "TEXT",
        "max_attempts": "INTEGER NOT NULL DEFAULT 3",
        "backoff_seconds": "REAL NOT NULL DEFAULT 3",
        "idempotency_key": "TEXT",
    }
    for name, declaration in outbox_extras.items():
        if outbox_cols and name not in outbox_cols:
            conn.execute(
                f"ALTER TABLE notification_outbox ADD COLUMN {name} {declaration}"
            )
    conn.execute(
        "UPDATE notification_outbox SET idempotency_key = 'legacy-' || id "
        "WHERE idempotency_key IS NULL OR idempotency_key = ''"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_notification_outbox_idempotency "
        "ON notification_outbox(idempotency_key)"
    )
    outbox_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(notification_outbox)").fetchall()
    }
    if outbox_cols and "automation_run_id" not in outbox_cols:
        conn.execute(
            "ALTER TABLE notification_outbox ADD COLUMN automation_run_id INTEGER"
        )
    _ensure_notification_outbox_delivery_status(conn)


_OUTBOX_STATUS_CHECK = (
    "'pending','sent','failed','expired','delivering','outcome_unknown'"
)


def _ensure_notification_outbox_delivery_status(conn) -> None:
    """Allow delivering / outcome_unknown on outbox rows created before the claim."""
    if not table_columns(conn, "notification_outbox"):
        return
    if _is_mysql_conn(conn):
        _ensure_mysql_outbox_status_check(conn)
        return
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'notification_outbox'"
    ).fetchone()
    ddl = ""
    if row is not None:
        ddl = row["sql"] if hasattr(row, "keys") else row[0]
    if "outcome_unknown" in str(ddl or ""):
        return
    _rebuild_sqlite_notification_outbox(conn)


def _ensure_mysql_outbox_status_check(conn) -> None:
    import re

    version = str(conn.execute("SELECT VERSION() AS v").fetchone()["v"])
    mariadb = "MariaDB" in version
    if mariadb:
        rows = conn.execute(
            "SELECT CONSTRAINT_NAME AS name, CHECK_CLAUSE AS clause "
            "FROM INFORMATION_SCHEMA.CHECK_CONSTRAINTS "
            "WHERE CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME = 'notification_outbox'"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT tc.CONSTRAINT_NAME AS name, cc.CHECK_CLAUSE AS clause "
            "FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc "
            "JOIN INFORMATION_SCHEMA.CHECK_CONSTRAINTS cc "
            "ON cc.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA "
            "AND cc.CONSTRAINT_NAME = tc.CONSTRAINT_NAME "
            "WHERE tc.TABLE_SCHEMA = DATABASE() "
            "AND tc.TABLE_NAME = 'notification_outbox' "
            "AND tc.CONSTRAINT_TYPE = 'CHECK'"
        ).fetchall()
    replacement = f"status IN ({_OUTBOX_STATUS_CHECK})"
    for row in rows:
        clause = str(row["clause"])
        if not re.search(r"\bstatus[`\"]?\s+IN\s*\(", clause, re.IGNORECASE):
            continue
        if "outcome_unknown" in clause:
            continue
        name = str(row["name"]).replace("`", "``")
        if mariadb and name == "status":
            conn.execute(
                "ALTER TABLE notification_outbox MODIFY COLUMN status "
                "VARCHAR(32) NOT NULL DEFAULT 'pending' "
                f"CHECK ({replacement})"
            )
        else:
            drop = "DROP CONSTRAINT" if mariadb else "DROP CHECK"
            conn.execute(
                "ALTER TABLE notification_outbox "
                f"{drop} `{name}`, ADD CONSTRAINT `{name}` CHECK ({replacement})"
            )


def _rebuild_sqlite_notification_outbox(conn) -> None:
    """Rebuild a pre-claim outbox so the status CHECK accepts the new values."""
    cols = table_columns(conn, "notification_outbox")
    if not cols:
        return
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        """
        CREATE TABLE notification_outbox_new (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       INTEGER NOT NULL,
            channel_id    INTEGER,
            binding_id    INTEGER,
            kind          TEXT NOT NULL,
            payload       TEXT NOT NULL DEFAULT '{}',
            status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
                              'pending', 'sent', 'failed', 'expired', 'delivering',
                              'outcome_unknown'
                          )),
            attempt_count INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TEXT,
            max_attempts  INTEGER NOT NULL DEFAULT 3,
            backoff_seconds REAL NOT NULL DEFAULT 3,
            idempotency_key TEXT NOT NULL UNIQUE,
            automation_run_id INTEGER,
            last_error    TEXT,
            created_at    TEXT NOT NULL DEFAULT (datetime('now')),
            sent_at       TEXT
        )
        """
    )
    shared = [
        name
        for name in (
            "id",
            "user_id",
            "channel_id",
            "binding_id",
            "kind",
            "payload",
            "status",
            "attempt_count",
            "next_attempt_at",
            "max_attempts",
            "backoff_seconds",
            "idempotency_key",
            "automation_run_id",
            "last_error",
            "created_at",
            "sent_at",
        )
        if name in cols
    ]
    col_sql = ", ".join(shared)
    conn.execute(
        f"INSERT INTO notification_outbox_new ({col_sql}) "
        f"SELECT {col_sql} FROM notification_outbox"
    )
    conn.execute("DROP TABLE notification_outbox")
    conn.execute("ALTER TABLE notification_outbox_new RENAME TO notification_outbox")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_notification_outbox_user "
        "ON notification_outbox(user_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_notification_outbox_status "
        "ON notification_outbox(status)"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_notification_outbox_idempotency "
        "ON notification_outbox(idempotency_key)"
    )
    conn.execute("PRAGMA foreign_keys = ON")


def _ensure_user_memory_table(conn: sqlite3.Connection) -> None:
    """幂等：建 user_memory 及 (user_id, created_at) 索引。新库 SCHEMA 已含同表。"""
    if _is_mysql_conn(conn):
        return
    conn.executescript(_USER_MEMORY_DDL)


def _chat_job_session_id_is_int(conn) -> bool:
    """chat_job.session_id 是否仍是整型（旧 DDL，需重建）。"""
    cols = table_columns(conn, "chat_job")
    if "session_id" not in cols:
        return False
    rows = conn.execute("PRAGMA table_info(chat_job)").fetchall()
    for row in rows:
        name = row[1] if not isinstance(row, dict) else row.get("name")
        typ = row[2] if not isinstance(row, dict) else row.get("type")
        if str(name) != "session_id":
            continue
        kind = str(typ or "").lower()
        if "char" in kind or kind == "text" or kind.startswith("text("):
            return False
        return kind in {"int", "integer", "bigint", "tinyint", "smallint"} or (
            "int" in kind and "text" not in kind
        )
    return False


def _rebuild_chat_job_table(conn) -> None:
    """DROP + CREATE：session_id 改为 VARCHAR(64) / TEXT。表新建无数据。"""
    conn.execute("DROP TABLE IF EXISTS chat_job")
    if _is_mysql_conn(conn):
        conn.execute(CHAT_JOB_MYSQL_DDL)
        return
    conn.executescript(_CHAT_JOB_SQLITE_DDL)


def ensure_chat_job_table(conn, *, _force: bool = False) -> None:
    """幂等创建 / 重建 chat_job。session_id 存 session_uuid（VARCHAR/TEXT）。

    init_db() 调用后设置进程级缓存，后续 CRUD 热路径跳过重复的
    table_columns / PRAGMA 查询。传入 ``_force=True`` 可绕过缓存
    （仅用于 init_db 本身）。
    """
    global _chat_job_ensured, _chat_job_columns_cache
    if _chat_job_ensured and not _force:
        return
    cols = table_columns(conn, "chat_job")
    if cols and _chat_job_session_id_is_int(conn):
        _rebuild_chat_job_table(conn)
        _chat_job_columns_cache = table_columns(conn, "chat_job")
        _chat_job_ensured = True
        return
    if cols:
        if "user_id" not in cols:
            if _is_mysql_conn(conn):
                conn.execute("ALTER TABLE chat_job ADD COLUMN user_id BIGINT NULL")
            else:
                conn.execute("ALTER TABLE chat_job ADD COLUMN user_id INTEGER")
        if "heartbeat_at" not in cols:
            if _is_mysql_conn(conn):
                if config.MYFUND_DB_NAME in _TEST_DB_NAMES:
                    conn.execute(
                        "ALTER TABLE chat_job ADD COLUMN heartbeat_at DATETIME NULL"
                    )
            else:
                conn.execute("ALTER TABLE chat_job ADD COLUMN heartbeat_at TEXT")
        if "research_depth" not in cols:
            if _is_mysql_conn(conn):
                if config.MYFUND_DB_NAME in _TEST_DB_NAMES:
                    conn.execute(
                        "ALTER TABLE chat_job ADD COLUMN research_depth VARCHAR(16) NULL"
                    )
            else:
                conn.execute("ALTER TABLE chat_job ADD COLUMN research_depth TEXT")
        if "research_context" not in cols:
            if _is_mysql_conn(conn):
                if config.MYFUND_DB_NAME in _TEST_DB_NAMES:
                    conn.execute(
                        "ALTER TABLE chat_job ADD COLUMN research_context MEDIUMTEXT NULL"
                    )
            else:
                conn.execute("ALTER TABLE chat_job ADD COLUMN research_context TEXT")
        _chat_job_columns_cache = table_columns(conn, "chat_job")
        _chat_job_ensured = True
        return
    if _is_mysql_conn(conn):
        conn.execute(CHAT_JOB_MYSQL_DDL)
    else:
        conn.executescript(_CHAT_JOB_SQLITE_DDL)
    _chat_job_columns_cache = table_columns(conn, "chat_job")
    _chat_job_ensured = True


def _row_to_mapping(row) -> dict[str, Any] | None:
    if row is None:
        return None
    if isinstance(row, dict):
        return dict(row)
    keys = row.keys() if hasattr(row, "keys") else []
    return {str(k): row[k] for k in keys}


def insert_chat_job(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    conn,
    session_id_uuid: str,
    job_id: str,
    prompt: str | None = None,
    model: str | None = None,
    mode: str | None = None,
    user_id: int | None = None,
    research_decision: dict[str, Any] | None = None,
) -> None:
    """写入一条投递。session_id 为 session_uuid。"""
    ensure_chat_job_table(conn)
    uid = int(user_id) if user_id is not None else None
    decision = research_decision if isinstance(research_decision, dict) else None
    depth = str((decision or {}).get("depth") or "")
    if depth not in {"quick", "focused", "comprehensive"}:
        depth = ""
    research_context = (
        json.dumps(decision, ensure_ascii=False, separators=(",", ":"))
        if decision is not None
        else None
    )
    columns = _chat_job_columns_cache or table_columns(conn, "chat_job")
    insert_names = ["session_id", "job_id", "user_id", "prompt", "model", "mode"]
    insert_values: list[Any] = [
        str(session_id_uuid),
        str(job_id),
        uid,
        prompt,
        model,
        mode,
    ]
    update_clauses = [
        "session_id = ?",
        "user_id = COALESCE(?, user_id)",
        "prompt = ?",
        "model = ?",
        "mode = ?",
    ]
    update_values: list[Any] = [str(session_id_uuid), uid, prompt, model, mode]
    if "research_depth" in columns:
        insert_names.append("research_depth")
        insert_values.append(depth or None)
        update_clauses.append("research_depth = ?")
        update_values.append(depth or None)
    if "research_context" in columns:
        insert_names.append("research_context")
        insert_values.append(research_context)
        update_clauses.append("research_context = ?")
        update_values.append(research_context)
    try:
        conn.execute(
            f"INSERT INTO chat_job ({', '.join(insert_names)}, status) "
            f"VALUES ({', '.join('?' for _ in insert_names)}, 'running')",
            tuple(insert_values),
        )
    except IntegrityError:
        conn.execute(
            f"UPDATE chat_job SET {', '.join(update_clauses)}, status = 'running' "
            "WHERE job_id = ?",
            (*update_values, str(job_id)),
        )


def finish_chat_job(
    conn,
    job_id: str,
    status: str,
    result: str | None = None,
    error: str | None = None,
) -> None:
    """终态回写 chat_job（done / failed / stopped）。"""
    ensure_chat_job_table(conn)
    if _is_mysql_conn(conn):
        conn.execute(
            "UPDATE chat_job SET status = ?, result = ?, error = ?, "
            "completed_at = NOW() WHERE job_id = ?",
            (status, result, error, job_id),
        )
        return
    conn.execute(
        "UPDATE chat_job SET status = ?, result = ?, error = ?, "
        "completed_at = datetime('now') WHERE job_id = ?",
        (status, result, error, job_id),
    )


def get_chat_job(
    conn, job_id: str, user_id: int | None = None
) -> dict[str, Any] | None:
    """按 job_id 取一条投递；传入 user_id 时校验归属。"""
    ensure_chat_job_table(conn)
    row = conn.execute(
        "SELECT * FROM chat_job WHERE job_id = ?",
        (job_id,),
    ).fetchone()
    mapping = _row_to_mapping(row)
    if mapping is None or user_id is None:
        return mapping
    stored = mapping.get("user_id")
    if stored is not None and int(stored) != int(user_id):
        return None
    return mapping


def get_latest_chat_job(conn, session_id_uuid: str) -> dict[str, Any] | None:
    """该 session 最近一条 chat_job（按 id 倒序）。"""
    ensure_chat_job_table(conn)
    row = conn.execute(
        "SELECT * FROM chat_job WHERE session_id = ? ORDER BY id DESC LIMIT 1",
        (str(session_id_uuid),),
    ).fetchone()
    return _row_to_mapping(row)


def _has_unique_session_uuid(conn) -> bool:
    if _is_mysql_conn(conn):
        row = conn.execute(
            "SELECT 1 FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() AND table_name = 'chat_session' "
            "AND index_name = 'uq_chat_session_uuid' LIMIT 1"
        ).fetchone()
        return row is not None
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' "
        "AND name = 'uq_chat_session_uuid'"
    ).fetchone()
    return row is not None


def ensure_chat_session_uuid_column(conn) -> None:
    """幂等：chat_session 补 session_uuid，存量行 uuid4 回填，UNIQUE。"""
    cols = table_columns(conn, "chat_session")
    if not cols:
        return
    if "session_uuid" not in cols:
        if _is_mysql_conn(conn):
            conn.execute(
                "ALTER TABLE chat_session ADD COLUMN session_uuid VARCHAR(64) NULL"
            )
        else:
            conn.execute("ALTER TABLE chat_session ADD COLUMN session_uuid TEXT")
    missing = conn.execute(
        "SELECT 1 FROM chat_session WHERE session_uuid IS NULL OR session_uuid = '' "
        "LIMIT 1"
    ).fetchone()
    if missing is not None:
        rows = conn.execute(
            "SELECT id FROM chat_session "
            "WHERE session_uuid IS NULL OR session_uuid = ''"
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE chat_session SET session_uuid = ? WHERE id = ?",
                (str(uuid.uuid4()), row["id"]),
            )
    if _has_unique_session_uuid(conn):
        return
    if _is_mysql_conn(conn):
        try:
            conn.execute(
                "ALTER TABLE chat_session ADD UNIQUE KEY uq_chat_session_uuid (session_uuid)"
            )
        except OperationalError:
            return
        return
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_chat_session_uuid "
        "ON chat_session(session_uuid)"
    )


def _ensure_fund_cache_tables(conn: sqlite3.Connection) -> None:
    """幂等：建自选基金净值/估算缓存表。新库 SCHEMA 已含同表。"""
    if _is_mysql_conn(conn):
        return
    conn.executescript(_FUND_CACHE_DDL)
    _migrate_fund_estimate_columns(conn)


def _migrate_fund_estimate_columns(conn: sqlite3.Connection) -> None:
    """老库补 bias/bias_n，并给误差表加 (code, date) 唯一约束。"""
    cols = {
        r[1] for r in conn.execute("PRAGMA table_info(fund_estimate_cache)").fetchall()
    }
    if cols and "bias" not in cols:
        conn.execute("ALTER TABLE fund_estimate_cache ADD COLUMN bias REAL")
    if cols and "bias_n" not in cols:
        conn.execute("ALTER TABLE fund_estimate_cache ADD COLUMN bias_n INTEGER")
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_fund_estimate_error_code_date "
            "ON fund_estimate_error(code, date)"
        )
    except Exception:  # noqa: BLE001
        conn.execute(
            """
            DELETE FROM fund_estimate_error
            WHERE id NOT IN (
                SELECT MIN(id) FROM fund_estimate_error GROUP BY code, date
            )
            """
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_fund_estimate_error_code_date "
            "ON fund_estimate_error(code, date)"
        )


def _ensure_point_tx_unique(conn: sqlite3.Connection) -> None:
    """去重后为 (user_id, type, ref_id) 建 UNIQUE，防双扣。

    只有带 ref_id 的流水参与去重与唯一约束；ref_id 为 NULL/空串的流水
    （admin_adjust 从不写 ref_id）彼此不是重复，任何时候都不能删。
    SQLite 用部分索引（忽略空 ref_id）；MySQL UNIQUE 允许多 NULL，
    空串仍受约束——应用层 ref_id 为空时写 NULL。
    去重 DELETE 只在确有重复时执行：索引就位后每次启动只剩一次索引查询。
    """
    duplicated = conn.execute(
        "SELECT 1 FROM user_point_transaction "
        "WHERE ref_id IS NOT NULL AND ref_id != '' "
        "GROUP BY user_id, type, ref_id HAVING COUNT(*) > 1 LIMIT 1"
    ).fetchone()
    if duplicated is not None:
        conn.execute(
            "DELETE FROM user_point_transaction "
            "WHERE ref_id IS NOT NULL AND ref_id != '' AND id NOT IN ("
            "  SELECT id FROM ("
            "    SELECT MIN(id) AS id FROM user_point_transaction "
            "    WHERE ref_id IS NOT NULL AND ref_id != '' "
            "    GROUP BY user_id, type, ref_id"
            "  ) _ptx"
            ")"
        )
    if is_mysql():
        return
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_user_point_tx_unique "
        "ON user_point_transaction(user_id, type, ref_id) "
        "WHERE ref_id IS NOT NULL AND ref_id != ''"
    )


def _migrate_watchlist_item_columns(conn: sqlite3.Connection) -> None:
    """仅在 SCHEMA 之前做老表列结构迁移（不建组表、不回填）。"""
    if _watchlist_item_needs_rebuild(conn):
        _rebuild_watchlist_item(conn)
    else:
        cols = {
            r[1] for r in conn.execute("PRAGMA table_info(watchlist_item)").fetchall()
        }
        if cols and "group_id" not in cols:
            conn.execute("ALTER TABLE watchlist_item ADD COLUMN group_id INTEGER")
        if cols and "exchange" not in cols:
            conn.execute("ALTER TABLE watchlist_item ADD COLUMN exchange TEXT")
