# -*- coding: utf-8 -*-
"""bot↔bot 投递：agent 名录 + 消息 to/from 落库。

名录每个 peer bot 一行 ``peer_bot:{bot_id}``。出站字段沿用 status / selected / open_url：
- ``status=sent`` + ``selected=true``：本轮正在投递给对方
- ``status=failed``：只保留 ``to``，不写假 ``from``
- ``open_url``：mybot-web 真实对话页 ``{MYBOT_WEB_PUBLIC_ORIGIN}/{bot_id}``
  （默认 ``https://invstbot.com/{id}``），作为目录 fallback，不作为点击目标。

pill 点击走站内只读对话流（``GET /api/mybots/{bot_id}/deliveries/{call_id}/thread``）。
历史上写给平台专家（``myfund_expert``）的行不再出站。
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import urlparse

from .db import _is_mysql_conn, get_conn, table_columns

logger = logging.getLogger(__name__)

AGENT_KIND_PEER_BOT = "peer_bot"
DEFAULT_PEER_BOT_OPEN_ORIGIN = "https://invstbot.com"
DEFAULT_PEER_AGENT_NAME = "助手"
DIRECTIONS = ("to", "from")
FAILED_ENVELOPE_STATUSES = {
    "failed",
    "timeout",
    "insufficient_points",
    "cancelled",
}
IN_FLIGHT_STATUSES = {"running", "queued"}
STATUS_IN_PROGRESS = "in_progress"
STATUS_FAILED = "failed"
STATUS_SENT = "sent"
STATUS_RECEIVED = "received"
_PEER_KIND_PREFIX = f"{AGENT_KIND_PEER_BOT}:"

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS mybot_agent (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL UNIQUE,
    display_name    TEXT NOT NULL,
    icon_url        TEXT,
    open_url        TEXT NOT NULL,
    enabled         INTEGER NOT NULL DEFAULT 1,
    owner_user_id   INTEGER,
    ref_bot_id      INTEGER,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS mybot_message_delivery (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id      INTEGER NOT NULL,
    direction       TEXT NOT NULL,
    agent_id        INTEGER NOT NULL,
    expert_call_id  TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'sent',
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (expert_call_id, direction)
);
CREATE INDEX IF NOT EXISTS idx_mybot_delivery_message
    ON mybot_message_delivery(message_id);
"""

_MYSQL_AGENT_DDL = (
    "CREATE TABLE IF NOT EXISTS mybot_agent ("
    "id BIGINT NOT NULL AUTO_INCREMENT, "
    "kind VARCHAR(32) NOT NULL, "
    "display_name VARCHAR(64) NOT NULL, "
    "icon_url VARCHAR(512) NULL, "
    "open_url VARCHAR(512) NOT NULL, "
    "enabled TINYINT(1) NOT NULL DEFAULT 1, "
    "owner_user_id BIGINT NULL, "
    "ref_bot_id BIGINT NULL, "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, "
    "PRIMARY KEY (id), "
    "UNIQUE KEY uq_mybot_agent_kind (kind)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)

_MYSQL_DELIVERY_DDL = (
    "CREATE TABLE IF NOT EXISTS mybot_message_delivery ("
    "id BIGINT NOT NULL AUTO_INCREMENT, "
    "message_id BIGINT NOT NULL, "
    "direction VARCHAR(8) NOT NULL, "
    "agent_id BIGINT NOT NULL, "
    "expert_call_id VARCHAR(64) NOT NULL, "
    "status VARCHAR(32) NOT NULL DEFAULT 'sent', "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "PRIMARY KEY (id), "
    "UNIQUE KEY uq_mybot_delivery_call_dir (expert_call_id, direction), "
    "KEY idx_mybot_delivery_message (message_id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)


def _optional_int(value) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def is_peer_bot_kind(kind: str | None) -> bool:
    value = str(kind or "").strip()
    return value == AGENT_KIND_PEER_BOT or value.startswith(_PEER_KIND_PREFIX)


def public_agent_kind(kind: str | None) -> str:
    """API 出站 kind：peer 行统一成 ``peer_bot``。"""

    if is_peer_bot_kind(kind):
        return AGENT_KIND_PEER_BOT
    return str(kind or "").strip()


def peer_agent_kind(bot_id: int) -> str:
    """名录唯一键。``kind`` 列仍 UNIQUE，所以每个 peer bot 一行 ``peer_bot:{id}``。"""

    return f"{_PEER_KIND_PREFIX}{int(bot_id)}"


def peer_bot_open_origin() -> str:
    """mybot-web 对外 origin；peer pill 只链到该站 ``/:id``，不发明工作台。"""

    raw = ""
    try:
        from . import config

        raw = str(getattr(config, "MYBOT_WEB_PUBLIC_ORIGIN", "") or "").strip()
    except Exception:  # noqa: BLE001 - 配置缺失时退回 env / 默认
        raw = ""
    if not raw:
        raw = (os.getenv("MYBOT_WEB_PUBLIC_ORIGIN") or "").strip()
    raw = raw.rstrip("/")
    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        return DEFAULT_PEER_BOT_OPEN_ORIGIN
    return raw


def peer_bot_open_url(bot_id: int) -> str:
    return f"{peer_bot_open_origin()}/{int(bot_id)}"


def ensure_mybot_delivery_schema(conn=None) -> None:
    """幂等建表。"""

    def apply(owned) -> None:
        if not table_columns(owned, "mybot_agent"):
            try:
                if _is_mysql_conn(owned):
                    owned.execute(_MYSQL_AGENT_DDL)
                else:
                    owned.executescript(_SQLITE_DDL)
            except Exception as exc:  # noqa: BLE001 - 缺表则跳过投递
                logger.warning("mybot_agent table unavailable: %s", exc)
                return
        if not table_columns(owned, "mybot_message_delivery"):
            try:
                if _is_mysql_conn(owned):
                    owned.execute(_MYSQL_DELIVERY_DDL)
                else:
                    owned.executescript(_SQLITE_DDL)
            except Exception as exc:  # noqa: BLE001
                logger.warning("mybot_message_delivery table unavailable: %s", exc)
                return
        _ensure_delivery_columns(owned)

    if conn is not None:
        apply(conn)
        return
    with get_conn() as owned:
        apply(owned)


def _add_column_if_missing(
    conn,
    table: str,
    column: str,
    sqlite_decl: str,
    mysql_decl: str,
) -> None:
    cols = table_columns(conn, table)
    if not cols or column in cols:
        return
    try:
        if _is_mysql_conn(conn):
            conn.execute(f"ALTER TABLE `{table}` ADD COLUMN `{column}` {mysql_decl}")
        else:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {sqlite_decl}")
    except Exception as exc:  # noqa: BLE001 - 缺列则跳过
        logger.warning("add %s.%s failed: %s", table, column, exc)


def _ensure_delivery_columns(conn) -> None:
    _add_column_if_missing(
        conn, "mybot_agent", "owner_user_id", "INTEGER", "BIGINT NULL"
    )
    _add_column_if_missing(
        conn, "mybot_agent", "ref_bot_id", "INTEGER", "BIGINT NULL"
    )


def _insert_agent(
    conn,
    *,
    kind: str,
    display_name: str,
    icon_url: str,
    open_url: str,
    owner_user_id: int | None = None,
    ref_bot_id: int | None = None,
) -> None:
    cols = table_columns(conn, "mybot_agent") or set()
    fields = ["kind", "display_name", "icon_url", "open_url", "enabled"]
    values: list[Any] = [kind, display_name, icon_url, open_url, 1]
    if "owner_user_id" in cols:
        fields.append("owner_user_id")
        values.append(owner_user_id)
    if "ref_bot_id" in cols:
        fields.append("ref_bot_id")
        values.append(ref_bot_id)
    placeholders = ", ".join("?" for _ in fields)
    conn.execute(
        "INSERT OR IGNORE INTO mybot_agent ("
        + ", ".join(fields)
        + ") VALUES ("
        + placeholders
        + ")",
        values,
    )


def _load_enabled_agent(conn, kind: str):
    if not table_columns(conn, "mybot_agent"):
        return None
    return conn.execute(
        "SELECT * FROM mybot_agent WHERE kind = ? AND enabled = 1 LIMIT 1",
        (str(kind),),
    ).fetchone()


def _load_peer_agent(conn, bot_id: int):
    stored = peer_agent_kind(bot_id)
    row = _load_enabled_agent(conn, stored)
    if row is not None:
        return row
    cols = table_columns(conn, "mybot_agent") or set()
    if "ref_bot_id" not in cols:
        return None
    return conn.execute(
        "SELECT * FROM mybot_agent WHERE kind = ? AND ref_bot_id = ? "
        "AND enabled = 1 LIMIT 1",
        (AGENT_KIND_PEER_BOT, int(bot_id)),
    ).fetchone()


def ensure_peer_bot_agent(
    conn,
    *,
    user_id: int,
    bot_id: int,
    display_name: str,
    icon_url: str = "",
    open_url: str | None = None,
):
    """为同用户目标 bot upsert 一行 peer_bot（名录按 ``peer_bot:{bot_id}`` 去重）。"""

    if not table_columns(conn, "mybot_agent"):
        return None
    name = str(display_name or "").strip() or DEFAULT_PEER_AGENT_NAME
    url = str(open_url or "").strip() or peer_bot_open_url(bot_id)
    icon = str(icon_url or "").strip()
    stored_kind = peer_agent_kind(bot_id)
    existing = _load_peer_agent(conn, bot_id)
    cols = table_columns(conn, "mybot_agent") or set()
    if existing is not None:
        sets = ["display_name = ?", "open_url = ?", "icon_url = ?"]
        params: list[Any] = [name, url, icon]
        if "owner_user_id" in cols:
            sets.append("owner_user_id = ?")
            params.append(int(user_id))
        if "ref_bot_id" in cols:
            sets.append("ref_bot_id = ?")
            params.append(int(bot_id))
        params.append(int(existing["id"]))
        conn.execute(
            "UPDATE mybot_agent SET " + ", ".join(sets) + " WHERE id = ?",
            params,
        )
        return conn.execute(
            "SELECT * FROM mybot_agent WHERE id = ?",
            (int(existing["id"]),),
        ).fetchone()
    _insert_agent(
        conn,
        kind=stored_kind,
        display_name=name,
        icon_url=icon,
        open_url=url,
        owner_user_id=int(user_id),
        ref_bot_id=int(bot_id),
    )
    return _load_enabled_agent(conn, stored_kind)


def _lookup_run_owner(conn, message_id: int | None):
    if message_id is None or not table_columns(conn, "mybot_run"):
        return None, None
    row = conn.execute(
        "SELECT user_id, bot_id FROM mybot_run WHERE id = ?",
        (int(message_id),),
    ).fetchone()
    if row is None:
        return None, None
    return _optional_int(row["user_id"]), _optional_int(row["bot_id"])


def record_message_delivery(
    *,
    message_id: int | None,
    direction: str,
    expert_call_id: str,
    agent_id: int | None,
    status: str | None = None,
    user_id: int | None = None,
    bot_id: int | None = None,
) -> bool:
    """按 ``(expert_call_id, direction)`` 幂等写入。缺 message_id / agent 则跳过。"""

    resolved = _optional_int(message_id)
    call_id = str(expert_call_id or "").strip()
    dest = str(direction or "").strip()
    pinned = _optional_int(agent_id)
    if not resolved or not call_id or dest not in DIRECTIONS or not pinned:
        return False
    row_status = str(status or ("received" if dest == "from" else "sent"))
    try:
        ensure_mybot_delivery_schema()
        with get_conn() as conn:
            if not table_columns(conn, "mybot_message_delivery"):
                return False
            agent = conn.execute(
                "SELECT id FROM mybot_agent WHERE id = ? AND enabled = 1",
                (pinned,),
            ).fetchone()
            if agent is None:
                logger.warning("mybot agent id=%s missing; skip delivery", pinned)
                return False
            conn.execute(
                "INSERT OR IGNORE INTO mybot_message_delivery "
                "(message_id, direction, agent_id, expert_call_id, status) "
                "VALUES (?, ?, ?, ?, ?)",
                (int(resolved), dest, int(agent["id"]), call_id, row_status),
            )
        return True
    except Exception:  # noqa: BLE001 - 投递失败不影响对话
        logger.exception(
            "mybot delivery write failed message_id=%s dir=%s call_id=%s",
            resolved,
            dest,
            call_id,
        )
        return False


def _agent_open_url(row: Mapping[str, Any]) -> str:
    raw = str(row.get("open_url") or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme and parsed.netloc:
        return raw
    ref = _optional_int(row.get("ref_bot_id"))
    if ref:
        return peer_bot_open_url(ref)
    return raw


def serialize_delivery(
    row: Mapping[str, Any],
    *,
    selected: bool = False,
    status: str | None = None,
) -> dict[str, Any]:
    call_id = str(row.get("expert_call_id") or row.get("call_id") or "")
    resolved_status = str(status or row.get("status") or "")
    name = str(row.get("display_name") or "").strip() or DEFAULT_PEER_AGENT_NAME
    agent = {
        "id": int(row["agent_id"]),
        "kind": public_agent_kind(row.get("kind")),
        "name": name,
        "icon": str(row.get("icon_url") or "").strip(),
        "open_url": _agent_open_url(row),
    }
    face = row.get("face")
    if isinstance(face, Mapping) and face.get("id"):
        agent["bot"] = {
            "id": int(face["id"]),
            "name": str(face.get("name") or name),
            "icon": face.get("icon") if isinstance(face.get("icon"), Mapping) else None,
        }
    return {
        "direction": str(row["direction"]),
        "agent": agent,
        "call_id": call_id,
        "selected": bool(selected),
        "status": resolved_status,
    }


def _delivery_visible(row: Mapping[str, Any], viewer_user_id: int | None) -> bool:
    """只出 peer_bot，且不跨用户：有 owner 则必须与浏览者相同。"""

    if not is_peer_bot_kind(row.get("kind")):
        return False
    if viewer_user_id is None:
        return True
    owner = _optional_int(row.get("owner_user_id"))
    if owner is None:
        return True
    return owner == int(viewer_user_id)


def load_deliveries_for_messages(
    message_ids: Iterable[int],
    viewer_user_id: int | None = None,
) -> dict[int, list[dict[str, Any]]]:
    ids = []
    seen: set[int] = set()
    for raw in message_ids:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value in seen:
            continue
        seen.add(value)
        ids.append(value)
    if not ids:
        return {}
    ensure_mybot_delivery_schema()
    placeholders = ",".join("?" for _ in ids)
    with get_conn() as conn:
        if not table_columns(conn, "mybot_message_delivery"):
            return {}
        if not table_columns(conn, "mybot_agent"):
            return {}
        agent_cols = table_columns(conn, "mybot_agent") or set()
        extra = []
        extra.append("a.kind" if "kind" in agent_cols else "NULL AS kind")
        extra.append(
            "a.owner_user_id"
            if "owner_user_id" in agent_cols
            else "NULL AS owner_user_id"
        )
        extra.append(
            "a.ref_bot_id" if "ref_bot_id" in agent_cols else "NULL AS ref_bot_id"
        )
        rows = conn.execute(
            "SELECT d.message_id, d.direction, d.expert_call_id, d.status, "
            "d.created_at, a.id AS agent_id, a.display_name, a.icon_url, a.open_url, "
            + ", ".join(extra)
            + " FROM mybot_message_delivery d "
            "JOIN mybot_agent a ON a.id = d.agent_id "
            "WHERE d.message_id IN (" + placeholders + ") "
            "ORDER BY d.id",
            ids,
        ).fetchall()
        face_ids = []
        for row in rows:
            ref = _optional_int(row["ref_bot_id"] if "ref_bot_id" in row.keys() else None)
            if ref:
                face_ids.append(ref)
        faces = _bot_faces(conn, face_ids)
    bundled: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        kind = public_agent_kind(row["kind"] if "kind" in row.keys() else None)
        item = {
            "message_id": int(row["message_id"]),
            "direction": str(row["direction"]),
            "expert_call_id": str(row["expert_call_id"]),
            "status": str(row["status"] or ""),
            "agent_id": int(row["agent_id"]),
            "kind": kind,
            "display_name": str(row["display_name"] or "") or DEFAULT_PEER_AGENT_NAME,
            "icon_url": str(row["icon_url"] or ""),
            "open_url": str(row["open_url"] or ""),
            "owner_user_id": _optional_int(
                row["owner_user_id"] if "owner_user_id" in row.keys() else None
            ),
            "ref_bot_id": _optional_int(
                row["ref_bot_id"] if "ref_bot_id" in row.keys() else None
            ),
        }
        face = faces.get(item["ref_bot_id"]) if item["ref_bot_id"] else None
        if face:
            item["face"] = face
        if not _delivery_visible(item, viewer_user_id):
            continue
        bundled.setdefault(item["message_id"], []).append(item)
    return bundled


def _public_delivery_status(
    *,
    direction: str,
    run_status: str,
    db_status: str,
) -> tuple[str, bool]:
    """(status, selected)。selected = 本轮正在投递给对方。"""

    if direction == "from":
        return (db_status or STATUS_RECEIVED, False)
    if run_status in IN_FLIGHT_STATUSES:
        return (STATUS_IN_PROGRESS, True)
    if run_status == STATUS_FAILED or db_status == STATUS_FAILED:
        return (STATUS_FAILED, False)
    return (db_status or STATUS_SENT, False)


def delivery_for_run(
    message_id: int | None,
    run_status: str | None,
    bundled: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """出站字段：有 from 用 from，否则 to；进行中 to 为 selected。"""

    if bundled is None:
        if message_id is None:
            return None
        bundled = load_deliveries_for_messages([message_id]).get(int(message_id), [])
    items = list(bundled or [])
    if not items:
        return None
    by_dir = {str(item.get("direction") or ""): item for item in items}
    # 对方没回话时禁止用假 from；失败只露出 to。
    chosen = by_dir.get("from") or by_dir.get("to")
    if chosen is None:
        return None
    direction = str(chosen.get("direction") or "")
    status, selected = _public_delivery_status(
        direction=direction,
        run_status=str(run_status or ""),
        db_status=str(chosen.get("status") or ""),
    )
    return serialize_delivery(
        chosen,
        selected=selected,
        status=status,
    )


def deliveries_for_run(
    message_id: int | None,
    run_status: str | None,
    bundled: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """按落库顺序返回每一跳。后来的 from 不替换原来的 to。"""

    if bundled is None:
        if message_id is None:
            return []
        bundled = load_deliveries_for_messages([message_id]).get(int(message_id), [])
    out: list[dict[str, Any]] = []
    for item in list(bundled or []):
        direction = str(item.get("direction") or "")
        if direction not in DIRECTIONS:
            continue
        status, selected = _public_delivery_status(
            direction=direction,
            run_status=str(run_status or ""),
            db_status=str(item.get("status") or ""),
        )
        out.append(
            serialize_delivery(
                item,
                selected=selected,
                status=status,
            )
        )
    return out


def _parse_bot_icon(raw: Any) -> dict[str, str] | None:
    if raw in (None, "", {}, []):
        return None
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return None
    if not isinstance(data, dict):
        return None
    shape = str(data.get("shape") or "").strip().lower()
    color = str(data.get("color") or "").strip()
    icon: dict[str, str] = {}
    if shape:
        icon["shape"] = shape
    if color:
        icon["color"] = color
    return icon or None


def _bot_faces(conn, bot_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    ids: list[int] = []
    seen: set[int] = set()
    for raw in bot_ids:
        value = _optional_int(raw)
        if not value or value in seen:
            continue
        seen.add(value)
        ids.append(value)
    if not ids or not table_columns(conn, "mybot"):
        return {}
    cols = table_columns(conn, "mybot") or set()
    icon_expr = "icon" if "icon" in cols else "NULL AS icon"
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT id, name, {icon_expr} FROM mybot WHERE id IN ({placeholders})",
        ids,
    ).fetchall()
    faces: dict[int, dict[str, Any]] = {}
    for row in rows:
        bot_id = int(row["id"])
        faces[bot_id] = {
            "id": bot_id,
            "name": str(row["name"] or ""),
            "icon": _parse_bot_icon(row["icon"] if "icon" in row.keys() else None),
        }
    return faces
