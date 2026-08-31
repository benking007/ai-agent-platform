#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""user_data_mcp.py — 只读用户自选数据 MCP（stdio newline-delimited JSON-RPC 2.0）。

协议对齐 scripts/fin_data_mcp.mjs：protocol 2024-11-05，
initialize / ping / tools/list / tools/call。无第三方依赖。

用法：
  python user_data_mcp.py                 # MCP stdio server
  python user_data_mcp.py --self-test     # 内存临时库验证三工具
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
    """内存临时库验证三工具 + user_id 过滤，不碰现网 DB。"""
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
