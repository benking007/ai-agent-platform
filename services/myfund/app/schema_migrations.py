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
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Iterable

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
