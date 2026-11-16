# -*- coding: utf-8 -*-
"""
数据库连接抽象层：统一 MySQL / SQLite 双后端。

设计目标：
- 全项目所有模块通过本文件的 get_connection() 获取连接
- 返回的连接对象行为一致：
  - cursor.execute(sql, params) 使用 %s 占位符（MySQL 原生风格）
  - SQLite 后端自动将 %s 转为 ? 后执行
  - fetchone() 返回 dict-like 对象（MySQL 用 DictCursor，SQLite 用 Row）
- 建表 SQL 的差异通过 adapt_schema() 处理
"""

from __future__ import annotations

import atexit
import logging
import os
import re
import sqlite3
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from functools import lru_cache
from typing import Any

from core.db_config import (
    DB_CHARSET,
    DB_HOST,
    DB_NAME,
    DB_PASSWORD,
    DB_PORT,
    DB_SQLITE_PATH,
    DB_TYPE,
    DB_USER,
    is_mysql,
)

YAHOO_CACHE_SQLITE_PATH = os.environ.get("YAHOO_CACHE_SQLITE_PATH", "/root/.fin-data/yahoo_cache.db")

logger = logging.getLogger("fin_data.db_pool")

try:
    _ADAPT_SQL_CACHE_MAXSIZE = max(
        128,
        min(int(os.getenv("FIN_DATA_SQL_ADAPT_CACHE_SIZE", "2048")), 8192),
    )
except ValueError:
    _ADAPT_SQL_CACHE_MAXSIZE = 2048


# ---------- SQL 词法切分：字符串字面量 / 注释内的文本不参与任何改写 ----------

def _sql_token_re(mysql: bool) -> re.Pattern[str]:
    if mysql:
        # MySQL 默认开启反斜杠转义，`#` 也是行注释。`--` 按 SQLite 规则一律视为
        # 注释（MySQL 要求后跟空白），以免 SQLite 风格的 `--don't` 吞掉后续语句。
        quoted = r"'(?:[^'\\]|\\.|'')*(?:'|\Z)|\"(?:[^\"\\]|\\.|\"\")*(?:\"|\Z)"
        line_comment = r"--[^\n]*|\#[^\n]*"
    else:
        quoted = r"'(?:[^']|'')*(?:'|\Z)|\"(?:[^\"]|\"\")*(?:\"|\Z)"
        line_comment = r"--[^\n]*"
    return re.compile(
        rf"(?P<literal>{quoted})"
        r"|(?P<ident>`(?:[^`]|``)*(?:`|\Z))"
        rf"|(?P<comment>/\*.*?(?:\*/|\Z)|{line_comment})",
        re.DOTALL,
    )


_SQL_TOKEN_RE = {True: _sql_token_re(True), False: _sql_token_re(False)}
_SQL_MASK_RE = re.compile("\ue000(\\d+)\ue001")


def _sql_segments(sql: str, *, mysql: bool) -> list[tuple[str, str]]:
    """切成 (kind, text)；kind ∈ code / literal / ident / comment，拼回即原文。"""
    segments: list[tuple[str, str]] = []
    pos = 0
    for match in _SQL_TOKEN_RE[mysql].finditer(sql):
        if match.start() > pos:
            segments.append(("code", sql[pos:match.start()]))
        segments.append((match.lastgroup or "code", match.group(0)))
        pos = match.end()
    if pos < len(sql):
        segments.append(("code", sql[pos:]))
    return segments


def _mask_sql_literals(sql: str, *, mysql: bool) -> tuple[str, list[str]]:
    """把字符串字面量和注释替换成占位标记，供正则改写后用 _unmask_sql 还原。

    多行字面量/注释按行分别打标记，保留换行，逐行处理的 adapt_schema 不会串行。
    反引号标识符保持原样（保留字加引号的逻辑本身依赖它们）。
    """
    saved: list[str] = []
    out: list[str] = []
    for kind, text in _sql_segments(sql, mysql=mysql):
        if kind in ("code", "ident"):
            out.append(text)
            continue
        pieces = []
        for piece in text.split("\n"):
            if piece:
                pieces.append(f"\ue000{len(saved)}\ue001")
                saved.append(piece)
            else:
                pieces.append("")
        out.append("\n".join(pieces))
    return "".join(out), saved


def _unmask_sql(sql: str, saved: list[str]) -> str:
    if not saved:
        return sql
    return _SQL_MASK_RE.sub(lambda m: saved[int(m.group(1))], sql)


def _split_sql_statements(sql: str, *, mysql: bool) -> list[str]:
    """按字面量/注释外的 `;` 切分多语句脚本。"""
    statements: list[str] = []
    current: list[str] = []
    for kind, text in _sql_segments(sql, mysql=mysql):
        if kind != "code":
            current.append(text)
            continue
        parts = text.split(";")
        current.append(parts[0])
        for part in parts[1:]:
            statements.append("".join(current))
            current = [part]
    statements.append("".join(current))
    return statements


_PERCENT_IN_CODE_RE = re.compile(r"%(?:%|s|\([^()]*\)s)?")
_PERCENT_IN_TEXT_RE = re.compile(r"%%?")


@lru_cache(maxsize=_ADAPT_SQL_CACHE_MAXSIZE)
def _escape_mysql_percent(sql: str) -> str:
    """PyMySQL 在传了 args 时执行 ``query % args``，字面 `%` 必须写成 `%%`。

    代码区保留 `%s` / `%(name)s` 占位符和已转义的 `%%`；字面量、标识符、
    注释里的单个 `%` 一律加倍（已是 `%%` 的不再加倍）。
    """
    if "%" not in sql:
        return sql
    out: list[str] = []
    for kind, text in _sql_segments(sql, mysql=True):
        if kind == "code":
            out.append(_PERCENT_IN_CODE_RE.sub(
                lambda m: "%%" if m.group(0) == "%" else m.group(0), text,
            ))
        else:
            out.append(_PERCENT_IN_TEXT_RE.sub("%%", text))
    return "".join(out)


# ---------- SQLite 包装：让 ? 占位符自动适配 %s 风格的 SQL ----------

@lru_cache(maxsize=_ADAPT_SQL_CACHE_MAXSIZE)
def _adapt_sql(sql: str, for_mysql: bool) -> str:
    """
    SQL 语法自动适配（字符串字面量和注释内的文本保持原样）。
    - SQLite 模式：%s → ?
    - MySQL 模式：
      - ? → %s
      - INSERT OR REPLACE INTO → REPLACE INTO
      - INSERT OR IGNORE INTO → INSERT IGNORE INTO
      - ON CONFLICT(...) DO UPDATE SET ... → ON DUPLICATE KEY UPDATE ...
      - substr( → SUBSTRING(
      - date('now', ...) → DATE_ADD(CURDATE(), ...)
      - 保留字列名加反引号
    字面 `%` 的转义依赖是否绑定参数，由 _escape_mysql_percent 在执行时处理。
    """
    if for_mysql:
        if re.fullmatch(r"\s*SET\s+TRANSACTION\s+ISOLATION\s+LEVEL\s+(?:REPEATABLE\s+READ|READ\s+COMMITTED|READ\s+UNCOMMITTED|SERIALIZABLE)\s*;?\s*", sql, flags=re.IGNORECASE):
            return sql
        # READ is also a legacy column name. Transaction characteristics are
        # SQL grammar, so they must bypass identifier quoting as whole fixed
        # statements; SELECT read still receives its required backticks.
        if re.fullmatch(r"\s*(?:START\s+TRANSACTION|SET\s+(?:(?:SESSION|GLOBAL)\s+)?TRANSACTION)\s+READ\s+(?:ONLY|WRITE)\s*;?\s*", sql, flags=re.IGNORECASE):
            return sql
        # date('now', ...) 的改写要读取其中的字面量，必须在屏蔽字面量之前完成
        # date('now', '-N days') → DATE_SUB(CURDATE(), INTERVAL N DAY)
        sql = re.sub(
            r"date\('now',\s*'(-?\d+)\s+days?'\)",
            lambda m: f"DATE_SUB(CURDATE(), INTERVAL {abs(int(m.group(1)))} DAY)",
            sql, flags=re.IGNORECASE,
        )
        # date('now') → CURDATE()
        sql = re.sub(r"date\('now'\)", "CURDATE()", sql, flags=re.IGNORECASE)
        sql, literals = _mask_sql_literals(sql, mysql=True)
        # ? → %s（SQLite 风格 → PyMySQL 风格）
        sql = sql.replace("?", "%s")
        # INSERT OR REPLACE / IGNORE
        sql = sql.replace("INSERT OR REPLACE INTO", "REPLACE INTO")
        sql = sql.replace("INSERT OR IGNORE INTO", "INSERT IGNORE INTO")
        # ON CONFLICT(...) DO UPDATE SET col=excluded.col
        # → ON DUPLICATE KEY UPDATE col=VALUES(col)
        sql = re.sub(
            r"ON\s+CONFLICT\s*\([^)]*\)\s+DO\s+UPDATE\s+SET\b",
            "ON DUPLICATE KEY UPDATE",
            sql, flags=re.IGNORECASE,
        )
        # excluded.col → VALUES(col)
        sql = re.sub(r"\bexcluded\.(\w+)", r"VALUES(\1)", sql)
        # substr( → SUBSTRING( (MySQL 兼容)
        sql = re.sub(r"\bsubstr\(", "SUBSTRING(", sql, flags=re.IGNORECASE)

        # MySQL 保留字列名加反引号（运行时 SQL 中的列引用）
        _COL_RESERVED = {"rank", "date", "name", "level", "action", "status",
                         "type", "source", "open", "close", "time", "change",
                         "signal", "read", "check"}
        for word in _COL_RESERVED:
            # 不匹配：已有反引号、表.列、函数名(；字符串/注释已被屏蔽
            # 匹配独立的列名词（前后是空格/逗号/括号/运算符）
            sql = re.sub(
                rf'(?<![`.\w])({word})(?![`\w(])',
                rf'`\1`',
                sql, flags=re.IGNORECASE,
            )
        # 恢复被误反引号的 SQL 关键字
        _SQL_KW = {
            "SELECT", "FROM", "WHERE", "AND", "OR", "ON", "SET", "INTO",
            "VALUES", "UPDATE", "DELETE", "INSERT", "CREATE", "TABLE",
            "INDEX", "NOT", "NULL", "DEFAULT", "ORDER", "BY", "ASC",
            "DESC", "LIMIT", "OFFSET", "AS", "LEFT", "JOIN", "GROUP",
            "HAVING", "UNION", "EXISTS", "IN", "LIKE", "BETWEEN", "IS",
            "IGNORE", "REPLACE", "DUPLICATE", "KEY", "PRIMARY", "FOREIGN",
            "REFERENCES", "CASCADE", "IF", "THEN", "ELSE", "END", "CASE",
            "WHEN", "MAX", "MIN", "COUNT", "SUM", "AVG", "DISTINCT",
            "DROP", "ALTER", "ADD", "COLUMN", "DAY", "INT",
            "VARCHAR", "DOUBLE", "LONGTEXT", "ENGINE", "CHARSET",
            "AUTO_INCREMENT", "INNODB", "UNIQUE", "SUBSTRING",
            "CURDATE", "DATE_SUB", "DATE_ADD", "NOW",
        }
        # DATE is also a valid identifier used throughout legacy reads. Restore
        # it as a type only in DDL constraint/type positions, retaining quoted
        # date columns in SELECT/INSERT and existing statement rewrites.
        if re.match(r"^\s*(?:CREATE|ALTER)\s+TABLE\b", sql, flags=re.IGNORECASE):
            sql = re.sub(
                r"`date`(?=\s*(?:NOT\s+NULL\b|NULL\b|DEFAULT\b|COMMENT\b|PRIMARY\b|UNIQUE\b|[,)]|;?\s*$))",
                "DATE", sql, flags=re.IGNORECASE,
            )
        for kw in _SQL_KW:
            sql = sql.replace(f"`{kw}`", kw)
            sql = sql.replace(f"`{kw.lower()}`", kw.lower())
        sql = sql.replace("``", "`")
        sql = _unmask_sql(sql, literals)
    else:
        sql, literals = _mask_sql_literals(sql, mysql=False)
        sql = _unmask_sql(sql.replace("%s", "?"), literals)
    return sql


class _Row(dict):
    """dict 子类，既支持 row['col_name'] 也支持 row[0] 位置索引。

    PyMySQL DictCursor 原生只支持按列名取；旧 db.py 里大量代码写
    `r[0]` 是 SQLite sqlite3.Row 风格（两种都支持）。为了兼容这些
    老代码，MySQL cursor 把每一行包成这个类，Python 3.7+ 的 dict
    保持插入顺序，列序就是 SQL SELECT 的顺序。
    """

    def __getitem__(self, key):
        if isinstance(key, int):
            try:
                col = list(self.keys())[key]
            except IndexError:
                raise IndexError(f"row index {key} out of range for {len(self)} cols")
            return dict.__getitem__(self, col)
        return dict.__getitem__(self, key)

    # 兼容 sqlite3.Row 的 keys() 行为（已有 dict.keys()）
    # 以及 iter：默认 dict 迭代 key，但 sqlite3.Row 迭代 value。
    # 这里保留 dict 的行为（迭代 key），老代码里遇到的少。


def _wrap_row(row):
    if row is None:
        return None
    if isinstance(row, dict):
        return _Row(row)
    return row


class _MySQLCursorWrapper:
    """包装 pymysql cursor，使得通过 cursor.execute/executemany 调用的 SQL
    也能走 _adapt_sql(for_mysql=True) —— SQLite 风格的 `?` 占位符 /
    `ON CONFLICT` / `excluded.x` / `substr(` 等在这里统一被改写。"""

    def __init__(self, cur):
        self._cur = cur

    def execute(self, sql, params=None):
        sql = _adapt_sql(sql, for_mysql=True)
        if params is None:
            return self._cur.execute(sql)
        return self._cur.execute(_escape_mysql_percent(sql), params)

    def executemany(self, sql, params_list):
        sql = _adapt_sql(sql, for_mysql=True)
        from pymysql.cursors import RE_INSERT_VALUES
        # INSERT ... VALUES(...) 走 PyMySQL 批量路径：前缀做 `% ()`、VALUES(...)
        # 按行格式化、ON DUPLICATE 后缀原样发送，所以只能转义前缀。
        bulk = RE_INSERT_VALUES.match(sql)
        if bulk:
            sql = sql[:bulk.start(1)] + _escape_mysql_percent(bulk.group(1)) + sql[bulk.end(1):]
        else:
            sql = _escape_mysql_percent(sql)
        return self._cur.executemany(sql, params_list)

    # 代理其余常用接口（MySQL DictCursor 返回 dict，包成 _Row 兼容 r[0] / r['col']）
    def fetchone(self):  return _wrap_row(self._cur.fetchone())
    def fetchall(self):  return [_wrap_row(r) for r in self._cur.fetchall()]
    def fetchmany(self, size=1): return [_wrap_row(r) for r in self._cur.fetchmany(size)]
    def close(self):     return self._cur.close()

    @property
    def lastrowid(self):
        return self._cur.lastrowid

    @property
    def rowcount(self):
        return self._cur.rowcount

    @property
    def description(self):
        return self._cur.description

    def __iter__(self):
        for row in self._cur:
            yield _wrap_row(row)

    def __getattr__(self, name):
        # 兜底：任何未显式声明的方法/属性都透传到底层 cursor
        return getattr(self._cur, name)


class _MySQLConnectionWrapper:
    """一次 MySQL checkout 的租约；close() 将底层连接归还到池。"""

    def __init__(
        self,
        conn,
        pool: MySQLConnectionPool,
        profile: tuple[int, int, int],
        *,
        adapt_sql: bool = True,
    ):
        self._conn = conn
        self._pool = pool
        self._profile = profile
        self._adapt_sql = adapt_sql
        self._closed = False
        self._cursors: list[Any] = []

    def execute(self, sql: str, params: Any = None) -> Any:
        # 复用 cursor wrapper，保证返回对象继续走 _adapt_sql
        cur = self.cursor()
        if params is None:
            cur.execute(sql)
        elif isinstance(params, (list, tuple)):
            cur.execute(sql, params)
        else:
            cur.execute(sql, params)
        return cur

    def executemany(self, sql: str, params_list: Any) -> Any:
        cur = self.cursor()
        cur.executemany(sql, params_list)
        return cur

    def executescript(self, sql: str) -> Any:
        # 进程级去重：同一段 DDL 片段只执行一次（避免 _ensure_*_tables 在
        # 每次 DB 操作前都往 RDS 打 10+ 条 CREATE TABLE/INDEX 往返）
        key = ("mysql.executescript", hash(sql))
        if key in _SCHEMA_EXECUTED:
            # 仍返回一个可用的 cursor，让调用方习惯不变
            return self._conn.cursor()
        _SCHEMA_EXECUTED.add(key)
        import sys
        _IDEMPOTENT_ERRNO = {1050, 1061, 1091}
        cur = self._conn.cursor()
        for statement in _split_sql_statements(sql, mysql=True):
            statement = statement.strip()
            if statement:
                try:
                    adapted = _adapt_sql(statement, for_mysql=True)
                    if adapted.upper().startswith("PRAGMA"):
                        continue
                    cur.execute(adapted)
                except Exception as ex:  # noqa: BLE001
                    errno = getattr(ex, "args", [None])[0] if getattr(ex, "args", None) else None
                    if isinstance(errno, int) and errno in _IDEMPOTENT_ERRNO:
                        continue
                    snippet = statement.split("\n", 1)[0][:120]
                    print(
                        f"[db_connection] executescript WARN: {ex!r}  sql=({snippet}...)",
                        file=sys.stderr,
                    )
        self._conn.commit()
        return cur

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        if self._closed:
            return
        self._closed = True
        for cursor in self._cursors:
            try:
                cursor.close()
            except Exception:  # noqa: BLE001, S110
                pass
        self._cursors.clear()
        self._pool.return_connection(self._conn, self._profile)

    def cursor(self):
        raw_cursor = self._conn.cursor()
        self._cursors.append(raw_cursor)
        if self._adapt_sql:
            return _MySQLCursorWrapper(raw_cursor)
        return raw_cursor

    def __getattr__(self, name):
        # 兼容历史裸 PyMySQL 调用使用的少量连接属性/方法。
        return getattr(self._conn, name)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class _SQLiteConnectionWrapper:
    """包装 sqlite3.Connection，将 %s 占位符自动转为 ?"""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def execute(self, sql: str, params: Any = None) -> Any:
        sql = _adapt_sql(sql, for_mysql=False)
        if params is None:
            return self._conn.execute(sql)
        return self._conn.execute(sql, params)

    def executemany(self, sql: str, params_list: Any) -> Any:
        sql = _adapt_sql(sql, for_mysql=False)
        return self._conn.executemany(sql, params_list)

    def executescript(self, sql: str) -> Any:
        return self._conn.executescript(sql)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()

    def cursor(self):
        return _SQLiteCursorWrapper(self._conn.cursor())

    @property
    def row_factory(self):
        return self._conn.row_factory

    @row_factory.setter
    def row_factory(self, value):
        self._conn.row_factory = value

    def __enter__(self):
        return self

    def __exit__(self, *args):
        try:
            self._conn.__exit__(*args)
        finally:
            self._conn.close()


class _SQLiteCursorWrapper:
    """包装 sqlite3.Cursor"""

    def __init__(self, cur):
        self._cur = cur

    def execute(self, sql: str, params: Any = None) -> "_SQLiteCursorWrapper":
        sql = _adapt_sql(sql, for_mysql=False)
        if params is None:
            self._cur.execute(sql)
        else:
            self._cur.execute(sql, params)
        return self

    def executemany(self, sql: str, params_list: Any) -> "_SQLiteCursorWrapper":
        sql = _adapt_sql(sql, for_mysql=False)
        self._cur.executemany(sql, params_list)
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def close(self):
        self._cur.close()

    @property
    def lastrowid(self):
        return self._cur.lastrowid

    @property
    def rowcount(self):
        return self._cur.rowcount

    @property
    def description(self):
        return self._cur.description


# ---------- 公共接口 ----------

# 有界池参数按进程读取。同一套代码可在 Web / 同步进程的环境文件中分别配置。
MYSQL_POOL_MAX_SIZE = max(1, int(os.environ.get("FIN_DATA_DB_POOL_MAX_SIZE", "8")))
MYSQL_POOL_CHECKOUT_TIMEOUT = max(
    0.1, float(os.environ.get("FIN_DATA_DB_POOL_CHECKOUT_TIMEOUT", "2"))
)
MYSQL_CONNECT_TIMEOUT = max(1, int(os.environ.get("FIN_DATA_DB_CONNECT_TIMEOUT", "10")))
MYSQL_READ_TIMEOUT = max(1, int(os.environ.get("FIN_DATA_DB_READ_TIMEOUT", "30")))
MYSQL_WRITE_TIMEOUT = max(1, int(os.environ.get("FIN_DATA_DB_WRITE_TIMEOUT", "30")))


class DatabaseUnavailableError(TimeoutError):
    """数据库资源暂时不可用；API 层应映射为 HTTP 503。"""


class PoolExhaustedError(DatabaseUnavailableError):
    """有界连接池在 checkout 时限内没有可用连接。"""


class DatabaseDeadlineExceeded(DatabaseUnavailableError):
    """数据库读取超过调用方的端到端时间预算。"""


class MySQLConnectionPool:
    """线程安全、有界、支持不同超时 profile 的进程内 MySQL 连接池。"""

    def __init__(
        self,
        factory: Callable[[tuple[int, int, int]], Any],
        *,
        max_size: int = MYSQL_POOL_MAX_SIZE,
        checkout_timeout: float = MYSQL_POOL_CHECKOUT_TIMEOUT,
    ) -> None:
        if max_size < 1:
            raise ValueError("max_size must be at least 1")
        if checkout_timeout <= 0:
            raise ValueError("checkout_timeout must be positive")
        self._factory = factory
        self.max_size = max_size
        self.checkout_timeout = checkout_timeout
        self._condition = threading.Condition()
        self._idle: dict[tuple[int, int, int], deque[Any]] = defaultdict(deque)
        self._all: dict[int, Any] = {}
        self._checked_out: set[int] = set()
        self._creating = 0
        self._waiting = 0
        self._checkout_wait_count = 0
        self._checkout_timeout_count = 0
        self._checkout_wait_seconds = 0.0
        self._closed = False
        self._pid = os.getpid()

    @property
    def total_count(self) -> int:
        with self._condition:
            return len(self._all) + self._creating

    @property
    def idle_count(self) -> int:
        with self._condition:
            return sum(len(items) for items in self._idle.values())

    @property
    def checked_out_count(self) -> int:
        with self._condition:
            return len(self._checked_out)

    def _status_locked(self) -> dict[str, int | float | bool]:
        return {
            "max_size": self.max_size,
            "total": len(self._all) + self._creating,
            "idle": sum(len(items) for items in self._idle.values()),
            "checked_out": len(self._checked_out),
            "creating": self._creating,
            "checkout_wait": self._waiting,
            "checkout_wait_count": self._checkout_wait_count,
            "checkout_timeout_count": self._checkout_timeout_count,
            "checkout_wait_seconds": round(self._checkout_wait_seconds, 6),
            "closed": self._closed,
        }

    def status(self) -> dict[str, int | float | bool]:
        """返回无凭据的池快照，供健康检查与耗尽日志观测。"""
        with self._condition:
            return self._status_locked()

    def _reset_after_fork_locked(self) -> list[Any]:
        current_pid = os.getpid()
        if current_pid == self._pid:
            return []
        inherited = list(self._all.values())
        self._idle.clear()
        self._all.clear()
        self._checked_out.clear()
        self._creating = 0
        self._waiting = 0
        self._checkout_wait_count = 0
        self._checkout_timeout_count = 0
        self._checkout_wait_seconds = 0.0
        self._closed = False
        self._pid = current_pid
        return inherited

    @staticmethod
    def _close_raw(conn: Any) -> None:
        try:
            conn.close()
        except Exception:  # noqa: BLE001, S110
            pass

    @staticmethod
    def _is_healthy(conn: Any) -> bool:
        try:
            conn.ping(reconnect=False)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _discard(self, conn: Any) -> None:
        with self._condition:
            conn_id = id(conn)
            self._all.pop(conn_id, None)
            self._checked_out.discard(conn_id)
            self._condition.notify()
        self._close_raw(conn)

    def checkout(
        self,
        profile: tuple[int, int, int],
        *,
        checkout_timeout: float | None = None,
    ) -> Any:
        timeout = (
            self.checkout_timeout
            if checkout_timeout is None
            else float(checkout_timeout)
        )
        if timeout <= 0:
            raise ValueError("checkout_timeout must be positive")
        deadline = time.monotonic() + timeout
        wait_started: float | None = None
        timed_out = False
        try:
            while True:
                inherited: list[Any] = []
                evicted = None
                create = False
                conn = None
                with self._condition:
                    inherited = self._reset_after_fork_locked()
                    if self._closed:
                        raise RuntimeError("MySQL connection pool is closed")
                    idle_for_profile = self._idle.get(profile)
                    if idle_for_profile:
                        conn = idle_for_profile.pop()
                        self._checked_out.add(id(conn))
                    elif len(self._all) + self._creating < self.max_size:
                        self._creating += 1
                        create = True
                    else:
                        # 池满但有其他 timeout profile 的空闲连接时，先回收再创建。
                        for idle_items in self._idle.values():
                            if idle_items:
                                evicted = idle_items.pop()
                                self._all.pop(id(evicted), None)
                                break
                        if evicted is None:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                self._checkout_timeout_count += 1
                                timed_out = True
                                status = self._status_locked()
                                raise PoolExhaustedError(
                                    "MySQL connection pool exhausted "
                                    f"(checkout_timeout={timeout:.3f}s, "
                                    f"max_size={status['max_size']}, total={status['total']}, "
                                    f"idle={status['idle']}, checked_out={status['checked_out']}, "
                                    f"checkout_wait={status['checkout_wait']})"
                                )
                            if wait_started is None:
                                wait_started = time.monotonic()
                                self._waiting += 1
                                self._checkout_wait_count += 1
                            self._condition.wait(remaining)
                for inherited_conn in inherited:
                    self._close_raw(inherited_conn)
                if evicted is not None:
                    self._close_raw(evicted)
                    continue
                if conn is not None:
                    if self._is_healthy(conn):
                        return conn
                    self._discard(conn)
                    continue
                if create:
                    try:
                        conn = self._factory(profile)
                    except Exception:
                        with self._condition:
                            self._creating -= 1
                            self._condition.notify()
                        raise
                    with self._condition:
                        self._creating -= 1
                        if self._closed:
                            self._condition.notify()
                        else:
                            self._all[id(conn)] = conn
                            self._checked_out.add(id(conn))
                            self._condition.notify()
                            return conn
                    self._close_raw(conn)
                    raise RuntimeError("MySQL connection pool closed during checkout")
        finally:
            if wait_started is not None:
                waited = time.monotonic() - wait_started
                with self._condition:
                    self._waiting = max(0, self._waiting - 1)
                    self._checkout_wait_seconds += waited
                    status = self._status_locked()
                log = logger.error if timed_out else logger.warning
                log(
                    "MySQL pool checkout wait ended after %.3fs status=%s",
                    waited,
                    status,
                )

    def return_connection(self, conn: Any, profile: tuple[int, int, int]) -> None:
        conn_id = id(conn)
        with self._condition:
            if conn_id not in self._checked_out:
                return
        try:
            # 每次归还都清掉调用方可能遗漏的事务，禁止事务跨 checkout 泄漏。
            conn.rollback()
        except Exception:
            self._discard(conn)
            return
        close_instead = False
        with self._condition:
            self._checked_out.discard(conn_id)
            if self._closed or conn_id not in self._all:
                self._all.pop(conn_id, None)
                close_instead = True
            else:
                self._idle[profile].append(conn)
            self._condition.notify()
        if close_instead:
            self._close_raw(conn)

    def close(self) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            connections = list(self._all.values())
            self._idle.clear()
            self._all.clear()
            self._checked_out.clear()
            self._condition.notify_all()
        for conn in connections:
            self._close_raw(conn)


def _open_mysql_raw(profile: tuple[int, int, int]):
    import pymysql
    import pymysql.cursors

    connect_timeout, read_timeout, write_timeout = profile
    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset=DB_CHARSET,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=connect_timeout,
        read_timeout=read_timeout,
        write_timeout=write_timeout,
    )


_mysql_pool = MySQLConnectionPool(_open_mysql_raw)
atexit.register(_mysql_pool.close)


def close_connection_pool() -> None:
    """关闭进程内池中的全部连接；正常退出时也会由 atexit 调用。"""
    _mysql_pool.close()


def get_connection_pool_status() -> dict[str, int | float | bool]:
    """返回当前进程 MySQL 连接池的无敏感信息状态。"""
    return _mysql_pool.status()


def get_connection(
    db_path: str | None = None,
    *,
    check_same_thread: bool = True,
    checkout_timeout: float | None = None,
    connect_timeout: int | None = None,
    read_timeout: int | None = None,
    write_timeout: int | None = None,
    adapt_sql: bool | None = None,
    **legacy_mysql_options: Any,
):
    """
    获取数据库连接。

    MySQL 模式：从进程内有界池 checkout；close()/with 退出时回滚并归还。
    SQLite 模式：返回包装后的 sqlite3 连接，自动将 %s 转为 ?。

    legacy_mysql_options 仅用于兼容正在收口的旧脚本参数；配置必须与
    core.db_config 一致，实际建连仍只会由本模块的池工厂完成。
    """
    if is_mysql() and db_path is None:
        expected_options = {
            "host": DB_HOST,
            "port": DB_PORT,
            "user": DB_USER,
            "password": DB_PASSWORD,
            "database": DB_NAME,
            "charset": DB_CHARSET,
            "autocommit": False,
        }
        unsupported = (
            set(legacy_mysql_options) - set(expected_options) - {"cursorclass"}
        )
        if unsupported:
            raise TypeError(
                f"unsupported MySQL connection options: {sorted(unsupported)}"
            )
        mismatched = {
            key: value
            for key, value in legacy_mysql_options.items()
            if key in expected_options and value != expected_options[key]
        }
        if mismatched:
            raise ValueError(
                "pooled MySQL connections must use core.db_config; mismatched options: "
                f"{sorted(mismatched)}"
            )
        profile = (
            max(1, int(connect_timeout or MYSQL_CONNECT_TIMEOUT)),
            max(1, int(read_timeout or MYSQL_READ_TIMEOUT)),
            max(1, int(write_timeout or MYSQL_WRITE_TIMEOUT)),
        )
        conn = _mysql_pool.checkout(profile, checkout_timeout=checkout_timeout)
        # 旧的裸 PyMySQL 调用都显式传 cursorclass；迁池期间保留其原始 SQL
        # 行为，避免 migration DDL 被兼容层改写。新调用默认走 SQL 适配。
        should_adapt_sql = not legacy_mysql_options if adapt_sql is None else adapt_sql
        return _MySQLConnectionWrapper(
            conn,
            _mysql_pool,
            profile,
            adapt_sql=should_adapt_sql,
        )
    else:
        if legacy_mysql_options or any(
            value is not None
            for value in (
                checkout_timeout,
                connect_timeout,
                read_timeout,
                write_timeout,
            )
        ):
            raise TypeError(
                "MySQL connection options cannot be used for a SQLite connection"
            )
        path = db_path or DB_SQLITE_PATH
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        conn = sqlite3.connect(path, timeout=15, check_same_thread=check_same_thread)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 10000")
        return _SQLiteConnectionWrapper(conn)


def adapt_schema(sqlite_sql: str, *, mysql: bool | None = None) -> str:
    """
    将 SQLite 建表 SQL 适配为 MySQL。

    转换规则：
    - INTEGER PRIMARY KEY AUTOINCREMENT → INT AUTO_INCREMENT PRIMARY KEY
    - TEXT → VARCHAR(512) 或 LONGTEXT（大字段）
    - REAL → DOUBLE
    - INTEGER → INT
    - CREATE TABLE IF NOT EXISTS → CREATE TABLE IF NOT EXISTS ... ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    - 移除 PRAGMA 语句
    - UNIQUE(...) 保留
    """
    if not (is_mysql() if mysql is None else mysql):
        return sqlite_sql

    # DEFAULT 'x' / CHECK (... IN ('a','b')) / 注释里的文本不参与下面任何改写
    sqlite_sql, literals = _mask_sql_literals(sqlite_sql, mysql=True)

    # MySQL 8.0 保留字——在列定义、UNIQUE、INDEX 中出现的列名都需要反引号
    _MYSQL_RESERVED = {
        "rank", "range", "order", "group", "key", "index", "status",
        "check", "change", "level", "action", "date", "time", "name",
        "type", "source", "open", "close", "read", "signal",
    }

    def _quote_reserved_in_line(line_text: str) -> str:
        """对一行 SQL 中作为列名出现的保留字加反引号。"""
        stripped = line_text.strip().upper()
        # 跳过非列定义行（CREATE/DROP/ALTER/PRAGMA 等）
        if any(stripped.startswith(kw) for kw in
               ("CREATE ", "DROP ", "ALTER ", "PRAGMA ", "--", "/*", ")")):
            # 但 UNIQUE(...) / INDEX ... ON 中的列名仍需处理
            if not any(kw in stripped for kw in ("UNIQUE(", " ON ")):
                return line_text
        for word in _MYSQL_RESERVED:
            # 列定义：date TEXT / rank INTEGER / open REAL 等
            line_text = re.sub(
                rf'(?<=[\s,(])({word})(?=\s+(?:INT|VARCHAR|DOUBLE|LONGTEXT|REAL|TEXT|INTEGER|BIGINT|DEFAULT|NOT))',
                rf'`\1`', line_text, flags=re.IGNORECASE,
            )
            # UNIQUE(date, ...) 或 ON table(date, ...) 中的列名
            line_text = re.sub(
                rf'(?<=[\(,])\s*({word})\s*(?=[,\)])',
                rf'`\1`', line_text, flags=re.IGNORECASE,
            )
        line_text = line_text.replace("``", "`")
        return line_text

    lines = sqlite_sql.strip().split("\n")
    result_lines = []
    in_create = False

    for line in lines:
        stripped = line.strip()

        if stripped.upper().startswith("PRAGMA"):
            continue

        if stripped.upper().startswith("CREATE TABLE"):
            in_create = True

        if in_create:
            # AUTOINCREMENT → AUTO_INCREMENT
            line = re.sub(
                r"INTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT",
                "INT AUTO_INCREMENT PRIMARY KEY",
                line, flags=re.IGNORECASE,
            )
            # INTEGER PRIMARY KEY (without AUTOINCREMENT, e.g. ths_flash)
            line = re.sub(
                r"INTEGER\s+PRIMARY\s+KEY(?!\s+AUTO)",
                "BIGINT PRIMARY KEY",
                line, flags=re.IGNORECASE,
            )

            # SQLite 允许 TEXT 列用 DEFAULT CURRENT_TIMESTAMP，MySQL 里 VARCHAR 不允许
            # 遇到这种写法，整列改为 DATETIME DEFAULT CURRENT_TIMESTAMP
            if re.search(r"DEFAULT\s+CURRENT_TIMESTAMP", line, re.IGNORECASE):
                line = re.sub(
                    r"\bTEXT\b\s+DEFAULT\s+CURRENT_TIMESTAMP",
                    "DATETIME DEFAULT CURRENT_TIMESTAMP",
                    line, flags=re.IGNORECASE,
                )
                # 该列已变成 DATETIME，跳过后续 TEXT→VARCHAR 替换
                result_lines.append(_quote_reserved_in_line(line))
                continue

            # 大文本字段：仅对列名含这些后缀/关键字的列用 LONGTEXT
            # 列定义格式如 "  col_name TEXT NOT NULL," 取第一个 word 作为列名
            words = stripped.split()
            col_name_lower = words[0].lower().strip("`'\"") if words else ""
            # 跳过非列定义行（UNIQUE/FOREIGN/CREATE/INDEX）
            if col_name_lower in ("unique", "foreign", "create", "index", "primary", ")"):
                col_name_lower = ""
            is_large_text = any(kw in col_name_lower for kw in
                   ["_json", "output", "raw_json", "summary", "content",
                    "drive_logic", "explanation", "from_value", "to_value",
                    "extra_json", "raw_result", "factors_json", "remark",
                    "advice_json", "distribution", "keywords_json",
                    "market_summary", "dynamic_tips", "reason",
                    "description", "report_path", "surge_reason",
                    "raw_signal"])
            if is_large_text:
                line = re.sub(r"\bTEXT\b", "LONGTEXT", line, count=1, flags=re.IGNORECASE)
            else:
                line = re.sub(r"\bTEXT\b", "VARCHAR(512)", line, flags=re.IGNORECASE)

            line = re.sub(r"\bREAL\b", "DOUBLE", line, flags=re.IGNORECASE)
            # INTEGER (not part of PRIMARY KEY) → INT
            line = re.sub(r"\bINTEGER\b(?!\s+PRIMARY)", "INT", line, flags=re.IGNORECASE)

            # UNIQUE/INDEX 列用 VARCHAR(191) 避免键长超限（191*4=764 < 3072）
            # 识别 UNIQUE(...) 行中引用的列，后面会统一缩短
            if stripped.upper().startswith("UNIQUE"):
                pass  # UNIQUE 行本身不需要改 VARCHAR，列类型在定义行已处理

        if stripped.startswith(")") and in_create:
            if ";" in stripped:
                line = stripped.rstrip(";") + " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;"
            in_create = False

        result_lines.append(line)

    # 逐行处理保留字列名
    final_lines = []
    for line in result_lines:
        final_lines.append(_quote_reserved_in_line(line))
    result = "\n".join(final_lines)

    # MySQL 不支持 CREATE INDEX IF NOT EXISTS（8.0 之前）
    # 改为 CREATE INDEX（迁移脚本里用 try-except 容错重复索引）
    result = re.sub(
        r"CREATE\s+(UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+",
        lambda m: f"CREATE {m.group(1) or ''}INDEX ",
        result, flags=re.IGNORECASE,
    )

    # MySQL 不支持带 WHERE 的过滤索引（partial index，仅 SQLite/PostgreSQL 有）
    # CREATE [UNIQUE] INDEX ... ON tab(...) WHERE cond;
    # → CREATE [UNIQUE] INDEX ... ON tab(...);
    # 语义会打折扣（唯一性约束从"过滤子集内唯一"退化成"整表唯一"），
    # 业务层需要自行保证；这里降级处理只是为了让 DDL 能执行成功
    result = re.sub(
        r"(CREATE\s+(?:UNIQUE\s+)?INDEX[^;]*?ON\s+\w+\s*\([^)]*\))\s+WHERE[^;]+",
        r"\1",
        result, flags=re.IGNORECASE,
    )

    # 收集所有在索引里被引用的列：
    # - UNIQUE(col1, col2)
    # - CREATE INDEX ... ON tab(col1, col2)
    indexed_cols: set[str] = set()
    for m in re.finditer(r"UNIQUE\s*\(([^)]+)\)", result, re.IGNORECASE):
        for col in m.group(1).split(","):
            col = col.strip().strip("`")
            if col:
                indexed_cols.add(col.lower())
    for m in re.finditer(
        r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+\S+\s+ON\s+\w+\s*\(([^)]+)\)",
        result, flags=re.IGNORECASE,
    ):
        for col in m.group(1).split(","):
            col = col.strip().strip("`")
            # 可能带排序 "col ASC" / "col(191)"
            col = re.split(r"\s+|\(", col, 1)[0].strip("`")
            if col:
                indexed_cols.add(col.lower())

    # 把这些列的 VARCHAR(512) 改为 VARCHAR(191)，规避 utf8mb4 下的 key-length 3072 限制
    varchar_indexed_cols: set[str] = set()
    if indexed_cols:
        for col in indexed_cols:
            # 先看该列在整段 SQL 里是不是 VARCHAR 类型
            if re.search(
                rf"(`?{re.escape(col)}`?\s+)VARCHAR\(\d+\)",
                result, flags=re.IGNORECASE,
            ):
                varchar_indexed_cols.add(col)
                result = re.sub(
                    rf"(`?{re.escape(col)}`?\s+)VARCHAR\(512\)",
                    rf"\1VARCHAR(191)",
                    result, flags=re.IGNORECASE,
                )

    # 对已经存在的老表（列可能仍是 VARCHAR(512)），CREATE TABLE IF NOT EXISTS 不会
    # 改列类型，所以单纯缩 DDL 不够——再给 CREATE INDEX 里对这些列的引用补 (191)
    # 前缀索引，确保无论底层列是 191 还是 512，索引 key length 都 ≤ 191*4=764B
    if varchar_indexed_cols:
        def _prefix_index_cols(m):
            head = m.group(1)  # "CREATE ... INDEX <name> ON <tab>("
            body = m.group(2)  # col list
            tail = m.group(3)  # ")"
            new_cols = []
            for raw in body.split(","):
                raw = raw.strip()
                # 已经显式写了长度（如 col(100)）就保留
                if "(" in raw:
                    new_cols.append(raw)
                    continue
                bare = raw.strip("`")
                # 去掉可能的 ASC/DESC
                name_only = re.split(r"\s+", bare, 1)[0].strip("`").lower()
                if name_only in varchar_indexed_cols:
                    quoted = f"`{name_only}`" if raw.startswith("`") else name_only
                    suffix = ""
                    # 保留 ASC/DESC 之类
                    rest = bare[len(name_only):].strip()
                    if rest:
                        suffix = " " + rest
                    new_cols.append(f"{quoted}(191){suffix}")
                else:
                    new_cols.append(raw)
            return f"{head}{', '.join(new_cols)}{tail}"

        result = re.sub(
            r"(CREATE\s+(?:UNIQUE\s+)?INDEX\s+\S+\s+ON\s+\w+\s*\()([^)]+)(\))",
            _prefix_index_cols, result, flags=re.IGNORECASE,
        )

    return _unmask_sql(result, literals)


_SCHEMA_EXECUTED: set[object] = set()


def _schema_uses_mysql(conn: Any) -> bool:
    """Decide DDL dialect from the actual connection, not only DB_TYPE.

    Unit tests and one-off maintenance code often pass an explicit SQLite
    db_path while production DB_TYPE is mysql. The previous global check made
    those SQLite connections receive MySQL-adapted DDL, so tables were never
    created correctly.
    """
    if isinstance(conn, _SQLiteConnectionWrapper):
        return False
    if isinstance(conn, _MySQLConnectionWrapper):
        return True
    return is_mysql()


def _schema_cache_key(conn: Any, schema_sql: str, for_mysql: bool) -> object:
    if for_mysql:
        return ("mysql", hash(schema_sql))
    sqlite_conn = getattr(conn, "_conn", None)
    if sqlite_conn is None:
        return ("sqlite", id(conn), hash(schema_sql))
    try:
        row = sqlite_conn.execute("PRAGMA database_list").fetchone()
        db_path = row[2] if row and len(row) > 2 else ""
    except Exception:
        db_path = ""
    return ("sqlite", db_path or id(sqlite_conn), hash(schema_sql))


def execute_schema(conn, schema_sql: str) -> None:
    """执行建表 SQL（兼容 MySQL 和 SQLite）。

    对 MySQL 的 IF NOT EXISTS / 重复索引错误保持幂等（降噪），
    对真正的 SQL 语法错误会打印到 stderr，避免"静默失败导致表不存在"的陷阱。

    进程级去重：同一个 schema_sql 片段只会被实际执行一次，避免
    init_db() 与各 _ensure_*_tables() 反复触发相同 DDL 把 stderr 刷屏。

    ``market_daily_*`` / ``market_adj_factor`` 的 DROP 或空壳 CREATE
    在非显式开发环境会被 ``core.schema_guard`` 拦住。
    """
    from core.schema_guard import guard_market_shell_ddl

    guard_market_shell_ddl(schema_sql, conn=conn)
    for_mysql = _schema_uses_mysql(conn)
    key = _schema_cache_key(conn, schema_sql, for_mysql)
    if key in _SCHEMA_EXECUTED:
        return
    _SCHEMA_EXECUTED.add(key)
    sql = adapt_schema(schema_sql) if for_mysql else schema_sql
    if for_mysql:
        import sys
        # MySQL 可幂等忽略的错误码
        #   1050 表已存在
        #   1061 索引已存在
        #   1091 列或索引不存在
        _IDEMPOTENT_ERRNO = {1050, 1061, 1091}
        cursor = conn.cursor()
        for statement in _split_sql_statements(sql, mysql=True):
            statement = statement.strip()
            if not statement or statement.upper().startswith("PRAGMA"):
                continue
            try:
                cursor.execute(statement)
            except Exception as ex:  # noqa: BLE001
                errno = getattr(ex, "args", [None])[0] if getattr(ex, "args", None) else None
                if isinstance(errno, int) and errno in _IDEMPOTENT_ERRNO:
                    continue
                snippet = statement.split("\n", 1)[0][:120]
                print(
                    f"[db_connection] execute_schema WARN: {ex!r}  sql=({snippet}...)",
                    file=sys.stderr,
                )
        conn.commit()
    else:
        conn.executescript(sql)


def get_db_type() -> str:
    return DB_TYPE


def get_yahoo_cache_sqlite_path() -> str:
    return YAHOO_CACHE_SQLITE_PATH
