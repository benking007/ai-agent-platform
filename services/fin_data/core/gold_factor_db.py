"""gold_factor_daily 读写。SQLite / MySQL 双后端，写入幂等。"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

log = logging.getLogger("fin-data.gold-factor-db")

BEIJING_TZ = timezone(timedelta(hours=8))
TABLE = "gold_factor_daily"

SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS gold_factor_daily (
  date TEXT NOT NULL,
  factor_key TEXT NOT NULL,
  value REAL,
  percentile REAL,
  state TEXT NOT NULL,
  note TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (date, factor_key)
)
"""

MYSQL_DDL = """
CREATE TABLE IF NOT EXISTS `gold_factor_daily` (
  `date` DATE NOT NULL COMMENT '因子交易日',
  `factor_key` VARCHAR(32) NOT NULL COMMENT '因子键',
  `value` DOUBLE NULL COMMENT '原始读数',
  `percentile` DOUBLE NULL COMMENT '250日滚动分位 0-100',
  `state` VARCHAR(32) NOT NULL COMMENT '状态标签',
  `note` TEXT COMMENT '一句话中文解读',
  `updated_at` DATETIME NOT NULL COMMENT '写入时间（北京）',
  PRIMARY KEY (`date`, `factor_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='黄金六因子日频长表'
"""

UPSERT_SQL = (
    "INSERT OR REPLACE INTO gold_factor_daily "
    "(date, factor_key, value, percentile, state, note, updated_at) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s)"
)

SELECT_SQL = (
    "SELECT date, factor_key, value, percentile, state, note, updated_at "
    "FROM gold_factor_daily WHERE date = %s"
)


def _now() -> str:
    return datetime.now(BEIJING_TZ).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")


def to_iso_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    text = str(value).strip()
    if not text:
        return None
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        return text[:10]
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def _get_conn(*, adapt_sql: bool | None = None):
    from core.db import get_connection

    if adapt_sql is None:
        return get_connection()
    return get_connection(adapt_sql=adapt_sql)


def _is_sqlite_conn(conn) -> bool:
    return "SQLite" in type(conn).__name__


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    if isinstance(row, dict):
        out = dict(row)
    else:
        out = {k: row[k] for k in row.keys()}  # noqa: SIM118 — sqlite3.Row iterates ints
    for key, val in list(out.items()):
        if isinstance(val, Decimal):
            out[key] = float(val)
        elif isinstance(val, datetime):
            if key == "date":
                out[key] = val.strftime("%Y-%m-%d")
            else:
                out[key] = val.strftime("%Y-%m-%d %H:%M:%S")
        elif isinstance(val, date):
            out[key] = val.strftime("%Y-%m-%d")
    return out


def init_table(conn=None) -> None:
    """幂等建表。MySQL DDL 走 get_connection(adapt_sql=False)，避免 DATE 类型被包成 `DATE`。"""
    from core.db_config import is_mysql
    from core.db_connection import adapt_schema

    own = conn is None
    use_mysql_ddl = is_mysql() and (conn is None or not _is_sqlite_conn(conn))
    if own:
        conn = _get_conn(adapt_sql=False) if use_mysql_ddl else _get_conn()
    try:
        if use_mysql_ddl:
            ddl_conn = conn
            ddl_own = False
            if getattr(conn, "_adapt_sql", True):
                ddl_conn = _get_conn(adapt_sql=False)
                ddl_own = True
            try:
                ddl_conn.execute(MYSQL_DDL)
                ddl_conn.commit()
            finally:
                if ddl_own:
                    ddl_conn.close()
        else:
            conn.execute(adapt_schema(SQLITE_DDL))
            conn.commit()
    finally:
        if own:
            conn.close()


def upsert_rows(rows: Iterable[dict[str, Any]], conn=None) -> int:
    """按 (date, factor_key) 覆盖写入。"""
    payload = []
    updated_at = _now()
    for row in rows:
        day = to_iso_date(row.get("date"))
        key = str(row.get("factor_key") or "").strip()
        if not day or not key:
            continue
        payload.append(
            (
                day,
                key,
                row.get("value"),
                row.get("percentile"),
                str(row.get("state") or ""),
                str(row.get("note") or ""),
                str(row.get("updated_at") or updated_at),
            )
        )
    if not payload:
        return 0
    own = conn is None
    conn = conn or _get_conn()
    sql = UPSERT_SQL
    try:
        conn.executemany(sql, payload)
        conn.commit()
        return len(payload)
    except Exception:
        conn.rollback()
        raise
    finally:
        if own:
            conn.close()


def latest_date(conn=None) -> str | None:
    own = conn is None
    conn = conn or _get_conn()
    try:
        cur = conn.execute("SELECT MAX(date) AS mx FROM gold_factor_daily")
        row = _row_to_dict(cur.fetchone())
        return to_iso_date((row or {}).get("mx"))
    finally:
        if own:
            conn.close()


def fetch_rows(
    as_of: str | None = None,
    factor_key: str | None = None,
    conn=None,
) -> list[dict[str, Any]]:
    own = conn is None
    conn = conn or _get_conn()
    try:
        day = to_iso_date(as_of) if as_of else latest_date(conn)
        if not day:
            return []
        sql = SELECT_SQL
        params: list[Any] = [day]
        if factor_key:
            sql += " AND factor_key = %s"
            params.append(factor_key)
        sql += " ORDER BY factor_key"
        cur = conn.execute(sql, params)
        return [item for item in (_row_to_dict(r) for r in cur.fetchall()) if item]
    finally:
        if own:
            conn.close()
