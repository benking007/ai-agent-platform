#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B1：阻止生产（或非显式开发环境）重建空的 market_* 壳。

产品事实源是 ``market_daily_kline`` / ``market_daily_basic`` / ``market_adj_factor``。
``CREATE TABLE IF NOT EXISTS`` 在表已有数据时是空操作，允许继续。
下面这些会 fail-loud：

- ``DROP TABLE`` 这些主表
- 在非显式 dev/test 里 ``CREATE`` 一张还不存在、或已经是空表的 market_* 壳

放行：``FIN_DATA_ENV`` 为 ``dev`` / ``test`` / ``ci``，或
``FIN_DATA_ALLOW_MARKET_SHELL_RECREATE=1``，或正在跑 pytest。
SQLite 回退本身不算放行；指向生产 MySQL 的脚本必须显式允许。
"""

from __future__ import annotations

import os
import re
from typing import Any, Iterable, Mapping, Optional

ALLOW_RECREATE_ENV = "FIN_DATA_ALLOW_MARKET_SHELL_RECREATE"
DEV_ENV_NAME = "FIN_DATA_ENV"
EXPLICIT_DEV_VALUES = frozenset({"dev", "test", "ci"})
MARKET_SHELL_TABLES = frozenset(
    {
        "market_daily_kline",
        "market_daily_basic",
        "market_adj_factor",
    }
)

_DROP_RE = re.compile(
    r"\bDROP\s+TABLE\b(?:\s+IF\s+EXISTS)?\s+`?("
    r"market_daily_kline|market_daily_basic|market_adj_factor"
    r")`?",
    re.IGNORECASE,
)
_CREATE_RE = re.compile(
    r"\bCREATE\s+TABLE\b(?:\s+IF\s+NOT\s+EXISTS)?\s+`?("
    r"market_daily_kline|market_daily_basic|market_adj_factor"
    r")`?",
    re.IGNORECASE,
)


class MarketShellRecreateError(RuntimeError):
    """生产或非显式开发环境拒绝破坏性重建 market_*。"""


def is_explicit_dev(environ: Optional[Mapping[str, str]] = None) -> bool:
    env = environ or os.environ
    if str(env.get(DEV_ENV_NAME) or "").strip().lower() in EXPLICIT_DEV_VALUES:
        return True
    if env.get("PYTEST_CURRENT_TEST"):
        return True
    return False


def is_recreate_allowed(environ: Optional[Mapping[str, str]] = None) -> bool:
    env = environ or os.environ
    if str(env.get(ALLOW_RECREATE_ENV) or "").strip() == "1":
        return True
    return is_explicit_dev(env)


def market_shell_drops(sql: str) -> list[str]:
    return [match.group(1).lower() for match in _DROP_RE.finditer(sql or "")]


def market_shell_creates(sql: str) -> list[str]:
    return [match.group(1).lower() for match in _CREATE_RE.finditer(sql or "")]


def _executor(conn_or_cur: Any) -> Any:
    if hasattr(conn_or_cur, "execute") and hasattr(conn_or_cur, "fetchone"):
        return conn_or_cur
    if hasattr(conn_or_cur, "cursor"):
        return conn_or_cur.cursor()
    if hasattr(conn_or_cur, "execute"):
        return conn_or_cur
    raise TypeError("conn_or_cur must provide execute() or cursor()")


def table_row_count(conn_or_cur: Any, table: str) -> Optional[int]:
    """表不存在返回 None；空表返回 0。表名必须在白名单里。"""
    if table not in MARKET_SHELL_TABLES:
        raise ValueError(f"not a market shell table: {table}")
    cur = _executor(conn_or_cur)
    try:
        cur.execute(f"SELECT COUNT(*) AS c FROM `{table}`")
        row = cur.fetchone()
    except Exception:
        return None
    if row is None:
        return 0
    if isinstance(row, dict) or hasattr(row, "keys"):
        try:
            return int(row["c"])
        except (KeyError, IndexError, TypeError):
            return int(list(row)[0])
    return int(row[0])


def _refuse(detail: str, path: str = "") -> None:
    suffix = f" path={path}" if path else ""
    raise MarketShellRecreateError(
        "拒绝在非显式开发环境对 market_* 做破坏性重建。"
        f"{detail} 需要 {DEV_ENV_NAME}=dev|test|ci 或 {ALLOW_RECREATE_ENV}=1。"
        f"{suffix}"
    )


def guard_market_shell_ddl(
    sql: str,
    *,
    conn: Any = None,
    environ: Optional[Mapping[str, str]] = None,
    path: str = "",
) -> None:
    """扫描 SQL。DROP 一律拒绝；CREATE 只允许盖在已有数据的表上。"""
    drops = market_shell_drops(sql)
    creates = market_shell_creates(sql)
    if not drops and not creates:
        return
    if is_recreate_allowed(environ):
        return
    if drops:
        _refuse(f"检测到 DROP TABLE {drops}。", path)
    missing_or_empty: list[tuple[str, Optional[int]]] = []
    if conn is None:
        _refuse(f"检测到 CREATE TABLE {creates} 且无法核对现有行数。", path)
    seen: set[str] = set()
    for table in creates:
        if table in seen:
            continue
        seen.add(table)
        count = table_row_count(conn, table)
        if count is None or count <= 0:
            missing_or_empty.append((table, count))
    if missing_or_empty:
        _refuse(
            f"CREATE 会生成空壳 {missing_or_empty}。"
            "已有数据的 CREATE TABLE IF NOT EXISTS 可以继续。",
            path,
        )


def guard_market_shell_recreate(
    *,
    reason: str,
    environ: Optional[Mapping[str, str]] = None,
    tables: Optional[Iterable[str]] = None,
) -> None:
    """脚本入口在动手前调用。没有显式放行就失败。"""
    if is_recreate_allowed(environ):
        return
    names = list(tables or MARKET_SHELL_TABLES)
    _refuse(f"reason={reason} tables={names}。")
