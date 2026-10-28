# -*- coding: utf-8 -*-
"""mybot 专家投递：agent 名录 + 消息 to/from 落库。

不改 Jev 路由，不替代 ExpertCall。local/light 路径不写 delivery。

P2 出站字段沿用 status / selected / open_url，不新增列：
- ``status=in_progress`` + ``selected=true``：本轮正在投递给专家
- ``status=failed``：专家终态失败，只保留 ``to``，不写假 ``from``
- ``open_url``：落在真实工作台 ``https://myfund.work/``，带
  ``expert_call_id`` / ``session_id`` 查询参数（不用 ``session``，避免撞
  myfund 聊天 UUID）。

P3：``kind=peer_bot`` 复用同一套 to/from pill。目标由 bot 级
``mybot.delivery_peer_bot_id`` 指向同用户另一个 mybot；未配置则仍是
麦复AI专家。peer 的 ``open_url`` 指向 mybot-web 真实对话页
``{MYBOT_WEB_PUBLIC_ORIGIN}/{bot_id}``（默认 ``https://bot.myfund.work/{id}``），
不发明工作台，也不带 ``expert_call_id``。

P4：pill 点击走站内只读对话流（``GET /api/mybots/{bot_id}/deliveries/{call_id}/thread``）。
``open_url`` 仍按上面的规则出站，作为目录 fallback，不作为点击目标。
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .db import _is_mysql_conn, get_conn, table_columns

logger = logging.getLogger(__name__)

AGENT_KIND_MYFUND_EXPERT = "myfund_expert"
AGENT_KIND_PEER_BOT = "peer_bot"
DEFAULT_AGENT_NAME = "麦复AI专家"
DEFAULT_AGENT_OPEN_URL = "https://myfund.work/"
DEFAULT_AGENT_ICON_URL = "https://myfund.work/favicon.svg"
DEFAULT_PEER_BOT_OPEN_ORIGIN = "https://bot.myfund.work"
DEFAULT_PEER_AGENT_NAME = "助手"
DIRECTIONS = ("to", "from")
FROM_STATUSES = {"succeeded", "partial"}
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
OPEN_URL_CALL_PARAM = "expert_call_id"
OPEN_URL_SESSION_PARAM = "session_id"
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


def message_id_from_session(session_id: str | None) -> int | None:
    """``mybot:{bot_id}:{run_id}`` → run_id。其它 session 不认。"""

    parts = str(session_id or "").split(":")
    if len(parts) != 3 or parts[0] != "mybot":
        return None
    try:
        return int(parts[2])
    except (TypeError, ValueError):
        return None


def resolve_message_id(
    message_id: int | None = None,
    session_id: str | None = None,
) -> int | None:
    if message_id is not None:
        try:
            value = int(message_id)
        except (TypeError, ValueError):
            value = None
        if value:
            return value
    return message_id_from_session(session_id)


def mybot_session_id(bot_id: int | None, run_id: int | None) -> str:
    return f"mybot:{int(bot_id)}:{int(run_id)}"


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
    """API 出站 kind：peer 行统一成 ``peer_bot``，平台专家保持 ``myfund_expert``。"""

    if is_peer_bot_kind(kind):
        return AGENT_KIND_PEER_BOT
    return str(kind or "").strip() or AGENT_KIND_MYFUND_EXPERT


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


def workbench_open_url(
    base: str | None,
    *,
    expert_call_id: str = "",
    session_id: str = "",
) -> str:
    """把专家上下文接到真实工作台 URL 上，不发明 call-detail 页。"""

    raw = str(base or "").strip() or DEFAULT_AGENT_OPEN_URL
    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        parsed = urlparse(DEFAULT_AGENT_OPEN_URL)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    call_id = str(expert_call_id or "").strip()
    sid = str(session_id or "").strip()
    if call_id:
        query[OPEN_URL_CALL_PARAM] = call_id
    if sid:
        query[OPEN_URL_SESSION_PARAM] = sid
    return urlunparse(parsed._replace(query=urlencode(query)))


def ensure_mybot_delivery_schema(conn=None) -> None:
    """幂等建表；空名录时种入一行麦复AI专家。"""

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
        _seed_default_agent(owned)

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
    except Exception as exc:  # noqa: BLE001 - 缺列则跳过，投递仍可用默认专家
        logger.warning("add %s.%s failed: %s", table, column, exc)


def _ensure_delivery_columns(conn) -> None:
    _add_column_if_missing(
        conn, "mybot", "delivery_peer_bot_id", "INTEGER", "BIGINT NULL"
    )
    _add_column_if_missing(
        conn, "mybot_agent", "owner_user_id", "INTEGER", "BIGINT NULL"
    )
    _add_column_if_missing(
        conn, "mybot_agent", "ref_bot_id", "INTEGER", "BIGINT NULL"
    )


def _seed_default_agent(conn) -> None:
    if not table_columns(conn, "mybot_agent"):
        return
    row = conn.execute(
        "SELECT id FROM mybot_agent WHERE kind = ? LIMIT 1",
        (AGENT_KIND_MYFUND_EXPERT,),
    ).fetchone()
    if row is not None:
        return
    _insert_agent(
        conn,
        kind=AGENT_KIND_MYFUND_EXPERT,
        display_name=DEFAULT_AGENT_NAME,
        icon_url=DEFAULT_AGENT_ICON_URL,
        open_url=DEFAULT_AGENT_OPEN_URL,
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


def _load_enabled_agent(conn, kind: str = AGENT_KIND_MYFUND_EXPERT):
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


def resolve_delivery_agent(
    conn,
    *,
    user_id: int | None = None,
    bot_id: int | None = None,
):
    """按 bot 配置选投递 agent；peer 必须同用户，否则回退麦复AI专家。"""

    peer_id = None
    if user_id and bot_id and table_columns(conn, "mybot"):
        cols = table_columns(conn, "mybot") or set()
        if "delivery_peer_bot_id" in cols:
            source = conn.execute(
                "SELECT delivery_peer_bot_id FROM mybot WHERE id = ? AND user_id = ?",
                (int(bot_id), int(user_id)),
            ).fetchone()
            if source is not None:
                peer_id = _optional_int(source["delivery_peer_bot_id"])
    if peer_id and user_id:
        peer = conn.execute(
            "SELECT * FROM mybot WHERE id = ? AND user_id = ?",
            (int(peer_id), int(user_id)),
        ).fetchone()
        if peer is None:
            logger.warning(
                "delivery_peer_bot_id=%s not owned by user_id=%s; default expert",
                peer_id,
                user_id,
            )
        else:
            agent = ensure_peer_bot_agent(
                conn,
                user_id=int(user_id),
                bot_id=int(peer["id"]),
                display_name=str(peer["name"] or ""),
            )
            if agent is not None:
                return agent
    return _load_enabled_agent(conn, AGENT_KIND_MYFUND_EXPERT)


def record_message_delivery(
    *,
    message_id: int | None,
    direction: str,
    expert_call_id: str,
    status: str | None = None,
    agent_kind: str | None = None,
    session_id: str | None = None,
    user_id: int | None = None,
    bot_id: int | None = None,
    agent_id: int | None = None,
) -> bool:
    """按 ``(expert_call_id, direction)`` 幂等写入。缺 message_id / agent 则跳过。"""

    resolved = resolve_message_id(message_id, session_id)
    call_id = str(expert_call_id or "").strip()
    dest = str(direction or "").strip()
    if resolved is None or not call_id or dest not in DIRECTIONS:
        return False
    row_status = str(status or ("received" if dest == "from" else "sent"))
    try:
        ensure_mybot_delivery_schema()
        with get_conn() as conn:
            if not table_columns(conn, "mybot_message_delivery"):
                return False
            owner_id = _optional_int(user_id)
            source_bot_id = _optional_int(bot_id)
            if owner_id is None or source_bot_id is None:
                looked_user, looked_bot = _lookup_run_owner(conn, resolved)
                owner_id = owner_id or looked_user
                source_bot_id = source_bot_id or looked_bot
            agent = None
            pinned = _optional_int(agent_id)
            if pinned:
                agent = conn.execute(
                    "SELECT * FROM mybot_agent WHERE id = ? AND enabled = 1",
                    (pinned,),
                ).fetchone()
            elif owner_id and source_bot_id:
                agent = resolve_delivery_agent(
                    conn, user_id=owner_id, bot_id=source_bot_id
                )
            else:
                agent = _load_enabled_agent(
                    conn, str(agent_kind or AGENT_KIND_MYFUND_EXPERT)
                )
            if agent is None:
                logger.warning(
                    "mybot agent kind=%s missing; skip delivery",
                    agent_kind or AGENT_KIND_MYFUND_EXPERT,
                )
                return False
            conn.execute(
                "INSERT OR IGNORE INTO mybot_message_delivery "
                "(message_id, direction, agent_id, expert_call_id, status) "
                "VALUES (?, ?, ?, ?, ?)",
                (int(resolved), dest, int(agent["id"]), call_id, row_status),
            )
        return True
    except Exception:  # noqa: BLE001 - 投递失败不影响专家主路径
        logger.exception(
            "mybot delivery write failed message_id=%s dir=%s call_id=%s",
            resolved,
            dest,
            call_id,
        )
        return False


def update_message_delivery_status(
    expert_call_id: str,
    direction: str,
    status: str,
) -> bool:
    """更新已有边的 status。缺行则跳过（不补假 from）。"""

    call_id = str(expert_call_id or "").strip()
    dest = str(direction or "").strip()
    row_status = str(status or "").strip()
    if not call_id or dest not in DIRECTIONS or not row_status:
        return False
    try:
        ensure_mybot_delivery_schema()
        with get_conn() as conn:
            if not table_columns(conn, "mybot_message_delivery"):
                return False
            cur = conn.execute(
                "UPDATE mybot_message_delivery SET status = ? "
                "WHERE expert_call_id = ? AND direction = ?",
                (row_status, call_id, dest),
            )
            return int(getattr(cur, "rowcount", 0) or 0) > 0
    except Exception:  # noqa: BLE001
        logger.exception(
            "mybot delivery status update failed dir=%s call_id=%s status=%s",
            dest,
            call_id,
            row_status,
        )
        return False


def record_expert_delivery(
    *,
    call_id: str,
    direction: str,
    envelope_status: str | None = None,
    message_id: int | None = None,
    session_id: str | None = None,
    status: str | None = None,
) -> bool:
    """ExpertCall 挂钩：start → to(in_progress)；succeeded/partial → from。

    失败终态不写 ``from``，只把已有 ``to`` 标成 ``failed``。
    """

    dest = str(direction or "").strip()
    env = str(envelope_status or "")
    if dest == "from" and env not in FROM_STATUSES:
        return False
    if dest == "to" and env in FAILED_ENVELOPE_STATUSES:
        if update_message_delivery_status(call_id, "to", STATUS_FAILED):
            return True
        return record_message_delivery(
            message_id=message_id,
            session_id=session_id,
            direction="to",
            expert_call_id=call_id,
            status=STATUS_FAILED,
        )
    row_status = status
    if not row_status:
        if dest == "from":
            row_status = STATUS_RECEIVED
        else:
            row_status = STATUS_IN_PROGRESS
    return record_message_delivery(
        message_id=message_id,
        session_id=session_id,
        direction=dest,
        expert_call_id=call_id,
        status=row_status,
    )


def _agent_open_url(
    row: Mapping[str, Any],
    *,
    call_id: str,
    session_id: str | None,
) -> str:
    kind = public_agent_kind(row.get("kind"))
    if kind == AGENT_KIND_PEER_BOT:
        raw = str(row.get("open_url") or "").strip()
        parsed = urlparse(raw)
        if parsed.scheme and parsed.netloc:
            return raw
        ref = _optional_int(row.get("ref_bot_id"))
        if ref:
            return peer_bot_open_url(ref)
        return raw
    return workbench_open_url(
        row.get("open_url") or DEFAULT_AGENT_OPEN_URL,
        expert_call_id=call_id,
        session_id=session_id or "",
    )


def serialize_delivery(
    row: Mapping[str, Any],
    *,
    selected: bool = False,
    status: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    call_id = str(row.get("expert_call_id") or row.get("call_id") or "")
    resolved_status = str(status or row.get("status") or "")
    kind = public_agent_kind(row.get("kind"))
    if kind == AGENT_KIND_PEER_BOT:
        name = str(row.get("display_name") or "").strip() or DEFAULT_PEER_AGENT_NAME
        icon = str(row.get("icon_url") or "").strip()
    else:
        name = str(row.get("display_name") or DEFAULT_AGENT_NAME)
        icon = str(row.get("icon_url") or DEFAULT_AGENT_ICON_URL)
    agent = {
        "id": int(row["agent_id"]),
        "kind": kind,
        "name": name,
        "icon": icon,
        "open_url": _agent_open_url(row, call_id=call_id, session_id=session_id),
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
    """peer_bot 默认不跨用户：有 owner 则必须与浏览者相同。"""

    if viewer_user_id is None or not is_peer_bot_kind(row.get("kind")):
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
            "display_name": str(row["display_name"] or "")
            or (DEFAULT_AGENT_NAME if kind != AGENT_KIND_PEER_BOT else DEFAULT_PEER_AGENT_NAME),
            "icon_url": str(row["icon_url"] or "")
            or (DEFAULT_AGENT_ICON_URL if kind != AGENT_KIND_PEER_BOT else ""),
            "open_url": str(row["open_url"] or "")
            or (DEFAULT_AGENT_OPEN_URL if kind != AGENT_KIND_PEER_BOT else ""),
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
    """(status, selected)。selected = 本轮正在投递给专家。"""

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
    session_id: str | None = None,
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
    # 专家没返回正文时禁止用假 from；失败只露出 to。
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
        session_id=session_id,
    )


def deliveries_for_run(
    message_id: int | None,
    run_status: str | None,
    bundled: Sequence[Mapping[str, Any]] | None = None,
    session_id: str | None = None,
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
                session_id=session_id,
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
