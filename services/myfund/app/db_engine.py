# -*- coding: utf-8 -*-
"""MySQL/SQLite 双引擎连接层：sqlite3 兼容 API + 轻量连接池 + SQL 方言适配。"""
from __future__ import annotations

import logging
import queue
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Iterable, Optional, Sequence

try:
    import pymysql
    import pymysql.cursors
    from pymysql.constants import CLIENT
except ImportError:  # pragma: no cover - 仅 sqlite 回滚路径
    pymysql = None  # type: ignore[assignment]


logger = logging.getLogger(__name__)


class IntegrityError(sqlite3.IntegrityError):
    """统一完整性错误；仍可被 except sqlite3.IntegrityError 捕获。"""


class OperationalError(sqlite3.OperationalError):
    """统一操作错误；仍可被 except sqlite3.OperationalError 捕获。"""


def _coerce(value: Any) -> Any:
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


class Row:
    """兼容 sqlite3.Row：支持 row['col']、row[0]、'col' in row.keys()。"""

    def __init__(self, mapping: dict[str, Any]):
        self._data = {str(k): _coerce(v) for k, v in mapping.items()}
        self._keys = list(self._data.keys())
        self._vals = list(self._data.values())

    def __getitem__(self, key: int | str) -> Any:
        if isinstance(key, int):
            return self._vals[key]
        return self._data[key]

    def keys(self) -> list[str]:
        return list(self._keys)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self._data

    def __iter__(self):
        return iter(self._vals)

    def __len__(self) -> int:
        return len(self._vals)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Row):
            return self._data == other._data
        if isinstance(other, dict):
            return self._data == other
        return NotImplemented


def _resolve_lastrowid(cur, raw=None) -> int:
    """只用本次 cursor 的 insert id。

    连接级 ``insert_id()`` 是 session 残留（TRUNCATE / SELECT /
    INSERT IGNORE / MULTI_STATEMENTS 之后仍可能非 0），覆盖它会把
    新 INSERT 的 lastrowid 指到已删或不存在的行，auth 表现为 401。
    ``raw`` 保留签名以便测试对照，故意不读取。
    """
    del raw  # 明确不使用 connection.insert_id()
    lid = getattr(cur, "lastrowid", None)
    if not lid:
        return 0
    try:
        return int(lid)
    except (TypeError, ValueError):
        return 0


class Cursor:
    def __init__(self, raw, lastrowid: int | None, rowcount: int, rows: list[Row]):
        self._raw = raw
        self.lastrowid = lastrowid if lastrowid is not None else getattr(raw, "lastrowid", None)
        self.rowcount = rowcount
        self._rows = rows
        self._i = 0
        self.description = getattr(raw, "description", None)

    def fetchone(self) -> Optional[Row]:
        if self._i >= len(self._rows):
            return None
        row = self._rows[self._i]
        self._i += 1
        return row

    def fetchall(self) -> list[Row]:
        rest = self._rows[self._i :]
        self._i = len(self._rows)
        return rest

    def fetchmany(self, size: int = 1) -> list[Row]:
        chunk = self._rows[self._i : self._i + size]
        self._i += len(chunk)
        return chunk

    def close(self) -> None:
        try:
            self._raw.close()
        except Exception:
            pass

    def __iter__(self):
        return iter(self.fetchall())


_STRING_RE = re.compile(
    r"('(?:''|[^'])*')|(\"(?:\"\"|[^\"])*\")|(`(?:[^`]|``)*`)",
    re.S,
)
_ON_CONFLICT_NOTHING = re.compile(
    r"\s+ON\s+CONFLICT\s*\([^)]+\)\s*DO\s+NOTHING\s*",
    re.I | re.S,
)
_ON_CONFLICT_UPDATE = re.compile(
    r"ON\s+CONFLICT\s*\([^)]+\)\s*DO\s+UPDATE\s+SET\s+(.*)\s*$",
    re.I | re.S,
)
_DATETIME_NOW = re.compile(r"datetime\s*\(\s*'now'\s*\)", re.I)
_DATE_NOW_OFFSET = re.compile(
    r"date\s*\(\s*'now'\s*,\s*'(-?\d+)\s+days?'\s*\)",
    re.I,
)
_DATE_NOW = re.compile(r"date\s*\(\s*'now'\s*\)", re.I)
_INSERT_OR_IGNORE = re.compile(r"\bINSERT\s+OR\s+IGNORE\b", re.I)
_INSERT_OR_REPLACE = re.compile(r"\bINSERT\s+OR\s+REPLACE\b", re.I)
_PRAGMA_TABLE_INFO = re.compile(r"^\s*PRAGMA\s+table_info\s*\(\s*[`'\"]?(\w+)[`'\"]?\s*\)\s*$", re.I)
_PRAGMA_FK = re.compile(r"^\s*PRAGMA\s+foreign_keys\s*=\s*(ON|OFF|1|0)\s*$", re.I)
_PRAGMA_OTHER = re.compile(r"^\s*PRAGMA\s+\w+", re.I)
_SQLITE_MASTER_SQL = re.compile(
    r"SELECT\s+sql\s+FROM\s+sqlite_master\s+WHERE\s+type\s*=\s*'table'\s+AND\s+name\s*=\s*'(\w+)'",
    re.I,
)
_SQLITE_MASTER_TABLES = re.compile(
    r"SELECT\s+name\s+FROM\s+sqlite_master\s+WHERE\s+type\s*=\s*'table'",
    re.I,
)
_KEY_PHRASE = re.compile(r"\b((?:PRIMARY|DUPLICATE|FOREIGN|UNIQUE)\s+KEY)\b", re.I)
# 仅保护「KEY idx_name (」索引定义，避免把 WHERE key IN ( 误当成 KEY 子句
_KEY_INDEX = re.compile(
    r"(?:(?<=,)|(?<=\n))\s*KEY\s+(?!(?:IN|NOT|EXISTS)\b)",
    re.I,
)
# MySQL 8.0 1101：TEXT/BLOB 字面量 DEFAULT '' 非法，必须写成表达式 DEFAULT ('')
_TEXT_BLOB_DEFAULT = re.compile(
    r"\b((?:TINY|MEDIUM|LONG)?TEXT|BLOB)\b"
    r"((?:(?!\bDEFAULT\b)[^,;])*?)"
    r"\bDEFAULT\s+'((?:''|[^'])*)'",
    re.I,
)
_CONCAT_TOKEN = re.compile(
    r"(?P<str>'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\")"
    r"|(?P<ident>`(?:``|[^`])*`|[A-Za-z_][\w$]*)"
    r"|(?P<pipe>\|\|)"
    r"|(?P<lp>\()"
    r"|(?P<rp>\))"
    r"|(?P<ws>\s+)"
    r"|(?P<num>\d+(?:\.\d+)?)"
    r"|(?P<other>.)",
    re.S,
)
# 紧挨 || 时不能当操作数的关键字；遇到它们就保留原 ||，交给会话 PIPES_AS_CONCAT。
_CONCAT_STOP_WORDS = frozenset(
    {
        "AND", "AS", "BETWEEN", "BY", "CASE", "DISTINCT", "ELSE", "END", "ESCAPE",
        "FROM", "GLOB", "IN", "IS", "LIKE", "NOT", "ON", "OR", "REGEXP",
        "RETURNING", "SELECT", "SET", "THEN", "WHEN", "WHERE",
    }
)
# 这两个模式由 _connect_kwargs 的 init_command 打开：templates.py 的 WHERE "key" 依赖
# ANSI_QUOTES；PIPES_AS_CONCAT 兜住 adapt_sql 无法安全改写的 ||（否则 || 是逻辑 OR）。
_REQUIRED_SQL_MODES = ("ANSI_QUOTES", "PIPES_AS_CONCAT")


def _qmark_to_percent(sql: str) -> str:
    out: list[str] = []
    i = 0
    n = len(sql)
    quote: str | None = None
    while i < n:
        c = sql[i]
        if quote:
            out.append(c)
            if c == quote:
                if quote == "'" and i + 1 < n and sql[i + 1] == "'":
                    out.append(sql[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if c in {"'", '"', "`"}:
            quote = c
            out.append(c)
            i += 1
            continue
        if c == "?":
            out.append("%s")
            i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _escape_pymysql_percents(sql: str) -> str:
    """pymysql 用 query % args 插值：字面量 % 必须写成 %%，占位符 %s 保留。"""
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        if sql[i] != "%":
            out.append(sql[i])
            i += 1
            continue
        if i + 1 < n and sql[i + 1] == "s":
            out.append("%s")
            i += 2
            continue
        if i + 1 < n and sql[i + 1] == "%":
            out.append("%%")
            i += 2
            continue
        out.append("%%")
        i += 1
    return "".join(out)


def _quote_reserved(sql: str) -> str:
    """把未加引号的 key/trigger 列名加上反引号；避开 PRIMARY KEY 等短语。"""
    pieces: list[str] = []
    last = 0
    for m in _STRING_RE.finditer(sql):
        pieces.append(("raw", sql[last : m.start()]))
        pieces.append(("str", m.group(0)))
        last = m.end()
    pieces.append(("raw", sql[last:]))

    def quote_chunk(chunk: str) -> str:
        sentinels: list[str] = []

        def keep(m: re.Match) -> str:
            sentinels.append(m.group(0))
            return f"__KW{len(sentinels) - 1}__"

        chunk = _KEY_PHRASE.sub(keep, chunk)
        chunk = _KEY_INDEX.sub(keep, chunk)
        chunk = re.sub(r"\bkey\b", "`key`", chunk, flags=re.I)
        chunk = re.sub(r"\btrigger\b", "`trigger`", chunk, flags=re.I)
        chunk = re.sub(r"\bchange\b", "`change`", chunk, flags=re.I)
        chunk = re.sub(r"\bdate\b(?!\s*\()", "`date`", chunk, flags=re.I)
        for i, phrase in enumerate(sentinels):
            chunk = chunk.replace(f"__KW{i}__", phrase)
        return chunk

    out = []
    for kind, text in pieces:
        out.append(text if kind == "str" else quote_chunk(text))
    return "".join(out)


def _adapt_create_table(sql: str) -> str:
    if not re.match(r"^\s*CREATE\s+TABLE\b", sql, re.I):
        return sql
    sql = re.sub(
        r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b",
        "BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY",
        sql,
        flags=re.I,
    )
    sql = re.sub(
        r"\bINTEGER\s+PRIMARY\s+KEY\b",
        "BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY",
        sql,
        flags=re.I,
    )
    sql = re.sub(r"\bINTEGER\b", "BIGINT", sql, flags=re.I)
    sql = re.sub(r"\bREAL\b", "DOUBLE", sql, flags=re.I)
    return _wrap_text_blob_defaults(sql)


def _wrap_text_blob_defaults(sql: str) -> str:
    """TEXT/BLOB ``DEFAULT ''`` → ``DEFAULT ('')``，避开 MySQL 8.0 error 1101。"""
    return _TEXT_BLOB_DEFAULT.sub(r"\1\2DEFAULT ('\3')", sql)


def adapt_sql(sql: str) -> str:
    """把 SQLite 方言转成 MySQL 8.0 可执行语句（占位符仍由调用方保持 ?）。"""
    text = sql.strip()
    if not text:
        return text
    text = _adapt_create_table(text)
    text = _wrap_text_blob_defaults(text)
    text = _DATETIME_NOW.sub("NOW()", text)

    def _date_off(m: re.Match) -> str:
        n = int(m.group(1))
        if n < 0:
            return f"DATE_SUB(CURDATE(), INTERVAL {abs(n)} DAY)"
        return f"DATE_ADD(CURDATE(), INTERVAL {n} DAY)"

    text = _DATE_NOW_OFFSET.sub(_date_off, text)
    text = _DATE_NOW.sub("CURDATE()", text)
    text = _INSERT_OR_IGNORE.sub("INSERT IGNORE", text)
    text = _INSERT_OR_REPLACE.sub("REPLACE", text)
    if _ON_CONFLICT_NOTHING.search(text):
        text = _ON_CONFLICT_NOTHING.sub(" ", text)
        text = re.sub(r"\bINSERT\s+INTO\b", "INSERT IGNORE INTO", text, count=1, flags=re.I)
    m = _ON_CONFLICT_UPDATE.search(text)
    if m:
        sets = re.sub(r"\bexcluded\.(\w+)\b", r"VALUES(\1)", m.group(1), flags=re.I)
        text = text[: m.start()] + "ON DUPLICATE KEY UPDATE " + sets
    text = _quote_reserved(text)
    text = _adapt_concat_pipes(text)
    # 先转义字面量 %，再把 ? 换成 %s，避免 LIKE '%stats%' 被当成占位符
    text = text.replace("%", "%%")
    text = _qmark_to_percent(text)
    return text


def _adapt_concat_pipes(sql: str) -> str:
    """SQLite ``||`` 字符串拼接 → MySQL ``CONCAT(a, b, ...)``。

    操作数是基本表达式：字符串字面量、数字、``?``、（带点/反引号的）标识符、
    函数调用（含 ``VALUES(col)``、嵌套括号）或括号表达式，与 SQLite 中 ``||``
    优先级最高的语义一致；字面量里的 ``||`` 不动。认不出操作数时保留原 ``||``。
    """
    if "||" not in sql:
        return sql
    tokens = [(m.lastgroup or "other", m.group(0)) for m in _CONCAT_TOKEN.finditer(sql)]
    text, _, _ = _concat_group(tokens, 0, nested=False)
    return text


def _concat_group(
    tokens: list[tuple[str, str]], i: int, *, nested: bool
) -> tuple[str, int, bool]:
    """改写一层括号内的 ``||``；返回（文本, 下一个下标, 是否遇到配对的右括号）。"""
    items: list[tuple[str, str]] = []
    n = len(tokens)
    while i < n:
        kind, text = tokens[i]
        if kind == "rp" and nested:
            return _render_concat(items), i + 1, True
        if kind == "lp":
            inner, i, closed = _concat_group(tokens, i + 1, nested=True)
            items.append(("atom", f"({inner})") if closed else ("raw", f"({inner}"))
            continue
        if kind == "ident":
            name, i = _concat_dotted_name(tokens, i)
            if "." not in name and name.upper() in _CONCAT_STOP_WORDS:
                items.append(("raw", name))
                continue
            j = i
            while j < n and tokens[j][0] == "ws":
                j += 1
            if j < n and tokens[j][0] == "lp":
                gap = "".join(t for _, t in tokens[i:j])
                inner, i, closed = _concat_group(tokens, j + 1, nested=True)
                call = f"{name}{gap}({inner}"
                items.append(("atom", call + ")") if closed else ("raw", call))
            else:
                items.append(("atom", name))
            continue
        if kind in {"str", "num"} or text == "?":
            items.append(("atom", text))
        else:
            items.append((kind if kind in {"pipe", "ws"} else "raw", text))
        i += 1
    return _render_concat(items), i, False


def _concat_dotted_name(tokens: list[tuple[str, str]], i: int) -> tuple[str, int]:
    parts = [tokens[i][1]]
    i += 1
    while (
        i + 1 < len(tokens)
        and tokens[i][1] == "."
        and tokens[i + 1][0] == "ident"
    ):
        parts.append("." + tokens[i + 1][1])
        i += 2
    return "".join(parts), i


def _render_concat(items: list[tuple[str, str]]) -> str:
    def skip_ws(k: int) -> int:
        while k < len(items) and items[k][0] == "ws":
            k += 1
        return k

    out: list[str] = []
    k = 0
    while k < len(items):
        kind, text = items[k]
        if kind == "atom":
            operands = [text]
            end = k
            while True:
                p = skip_ws(end + 1)
                if p >= len(items) or items[p][0] != "pipe":
                    break
                q = skip_ws(p + 1)
                if q >= len(items) or items[q][0] != "atom":
                    break
                operands.append(items[q][1])
                end = q
            if len(operands) > 1:
                out.append("CONCAT(" + ", ".join(operands) + ")")
                k = end + 1
                continue
        out.append(text)
        k += 1
    return "".join(out)


def _split_script(script: str) -> list[str]:
    """按 ``;`` 切分多语句脚本，去掉注释，字面量/标识符内的 ``;``、``--`` 原样保留。

    单引号字面量内的反斜杠转义按 MySQL 默认 sql_mode（无 NO_BACKSLASH_ESCAPES）处理；
    ``/*! */``、``/*+ */`` 是 MySQL 可执行注释/优化器提示，保留不删。
    """
    stmts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(script)
    while i < n:
        c = script[i]
        if quote:
            buf.append(c)
            if c == "\\" and quote == "'" and i + 1 < n:
                buf.append(script[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in {"'", '"', "`"}:
            quote = c
            buf.append(c)
            i += 1
            continue
        if (c == "-" and i + 1 < n and script[i + 1] == "-") or c == "#":
            while i < n and script[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and script[i + 1] == "*" and script[i + 2 : i + 3] not in {"!", "+"}:
            end = script.find("*/", i + 2)
            i = n if end < 0 else end + 2
            buf.append(" ")
            continue
        if c == ";":
            stmt = "".join(buf).strip()
            if stmt:
                stmts.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(c)
        i += 1
    stmt = "".join(buf).strip()
    if stmt:
        stmts.append(stmt)
    return stmts


def _table_info_sql(table: str) -> str:
    return (
        "SELECT ORDINAL_POSITION - 1 AS cid, COLUMN_NAME AS name, COLUMN_TYPE AS type, "
        "IF(IS_NULLABLE='NO', 1, 0) AS `notnull`, COLUMN_DEFAULT AS dflt_value, "
        "IF(COLUMN_KEY='PRI', 1, 0) AS pk "
        "FROM information_schema.columns "
        "WHERE table_schema = DATABASE() AND table_name = %s "
        "ORDER BY ORDINAL_POSITION"
    )


class MysqlConnection:
    """sqlite3.Connection 兼容包装：execute / 事务 with / lastrowid / Row。"""

    def __init__(self, raw, pool: Optional["_Pool"] = None):
        self._raw = raw
        self._pool = pool
        self._returned = False
        self._closed = False

    def _cursor(self):
        return self._raw.cursor(pymysql.cursors.DictCursor)

    def _translate_special(self, sql: str) -> tuple[str, tuple] | None:
        m = _PRAGMA_TABLE_INFO.match(sql.strip())
        if m:
            return _table_info_sql(m.group(1)), (m.group(1),)
        m = _PRAGMA_FK.match(sql.strip())
        if m:
            on = m.group(1).upper() in {"ON", "1"}
            return f"SET FOREIGN_KEY_CHECKS = {1 if on else 0}", ()
        if _PRAGMA_OTHER.match(sql.strip()):
            return "", ()  # WAL / busy_timeout 等：忽略
        m = _SQLITE_MASTER_SQL.search(sql)
        if m:
            return "SHOW CREATE TABLE `" + m.group(1) + "`", ()
        if _SQLITE_MASTER_TABLES.search(sql):
            return (
                "SELECT table_name AS name FROM information_schema.tables "
                "WHERE table_schema = DATABASE()",
                (),
            )
        return None

    def _run(self, sql: str, params: Sequence[Any] | None = None) -> Cursor:
        # Never retry a single statement after a deadlock. MySQL has already
        # rolled back the whole transaction, so replaying only the failed SQL
        # could commit a partial operation (for example balance without ledger).
        # Callers that need retries must replay their complete transaction.
        return self._run_once(sql, params)

    def _bind_args(self, params: Sequence[Any] | None) -> tuple | None:
        if params is None:
            return None
        bind = tuple(
            item.astimezone(timezone.utc).replace(tzinfo=None)
            if isinstance(item, datetime) and item.tzinfo is not None
            else item
            for item in params
        )
        return bind if bind else None

    def _run_once(self, sql: str, params: Sequence[Any] | None = None) -> Cursor:
        special = self._translate_special(sql)
        if special is not None:
            adapted, extra = special
            if not adapted:
                return Cursor(self._cursor(), 0, 0, [])
            adapted = _escape_pymysql_percents(adapted)
            bind = extra if extra else params
        else:
            adapted = adapt_sql(sql)
            bind = params
        args = self._bind_args(bind) or ()
        cur = self._cursor()
        try:
            cur.execute(adapted, args)
        except Exception as exc:
            cur.close()
            self._reraise(exc)
        # execute 之后立刻拍 lastrowid，避免后续 fetchall/nextset 推进结果集
        lid = _resolve_lastrowid(cur)
        rows: list[Row] = []
        if cur.description:
            fetched = cur.fetchall() or []
            for item in fetched:
                if isinstance(item, dict):
                    # SHOW CREATE TABLE → 伪装 sqlite_master.sql
                    if "Create Table" in item and "sql" not in item:
                        item = {"sql": item.get("Create Table") or "", **item}
                    rows.append(Row(item))
                else:
                    rows.append(Row({"0": item}))
        result = Cursor(cur, lid, cur.rowcount, rows)
        cur.close()
        return result

    @staticmethod
    def _reraise(exc: BaseException) -> None:
        if pymysql is not None:
            if isinstance(exc, pymysql.err.IntegrityError):
                raise IntegrityError(*exc.args) from exc
            if isinstance(exc, pymysql.err.OperationalError):
                raise OperationalError(*exc.args) from exc
            if isinstance(exc, pymysql.err.ProgrammingError):
                raise OperationalError(*exc.args) from exc
        raise exc

    def execute(self, sql: str, params: Sequence[Any] | None = None) -> Cursor:
        return self._run(sql, params)

    def executemany(self, sql: str, seq: Iterable[Sequence[Any]]) -> Cursor:
        adapted = adapt_sql(sql)
        cur = self._cursor()
        try:
            cur.executemany(adapted, list(seq))
        except Exception as exc:
            cur.close()
            self._reraise(exc)
        result = Cursor(cur, _resolve_lastrowid(cur), cur.rowcount, [])
        cur.close()
        return result

    def executescript(self, script: str) -> Cursor:
        last = Cursor(self._cursor(), 0, 0, [])
        for stmt in _split_script(script):
            last = self._run(stmt, ())
        return last

    def executescript_native(self, script: str) -> None:
        """执行已是 MySQL 方言的 DDL，不再做 SQLite 转译。"""
        for stmt in _split_script(script):
            cur = self._cursor()
            try:
                cur.execute(stmt)
            except Exception as exc:
                cur.close()
                self._reraise(exc)
            cur.close()

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        try:
            self._raw.rollback()
        except Exception:
            pass

    def close(self) -> None:
        if self._returned or self._closed:
            return
        self._returned = True
        try:
            self._raw.rollback()
        except Exception:
            pass
        if self._pool is not None:
            self._pool.release(self._raw)
        else:
            try:
                self._raw.close()
            except Exception:
                pass
            self._closed = True

    def ping(self, reconnect: bool = True) -> None:
        self._raw.ping(reconnect=reconnect)

    def __enter__(self) -> "MysqlConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self.commit()
            else:
                self.rollback()
        finally:
            self.close()

    def __del__(self) -> None:  # noqa: D401
        try:
            self.close()
        except Exception:
            pass


class _Pool:
    def __init__(self, factory, maxsize: int = 8):
        self._factory = factory
        self._q: queue.Queue = queue.Queue(maxsize=maxsize)
        self._maxsize = maxsize
        self._lock = threading.Lock()
        self._created = 0

    def acquire(self):
        deadline = time.monotonic() + 30.0
        while True:
            try:
                raw = self._q.get_nowait()
            except queue.Empty:
                created = self._try_new()
                if created is not None:
                    return created
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise OperationalError("connection pool exhausted")
                try:
                    raw = self._q.get(timeout=min(remaining, 1.0))
                except queue.Empty:
                    continue
            try:
                raw.ping()
                self._sanitize(raw)
                return raw
            except Exception:
                try:
                    raw.close()
                except Exception:
                    pass
                with self._lock:
                    self._created = max(0, self._created - 1)

    @staticmethod
    def _sanitize(raw) -> None:
        """归还/取出连接时回滚，避免未提交事务和残留结果集。"""
        try:
            raw.rollback()
        except Exception:
            pass

    def release(self, raw) -> None:
        self._sanitize(raw)
        try:
            self._q.put_nowait(raw)
        except queue.Full:
            try:
                raw.close()
            except Exception:
                pass
            with self._lock:
                self._created = max(0, self._created - 1)

    def _try_new(self):
        with self._lock:
            if self._created >= self._maxsize:
                return None
            self._created += 1
        try:
            return self._factory()
        except Exception:
            with self._lock:
                self._created = max(0, self._created - 1)
            raise

    def _new(self):
        created = self._try_new()
        if created is None:
            raise OperationalError("connection pool exhausted")
        return created

    def dispose(self) -> None:
        while True:
            try:
                raw = self._q.get_nowait()
            except queue.Empty:
                break
            try:
                raw.close()
            except Exception:
                pass


_pool: _Pool | None = None
_pool_lock = threading.Lock()
_pool_key: tuple | None = None


def _connect_kwargs(cfg) -> dict[str, Any]:
    return {
        "host": cfg.MYFUND_DB_HOST,
        "port": int(cfg.MYFUND_DB_PORT),
        "user": cfg.MYFUND_DB_USER,
        "password": cfg.MYFUND_DB_PASSWORD,
        "database": cfg.MYFUND_DB_NAME,
        "charset": "utf8mb4",
        "autocommit": False,
        "connect_timeout": 10,
        "read_timeout": 60,
        "write_timeout": 60,
        # 不用 MULTI_STATEMENTS：未读完的结果集会污染下一次 lastrowid。
        "client_flag": CLIENT.FOUND_ROWS,
        "init_command": (
            "SET time_zone='+00:00', "
            "sql_mode=CONCAT(@@sql_mode, ',ANSI_QUOTES,PIPES_AS_CONCAT'), "
            "NAMES utf8mb4 COLLATE utf8mb4_unicode_ci"
        ),
    }


def _raw_connect(cfg):
    if pymysql is None:
        raise RuntimeError("pymysql 未安装，无法使用 MySQL 引擎")
    raw = pymysql.connect(**_connect_kwargs(cfg))
    try:
        _assert_session_sql_mode(raw)
    except Exception:
        raw.close()
        raise
    return raw


def _assert_session_sql_mode(raw) -> None:
    """init_command 未生效（代理吞掉、权限不足等）时拒绝交付连接，避免 || 静默变成 OR。"""
    cur = raw.cursor()
    try:
        cur.execute("SELECT @@SESSION.sql_mode")
        row = cur.fetchone()
    finally:
        cur.close()
    if isinstance(row, dict):
        row = tuple(row.values())
    modes = {m.strip().upper() for m in str((row or ("",))[0] or "").split(",")}
    missing = [m for m in _REQUIRED_SQL_MODES if m not in modes]
    if missing:
        raise OperationalError(
            f"MySQL 会话 sql_mode 缺少 {','.join(missing)}；"
            "检查 init_command 是否被代理或账号权限拦截"
        )


def mysql_exec_multi(cfg, script: str) -> None:
    """一次性连接执行多语句（不进池），跑完即关。

    测试库 TRUNCATE 24 表走这条，避免 26 次 RDS RTT，也不污染业务池 lastrowid。
    """
    if pymysql is None:
        raise RuntimeError("pymysql 未安装，无法使用 MySQL 引擎")
    kwargs = dict(_connect_kwargs(cfg))
    kwargs["client_flag"] = CLIENT.FOUND_ROWS | CLIENT.MULTI_STATEMENTS
    raw = pymysql.connect(**kwargs)
    try:
        cur = raw.cursor()
        try:
            cur.execute(script)
            while cur.nextset():
                pass
        finally:
            cur.close()
        raw.commit()
    finally:
        raw.close()


def reset_pool() -> None:
    global _pool, _pool_key
    with _pool_lock:
        if _pool is not None:
            _pool.dispose()
        _pool = None
        _pool_key = None


def get_mysql_conn(cfg) -> MysqlConnection:
    global _pool, _pool_key
    key = (
        cfg.MYFUND_DB_HOST,
        int(cfg.MYFUND_DB_PORT),
        cfg.MYFUND_DB_USER,
        cfg.MYFUND_DB_NAME,
    )
    with _pool_lock:
        if _pool is None or _pool_key != key:
            if _pool is not None:
                _pool.dispose()
            _pool = _Pool(lambda: _raw_connect(cfg), maxsize=8)
            _pool_key = key
        pool = _pool
    raw = pool.acquire()
    return MysqlConnection(raw, pool=pool)


def warm_pool(cfg) -> bool:
    """创建并探活 MySQL 连接池；预热失败仅记录，不阻断服务启动。"""
    try:
        conn = get_mysql_conn(cfg)
        conn.close()
    except Exception:  # noqa: BLE001 - warmup is best-effort during startup
        logger.warning("MySQL connection pool warmup failed", exc_info=True)
        return False
    return True
