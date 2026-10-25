# -*- coding: utf-8 -*-
"""mybot 专家投递：agent 名录 + 消息 to/from 落库。

不改 Jev 路由，不替代 ExpertCall。local/light 路径不写 delivery。

P2 出站字段沿用 status / selected / open_url，不新增列：
- ``status=in_progress`` + ``selected=true``：本轮正在投递给专家
- ``status=failed``：专家终态失败，只保留 ``to``，不写假 ``from``
- ``open_url``：落在真实工作台 ``https://myfund.work/``，带
  ``expert_call_id`` / ``session_id`` 查询参数（不用 ``session``，避免撞
  myfund 聊天 UUID）。
"""
from __future__ import annotations

import logging
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .db import _is_mysql_conn, get_conn, table_columns

logger = logging.getLogger(__name__)

AGENT_KIND_MYFUND_EXPERT = "myfund_expert"
DEFAULT_AGENT_NAME = "麦复AI专家"
DEFAULT_AGENT_OPEN_URL = "https://myfund.work/"
DEFAULT_AGENT_ICON_URL = "https://myfund.work/favicon.svg"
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

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS mybot_agent (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL UNIQUE,
    display_name    TEXT NOT NULL,
    icon_url        TEXT,
    open_url        TEXT NOT NULL,
    enabled         INTEGER NOT NULL DEFAULT 1,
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
        _seed_default_agent(owned)

    if conn is not None:
        apply(conn)
        return
    with get_conn() as owned:
        apply(owned)


def _seed_default_agent(conn) -> None:
    if not table_columns(conn, "mybot_agent"):
        return
    row = conn.execute(
        "SELECT id FROM mybot_agent WHERE kind = ? LIMIT 1",
        (AGENT_KIND_MYFUND_EXPERT,),
    ).fetchone()
    if row is not None:
        return
    conn.execute(
        "INSERT OR IGNORE INTO mybot_agent "
        "(kind, display_name, icon_url, open_url, enabled) "
        "VALUES (?, ?, ?, ?, 1)",
        (
            AGENT_KIND_MYFUND_EXPERT,
            DEFAULT_AGENT_NAME,
            DEFAULT_AGENT_ICON_URL,
            DEFAULT_AGENT_OPEN_URL,
        ),
    )


def _load_enabled_agent(conn, kind: str = AGENT_KIND_MYFUND_EXPERT):
    if not table_columns(conn, "mybot_agent"):
        return None
    return conn.execute(
        "SELECT id, kind, display_name, icon_url, open_url, enabled "
        "FROM mybot_agent WHERE kind = ? AND enabled = 1 LIMIT 1",
        (str(kind),),
    ).fetchone()


def record_message_delivery(
    *,
    message_id: int | None,
    direction: str,
    expert_call_id: str,
    status: str | None = None,
    agent_kind: str = AGENT_KIND_MYFUND_EXPERT,
    session_id: str | None = None,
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
            agent = _load_enabled_agent(conn, agent_kind)
            if agent is None:
                logger.warning("mybot agent kind=%s missing; skip delivery", agent_kind)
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


def serialize_delivery(
    row: Mapping[str, Any],
    *,
    selected: bool = False,
    status: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    call_id = str(row.get("expert_call_id") or row.get("call_id") or "")
    resolved_status = str(status or row.get("status") or "")
    agent = {
        "id": int(row["agent_id"]),
        "name": str(row.get("display_name") or DEFAULT_AGENT_NAME),
        "icon": str(row.get("icon_url") or DEFAULT_AGENT_ICON_URL),
        "open_url": workbench_open_url(
            row.get("open_url") or DEFAULT_AGENT_OPEN_URL,
            expert_call_id=call_id,
            session_id=session_id or "",
        ),
    }
    return {
        "direction": str(row["direction"]),
        "agent": agent,
        "call_id": call_id,
        "selected": bool(selected),
        "status": resolved_status,
    }


def load_deliveries_for_messages(
    message_ids: Iterable[int],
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
        rows = conn.execute(
            "SELECT d.message_id, d.direction, d.expert_call_id, d.status, "
            "d.created_at, a.id AS agent_id, a.display_name, a.icon_url, a.open_url "
            "FROM mybot_message_delivery d "
            "JOIN mybot_agent a ON a.id = d.agent_id "
            "WHERE d.message_id IN (" + placeholders + ") "
            "ORDER BY d.id",
            ids,
        ).fetchall()
    bundled: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        item = {
            "message_id": int(row["message_id"]),
            "direction": str(row["direction"]),
            "expert_call_id": str(row["expert_call_id"]),
            "status": str(row["status"] or ""),
            "agent_id": int(row["agent_id"]),
            "display_name": str(row["display_name"] or DEFAULT_AGENT_NAME),
            "icon_url": str(row["icon_url"] or DEFAULT_AGENT_ICON_URL),
            "open_url": str(row["open_url"] or DEFAULT_AGENT_OPEN_URL),
        }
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
