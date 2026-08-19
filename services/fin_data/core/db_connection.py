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

import os
import sqlite3
import threading
from typing import Any, Optional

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


# ---------- SQLite 包装：让 ? 占位符自动适配 %s 风格的 SQL ----------

def _adapt_sql(sql: str, for_mysql: bool) -> str:
    """
    SQL 语法自动适配。
    - SQLite 模式：%s → ?
    - MySQL 模式：
      - INSERT OR REPLACE INTO → REPLACE INTO
      - INSERT OR IGNORE INTO → INSERT IGNORE INTO
      - ON CONFLICT(...) DO UPDATE SET ... → ON DUPLICATE KEY UPDATE ...
      - substr( → SUBSTRING(
      - date('now', ...) → DATE_ADD(CURDATE(), ...)
    """
    if for_mysql:
        import re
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
        # date('now', '-N days') → DATE_SUB(CURDATE(), INTERVAL N DAY)
        sql = re.sub(
            r"date\('now',\s*'(-?\d+)\s+days?'\)",
            lambda m: f"DATE_SUB(CURDATE(), INTERVAL {abs(int(m.group(1)))} DAY)",
            sql, flags=re.IGNORECASE,
        )
        # date('now') → CURDATE()
        sql = re.sub(r"date\('now'\)", "CURDATE()", sql, flags=re.IGNORECASE)

        # MySQL 保留字列名加反引号（运行时 SQL 中的列引用）
        _COL_RESERVED = {"rank", "date", "name", "level", "action", "status",
                         "type", "source", "open", "close", "time", "change",
                         "signal", "read", "check"}
        for word in _COL_RESERVED:
            # 不匹配：已有反引号、表.列、函数名(、字符串内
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
        for kw in _SQL_KW:
            sql = sql.replace(f"`{kw}`", kw)
            sql = sql.replace(f"`{kw.lower()}`", kw.lower())
        sql = sql.replace("``", "`")
    else:
        sql = sql.replace("%s", "?")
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
        return self._cur.execute(sql, params)

    def executemany(self, sql, params_list):
        sql = _adapt_sql(sql, for_mysql=True)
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
    """包装 pymysql 连接，自动适配 SQLite 风格的 SQL。"""

    def __init__(self, conn, pooled: bool = False):
        self._conn = conn
        # 池化连接：close() 不真关，只清理未提交的事务（保持下次可用）
        self._pooled = pooled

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
        for statement in sql.split(";"):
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
        if self._pooled:
            # 池化连接不真关，回滚掉可能残留的事务后交还线程本地缓存
            try:
                self._conn.rollback()
            except Exception:
                # 连接坏了 —— 从缓存剔除，下次 get_connection 会重建
                try:
                    del _conn_local.conn
                except Exception:
                    pass
                try:
                    self._conn.close()
                except Exception:
                    pass
            return
        self._conn.close()

    def cursor(self):
        return _MySQLCursorWrapper(self._conn.cursor())

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._conn.close()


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
        self._conn.__exit__(*args)


class _SQLiteCursorWrapper:
    """包装 sqlite3.Cursor"""

    def __init__(self, cur):
        self._cur = cur

    def execute(self, sql: str, params: Any = None) -> "_SQLiteCursorWrapper":
        sql = sql.replace("%s", "?")
        if params is None:
            self._cur.execute(sql)
        else:
            self._cur.execute(sql, params)
        return self

    def executemany(self, sql: str, params_list: Any) -> "_SQLiteCursorWrapper":
        sql = sql.replace("%s", "?")
        self._cur.executemany(sql, params_list)
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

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

# 线程级 MySQL 连接缓存：每个线程复用一个长连接，省掉远程 RDS 的重复建连
# （TCP + TLS + auth 往返）开销。close() 不真关，rollback 后回池；坏连接
# 自动剔除下次 get_connection 会重建。使用 threading.local 避免多线程共享
# 同一个 pymysql 连接造成协议状态混乱。
_conn_local = threading.local()


def _open_mysql_raw():
    import pymysql
    import pymysql.cursors
    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset=DB_CHARSET,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=10,
        read_timeout=30,
        write_timeout=30,
    )


def get_connection(db_path: Optional[str] = None, *, check_same_thread: bool = True):
    """
    获取数据库连接。

    MySQL 模式：返回 pymysql 连接（DictCursor），SQL 用 %s 占位符；
                 使用线程级连接池，close() 不真关只清事务。
    SQLite 模式：返回包装后的 sqlite3 连接，自动将 %s 转为 ?。
    """
    if is_mysql() and db_path is None:
        conn = getattr(_conn_local, "conn", None)
        if conn is None:
            conn = _open_mysql_raw()
            _conn_local.conn = conn
        else:
            # 长连接可能被 RDS 因 wait_timeout / 网络波动断开，ping 保活
            try:
                conn.ping(reconnect=True)
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                conn = _open_mysql_raw()
                _conn_local.conn = conn
        return _MySQLConnectionWrapper(conn, pooled=True)
    else:
        path = db_path or DB_SQLITE_PATH
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        conn = sqlite3.connect(path, timeout=15, check_same_thread=check_same_thread)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 10000")
        return _SQLiteConnectionWrapper(conn)


def adapt_schema(sqlite_sql: str) -> str:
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
    if not is_mysql():
        return sqlite_sql

    import re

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

    return result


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
    """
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
        for statement in sql.split(";"):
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
