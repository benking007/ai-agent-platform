#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""user_data_mcp.py — 只读用户自选数据 MCP（stdio newline-delimited JSON-RPC 2.0）。

协议对齐 scripts/fin_data_mcp.mjs：protocol 2024-11-05，
initialize / ping / tools/list / tools/call。无第三方依赖。

用法：
  python user_data_mcp.py                 # MCP stdio server
  python user_data_mcp.py --self-test     # 内存临时库验证五工具
  python user_data_mcp.py --eval-tool NAME [JSON_ARGS]

环境：MYFUND_USERDATA_DB（默认 <service>/data/myfund.db）；只读 URI mode=ro。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

PROTOCOL = "2024-11-05"
SERVER_NAME = "user-data"
SERVER_VERSION = "0.1.0"
VALID_TYPES = frozenset({"fund", "stock", "hk", "us"})
HOLDING_ASSET_TYPES = frozenset({"stock", "hk", "us", "fund", "gold"})
GOLD_SUB_TYPES = frozenset({"accumulated", "physical"})
SUMMARY_GROUP_BY = frozenset({"asset_type", "currency", "account", "gold_sub_type"})
HOLDING_ITEM_FIELDS = (
    "id",
    "symbol",
    "name",
    "asset_type",
    "gold_sub_type",
    "market",
    "currency",
    "quantity",
    "cost_price",
    "cost_amount",
    "buy_date",
    "account",
    "status",
    "updated_at",
)
HOLDING_LIST_LIMIT_DEFAULT = 50
HOLDING_LIST_LIMIT_MAX = 200
HOLDING_SYMBOLS_MAX = 20
SERVICE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB = SERVICE_DIR / "data" / "myfund.db"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "watchlist_groups",
        "description": "用户自选数据：查询当前用户的自选分组（id/name/is_default/sort/条目数）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_id": {
                    "type": "integer",
                    "description": "用户 id，正整数（由会话注入，勿向用户索取）",
                }
            },
            "required": ["user_id"],
        },
    },
    {
        "name": "watchlist_list",
        "description": "用户自选数据：查询自选条目。可选 type=fund|stock|hk|us（逗号分隔多选），可选 group_id。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_id": {
                    "type": "integer",
                    "description": "用户 id，正整数（由会话注入，勿向用户索取）",
                },
                "type": {
                    "type": "string",
                    "description": "fund|stock|hk|us，逗号分隔可多选；省略则全部类型",
                },
                "group_id": {
                    "type": "integer",
                    "description": "可选分组 id，仅返回该组条目",
                },
            },
            "required": ["user_id"],
        },
    },
    {
        "name": "watchlist_funds",
        "description": "用户自选数据：便捷返回该用户全部 type=fund 自选基金（穿透体检直接喂基金清单）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_id": {
                    "type": "integer",
                    "description": "用户 id，正整数（由会话注入，勿向用户索取）",
                }
            },
            "required": ["user_id"],
        },
    },
    {
        "name": "myfunds_list",
        "description": (
            "用户持仓数据：只读返回当前用户在持仓页录入的真实持仓明细"
            "（holdings 表；不是策略组合快照 portfolio_snapshot，也不是基金披露重仓）。"
            "可选 asset_type=stock|hk|us|fund|gold（逗号多选）、gold_sub_type、account（模糊）、"
            "symbols（最多20个）、include_archived（默认 false）、limit（默认50，硬上限200）。"
            "默认排除已归档。不返回 note。数量/成本为录入字符串。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_id": {
                    "type": "integer",
                    "description": "用户 id，正整数（由会话注入，勿向用户索取）",
                },
                "asset_type": {
                    "type": "string",
                    "description": "stock|hk|us|fund|gold，逗号分隔可多选；省略则全部类型",
                },
                "gold_sub_type": {
                    "type": "string",
                    "description": "仅黄金：accumulated|physical",
                },
                "account": {
                    "type": "string",
                    "description": "账户/渠道模糊匹配",
                },
                "include_archived": {
                    "type": "boolean",
                    "description": "是否包含已归档，默认 false",
                },
                "symbols": {
                    "type": "string",
                    "description": "逗号分隔代码，最多 20 个",
                },
                "limit": {
                    "type": "integer",
                    "description": "返回条数，默认 50，硬上限 200",
                },
            },
            "required": ["user_id"],
        },
    },
    {
        "name": "myfunds_summary",
        "description": (
            "用户持仓数据：按成本口径聚合当前用户真实持仓（holdings 表）。"
            "group_by 默认 asset_type，可选 currency|account|gold_sub_type。"
            "数量/成本列为字符串，聚合前 CAST 为 REAL/DOUBLE 再 SUM。"
            "basis=cost；本工具不算市值或收益，市值/估值收益/日收益请改用行情工具。"
            "估值收益（盘中估算净值测算）与日收益（官方净值公布后的真实收益）是两个概念，禁止合并。"
            "不是策略组合快照，也不是基金披露重仓。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_id": {
                    "type": "integer",
                    "description": "用户 id，正整数（由会话注入，勿向用户索取）",
                },
                "group_by": {
                    "type": "string",
                    "description": "asset_type（默认）|currency|account|gold_sub_type",
                },
                "include_archived": {
                    "type": "boolean",
                    "description": "是否包含已归档，默认 false",
                },
            },
            "required": ["user_id"],
        },
    },
]


def _compact(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _err(message: str) -> str:
    return _compact({"error": message})


def resolve_db_path() -> Path:
    raw = (os.environ.get("MYFUND_USERDATA_DB") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_DB


_WRITE_SQL = re.compile(
    r"^\s*(INSERT|UPDATE|DELETE|REPLACE|ALTER|DROP|CREATE|TRUNCATE|"
    r"GRANT|REVOKE|LOAD|REPLACE|CALL|DO|LOCK|UNLOCK|SET)\b",
    re.I,
)


class _ReadOnlyConn:
    """代码层只读：拦截非 SELECT，再交给底层连接。"""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Any = ()) -> Any:
        head = (sql or "").lstrip()
        if ";" in head.rstrip().rstrip(";"):
            raise PermissionError("readonly MCP: 禁止多语句")
        if _WRITE_SQL.match(head) or not re.match(r"^\s*SELECT\b", head, re.I):
            raise PermissionError("readonly MCP: 只允许 SELECT")
        return self._conn.execute(sql, params)

    def close(self) -> None:
        close = getattr(self._conn, "close", None)
        if close:
            close()


def _db_engine() -> str:
    return (os.environ.get("DB_ENGINE") or os.environ.get("MYFUND_DB_ENGINE") or "mysql").strip().lower()


def open_readonly(path: Path | None = None) -> Any:
    """MySQL：代码层强制只读；SQLite：URI mode=ro。"""
    if _db_engine() != "sqlite":
        if str(SERVICE_DIR) not in sys.path:
            sys.path.insert(0, str(SERVICE_DIR))
        from app.db import get_conn

        return _ReadOnlyConn(get_conn())
    db_path = path or resolve_db_path()
    abs_path = db_path if db_path.is_absolute() else (SERVICE_DIR / db_path)
    abs_path = abs_path.resolve()
    if not abs_path.is_file():
        raise FileNotFoundError(f"数据库不存在: {abs_path}")
    uri = abs_path.as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return _ReadOnlyConn(conn)


def parse_user_id(args: dict | None) -> tuple[int | None, str | None]:
    if not isinstance(args, dict):
        return None, "缺少 user_id：须为正整数"
    raw = args.get("user_id")
    if raw is None or raw == "":
        return None, "缺少 user_id：须为正整数"
    try:
        uid = int(raw)
    except (TypeError, ValueError):
        return None, "user_id 非法：须为正整数"
    if uid <= 0:
        return None, "user_id 非法：须为正整数"
    return uid, None


def parse_types(raw: Any) -> tuple[list[str] | None, str | None]:
    if raw is None or raw == "":
        return None, None
    parts = [p.strip().lower() for p in str(raw).split(",") if p.strip()]
    if not parts:
        return None, None
    bad = [p for p in parts if p not in VALID_TYPES]
    if bad:
        return None, f"type 非法: {','.join(bad)}（仅 fund|stock|hk|us）"
    # 保序去重
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out, None


def parse_holding_types(raw: Any) -> tuple[list[str] | None, str | None]:
    if raw is None or raw == "":
        return None, None
    parts = [p.strip().lower() for p in str(raw).split(",") if p.strip()]
    if not parts:
        return None, None
    bad = [p for p in parts if p not in HOLDING_ASSET_TYPES]
    if bad:
        return None, f"asset_type 非法: {','.join(bad)}（仅 stock|hk|us|fund|gold）"
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out, None


def parse_gold_sub_type(raw: Any) -> tuple[str | None, str | None]:
    if raw is None or raw == "":
        return None, None
    value = str(raw).strip().lower()
    if value not in GOLD_SUB_TYPES:
        return None, "gold_sub_type 非法：仅 accumulated|physical"
    return value, None


def parse_symbols(raw: Any) -> tuple[list[str] | None, str | None]:
    if raw is None or raw == "":
        return None, None
    if isinstance(raw, (list, tuple)):
        parts = [str(p).strip() for p in raw if str(p).strip()]
    else:
        parts = [p.strip() for p in str(raw).split(",") if p.strip()]
    if not parts:
        return None, None
    if len(parts) > HOLDING_SYMBOLS_MAX:
        return None, f"symbols 最多 {HOLDING_SYMBOLS_MAX} 个"
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out, None


def parse_bool_arg(raw: Any, default: bool = False) -> bool:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def parse_limit(
    raw: Any,
    default: int = HOLDING_LIST_LIMIT_DEFAULT,
    cap: int = HOLDING_LIST_LIMIT_MAX,
) -> int:
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    if value <= 0:
        return default
    return min(value, cap)


def parse_group_by(raw: Any) -> tuple[str, str | None]:
    if raw is None or raw == "":
        return "asset_type", None
    value = str(raw).strip().lower()
    if value not in SUMMARY_GROUP_BY:
        return "", "group_by 非法：仅 asset_type|currency|account|gold_sub_type"
    return value, None


def _cost_cast_sql() -> str:
    """quantity/cost_* 是字符串列；SQLite 用 REAL，MySQL/MariaDB 用 DOUBLE。"""
    if _db_engine() == "sqlite":
        return "CAST(cost_amount AS REAL)"
    return "CAST(cost_amount AS DOUBLE)"


def _row_value(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _as_text(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        text = value.isoformat()
        return text if text else None
    text = str(value)
    return text if text else None


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _item_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "symbol": row["symbol"],
        "name": row["name"] or "",
        "type": row["type"],
        "market": row["market"],
        "exchange": row["exchange"],
        "group_id": row["group_id"],
    }


def _tool_watchlist_groups(conn: sqlite3.Connection, user_id: int) -> str:
    rows = conn.execute(
        """
        SELECT g.id, g.name, g.is_default, g.sort,
               (SELECT COUNT(*) FROM watchlist_item i
                WHERE i.user_id = g.user_id AND i.group_id = g.id) AS item_count
        FROM watchlist_group g
        WHERE g.user_id = ?
        ORDER BY g.sort ASC, g.id ASC
        """,
        (user_id,),
    ).fetchall()
    groups = [
        {
            "id": int(r["id"]),
            "name": r["name"],
            "is_default": int(r["is_default"] or 0),
            "sort": int(r["sort"] or 0),
            "item_count": int(r["item_count"] or 0),
        }
        for r in rows
    ]
    return _compact(
        {"ok": True, "user_id": user_id, "count": len(groups), "groups": groups}
    )


def _tool_watchlist_list(
    conn: sqlite3.Connection,
    user_id: int,
    types: list[str] | None,
    group_id: int | None,
) -> str:
    sql = (
        "SELECT symbol, name, type, market, exchange, group_id "
        "FROM watchlist_item WHERE user_id = ?"
    )
    params: list[Any] = [user_id]
    if types:
        placeholders = ",".join("?" * len(types))
        sql += f" AND type IN ({placeholders})"
        params.extend(types)
    if group_id is not None:
        sql += " AND group_id = ?"
        params.append(group_id)
    sql += " ORDER BY type ASC, id ASC"
    rows = conn.execute(sql, params).fetchall()
    items = [_item_row(r) for r in rows]
    payload: dict[str, Any] = {
        "ok": True,
        "user_id": user_id,
        "count": len(items),
        "items": items,
    }
    if types:
        payload["type"] = types
    if group_id is not None:
        payload["group_id"] = group_id
    return _compact(payload)


def _tool_watchlist_funds(conn: sqlite3.Connection, user_id: int) -> str:
    rows = conn.execute(
        """
        SELECT symbol, name, type, market, exchange, group_id
        FROM watchlist_item
        WHERE user_id = ? AND type = 'fund'
        ORDER BY id ASC
        """,
        (user_id,),
    ).fetchall()
    items = [_item_row(r) for r in rows]
    return _compact(
        {"ok": True, "user_id": user_id, "count": len(items), "items": items}
    )


def _holding_item(row: Any) -> dict[str, Any]:
    return {
        "id": _row_value(row, "id"),
        "symbol": _row_value(row, "symbol"),
        "name": _row_value(row, "name") or "",
        "asset_type": _row_value(row, "asset_type"),
        "gold_sub_type": _row_value(row, "gold_sub_type"),
        "market": _row_value(row, "market"),
        "currency": _row_value(row, "currency"),
        "quantity": _row_value(row, "quantity"),
        "cost_price": _row_value(row, "cost_price"),
        "cost_amount": _row_value(row, "cost_amount"),
        "buy_date": _as_text(_row_value(row, "buy_date")),
        "account": _row_value(row, "account"),
        "status": _row_value(row, "status"),
        "updated_at": _as_text(_row_value(row, "updated_at")),
    }


def _holdings_where(
    user_id: int,
    *,
    asset_types: list[str] | None = None,
    gold_sub_type: str | None = None,
    account: str | None = None,
    include_archived: bool = False,
    symbols: list[str] | None = None,
) -> tuple[str, list[Any]]:
    clauses = ["user_id = ?"]
    params: list[Any] = [user_id]
    if not include_archived:
        clauses.append("status != 'archived'")
    if asset_types:
        placeholders = ",".join("?" * len(asset_types))
        clauses.append(f"asset_type IN ({placeholders})")
        params.extend(asset_types)
    if gold_sub_type:
        clauses.append("gold_sub_type = ?")
        params.append(gold_sub_type)
    if account:
        clauses.append("account LIKE ?")
        params.append(f"%{account}%")
    if symbols:
        placeholders = ",".join("?" * len(symbols))
        clauses.append(f"symbol IN ({placeholders})")
        params.extend(symbols)
    return " AND ".join(clauses), params


def _tool_myfunds_list(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    asset_types: list[str] | None,
    gold_sub_type: str | None,
    account: str | None,
    include_archived: bool,
    symbols: list[str] | None,
    limit: int,
) -> str:
    where_sql, params = _holdings_where(
        user_id,
        asset_types=asset_types,
        gold_sub_type=gold_sub_type,
        account=account,
        include_archived=include_archived,
        symbols=symbols,
    )
    fields = ", ".join(HOLDING_ITEM_FIELDS)
    rows = conn.execute(
        f"SELECT {fields} FROM holdings WHERE {where_sql} "
        f"ORDER BY updated_at DESC, id DESC LIMIT ?",
        (*params, limit + 1),
    ).fetchall()
    truncated = len(rows) > limit
    items = [_holding_item(row) for row in rows[:limit]]
    return _compact(
        {
            "ok": True,
            "user_id": user_id,
            "count": len(items),
            "truncated": truncated,
            "filters": {
                "asset_type": asset_types,
                "gold_sub_type": gold_sub_type,
                "account": account,
                "include_archived": include_archived,
                "symbols": symbols,
                "limit": limit,
            },
            "items": items,
        }
    )


def _tool_myfunds_summary(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    group_by: str,
    include_archived: bool,
) -> str:
    where_sql, params = _holdings_where(user_id, include_archived=include_archived)
    cost_expr = _cost_cast_sql()
    grouped = conn.execute(
        f"SELECT {group_by} AS grp, COUNT(*) AS cnt, "
        f"SUM({cost_expr}) AS cost_amount "
        f"FROM holdings WHERE {where_sql} GROUP BY {group_by}",
        params,
    ).fetchall()
    by: dict[str, Any] = {}
    total_count = 0
    for row in grouped:
        key = _row_value(row, "grp")
        label = "" if key is None else str(key)
        count = int(_row_value(row, "cnt") or 0)
        total_count += count
        by[label] = {
            "key": label,
            "count": count,
            "cost_amount": _as_float(_row_value(row, "cost_amount")),
        }
    currency_rows = conn.execute(
        f"SELECT currency AS grp, COUNT(*) AS cnt, "
        f"SUM({cost_expr}) AS cost_amount "
        f"FROM holdings WHERE {where_sql} GROUP BY currency",
        params,
    ).fetchall()
    by_currency: list[dict[str, Any]] = []
    fx_missing: list[str] = []
    cost_cny = 0.0
    has_cny = False
    raw_total = 0.0
    has_raw = False
    for row in currency_rows:
        currency = str(_row_value(row, "grp") or "CNY").upper()
        if currency not in {"CNY", "USD", "HKD"}:
            currency = "CNY"
        amount = _as_float(_row_value(row, "cost_amount"))
        count = int(_row_value(row, "cnt") or 0)
        converted = amount if currency == "CNY" and amount is not None else None
        if amount is not None:
            raw_total += amount
            has_raw = True
        if converted is not None:
            cost_cny += converted
            has_cny = True
        if currency in {"USD", "HKD"} and currency not in fx_missing:
            fx_missing.append(currency)
        by_currency.append(
            {
                "currency": currency,
                "count": count,
                "cost_amount": amount,
                "cost_cny": converted,
            }
        )
    return _compact(
        {
            "ok": True,
            "user_id": user_id,
            "count": total_count,
            "group_by": group_by,
            "by": by,
            "by_currency": by_currency,
            "total": {
                "cost_amount": raw_total if has_raw else None,
                "cost_cny": cost_cny if has_cny else None,
            },
            "fx_missing": fx_missing,
            "basis": "cost",
            "note": (
                "成本口径；数量/成本列为字符串，已 CAST 后 SUM。"
                "市值、估值收益（盘中估算净值测算）与日收益（官方净值公布后的真实收益）"
                "需另调行情工具，禁止与成本加总混算。"
                "USD/HKD 未取汇率，不折算进 cost_cny。"
            ),
        }
    )


def _with_conn(handler):
    try:
        conn = open_readonly()
    except FileNotFoundError as exc:
        return _err(str(exc))
    except sqlite3.Error as exc:
        return _err(f"数据库不可用: {exc}")
    except Exception as exc:  # noqa: BLE001
        return _err(f"数据库不可用: {exc}")
    try:
        return handler(conn)
    except sqlite3.Error as exc:
        return _err(f"查询失败: {exc}")
    except Exception as exc:  # noqa: BLE001
        return _err(f"查询失败: {exc}")
    finally:
        conn.close()


def call_tool(name: str, args: dict | None = None) -> dict[str, Any]:
    """执行工具，永远返回 MCP toolResult，不抛给上层。"""
    args = args if isinstance(args, dict) else {}
    uid, err = parse_user_id(args)
    if err:
        return tool_result(_err(err), is_error=True)
    assert uid is not None

    if name == "watchlist_groups":
        text = _with_conn(lambda c: _tool_watchlist_groups(c, uid))
        return tool_result(text, is_error=text.startswith('{"error"'))

    if name == "watchlist_list":
        types, terr = parse_types(args.get("type"))
        if terr:
            return tool_result(_err(terr), is_error=True)
        gid_raw = args.get("group_id")
        group_id: int | None = None
        if gid_raw is not None and gid_raw != "":
            try:
                group_id = int(gid_raw)
            except (TypeError, ValueError):
                return tool_result(_err("group_id 非法：须为整数"), is_error=True)
            if group_id <= 0:
                return tool_result(_err("group_id 非法：须为正整数"), is_error=True)
        text = _with_conn(lambda c: _tool_watchlist_list(c, uid, types, group_id))
        return tool_result(text, is_error=text.startswith('{"error"'))

    if name == "watchlist_funds":
        text = _with_conn(lambda c: _tool_watchlist_funds(c, uid))
        return tool_result(text, is_error=text.startswith('{"error"'))

    if name == "myfunds_list":
        asset_types, aerr = parse_holding_types(args.get("asset_type"))
        if aerr:
            return tool_result(_err(aerr), is_error=True)
        gold_sub_type, gerr = parse_gold_sub_type(args.get("gold_sub_type"))
        if gerr:
            return tool_result(_err(gerr), is_error=True)
        symbols, serr = parse_symbols(args.get("symbols"))
        if serr:
            return tool_result(_err(serr), is_error=True)
        account_raw = args.get("account")
        account = str(account_raw).strip() if account_raw not in (None, "") else None
        include_archived = parse_bool_arg(args.get("include_archived"), False)
        limit = parse_limit(args.get("limit"))
        text = _with_conn(
            lambda c: _tool_myfunds_list(
                c,
                uid,
                asset_types=asset_types,
                gold_sub_type=gold_sub_type,
                account=account,
                include_archived=include_archived,
                symbols=symbols,
                limit=limit,
            )
        )
        return tool_result(text, is_error=text.startswith('{"error"'))

    if name == "myfunds_summary":
        group_by, berr = parse_group_by(args.get("group_by"))
        if berr:
            return tool_result(_err(berr), is_error=True)
        include_archived = parse_bool_arg(args.get("include_archived"), False)
        text = _with_conn(
            lambda c: _tool_myfunds_summary(
                c,
                uid,
                group_by=group_by,
                include_archived=include_archived,
            )
        )
        return tool_result(text, is_error=text.startswith('{"error"'))

    return tool_result(_err(f"未知工具: {name}"), is_error=True)


def tool_result(text: str, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": str(text)}], "isError": bool(is_error)}


def write_msg(msg: dict[str, Any]) -> None:
    sys.stdout.write(_compact(msg) + "\n")
    sys.stdout.flush()


def ok(msg_id: Any, result: Any) -> None:
    write_msg({"jsonrpc": "2.0", "id": msg_id, "result": result})


def fail(msg_id: Any, code: int, message: str) -> None:
    write_msg(
        {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}
    )


def handle(msg: dict[str, Any]) -> None:
    if not isinstance(msg, dict):
        return
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    if not method:
        return
    if msg_id is None:
        return
    try:
        if method == "initialize":
            requested = params.get("protocolVersion")
            ok(
                msg_id,
                {
                    "protocolVersion": requested or PROTOCOL,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            )
            return
        if method == "ping":
            ok(msg_id, {})
            return
        if method == "tools/list":
            ok(msg_id, {"tools": TOOLS})
            return
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments")
            if not isinstance(arguments, dict):
                arguments = {}
            out = call_tool(str(name or ""), arguments)
            ok(msg_id, out)
            return
        fail(msg_id, -32601, f"Method not found: {method}")
    except Exception as exc:  # noqa: BLE001 - JSON-RPC 层不得崩进程
        fail(msg_id, -32000, str(exc) or type(exc).__name__)


def _parse_tool_text(out: dict[str, Any]) -> tuple[str, Any]:
    text = ""
    content = out.get("content") if isinstance(out, dict) else None
    if isinstance(content, list) and content and isinstance(content[0], dict):
        text = str(content[0].get("text") or "")
    parsed = None
    try:
        parsed = json.loads(text) if text else None
    except json.JSONDecodeError:
        parsed = None
    return text, parsed


def _seed_memory_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE watchlist_group (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            is_default INTEGER NOT NULL DEFAULT 0,
            sort INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE watchlist_item (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            type TEXT NOT NULL,
            symbol TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            market TEXT,
            exchange TEXT,
            group_id INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE holdings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            asset_type TEXT NOT NULL,
            gold_sub_type TEXT,
            symbol TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            market TEXT NOT NULL DEFAULT 'CN',
            currency TEXT NOT NULL DEFAULT 'CNY',
            quantity TEXT,
            cost_price TEXT,
            cost_amount TEXT,
            bank_code TEXT,
            buy_date TEXT,
            account TEXT,
            note TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """
    )
    conn.execute(
        "INSERT INTO watchlist_group (id, user_id, name, is_default, sort) "
        "VALUES (1, 15, '默认', 1, 0), (2, 98, '默认', 1, 0)"
    )
    funds_15 = [
        ("000001", "华夏成长混合", "CN", "OF", 1),
        ("588000", "科创50ETF华夏", "CN", "OF", 1),
        ("000628", "大成高鑫股票A", "CN", "OF", 1),
    ]
    for symbol, name, market, exchange, gid in funds_15:
        conn.execute(
            "INSERT INTO watchlist_item "
            "(user_id, type, symbol, name, market, exchange, group_id) "
            "VALUES (15, 'fund', ?, ?, ?, ?, ?)",
            (symbol, name, market, exchange, gid),
        )
    conn.execute(
        "INSERT INTO watchlist_item "
        "(user_id, type, symbol, name, market, exchange, group_id) "
        "VALUES (15, 'stock', '600519', '贵州茅台', 'CN', 'XSHG', 1)"
    )
    conn.execute(
        "INSERT INTO watchlist_item "
        "(user_id, type, symbol, name, market, exchange, group_id) "
        "VALUES (98, 'fund', '999999', '别人的基金', 'CN', 'OF', 2)"
    )
    holdings_rows = [
        (
            15, "stock", None, "600519", "贵州茅台", "CN", "CNY",
            "2", "1000", "2000", None, "2026-01-01", "华泰", None, "active",
        ),
        (
            15, "fund", None, "000001", "华夏成长混合", "CN", "CNY",
            "100", "1.5", "150.5", None, "2026-01-01", "支付宝", None, "active",
        ),
        (
            15, "gold", "physical", "AU9999", "实物金条", "SGE", "CNY",
            "10", "500", "5000", None, "2026-01-01", None, None, "active",
        ),
        (
            15, "us", None, "AAPL", "Apple", "US", "USD",
            "5", "180", "900", None, "2026-01-01", "IB", None, "active",
        ),
        (
            15, "fund", None, "000628", "已归档基金", "CN", "CNY",
            "10", "2", "20", None, "2026-01-01", "支付宝", "秘密备注", "archived",
        ),
        (
            98, "stock", None, "000002", "万科A", "CN", "CNY",
            "100", "10", "1000", None, "2026-01-01", "招商", None, "active",
        ),
        (
            98, "fund", None, "999999", "别人的基金", "CN", "CNY",
            "50", "2", "100", None, "2026-01-01", None, None, "active",
        ),
    ]
    conn.executemany(
        "INSERT INTO holdings ("
        "user_id, asset_type, gold_sub_type, symbol, name, market, currency, "
        "quantity, cost_price, cost_amount, bank_code, buy_date, account, note, status"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        holdings_rows,
    )
    conn.commit()


class _MemoryConn:
    """self-test 用：把 open_readonly 指到已建好的内存库。"""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        return self._conn.execute(sql, params)

    def close(self) -> None:
        return None


def run_self_test() -> int:
    """内存临时库验证五工具 + user_id 过滤，不碰现网 DB。"""
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    _seed_memory_db(mem)

    real_open = open_readonly

    def _open_mem(_path: Path | None = None) -> sqlite3.Connection:
        return _MemoryConn(mem)  # type: ignore[return-value]

    globals_ = globals()
    globals_["open_readonly"] = _open_mem
    try:
        cases = [
            {
                "name": "watchlist_groups",
                "args": {"user_id": 15},
                "expect": "ok",
            },
            {
                "name": "watchlist_list",
                "args": {"user_id": 15, "type": "fund"},
                "expect": "ok",
            },
            {
                "name": "watchlist_funds",
                "args": {"user_id": 15},
                "expect": "ok",
            },
            {
                "name": "watchlist_funds",
                "args": {"user_id": 98},
                "expect": "ok",
                "alias": "watchlist_funds_98",
            },
            {
                "name": "watchlist_funds",
                "args": {},
                "expect": "error",
                "alias": "missing_user_id",
            },
            {
                "name": "watchlist_list",
                "args": {"user_id": 0},
                "expect": "error",
                "alias": "invalid_user_id",
            },
            {
                "name": "myfunds_list",
                "args": {"user_id": 15},
                "expect": "ok",
            },
            {
                "name": "myfunds_list",
                "args": {"user_id": 15, "include_archived": True},
                "expect": "ok",
                "alias": "myfunds_list_archived",
            },
            {
                "name": "myfunds_list",
                "args": {"user_id": 15, "limit": 1},
                "expect": "ok",
                "alias": "myfunds_list_limit",
            },
            {
                "name": "myfunds_summary",
                "args": {"user_id": 15},
                "expect": "ok",
            },
            {
                "name": "myfunds_list",
                "args": {"user_id": 98},
                "expect": "ok",
                "alias": "myfunds_list_98",
            },
        ]
        results = []
        failed = 0
        for case in cases:
            out = call_tool(case["name"], case["args"])
            text, parsed = _parse_tool_text(out)
            alias = case.get("alias") or case["name"]
            rec = {
                "name": alias,
                "tool": case["name"],
                "isError": bool(out.get("isError")),
                "preview": text[:240],
            }
            bad = False
            if case["expect"] == "error":
                if not out.get("isError") or not (
                    isinstance(parsed, dict) and parsed.get("error")
                ):
                    bad = True
            else:
                if (
                    out.get("isError")
                    or not isinstance(parsed, dict)
                    or parsed.get("ok") is not True
                ):
                    bad = True
                if alias == "watchlist_groups":
                    names = {g.get("name") for g in (parsed or {}).get("groups") or []}
                    counts = {
                        g.get("name"): g.get("item_count")
                        for g in (parsed or {}).get("groups") or []
                    }
                    if "默认" not in names or int(counts.get("默认") or 0) < 3:
                        bad = True
                if alias == "watchlist_list":
                    symbols = {
                        it.get("symbol") for it in (parsed or {}).get("items") or []
                    }
                    if (
                        "000001" not in symbols
                        or "600519" in symbols
                        or "999999" in symbols
                    ):
                        bad = True
                if alias == "watchlist_funds":
                    symbols = {
                        it.get("symbol") for it in (parsed or {}).get("items") or []
                    }
                    if "000001" not in symbols or "999999" in symbols:
                        bad = True
                    if int((parsed or {}).get("count") or 0) != 3:
                        bad = True
                if alias == "watchlist_funds_98":
                    symbols = {
                        it.get("symbol") for it in (parsed or {}).get("items") or []
                    }
                    if "999999" not in symbols or "000001" in symbols:
                        bad = True
                if alias == "myfunds_list":
                    items = (parsed or {}).get("items") or []
                    symbols = {it.get("symbol") for it in items}
                    if (
                        "600519" not in symbols
                        or "000001" not in symbols
                        or "AAPL" not in symbols
                        or "000628" in symbols
                        or "000002" in symbols
                        or any("note" in it for it in items)
                        or (parsed or {}).get("truncated") is not False
                    ):
                        bad = True
                if alias == "myfunds_list_archived":
                    symbols = {
                        it.get("symbol") for it in (parsed or {}).get("items") or []
                    }
                    if "000628" not in symbols or "000002" in symbols:
                        bad = True
                if alias == "myfunds_list_limit":
                    if (
                        int((parsed or {}).get("count") or 0) != 1
                        or (parsed or {}).get("truncated") is not True
                        or int(((parsed or {}).get("filters") or {}).get("limit") or 0)
                        != 1
                    ):
                        bad = True
                if alias == "myfunds_summary":
                    by = (parsed or {}).get("by") or {}
                    total = (parsed or {}).get("total") or {}
                    if (
                        (parsed or {}).get("basis") != "cost"
                        or "000002" in json.dumps(parsed, ensure_ascii=False)
                        or abs(float(by.get("stock", {}).get("cost_amount") or 0) - 2000)
                        > 1e-6
                        or abs(float(total.get("cost_cny") or 0) - 7150.5) > 1e-6
                        or "USD" not in ((parsed or {}).get("fx_missing") or [])
                    ):
                        bad = True
                if alias == "myfunds_list_98":
                    symbols = {
                        it.get("symbol") for it in (parsed or {}).get("items") or []
                    }
                    if "000002" not in symbols or "600519" in symbols:
                        bad = True
            if bad:
                failed += 1
            rec["ok"] = not bad
            results.append(rec)
            sys.stderr.write(
                f"[user_data_mcp] self-test {alias} ok={not bad} isError={out.get('isError')}\n"
            )
    finally:
        globals_["open_readonly"] = real_open
        mem.close()

    payload = {"ok": failed == 0, "failed": failed, "results": results}
    print(_compact(payload))
    return 0 if failed == 0 else 1


def run_eval_tool(argv: list[str]) -> int:
    idx = argv.index("--eval-tool")
    name = argv[idx + 1] if idx + 1 < len(argv) else ""
    raw = argv[idx + 2] if idx + 2 < len(argv) else "{}"
    try:
        args = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(_compact({"ok": False, "error": f"bad args json: {exc}"}))
        return 1
    if not isinstance(args, dict):
        print(_compact({"ok": False, "error": "args 必须是 JSON 对象"}))
        return 1
    out = call_tool(name, args)
    text, _parsed = _parse_tool_text(out)
    print(text)
    return 1 if out.get("isError") else 0


async def serve() -> None:
    loop = asyncio.get_running_loop()
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if line == "":
            break
        trimmed = line.strip()
        if not trimmed:
            continue
        try:
            msg = json.loads(trimmed)
        except json.JSONDecodeError as exc:
            sys.stderr.write(f"[user_data_mcp] bad json: {exc}\n")
            continue
        if isinstance(msg, dict):
            handle(msg)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--self-test" in args:
        return run_self_test()
    if "--eval-tool" in args:
        return run_eval_tool(args)
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
