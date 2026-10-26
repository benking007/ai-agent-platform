# -*- coding: utf-8 -*-
"""把 mybot 专家派发接到首页能看见的投资会话上。

首页最近会话来自 ``chat_session``（``GET /api/chat/sessions``）。
ExpertCall 以前把 ``session_id`` 记成 ``mybot:{bot}:{run}``，那是幂等键的旁路，
不是投资会话，所以不会出现在 myfund 历史里。

本模块只负责建档和落正文。执行仍走 ``create_expert_call`` → ``run_agent``
（``role=invest`` / ``surface=expert``），计费、幂等键、框架门禁都不改。
pill 仍用 ``expert_call`` id 打开站内 PeerThread。
"""
from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from .db import (
    _migrate_chat_session_columns,
    get_conn,
    table_columns,
)
from .mybot_delivery import mybot_session_id
from .session_store import default_store

logger = logging.getLogger(__name__)

_FORMAL_SESSION_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_NAME_MAX = 24
_MESSAGE_MAX = 4000
_SYMBOL_MAX = 32
_SYMBOL_LIMIT = 16
_columns_ready = False


def is_formal_invest_session_id(session_id: str | None) -> bool:
    """首页聊天会话的 uuid。``mybot:`` 旁路键和空值都不是。"""

    return bool(_FORMAL_SESSION_RE.fullmatch(str(session_id or "").strip()))


def resolve_dispatch_invest_session(
    *,
    user_id: int,
    bot_id: int,
    run_id: int,
    title: str,
    symbols: list[str] | None = None,
    idempotency_key: str,
) -> tuple[str, str]:
    """返回 ``(交给 ExpertCall 的 session_id, 本轮新建的 uuid)``。

    同一幂等键已有正式会话时复用，第二项为空。
    旧行仍是 ``mybot:`` 键时保持原样，不为重放再开一条历史。
    建档失败则退回 ``mybot:`` 键，专家调用照旧进行。
    """

    existing = _stored_call_session_id(user_id, idempotency_key)
    if existing is not None:
        if is_formal_invest_session_id(existing) and _owns_session(user_id, existing):
            return existing, ""
        if existing:
            return existing, ""
        return mybot_session_id(bot_id, run_id), ""
    try:
        session_id = _insert_invest_session(
            user_id=int(user_id),
            title=title,
            symbols=symbols,
        )
    except Exception:  # noqa: BLE001 - 建档失败不得挡住专家派发
        logger.exception(
            "invest session create failed user_id=%s run_id=%s",
            user_id,
            run_id,
        )
        return mybot_session_id(bot_id, run_id), ""
    _append_role_once(
        session_id,
        "user",
        _plain(title),
        user_id=int(user_id),
    )
    return session_id, session_id


def release_unlinked_invest_session(
    *,
    user_id: int,
    minted: str,
    kept: str,
) -> None:
    """幂等竞争里输掉的空会话不要留在首页历史。"""

    minted_id = str(minted or "").strip()
    kept_id = str(kept or "").strip()
    if not minted_id or minted_id == kept_id or not is_formal_invest_session_id(minted_id):
        return
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status FROM chat_session "
                "WHERE session_uuid = ? AND user_id = ?",
                (minted_id, int(user_id)),
            ).fetchone()
            if row is None or str(row["status"] or "") != "running":
                return
            conn.execute(
                "DELETE FROM chat_session WHERE session_uuid = ? AND user_id = ?",
                (minted_id, int(user_id)),
            )
        path = default_store().session_path(minted_id)
        path.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 - 清理失败只留一条空会话
        logger.exception("invest session release failed session_id=%s", minted_id)


def finish_dispatch_invest_session(
    *,
    user_id: int,
    session_id: str | None,
    user_text: str,
    answer: str = "",
    ok: bool,
) -> None:
    """把用户问题和专家正文写入会话，并标成首页认识的终态。"""

    sid = str(session_id or "").strip()
    if not is_formal_invest_session_id(sid) or not _owns_session(user_id, sid):
        return
    status = "done" if ok else "failed"
    question = _plain(user_text)
    report = str(answer or "").strip()
    try:
        _append_role_once(sid, "user", question, user_id=int(user_id))
        if report:
            _append_role_once(sid, "assistant", report, user_id=int(user_id))
        with get_conn() as conn:
            conn.execute(
                "UPDATE chat_session SET status = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE session_uuid = ? AND user_id = ?",
                (status, sid, int(user_id)),
            )
    except Exception:  # noqa: BLE001 - 历史落库不得挡住 mybot 终态
        logger.exception("invest session finish failed session_id=%s", sid)


def formal_session_ids_for_runs(user_id: int, rows) -> dict[int, str]:
    """``run_id`` → 已落库的正式投资会话 uuid。旧 ``mybot:`` 行不在这里。"""

    keys: dict[str, int] = {}
    for row in rows:
        try:
            run_id = int(row["id"])
            bot_id = int(row["bot_id"])
        except (KeyError, TypeError, ValueError):
            continue
        keys[f"mybot:{bot_id}:{run_id}"] = run_id
    if not keys:
        return {}
    placeholders = ",".join("?" for _ in keys)
    try:
        with get_conn() as conn:
            if not table_columns(conn, "expert_call"):
                return {}
            found = conn.execute(
                "SELECT idempotency_key, session_id FROM expert_call "
                f"WHERE user_id = ? AND idempotency_key IN ({placeholders})",
                (int(user_id), *keys.keys()),
            ).fetchall()
    except Exception:  # noqa: BLE001 - 列表出站不得因会话查询失败
        logger.exception("invest session lookup for runs failed")
        return {}
    out: dict[int, str] = {}
    for row in found:
        run_id = keys.get(str(row["idempotency_key"] or ""))
        sid = str(row["session_id"] or "").strip()
        if run_id and is_formal_invest_session_id(sid):
            out[run_id] = sid
    return out


def _stored_call_session_id(user_id: int, idempotency_key: str) -> str | None:
    """已有 ExpertCall 的 session_id。没有这一行时返回 None。"""

    key = str(idempotency_key or "").strip()
    if not key:
        return None
    try:
        with get_conn() as conn:
            if not table_columns(conn, "expert_call"):
                return None
            row = conn.execute(
                "SELECT session_id FROM expert_call "
                "WHERE user_id = ? AND idempotency_key = ?",
                (int(user_id), key),
            ).fetchone()
    except Exception:  # noqa: BLE001 - 查重失败时按新建处理会在插入时撞唯一键
        logger.exception("invest session idempotency lookup failed")
        return ""
    if row is None:
        return None
    return str(row["session_id"] or "").strip()


def _owns_session(user_id: int, session_id: str) -> bool:
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id FROM chat_session WHERE session_uuid = ? AND user_id = ?",
                (session_id, int(user_id)),
            ).fetchone()
    except Exception:  # noqa: BLE001
        logger.exception("invest session ownership lookup failed")
        return False
    return row is not None


def _ensure_columns(conn) -> None:
    global _columns_ready
    if _columns_ready:
        return
    _migrate_chat_session_columns(conn)
    _columns_ready = True


def _insert_invest_session(
    *,
    user_id: int,
    title: str,
    symbols: list[str] | None,
) -> str:
    session_uuid = str(uuid.uuid4())
    question = _plain(title)
    name = _clip_name(question) or "新会话"
    with get_conn() as conn:
        _ensure_columns(conn)
        conn.execute(
            "INSERT INTO chat_session "
            "(user_id, session_uuid, job_id, message, symbols, status, "
            "name, is_pinned, is_archived, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
            (
                int(user_id),
                session_uuid,
                None,
                question,
                _symbols_csv(symbols),
                "running",
                name,
            ),
        )
    return session_uuid


def _append_role_once(
    session_id: str,
    role: str,
    content: str,
    *,
    user_id: int,
) -> None:
    text = str(content or "").strip()
    if not text:
        return
    store = default_store()
    try:
        existing = store.read_messages(session_id, limit=50, include_events=False) or []
    except (OSError, TypeError, ValueError):
        existing = []
    if any(str(item.get("role") or "") == role for item in existing):
        return
    store.append_message(session_id, role, text, user_id=int(user_id))


def _plain(text: str) -> str:
    return str(text or "").strip()[:_MESSAGE_MAX]


def _clip_name(text: str) -> str:
    compact = " ".join(str(text or "").split())
    return compact[:_NAME_MAX]


def _symbols_csv(symbols: list[str] | None) -> str | None:
    cleaned: list[str] = []
    for item in symbols or []:
        text = str(item or "").strip()
        if not text or len(text) > _SYMBOL_MAX or "," in text:
            continue
        cleaned.append(text)
        if len(cleaned) >= _SYMBOL_LIMIT:
            break
    return ",".join(cleaned) or None


def session_messages(session_id: str) -> list[dict[str, Any]]:
    """测试与诊断：读 jsonl 正文。文件不存在时返回空列表。"""

    try:
        rows = default_store().read_messages(
            session_id, limit=50, include_events=False
        )
    except (OSError, TypeError, ValueError):
        return []
    return list(rows or [])
