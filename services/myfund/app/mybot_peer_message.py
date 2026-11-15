# -*- coding: utf-8 -*-
"""bot↔bot 投递。

同一来源运行、同一个目标只落一条接收运行。``@`` 直投和 ``send_to_bot`` 撞上时
不再各写一笔，避免对方答两遍。新的一轮（另一条来源运行）仍会再投一次。
接收方 ``origin=peer`` 的原文只给模型，列表不把它画成用户气泡。
接收方做完后，在发送方时间线末尾追加一条已完成的 ``peer_reply`` 运行。
主对话里同一对 bot 的多轮「已发消息给 / 消息来自」由前端收成一条提示。

点开提示走现有 peer thread。
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import timedelta
from typing import Any, Callable, Mapping, Sequence

from .db import get_conn, table_columns, transaction_scope
from .mybot_mentions import (
    BotMention,
    BotRef,
    list_owned_bots,
    resolve_send_target,
)
from .mybot_delivery import (
    STATUS_RECEIVED,
    STATUS_SENT,
    ensure_mybot_delivery_schema,
    ensure_peer_bot_agent,
    peer_bot_open_url,
    record_message_delivery,
    serialize_delivery,
)

logger = logging.getLogger(__name__)

PEER_ORIGIN = "peer"
PEER_REPLY_ORIGIN = "peer_reply"
_BODY_LIMIT = 4000
_WINDOW_SEC = 300
_TARGET_MAX = 8
_USER_MAX = 24
_BLOCKED_ORIGINS = frozenset(
    {"peer", "peer_reply", "schedule", "wake", "webhook", "workflow_notify"}
)
_MESSAGE_LIMIT = 8000
_NAME_PUNCT = set("，。！？、,.!?;:；：）)】]》>\"'`")


def new_peer_call_id() -> str:
    return "peer" + uuid.uuid4().hex[:20]


def _optional_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def _clip(text: str, limit: int = _MESSAGE_LIMIT) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip()


def _boundary_before(text: str, index: int) -> bool:
    if index <= 0:
        return True
    prev = text[index - 1]
    if prev.isalnum() or prev in "._%+-@":
        return False
    return True


def _boundary_after(ch: str) -> bool:
    if not ch:
        return True
    if ch.isspace() or ch in _NAME_PUNCT:
        return True
    if "\u4e00" <= ch <= "\u9fff":
        return True
    return False


def mentioned_bots(
    text: str,
    bots: Sequence[Mapping[str, Any]],
    *,
    source_id: int | None = None,
) -> list[dict[str, Any]]:
    """按名字从长到短匹配 ``@bot``。邮箱里的 @ 不算。"""

    raw = str(text or "")
    if "@" not in raw:
        return []
    catalog = []
    for bot in bots:
        bot_id = _optional_int(bot.get("id") if isinstance(bot, Mapping) else None)
        name = str((bot.get("name") if isinstance(bot, Mapping) else "") or "").strip()
        if not bot_id or not name:
            continue
        if source_id is not None and bot_id == int(source_id):
            continue
        catalog.append({"id": bot_id, "name": name})
    catalog.sort(key=lambda item: len(item["name"]), reverse=True)
    found: list[dict[str, Any]] = []
    seen: set[int] = set()
    occupied: list[tuple[int, int]] = []
    for bot in catalog:
        needle = "@" + bot["name"]
        start = 0
        while True:
            index = raw.find(needle, start)
            if index < 0:
                break
            end = index + len(needle)
            after = raw[end] if end < len(raw) else ""
            overlaps = any(not (end <= left or index >= right) for left, right in occupied)
            if _boundary_before(raw, index) and _boundary_after(after) and not overlaps:
                occupied.append((index, end))
                if bot["id"] not in seen:
                    seen.add(bot["id"])
                    found.append(bot)
                break
            start = index + 1
    return found


def strip_leading_mention(text: str, name: str) -> str:
    raw = str(text or "").strip()
    label = str(name or "").strip()
    if not raw or not label:
        return raw
    pattern = re.compile(rf"(?:^|\s)@{re.escape(label)}")
    match = pattern.search(raw)
    if match is None:
        return raw
    stripped = (raw[: match.start()] + raw[match.end() :]).strip()
    return stripped or raw


def peer_sender_label(run_id: int) -> str:
    with get_conn() as conn:
        cols = table_columns(conn, "mybot_run") or set()
        if "peer_bot_id" not in cols:
            return ""
        row = conn.execute(
            "SELECT peer_bot_id FROM mybot_run WHERE id = ?",
            (int(run_id),),
        ).fetchone()
        other = _optional_int(_row_get(row, "peer_bot_id"))
        if not other or not table_columns(conn, "mybot"):
            return ""
        bot = conn.execute(
            "SELECT name FROM mybot WHERE id = ?",
            (other,),
        ).fetchone()
    return str(_row_get(bot, "name") or "").strip()


def model_text_for_peer(text: str, *, sender_name: str) -> str:
    body = str(text or "").strip()
    name = str(sender_name or "").strip()
    if not name:
        return body
    prefix = f"来自「{name}」的消息："
    if body.startswith(prefix):
        return body
    return f"{prefix}\n{body}" if body else prefix


def _ensure_peer_columns(conn) -> None:
    from .service_role import current_role
    if current_role()!="combined":
        # Split roles require the existing product migration. They never repair
        # schema while admitting an external tool's product-side effect.
        conn.execute("SELECT id,origin,schedule_task_id,peer_call_id,peer_bot_id,execution_owner,execution_lease_until FROM mybot_run LIMIT 0")
        conn.execute("SELECT id,owner_user_id,ref_bot_id FROM mybot_agent LIMIT 0")
        conn.execute("SELECT message_id,expert_call_id,direction FROM mybot_message_delivery LIMIT 0")
        return
    from .db import ensure_mybot_p2_schema

    ensure_mybot_p2_schema(conn)
    ensure_mybot_delivery_schema(conn)


def _admission_connection():
    from .service_role import durable_admission_required
    return transaction_scope() if durable_admission_required() else get_conn()


def _admit_spawned_run(conn,user_id,bot_id,run_id,text,origin):
    from .service_role import durable_admission_required,admit_new_run
    if durable_admission_required():
        admit_new_run(conn,user_id=user_id,bot_id=bot_id,run_id=run_id,text=text,origin=origin)
        conn.execute("UPDATE mybot_run SET status='queued' WHERE id=? AND execution_owner IS NULL",(run_id,))


def _owned_bots(conn, user_id: int) -> list[dict[str, Any]]:
    from .mybot_internal import public_bot_predicate
    rows = conn.execute(
        "SELECT id, name, enabled FROM mybot WHERE user_id = ? AND "+public_bot_predicate(conn)+" ORDER BY id",
        (int(user_id),),
    ).fetchall()
    out = []
    for row in rows:
        out.append(
            {
                "id": int(row["id"]),
                "name": str(row["name"] or ""),
                "enabled": bool(int(row["enabled"] or 0)),
            }
        )
    return out


def _resolve_target(conn, user_id: int, source_bot_id: int, bot_ref: str):
    ref = str(bot_ref or "").strip()
    if not ref:
        return None, "请说明要发给哪个 bot"
    bots = _owned_bots(conn, user_id)
    chosen = None
    if ref.isdigit():
        wanted = int(ref)
        chosen = next((item for item in bots if item["id"] == wanted), None)
    else:
        exact = [item for item in bots if item["name"] == ref]
        if not exact:
            folded = ref.casefold()
            exact = [item for item in bots if item["name"].casefold() == folded]
        chosen = exact[0] if exact else None
    if chosen is None:
        return None, "找不到这个 bot"
    if int(chosen["id"]) == int(source_bot_id):
        return None, "不能把消息发给自己"
    if not chosen["enabled"]:
        return None, "这个 bot 已停用"
    return chosen, ""


def _run_origin(conn, run_id: int) -> str:
    cols = table_columns(conn, "mybot_run") or set()
    if "origin" not in cols:
        return "message"
    row = conn.execute(
        "SELECT origin FROM mybot_run WHERE id = ?",
        (int(run_id),),
    ).fetchone()
    return str(_row_get(row, "origin") or "message").strip().lower() or "message"


def _already_sent(conn, sender_run_id: int, target_bot_id: int) -> str:
    cols = table_columns(conn, "mybot_agent") or set()
    if "ref_bot_id" not in cols or not table_columns(conn, "mybot_message_delivery"):
        return ""
    row = conn.execute(
        "SELECT d.expert_call_id FROM mybot_message_delivery d "
        "JOIN mybot_agent a ON a.id = d.agent_id "
        "WHERE d.message_id = ? AND d.direction = 'to' AND a.ref_bot_id = ? "
        "ORDER BY d.id DESC LIMIT 1",
        (int(sender_run_id), int(target_bot_id)),
    ).fetchone()
    return str(_row_get(row, "expert_call_id") or "")


def _stamp_peer(conn, run_id: int, call_id: str, peer_bot_id: int) -> None:
    cols = table_columns(conn, "mybot_run") or set()
    sets = []
    params: list[Any] = []
    if "peer_call_id" in cols:
        sets.append("peer_call_id = ?")
        params.append(call_id)
    if "peer_bot_id" in cols:
        sets.append("peer_bot_id = ?")
        params.append(int(peer_bot_id))
    if not sets:
        return
    params.append(int(run_id))
    conn.execute(
        "UPDATE mybot_run SET " + ", ".join(sets) + " WHERE id = ?",
        params,
    )


def _insert_run(
    conn,
    *,
    user_id: int,
    bot_id: int,
    text: str,
    origin: str,
    status: str,
    answer: str = "",
    peer_call_id: str = "",
    peer_bot_id: int | None = None,
) -> int:
    from .mybot_run_lifecycle import queued_lease_until
    from .mybot_delete import lock_owned_bot

    lock_owned_bot(conn, user_id, bot_id)

    cols = table_columns(conn, "mybot_run") or set()
    columns = ["user_id", "bot_id", "status", "user_message"]
    values: list[Any] = [int(user_id), int(bot_id), status, text]
    if status == "running" and "execution_lease_until" in cols:
        columns.append("execution_lease_until")
        values.append(queued_lease_until())
    if "origin" in cols:
        columns.append("origin")
        values.append(origin)
    if "answer" in cols and answer:
        columns.append("answer")
        values.append(answer)
    if "peer_call_id" in cols and peer_call_id:
        columns.append("peer_call_id")
        values.append(peer_call_id)
    if "peer_bot_id" in cols and peer_bot_id:
        columns.append("peer_bot_id")
        values.append(int(peer_bot_id))
    col_sql = ", ".join(columns)
    val_sql = ", ".join("?" for _ in columns)
    if status != "running" and "finished_at" in cols:
        col_sql += ", finished_at"
        val_sql += ", CURRENT_TIMESTAMP"
    cur = conn.execute(
        f"INSERT INTO mybot_run ({col_sql}) VALUES ({val_sql})",
        tuple(values),
    )
    run_id=int(cur.lastrowid)
    if status=="running":_admit_spawned_run(conn,user_id,bot_id,run_id,text,origin)
    return run_id


def _agent_for_bot(conn, *, user_id: int, bot_id: int) -> dict[str, Any] | None:
    cols = table_columns(conn, "mybot") or set()
    icon_expr = "icon" if "icon" in cols else "NULL AS icon"
    row = conn.execute(
        f"SELECT id, name, {icon_expr} FROM mybot WHERE id = ? AND user_id = ?",
        (int(bot_id), int(user_id)),
    ).fetchone()
    if row is None:
        return None
    from .mybot_delivery import _parse_bot_icon

    agent = ensure_peer_bot_agent(
        conn,
        user_id=int(user_id),
        bot_id=int(bot_id),
        display_name=str(row["name"] or ""),
        open_url=peer_bot_open_url(int(bot_id)),
    )
    if agent is None:
        return None
    icon = _parse_bot_icon(row["icon"] if "icon" in row.keys() else None)
    return serialize_delivery(
        {
            "direction": "to",
            "agent_id": int(agent["id"]),
            "kind": agent["kind"],
            "display_name": str(agent["display_name"] or row["name"] or ""),
            "icon_url": str(agent["icon_url"] or ""),
            "open_url": str(agent["open_url"] or ""),
            "expert_call_id": "",
            "ref_bot_id": int(bot_id),
            "face": {
                "id": int(bot_id),
                "name": str(row["name"] or ""),
                "icon": icon,
            },
        }
    )["agent"]


def _deliver_tracked_peer(
    *,
    user_id: int,
    bot_id: int,
    run_id: int,
    bot: str,
    message: str,
    spawn: bool = True,
) -> dict[str, Any]:
    """把当前 bot 的一条消息交给同用户的另一个 bot。幂等于 (run, 目标)。"""

    task = _clip(message)
    if not task:
        return {"ok": False, "sent": False, "detail": "消息不能为空"}
    try:
        with _admission_connection() as conn:
            _ensure_peer_columns(conn)
            origin = _run_origin(conn, int(run_id))
            if origin in _BLOCKED_ORIGINS:
                return {
                    "ok": False,
                    "sent": False,
                    "detail": "这一轮不能再转发给别的 bot",
                }
            target, detail = _resolve_target(conn, int(user_id), int(bot_id), bot)
            if target is None:
                return {"ok": False, "sent": False, "detail": detail}
            existing = _already_sent(conn, int(run_id), int(target["id"]))
            if existing:
                return {
                    "ok": True,
                    "sent": True,
                    "duplicate": True,
                    "call_id": existing,
                    "bot_id": int(target["id"]),
                    "bot_name": target["name"],
                }
            call_id = new_peer_call_id()
            agent = ensure_peer_bot_agent(
                conn,
                user_id=int(user_id),
                bot_id=int(target["id"]),
                display_name=target["name"],
                open_url=peer_bot_open_url(int(target["id"])),
            )
            agent_id = int(agent["id"]) if agent is not None else None
            if not agent_id:
                return {"ok": False, "sent": False, "detail": "发送没有记下来"}
            _stamp_peer(conn, int(run_id), call_id, int(target["id"]))
            receiver_id = _insert_run(
                conn,
                user_id=int(user_id),
                bot_id=int(target["id"]),
                text=task,
                origin=PEER_ORIGIN,
                status="running",
                peer_call_id=call_id,
                peer_bot_id=int(bot_id),
            )
        sent = record_message_delivery(
            message_id=int(run_id),
            direction="to",
            expert_call_id=call_id,
            status=STATUS_SENT,
            user_id=int(user_id),
            bot_id=int(bot_id),
            agent_id=agent_id,
        )
        if not sent:
            return {"ok": False, "sent": False, "detail": "发送没有记下来"}
    except Exception:  # noqa: BLE001 - 工具失败要回给模型，不能冒充已发送
        logger.exception("peer message deliver failed run_id=%s", run_id)
        return {"ok": False, "sent": False, "detail": "发送失败"}
    if spawn and receiver_id:
        try:
            _spawn_receiver(receiver_id)
        except Exception:  # noqa: BLE001 - 行已经记下，投递结果不能再改成失败
            logger.exception("peer receiver spawn failed run_id=%s", receiver_id)
    return {
        "ok": True,
        "sent": True,
        "duplicate": False,
        "call_id": call_id,
        "run_id": receiver_id,
        "bot_id": int(target["id"]),
        "bot_name": target["name"],
    }


def _spawn_receiver(run_id: int) -> None:
    from .background_tasks import spawn_background_task
    from .mybot import enqueue_mybot_run
    from .mybot_events import publish_run_started_from_row

    publish_run_started_from_row(int(run_id))
    if not enqueue_mybot_run(
        int(run_id), name=f"mybot-peer-{int(run_id)}", spawner=spawn_background_task,
    ):
        raise RuntimeError("peer receiver could not be started")


def dispatch_explicit_mentions(
    *,
    user_id: int,
    bot_id: int,
    run_id: int,
    text: str,
    sender_name: str = "",
    spawn: bool = True,
) -> list[dict[str, Any]]:
    """用户原文里的 @其他bot 直接投递，不依赖模型是否调用工具。"""

    del sender_name
    try:
        with get_conn() as conn:
            _ensure_peer_columns(conn)
            bots = _owned_bots(conn, int(user_id))
    except Exception:  # noqa: BLE001
        logger.exception("peer mention lookup failed run_id=%s", run_id)
        return []
    hits = mentioned_bots(text, bots, source_id=int(bot_id))
    sent = []
    for hit in hits:
        body = strip_leading_mention(text, hit["name"])
        result = deliver_peer_message(
            user_id=int(user_id),
            bot_id=int(bot_id),
            run_id=int(run_id),
            bot=hit["name"],
            message=body,
            spawn=spawn,
        )
        sent.append(result)
    return sent


def reply_peer_to_sender(receiver_run_id: int, answer: str) -> bool:
    """接收方完成后，在发送方时间线追加一条新回复，不改原来的已发提示。"""

    body = _clip(answer, limit=200_000)
    if not body:
        return False
    try:
        with get_conn() as conn:
            _ensure_peer_columns(conn)
            cols = table_columns(conn, "mybot_run") or set()
            if "peer_call_id" not in cols or "origin" not in cols:
                return False
            row = conn.execute(
                "SELECT id, user_id, bot_id, origin, peer_call_id, peer_bot_id, status "
                "FROM mybot_run WHERE id = ?",
                (int(receiver_run_id),),
            ).fetchone()
            if row is None:
                return False
            if str(_row_get(row, "origin") or "") != PEER_ORIGIN:
                return False
            call_id = str(_row_get(row, "peer_call_id") or "").strip()
            sender_bot_id = _optional_int(_row_get(row, "peer_bot_id"))
            user_id = _optional_int(_row_get(row, "user_id"))
            receiver_bot_id = _optional_int(_row_get(row, "bot_id"))
            if not call_id or not sender_bot_id or not user_id or not receiver_bot_id:
                return False
            existing = conn.execute(
                "SELECT id FROM mybot_run WHERE user_id = ? AND bot_id = ? "
                "AND origin = ? AND peer_call_id = ? LIMIT 1",
                (user_id, sender_bot_id, PEER_REPLY_ORIGIN, call_id),
            ).fetchone()
            if existing is not None:
                return True
            receiver = conn.execute(
                "SELECT name FROM mybot WHERE id = ? AND user_id = ?",
                (receiver_bot_id, user_id),
            ).fetchone()
            agent = ensure_peer_bot_agent(
                conn,
                user_id=user_id,
                bot_id=receiver_bot_id,
                display_name=str(_row_get(receiver, "name") or ""),
                open_url=peer_bot_open_url(receiver_bot_id),
            )
            agent_id = int(agent["id"]) if agent is not None else None
            if not agent_id:
                return False
            reply_id = _insert_run(
                conn,
                user_id=user_id,
                bot_id=sender_bot_id,
                text=body,
                origin=PEER_REPLY_ORIGIN,
                status="succeeded",
                answer=body,
                peer_call_id=call_id,
                peer_bot_id=receiver_bot_id,
            )
        wrote = record_message_delivery(
            message_id=reply_id,
            direction="from",
            expert_call_id=call_id,
            status=STATUS_RECEIVED,
            user_id=user_id,
            bot_id=sender_bot_id,
            agent_id=agent_id,
        )
        if wrote:
            from .mybot_events import publish_run_finished_for

            publish_run_finished_for(
                run_id=reply_id,
                user_id=user_id,
                bot_id=sender_bot_id,
                status="succeeded",
            )
        return wrote
    except Exception:  # noqa: BLE001 - 回执失败不得挡住接收方自己的答案
        logger.exception("peer reply failed run_id=%s", receiver_run_id)
        return False


def peer_tips_for_runs(rows: Sequence[Any]) -> dict[int, dict[str, Any]]:
    """接收方运行没有 from 行（那一跳留给发送方的完成回复）。这里补「消息来自」。"""

    inbound = []
    for row in rows:
        origin = str(_row_get(row, "origin") or "")
        if origin != PEER_ORIGIN:
            continue
        call_id = str(_row_get(row, "peer_call_id") or "").strip()
        other = _optional_int(_row_get(row, "peer_bot_id"))
        user_id = _optional_int(_row_get(row, "user_id"))
        run_id = _optional_int(_row_get(row, "id"))
        if not call_id or not other or not user_id or not run_id:
            continue
        inbound.append((run_id, user_id, other, call_id))
    if not inbound:
        return {}
    tips: dict[int, dict[str, Any]] = {}
    with get_conn() as conn:
        _ensure_peer_columns(conn)
        for run_id, user_id, other, call_id in inbound:
            agent = _agent_for_bot(conn, user_id=user_id, bot_id=other)
            if not agent or not str(agent.get("name") or "").strip():
                continue
            tips[run_id] = {
                "call_id": call_id,
                "role": "inbound",
                "agent": agent,
            }
    return tips


def load_bot_peer_thread(
    *,
    user_id: int,
    bot_id: int,
    call_id: str,
) -> dict[str, Any] | None:
    """用 peer_call_id 把双方运行收成同一条只读对话。"""

    call_id = str(call_id or "").strip()
    if not call_id:
        return None
    with get_conn() as conn:
        _ensure_peer_columns(conn)
        cols = table_columns(conn, "mybot_run") or set()
        if "peer_call_id" not in cols:
            return None
        runs = conn.execute(
            "SELECT * FROM mybot_run WHERE user_id = ? AND peer_call_id = ? ORDER BY id",
            (int(user_id), call_id),
        ).fetchall()
    if not runs:
        return None
    involved = False
    receiver = None
    for row in runs:
        host = _optional_int(_row_get(row, "bot_id"))
        other = _optional_int(_row_get(row, "peer_bot_id"))
        if host == int(bot_id) or other == int(bot_id):
            involved = True
        if str(_row_get(row, "origin") or "") == PEER_ORIGIN:
            receiver = row
    if not involved or receiver is None:
        return None
    task = str(_row_get(receiver, "user_message") or "").strip()
    answer = str(_row_get(receiver, "answer") or "").strip()
    if not answer:
        for row in runs:
            if str(_row_get(row, "origin") or "") == PEER_REPLY_ORIGIN:
                answer = str(_row_get(row, "answer") or _row_get(row, "user_message") or "").strip()
                if answer:
                    break
    status = str(_row_get(receiver, "status") or "")
    if status == "failed":
        call_status = "failed"
    elif answer or status == "succeeded":
        call_status = "succeeded"
    else:
        call_status = "running"
    receiver_bot_id = _optional_int(_row_get(receiver, "bot_id"))
    sender_bot_id = _optional_int(_row_get(receiver, "peer_bot_id"))
    if int(bot_id) == receiver_bot_id:
        other_bot_id = sender_bot_id
    else:
        other_bot_id = receiver_bot_id
    if not other_bot_id:
        return None
    with get_conn() as conn:
        agent = _agent_for_bot(conn, user_id=int(user_id), bot_id=int(other_bot_id))
    if not agent:
        return None
    from .mybot_peer_thread import build_peer_thread

    return build_peer_thread(
        call_id=call_id,
        bot_id=int(bot_id),
        run_id=_optional_int(_row_get(receiver, "id")),
        session_id="",
        call_status=call_status,
        run_status=status,
        request_json={"input_text": task} if task else None,
        answer_json={"text": answer, "cards": []} if answer and call_status != "failed" else None,
        run_answer=answer if call_status != "failed" else "",
        has_from=bool(answer) and call_status != "failed",
        agent=agent,
    )


def peer_receipt(payload: dict[str, Any]) -> str:
    body = {"ok": False, "delivered": False}
    body.update(payload)
    body["ok"] = bool(body.get("ok"))
    body["delivered"] = bool(body.get("delivered"))
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def peer_user_message(source_name: str, body: str) -> str:
    name = str(source_name or "").strip() or "bot"
    text = str(body or "").strip()
    return f"来自「{name}」的消息：\n{text}"


def _detail_for(mention: BotMention) -> str:
    if mention.status == "self":
        return "不能给当前这个 bot 发消息。"
    if mention.status == "disabled" and mention.bot is not None:
        name = mention.bot.name.strip() or f"bot {mention.bot.id}"
        return f"「{name}」已停用，消息没有发出。"
    if mention.status == "ambiguous":
        names = "、".join(
            f"「{bot.name.strip() or f'bot {bot.id}'}」"
            for bot in list(mention.candidates)[:8]
        )
        return f"你有多只 bot：{names}。请说明要发给哪一只。"
    if mention.status == "unavailable":
        return "其他 bot 都已停用，消息没有发出。"
    if mention.status == "missing":
        label = mention.token.strip()
        if label:
            return f"没有找到名为「{label}」的其他 bot。"
        return "请说明要发给哪一只 bot。"
    return "没有找到要发送的 bot。"


def _too_many(conn, *, user_id: int, target_bot_id: int) -> str:
    from .time_semantics import format_utc_storage, utc_now

    cols = table_columns(conn, "mybot_run") or set()
    if "origin" not in cols or "created_at" not in cols:
        return ""
    cutoff = format_utc_storage(utc_now() - timedelta(seconds=_WINDOW_SEC))
    target_row = conn.execute(
        "SELECT COUNT(*) AS n FROM mybot_run "
        "WHERE user_id = ? AND bot_id = ? AND origin = ? AND created_at >= ?",
        (int(user_id), int(target_bot_id), PEER_ORIGIN, cutoff),
    ).fetchone()
    if int(target_row["n"] or 0) >= _TARGET_MAX:
        return "发给这只 bot 太频繁，请稍后再试。"
    user_row = conn.execute(
        "SELECT COUNT(*) AS n FROM mybot_run "
        "WHERE user_id = ? AND origin = ? AND created_at >= ?",
        (int(user_id), PEER_ORIGIN, cutoff),
    ).fetchone()
    if int(user_row["n"] or 0) >= _USER_MAX:
        return "发给其他 bot 太频繁，请稍后再试。"
    return ""


def _insert_peer_run(
    conn,
    *,
    user_id: int,
    target_bot_id: int,
    message: str,
) -> int:
    from .time_semantics import format_utc_storage
    from .mybot_run_lifecycle import queued_lease_until
    from .mybot_delete import lock_owned_bot

    lock_owned_bot(conn, user_id, target_bot_id)

    cols = table_columns(conn, "mybot_run") or set()
    columns = ["user_id", "bot_id", "status", "user_message"]
    values: list[Any] = [int(user_id), int(target_bot_id), "running", message]
    if "execution_lease_until" in cols:
        columns.append("execution_lease_until")
        values.append(queued_lease_until())
    if "origin" in cols:
        columns.append("origin")
        values.append(PEER_ORIGIN)
    if "created_at" in cols:
        columns.append("created_at")
        values.append(format_utc_storage())
    placeholders = ", ".join("?" for _ in columns)
    cur = conn.execute(
        f"INSERT INTO mybot_run ({', '.join(columns)}) VALUES ({placeholders})",
        tuple(values),
    )
    run_id=int(cur.lastrowid)
    _admit_spawned_run(conn,user_id,target_bot_id,run_id,message,PEER_ORIGIN)
    return run_id


def _mark_failed(run_id: int, detail: str) -> None:
    try:
        with get_conn() as conn:
            conn.execute(
                "UPDATE mybot_run SET status = 'failed', error = ? WHERE id = ?",
                (detail[:500], int(run_id)),
            )
    except Exception:
        logger.warning("mybot peer run fail mark skipped", exc_info=True)


def _enqueue_peer_run(run_id: int) -> None:
    _spawn_receiver(int(run_id))


def _deliver_peer_receipt(
    *,
    user_id: int,
    source_bot_id: int,
    target: str,
    message: str,
    bots: list[BotRef] | None = None,
    enqueue: bool | Callable[[int], None] | None = True,
    source_run_id: int | None = None,
) -> str:
    """#212 回执。enqueue=False 时只落库。有来源运行时同时记下已发提示。"""

    body = str(message or "").strip()
    if not body:
        return peer_receipt({"code": "empty", "detail": "请写上要发给对方的内容。"})
    body = body[:_BODY_LIMIT]
    try:
        owned = list(bots) if bots is not None else list_owned_bots(int(user_id))
    except Exception:
        logger.warning("mybot peer bot list failed", exc_info=True)
        return peer_receipt({"code": "internal", "detail": "暂时列不出你的 bot，消息没有发出。"})
    source = next((bot for bot in owned if bot.id == int(source_bot_id)), None)
    if source is None:
        return peer_receipt({"code": "invalid_request", "detail": "当前 bot 不存在，消息没有发出。"})
    mention = resolve_send_target(target, owned, int(source_bot_id))
    if mention.status != "resolved" or mention.bot is None:
        code = mention.status if mention.status in {
            "self",
            "disabled",
            "ambiguous",
            "unavailable",
            "missing",
        } else "missing"
        return peer_receipt({"code": code, "detail": _detail_for(mention)})
    target_bot = mention.bot
    call_id = ""
    agent_id = None
    try:
        with _admission_connection() as conn:
            limited = _too_many(
                conn, user_id=int(user_id), target_bot_id=int(target_bot.id)
            )
            if limited:
                return peer_receipt({"code": "rate_limit", "detail": limited})
            _ensure_peer_columns(conn)
            # @ 直投已经按 (来源运行, 目标) 记过一笔时，工具再调一次不能另开对话。
            if source_run_id:
                existing = _already_sent(
                    conn, int(source_run_id), int(target_bot.id)
                )
                if existing:
                    name = target_bot.name.strip() or f"bot {target_bot.id}"
                    return peer_receipt(
                        {
                            "ok": True,
                            "delivered": True,
                            "duplicate": True,
                            "bot_id": int(target_bot.id),
                            "bot_name": name,
                            "call_id": existing,
                            "detail": f"已发给「{name}」。对方会在自己的对话里处理。",
                        }
                    )
            stored = peer_user_message(source.name, body)
            run_id = _insert_peer_run(
                conn,
                user_id=int(user_id),
                target_bot_id=int(target_bot.id),
                message=stored,
            )
            call_id = new_peer_call_id()
            _stamp_peer(conn, run_id, call_id, int(source_bot_id))
            if source_run_id:
                _stamp_peer(conn, int(source_run_id), call_id, int(target_bot.id))
                agent = ensure_peer_bot_agent(
                    conn,
                    user_id=int(user_id),
                    bot_id=int(target_bot.id),
                    display_name=target_bot.name,
                    open_url=peer_bot_open_url(int(target_bot.id)),
                )
                agent_id = int(agent["id"]) if agent is not None else None
    except Exception:
        logger.warning("mybot peer insert failed", exc_info=True)
        return peer_receipt({"code": "internal", "detail": "消息没有写入对方对话。"})
    if source_run_id and call_id and agent_id:
        record_message_delivery(
            message_id=int(source_run_id),
            direction="to",
            expert_call_id=call_id,
            status=STATUS_SENT,
            user_id=int(user_id),
            bot_id=int(source_bot_id),
            agent_id=agent_id,
        )

    starter: Callable[[int], None] | None
    if enqueue is False or enqueue is None:
        starter = None
    elif enqueue is True:
        starter = _enqueue_peer_run
    else:
        starter = enqueue
    if starter is not None:
        try:
            starter(run_id)
        except Exception:
            logger.warning("mybot peer enqueue failed run_id=%s", run_id, exc_info=True)
            detail = "消息已记下，但对方暂时没有开始处理。"
            _mark_failed(run_id, detail)
            return peer_receipt(
                {
                    "code": "enqueue_failed",
                    "detail": detail,
                    "bot_id": int(target_bot.id),
                    "bot_name": target_bot.name,
                    "run_id": run_id,
                }
            )
    name = target_bot.name.strip() or f"bot {target_bot.id}"
    return peer_receipt(
        {
            "ok": True,
            "delivered": True,
            "bot_id": int(target_bot.id),
            "bot_name": name,
            "run_id": run_id,
            "detail": f"已发给「{name}」。对方会在自己的对话里处理。",
        }
    )


def deliver_peer_message(
    *,
    user_id: int,
    message: str,
    source_bot_id: int | None = None,
    target: str = "",
    bots: list[BotRef] | None = None,
    enqueue: bool | Callable[[int], None] | None = True,
    source_run_id: int | None = None,
    bot_id: int | None = None,
    run_id: int | None = None,
    bot: str = "",
    spawn: bool | None = None,
) -> str | dict[str, Any]:
    """#212 用 source_bot_id 收回执字符串；本 PR 用 bot_id/run_id 收追加提示。"""

    if source_bot_id is not None:
        return _deliver_peer_receipt(
            user_id=int(user_id),
            source_bot_id=int(source_bot_id),
            target=target,
            message=message,
            bots=bots,
            enqueue=enqueue,
            source_run_id=source_run_id,
        )
    return _deliver_tracked_peer(
        user_id=int(user_id),
        bot_id=int(bot_id),
        run_id=int(run_id),
        bot=bot or target,
        message=message,
        spawn=True if spawn is None else bool(spawn),
    )
