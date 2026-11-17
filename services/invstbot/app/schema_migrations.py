# -*- coding: utf-8 -*-
"""schema_migrations 台账：记录 ``migrations/*.sql`` 是否已在当前库执行。

约定（2026-09-16 起）：

- 新的 schema 变更一律写 ``migrations/YYYYMMDD_<topic>.sql``，不再往 ``init_db``
  里追加 ``ADD COLUMN``/数据修复；``init_db`` 只负责建缺失表与兼容旧库。
- 迁移仍由 DBA/运维手工执行（``scripts/migrate_schema.py`` 或直接跑 SQL）；执行后用
  ``scripts/migrate_schema.py --mark-applied <文件名>`` 登记，代替写在文件头注释里。
- 服务启动（MySQL 模式）时 :func:`warn_pending_migrations` 列出**未登记**的迁移文件
  打 WARNING，只提醒不自动执行。对只含 ``ADD COLUMN`` / ``CREATE TABLE IF NOT EXISTS``
  的文件会顺带用 information_schema 探测对象是否已存在，帮助区分「疑似已手工执行但
  未登记」与「确实未执行」。
- 四项已审阅遗留另有固定版本的完整列/索引契约；``--mark-present`` 只登记
  契约验证通过的文件，修改版或含未审阅数据语句的文件保持未登记。
"""

from __future__ import annotations

import logging
import hashlib
import os
import re
from pathlib import Path
from typing import Any, Iterable

from .db import _is_mysql_conn, table_columns

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    name       VARCHAR(160) NOT NULL,
    applied_at TEXT NOT NULL DEFAULT (datetime('now')),
    applied_by VARCHAR(128),
    note       TEXT,
    PRIMARY KEY (name)
);
"""

MYSQL_LEDGER_DDL = (
    "CREATE TABLE IF NOT EXISTS schema_migrations ("
    "name VARCHAR(160) NOT NULL, "
    "applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "applied_by VARCHAR(128) NULL, "
    "note TEXT NULL, "
    "PRIMARY KEY (name)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)

_ADD_COLUMN_RE = re.compile(
    r"ALTER\s+TABLE\s+`?(?P<table>\w+)`?\s+(?P<body>.*?);", re.I | re.S
)
_ADD_COLUMN_ITEM_RE = re.compile(
    r"ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?`?(?P<column>\w+)`?", re.I
)
_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+`?(?P<table>\w+)`?", re.I
)
_COMMENT_RE = re.compile(r"--[^\n]*")
# 建表语句里的外键动作 / 自动更新时间戳不是数据修复，探测前先剔掉，免得误判为无法探测。
_REFERENTIAL_ACTION_RE = re.compile(
    r"\bON\s+(?:DELETE|UPDATE)\s+"
    r"(?:CASCADE|RESTRICT|NO\s+ACTION|SET\s+NULL|SET\s+DEFAULT|CURRENT_TIMESTAMP(?:\(\))?)",
    re.I,
)
# 出现这些关键字说明文件含无法只靠“对象是否存在”验证的语句（数据回填、约束改写、
# 预编译语句等），一律按“无法探测”处理。CREATE TABLE 内的 CHECK 不在此列。
_UNVERIFIABLE_RE = re.compile(
    r"\b(UPDATE|INSERT|DELETE|DROP|PREPARE|EXECUTE|RENAME|MODIFY|CHANGE)\b"
    r"|\bADD\s+CONSTRAINT\b",
    re.I,
)

# Exact reviewed files only. A changed dynamic script must never inherit an
# earlier file's proof merely because it has the same filename/table names.
VERIFIED_MIGRATION_HASHES = {
    "20261026_mybot_model_stream.sql": "71c657d3d28af10baa38f8e7fa900a622509d289aabdc2314679de9c4107fef6",
    "20261027_mybot_web_push.sql": "6e60b95ce8f4e942908d2be019ce24ffad43da640dc6daaefff10642d5369538",
    "20261028_connector_notion_oauth.sql": "50369d85a517213f30df8277c99206dd171c4028547035206c3720f8888db298",
    "20261103_mybot_transcript_compaction.sql": "23a7eedab85754bbbf641745fc65d14cbfe61f02d8fe2f5c68aafa2deb4e59d0",
}


def _column(kind, *, nullable=False, default=None, extra=""):
    return (kind, nullable, default, extra)


_ID = _column("bigint", extra="auto_increment")
_STAMP = _column("datetime", default="CURRENT_TIMESTAMP")
_UPDATE_STAMP = _column("datetime", default="CURRENT_TIMESTAMP", extra="on update current_timestamp")
# A table contract is (required columns, named indexes). Extra columns/indexes
# from later migrations are compatible; every declared object is still checked.
_VERIFIED_CONTRACTS = {
    "20261026_mybot_model_stream.sql": {
        "model": ({"catalog": _column("varchar(16)", default="myfund")},
                  {"idx_model_catalog": (("catalog", "enabled", "is_default"), False)}),
        "mybot_model_pref": ({"id": _column("bigint"), "selected_key": _column("varchar(64)"),
                              "updated_at": _STAMP}, {"PRIMARY": (("id",), True)}),
        "mybot_run": ({"stream_json": _column("mediumtext", nullable=True)}, {}),
    },
    "20261027_mybot_web_push.sql": {
        "mybot_push_subscription": ({"id": _ID, "user_id": _column("bigint"),
            "endpoint": _column("text"), "endpoint_hash": _column("char(64)"),
            "p256dh": _column("varchar(255)"), "auth": _column("varchar(255)"),
            "created_at": _STAMP, "updated_at": _UPDATE_STAMP},
            {"PRIMARY": (("id",), True), "uq_mybot_push_endpoint": (("endpoint_hash",), True),
             "idx_mybot_push_sub_user": (("user_id",), False)}),
        "mybot_push_pref": ({"user_id": _column("bigint"),
            "all_finishes": _column("tinyint(1)", default="0"), "updated_at": _UPDATE_STAMP},
            {"PRIMARY": (("user_id",), True)}),
    },
    "20261028_connector_notion_oauth.sql": {
        "connector_oauth_client": ({"slug": _column("varchar(64)"),
            "client_id": _column("varchar(255)"), "client_secret_enc": _column("text"),
            "redirect_uri": _column("varchar(512)", default=""),
            "created_at": _column("varchar(32)", default="")},
            {"PRIMARY": (("slug",), True)}),
    },
    "20261103_mybot_transcript_compaction.sql": {
        "mybot_transcript_compaction": ({"id": _ID, "user_id": _column("bigint"),
            "bot_id": _column("bigint"), "run_id": _column("bigint"),
            "session_id": _column("bigint", nullable=True), "scope": _column("varchar(16)"),
            "source_digest": _column("varchar(64)"), "summary": _column("longtext"),
            "first_kept_entry_id": _column("bigint", nullable=True),
            "cursor_exclusive": _column("bigint", nullable=True), "tokens_before": _column("bigint"),
            "reason": _column("varchar(128)"), "source_json": _column("longtext"), "created_at": _STAMP},
            {"PRIMARY": (("id",), True),
             "uq_mybot_transcript_source": (("user_id", "bot_id", "run_id", "scope", "source_digest"), True),
             "idx_mybot_transcript_session": (("session_id", "id"), False),
             "idx_mybot_transcript_run": (("run_id", "id"), False)}),
    },
}
_VERIFIED_CREATED_TABLES = {
    "20261026_mybot_model_stream.sql": frozenset({"mybot_model_pref"}),
    "20261027_mybot_web_push.sql": frozenset({"mybot_push_subscription", "mybot_push_pref"}),
    "20261028_connector_notion_oauth.sql": frozenset({"connector_oauth_client"}),
    "20261103_mybot_transcript_compaction.sql": frozenset({"mybot_transcript_compaction"}),
}


def _identifier(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError("invalid catalog identifier")
    return "`" + value + "`"


def _default(value, *, mysql=False, column_type=""):
    if value is None:
        return None
    if mysql:
        # information_schema already returns SQL NULL as None and literal
        # defaults as decoded strings. Removing quotes/NULL here would turn
        # literal text into a different default and falsely prove a migration.
        text = str(value)
        if (str(column_type).lower() in {"datetime", "timestamp"}
                and text.upper() in {"CURRENT_TIMESTAMP", "CURRENT_TIMESTAMP()"}):
            return "CURRENT_TIMESTAMP"
        return text
    # SQLite PRAGMA dflt_value is a SQL expression, so quoted literals and SQL
    # NULL need decoding. Do not apply this path to MySQL catalog values.
    text = str(value).strip()
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    if text.upper() == "NULL":
        return None
    if text.upper() in {"CURRENT_TIMESTAMP", "CURRENT_TIMESTAMP()"} or text.lower() == "datetime('now')":
        return "CURRENT_TIMESTAMP"
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1].replace("''", "'")
    return text


def _type_matches(actual: str, expected: str, *, mysql: bool) -> bool:
    actual = re.sub(r"\s+", "", str(actual).lower())
    if mysql:
        # Display widths are not integer capacity. Unsigned differs in range and
        # is not silently accepted. Wider text capacities remain compatible.
        actual = re.sub(r"^(bigint|tinyint)\(\d+\)$", r"\1", actual)
        expected = re.sub(r"^(bigint|tinyint)\(\d+\)$", r"\1", expected)
        capacity = {"tinytext": 255, "text": 65535, "mediumtext": 16777215, "longtext": 4294967295}
        if expected in capacity:
            return actual in capacity and capacity[actual] >= capacity[expected]
        return actual == expected
    if expected.startswith(("bigint", "tinyint")):
        return actual in {"integer", "int", "bigint", "tinyint", "tinyint(1)"}
    if expected in {"text", "mediumtext", "longtext", "datetime"}:
        return actual in {expected, "text"}
    return actual == expected or actual == "text"


def _schema_objects(conn, table: str):
    """Read columns and complete ordered index definitions; never issue DDL."""
    mysql = _is_mysql_conn(conn)
    if mysql:
        rows = conn.execute("SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, EXTRA "
            "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?", (table,)).fetchall()
        columns = {str(r["COLUMN_NAME"]): (str(r["COLUMN_TYPE"]), str(r["IS_NULLABLE"]).upper() == "YES",
                    _default(r["COLUMN_DEFAULT"], mysql=True, column_type=str(r["COLUMN_TYPE"])),
                    str(r["EXTRA"] or "").lower()) for r in rows}
        rows = conn.execute("SELECT INDEX_NAME, COLUMN_NAME, SEQ_IN_INDEX, NON_UNIQUE, SUB_PART, INDEX_TYPE "
            "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? "
            "ORDER BY INDEX_NAME,SEQ_IN_INDEX", (table,)).fetchall()
        grouped = {}
        for row in rows:
            grouped.setdefault(str(row["INDEX_NAME"]), []).append(row)
        indexes = {name: (tuple(str(r["COLUMN_NAME"]) for r in group),
            all(int(r["NON_UNIQUE"]) == 0 for r in group),
            all(r["SUB_PART"] is None and str(r["INDEX_TYPE"]).upper() == "BTREE" for r in group))
            for name, group in grouped.items()}
        return columns, indexes, mysql
    rows = conn.execute("PRAGMA table_info(" + _identifier(table) + ")").fetchall()
    columns = {str(r[1]): (str(r[2]), not bool(r[3] or r[5]), _default(r[4]), "") for r in rows}
    primary = tuple(str(r[1]) for r in sorted(rows, key=lambda r: int(r[5])) if int(r[5]) > 0)
    indexes = {"PRIMARY": (primary, True, True)} if primary else {}
    for row in conn.execute("PRAGMA index_list(" + _identifier(table) + ")").fetchall():
        index_rows = conn.execute("PRAGMA index_info(" + _identifier(str(row[1])) + ")").fetchall()
        indexes[str(row[1])] = (tuple(str(r[2]) for r in index_rows), bool(row[2]), not bool(row[4]))
    return columns, indexes, mysql


def probe_migration_details(conn, path: Path) -> dict[str, Any]:
    """Strict read-only proof for the four reviewed migrations, including dynamic DDL.

    Unknown/changed SQL is never executed or inferred from table existence.
    These pinned files contain no data UPDATE; any new data statement changes
    the fingerprint and requires a reviewed read-only postcondition first.
    """
    result = {"name": path.name, "state": "unknown", "issues": []}
    expected_hash = VERIFIED_MIGRATION_HASHES.get(path.name)
    if expected_hash is None:
        return {**result, "issues": ["no reviewed verification contract"]}
    try:
        actual_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return {**result, "issues": ["migration file unreadable"]}
    if actual_hash != expected_hash:
        return {**result, "state": "changed", "issues": ["migration differs from reviewed SQL; no automatic proof"]}
    issues, unsupported = [], []
    try:
        for table, (required_columns, required_indexes) in _VERIFIED_CONTRACTS[path.name].items():
            columns, indexes, mysql = _schema_objects(conn, table)
            if not columns:
                issues.append("missing table: " + table)
                continue
            if table in _VERIFIED_CREATED_TABLES[path.name]:
                if mysql:
                    storage = conn.execute("SELECT ENGINE,TABLE_COLLATION FROM information_schema.TABLES "
                        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?", (table,)).fetchall()
                    if not storage:
                        issues.append("missing table storage metadata: " + table)
                    elif (len(storage) != 1 or str(storage[0]["ENGINE"]).lower() != "innodb"
                          or str(storage[0]["TABLE_COLLATION"]).lower() != "utf8mb4_unicode_ci"):
                        issues.append("incompatible table engine/collation: " + table)
                else:
                    unsupported.append("SQLite cannot verify MySQL InnoDB/utf8mb4_unicode_ci: " + table)
            for name, (kind, nullable, default, extra) in required_columns.items():
                actual = columns.get(name)
                if actual is None:
                    issues.append(f"missing column: {table}.{name}")
                elif not mysql and extra == "on update current_timestamp":
                    return {**result, "issues": ["SQLite cannot verify MySQL ON UPDATE timestamp behavior"]}
                elif (not _type_matches(actual[0], kind, mysql=mysql) or actual[1] != nullable
                      or actual[2] != default or (mysql and extra and extra not in actual[3])):
                    issues.append(f"incompatible column: {table}.{name}")
                elif not mysql and extra == "auto_increment" and (
                        actual[0].lower() != "integer" or indexes.get("PRIMARY") != ((name,), True, True)):
                    issues.append(f"incompatible auto-increment column: {table}.{name}")
            for name, (ordered_columns, unique) in required_indexes.items():
                actual = indexes.get(name)
                if actual is None:
                    issues.append(f"missing index: {table}.{name}")
                elif actual != (ordered_columns, unique, True):
                    issues.append(f"incompatible index: {table}.{name}")
    except Exception:
        logger.debug("strict migration probe failed name=%s", path.name, exc_info=True)
        return {**result, "issues": ["catalog unavailable or unsupported; not verified"]}
    return {**result, "state": "missing" if issues else "unknown" if unsupported else "present",
            "issues": issues or unsupported}


def probe_migration_cursor(cursor, path: Path) -> dict[str, Any]:
    """DB-API MySQL cursor adapter; every query remains a parameterized SELECT."""
    class ReadOnlyCatalog:
        def executescript_native(self, _sql):
            raise ValueError("migration probe cannot execute scripts")

        def execute(self, sql, params=()):
            if not sql.lstrip().upper().startswith("SELECT "):
                raise ValueError("migration probe is read-only")
            cursor.execute(sql.replace("?", "%s"), params)
            names = [column[0] for column in cursor.description]
            rows = cursor.fetchall()
            mapped = [dict(row) if isinstance(row, dict) else dict(zip(names, row)) for row in rows]
            class Result:
                def fetchall(self):
                    return mapped
            return Result()
    return probe_migration_details(ReadOnlyCatalog(), path)


def ensure_schema_migrations_table(conn) -> None:
    """幂等创建 schema_migrations(name PK, applied_at, applied_by, note)。"""

    if table_columns(conn, "schema_migrations"):
        return
    if _is_mysql_conn(conn):
        conn.executescript_native(MYSQL_LEDGER_DDL)
        return
    conn.executescript(_SQLITE_DDL)


def is_permission_error(exc: BaseException) -> bool:
    """MySQL 1142/1044（无 CREATE 权限）——生产服务账号按设计如此，不算故障。"""

    text = str(exc).lower()
    return "denied" in text or "1142" in text or "1044" in text


def list_migration_files(directory: Path | None = None) -> list[str]:
    """按文件名排序返回 ``migrations/*.sql``（``.md`` 是人工流程说明，不计入）。"""

    root = directory or MIGRATIONS_DIR
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.glob("*.sql") if p.is_file())


def applied_migrations(conn) -> set[str]:
    ensure_schema_migrations_table(conn)
    rows = conn.execute("SELECT name FROM schema_migrations").fetchall()
    return {str(row["name"]) for row in rows}


def record_migration(
    conn, name: str, *, applied_by: str | None = None, note: str | None = None
) -> bool:
    """登记一条迁移（幂等）。返回是否新增。"""

    clean = str(name or "").strip()
    if not clean:
        raise ValueError("migration name 不能为空")
    ensure_schema_migrations_table(conn)
    cur = conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (name, applied_at, applied_by, note) "
        "VALUES (?, datetime('now'), ?, ?)",
        (clean, applied_by or None, note or None),
    )
    return int(getattr(cur, "rowcount", 0) or 0) > 0


def unrecord_migration(conn, name: str) -> bool:
    """撤销登记（登记错了才用）。返回是否删除了记录。"""

    ensure_schema_migrations_table(conn)
    cur = conn.execute(
        "DELETE FROM schema_migrations WHERE name = ?", (str(name or "").strip(),)
    )
    return int(getattr(cur, "rowcount", 0) or 0) > 0


def pending_migrations(conn, directory: Path | None = None) -> list[str]:
    """磁盘上有、台账里没有的迁移文件名（有序）。"""

    applied = applied_migrations(conn)
    return [name for name in list_migration_files(directory) if name not in applied]


def probe_migration(conn, path: Path) -> str:
    """只读探测一个迁移文件在当前库的状态。

    返回 ``"present"``（文件里所有可验证对象都已存在）、``"missing"``（至少一个
    对象不存在）或 ``"unknown"``（含无法只靠对象存在性验证的语句，或解析不到 DDL）。
    """

    if path.name in VERIFIED_MIGRATION_HASHES:
        state = probe_migration_details(conn, path)["state"]
        # Keep the existing startup grouping/API compatible. The explicit
        # reconciliation command reports changed source files separately.
        return "unknown" if state == "changed" else state
    try:
        text = _COMMENT_RE.sub("", path.read_text(encoding="utf-8"))
    except OSError:
        return "unknown"
    text = _REFERENTIAL_ACTION_RE.sub(" ", text)
    if _UNVERIFIABLE_RE.search(text):
        return "unknown"
    checks: list[bool] = []
    for match in _ADD_COLUMN_RE.finditer(text):
        table = match.group("table")
        columns = _ADD_COLUMN_ITEM_RE.findall(match.group("body"))
        if not columns:
            return "unknown"
        existing = {c.lower() for c in table_columns(conn, table)}
        checks.extend(column.lower() in existing for column in columns)
    for match in _CREATE_TABLE_RE.finditer(text):
        checks.append(bool(table_columns(conn, match.group("table"))))
    if not checks:
        return "unknown"
    return "present" if all(checks) else "missing"


def describe_pending(conn, directory: Path | None = None) -> dict[str, list[str]]:
    """把未登记迁移按探测结果分组：present / missing / unknown。"""

    root = directory or MIGRATIONS_DIR
    groups: dict[str, list[str]] = {"present": [], "missing": [], "unknown": []}
    for name in pending_migrations(conn, root):
        try:
            state = probe_migration(conn, root / name)
        except Exception:  # noqa: BLE001 - 探测失败不影响提醒本身
            logger.debug("migration probe failed name=%s", name, exc_info=True)
            state = "unknown"
        groups[state].append(name)
    return groups


def warn_pending_migrations(conn, directory: Path | None = None) -> list[str]:
    """MySQL 模式启动期提醒：列出未登记的迁移文件（不执行）。返回未登记文件名。

    SQLite 模式由 ``init_db`` 的完整 DDL 建表，迁移文件都是 MySQL 语法，不提醒。
    """

    if not _is_mysql_conn(conn):
        return []
    if os.getenv("MYFUND_SKIP_MIGRATION_CHECK", "").strip().lower() in {
        "1",
        "true",
    }:
        return []
    groups = describe_pending(conn, directory)
    pending = groups["present"] + groups["missing"] + groups["unknown"]
    if not pending:
        return []
    parts: list[str] = []
    if groups["missing"]:
        parts.append("对象缺失、疑似未执行: " + ", ".join(groups["missing"]))
    if groups["present"]:
        parts.append("对象已存在、疑似已执行未登记: " + ", ".join(groups["present"]))
    if groups["unknown"]:
        parts.append("无法探测（含数据修复/约束改写）: " + ", ".join(groups["unknown"]))
    logger.warning(
        "schema_migrations 台账有 %s 个 migrations/*.sql 未登记。%s。"
        "确认已执行的请登记: scripts/migrate_schema.py --mark-applied <文件名>",
        len(pending),
        "；".join(parts),
    )
    return pending


def mark_applied(
    conn,
    names: Iterable[str],
    *,
    applied_by: str | None = None,
    note: str | None = None,
) -> list[str]:
    """批量登记（CLI 用）；文件名必须真实存在于 migrations/ 目录。返回新增的名字。"""

    known = set(list_migration_files())
    added: list[str] = []
    for raw in names:
        name = Path(str(raw)).name
        if name not in known:
            raise ValueError(f"migrations/ 目录下没有 {name}")
        if record_migration(conn, name, applied_by=applied_by, note=note):
            added.append(name)
    return added
