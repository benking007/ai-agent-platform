# -*- coding: utf-8 -*-
"""自动化任务写入硬闸。

两条规则都在这里，不靠提示词：

1. 非用户消息回合不能成为创建任务的指令。定时 / 唤醒、到价命中后的
   ``workflow_notify``、peer、系统重试、``schedule_requeue`` 以及任何
   不是 ``message`` 的来源，都不得新建或改写 ``automation_task``。
2. 即使用户本轮说了盯盘或定时，也不得静默 INSERT。先落一条待确认记录，
   用户调用确认接口把它标成 ``user_http`` 之后，才允许新建或同条件复用。

模型参数里的 ``confirm=true`` 不是审批。审批只认本表里
``actor=user_http`` 且 ``status=approved`` 的行。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

logger = logging.getLogger(__name__)

# 这些来源都不是用户刚发出的那条消息。空白来源也不算 message。
SELF_TALK_ORIGINS = frozenset(
    {
        "schedule",
        "wake",
        "webhook",
        "peer",
        "peer_reply",
        "workflow_notify",
        "retry",
        "system",
        "system_retry",
        "requeue",
        "schedule_requeue",
    }
)
TASK_WRITE_TOOLS = frozenset(
    {
        "create_bot_schedule",
        "create_bot_price_alert",
        "migrate_prompt_price_watch",
    }
)
_USER_ORIGIN = "message"
_ACTOR_USER = "user_http"
_ACTOR_PROPOSAL = "proposal"
_KIND_TITLES = {
    "price_alert": "到价提醒",
    "schedule": "定时任务",
    "migrate": "迁移盯盘",
}
_PENDING_ACTIONS = (
    {"action": "confirm", "label": "确认"},
    {"action": "cancel", "label": "取消"},
)


class SelfTalkDenied(Exception):
    """bot 自己的回合试图写自动化任务。"""

    code = "self_talk_forbidden"

    def __init__(self, message: str | None = None):
        self.message = message or (
            "这一轮不是用户发出的消息，不能创建、复用或修改自动化任务。"
            "定时唤醒、到价命中后的回合、bot 互发、系统重试和补跑都不行。"
        )
        super().__init__(self.message)


class ApprovalRequired(Exception):
    """还没有用户确认记录，拒绝写入。``card`` 是给用户看的确认卡。"""

    code = "approval_required"

    def __init__(self, card: dict | None = None):
        payload = dict(card or {})
        payload.setdefault("ok", False)
        payload.setdefault("created", False)
        payload.setdefault("approval_required", True)
        payload.setdefault("code", self.code)
        payload.setdefault("message", "需要用户确认后才能写入自动化任务。")
        self.card = payload
        self.message = str(payload["message"])
        super().__init__(self.message)


@dataclass(frozen=True)
class TurnView:
    origin: str
    user_message: bool
    schedule_wake: bool
    peer_message: bool
    schedule_requeue: bool


USER_TURN = TurnView(
    origin=_USER_ORIGIN,
    user_message=True,
    schedule_wake=False,
    peer_message=False,
    schedule_requeue=False,
)


def describe_turn(
    *,
    origin: str | None,
    schedule_wake: bool = False,
    peer_message: bool = False,
    schedule_requeue: bool = False,
) -> TurnView:
    """只有明确的 ``message`` 且不带自唤醒标记，才是用户回合。"""

    origin_norm = str(origin or "").strip().lower()
    self_talk = (
        bool(schedule_wake)
        or bool(peer_message)
        or bool(schedule_requeue)
        or origin_norm != _USER_ORIGIN
    )
    return TurnView(
        origin=origin_norm,
        user_message=not self_talk,
        schedule_wake=bool(schedule_wake),
        peer_message=bool(peer_message),
        schedule_requeue=bool(schedule_requeue),
    )


def turn_from_tool_args(args: dict | None) -> TurnView:
    """只信运行时盖章。模型自己塞的 ``_user_turn`` 在绑定阶段会被丢掉。"""

    source = args if isinstance(args, dict) else {}
    if source.get("_turn_trusted") is not True:
        return describe_turn(origin="untrusted")
    return TurnView(
        origin=str(source.get("_turn_origin") or ""),
        user_message=bool(source.get("_user_turn")),
        schedule_wake=bool(source.get("_schedule_wake")),
        peer_message=bool(source.get("_peer_message")),
        schedule_requeue=bool(source.get("_schedule_requeue")),
    )


def refuse_unless_user_turn(turn: TurnView | None) -> None:
    if turn is not None and not turn.user_message:
        raise SelfTalkDenied()


def condition_key(material: str) -> str:
    return hashlib.sha256(str(material or "").encode("utf-8")).hexdigest()


def fingerprint_for(condition: tuple) -> str:
    """确认记录和 #230/#233 的去重键用同一串，避免同条件另插一行。"""

    return condition_key(
        json.dumps(list(condition), ensure_ascii=False, separators=(",", ":"), default=str)
    )


def task_requeue_pending(task_id: int | None) -> bool:
    """补跑标记还在时，这一拍唤醒也是系统回合，不是用户消息。"""

    if not task_id:
        return False
    try:
        from .db import get_conn, table_columns

        with get_conn() as conn:
            if "schedule_requeue_pending" not in table_columns(conn, "automation_task"):
                return False
            row = conn.execute(
                "SELECT schedule_requeue_pending FROM automation_task WHERE id = ?",
                (int(task_id),),
            ).fetchone()
    except Exception:
        logger.info("schedule requeue flag lookup skipped", exc_info=True)
        return False
    if row is None:
        return False
    try:
        return int(row["schedule_requeue_pending"] or 0) == 1
    except (TypeError, ValueError, KeyError):
        return False


def ensure_mybot_task_approval_table(conn) -> None:
    """旧库补表。不改已有 ``automation_task`` 行。"""

    from .db import _is_mysql_conn, table_columns

    # DDL must not run while confirm_task_approval holds its transaction/row
    # lock: MySQL would implicitly commit even an existing CREATE IF NOT EXISTS.
    if table_columns(conn, "mybot_task_approval"):
        return

    if _is_mysql_conn(conn):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS mybot_task_approval ("
            "id BIGINT NOT NULL AUTO_INCREMENT, "
            "user_id BIGINT NOT NULL, "
            "bot_id BIGINT NOT NULL, "
            "kind VARCHAR(32) NOT NULL, "
            "fingerprint CHAR(64) NOT NULL, "
            "payload_json MEDIUMTEXT NOT NULL, "
            "card_text TEXT NOT NULL, "
            "status VARCHAR(16) NOT NULL, "
            "reuse_task_id BIGINT NULL, "
            "actor VARCHAR(32) NOT NULL, "
            "run_id BIGINT NULL, "
            "task_id BIGINT NULL, "
            "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
            "approved_at DATETIME NULL, "
            "consumed_at DATETIME NULL, "
            "PRIMARY KEY (id), "
            "KEY idx_mybot_task_approval_open (user_id, bot_id, kind, fingerprint, status)"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
        )
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS mybot_task_approval ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "user_id INTEGER NOT NULL, "
        "bot_id INTEGER NOT NULL, "
        "kind TEXT NOT NULL, "
        "fingerprint TEXT NOT NULL, "
        "payload_json TEXT NOT NULL, "
        "card_text TEXT NOT NULL, "
        "status TEXT NOT NULL, "
        "reuse_task_id INTEGER, "
        "actor TEXT NOT NULL, "
        "run_id INTEGER, "
        "task_id INTEGER, "
        "created_at TEXT NOT NULL DEFAULT (datetime('now')), "
        "approved_at TEXT, "
        "consumed_at TEXT"
        ")"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_mybot_task_approval_open "
        "ON mybot_task_approval(user_id, bot_id, kind, fingerprint, status)"
    )


def lookup_approved(
    user_id: int,
    bot_id: int,
    kind: str,
    fingerprint: str,
) -> dict | None:
    """只返回用户已经确认、还没消费的记录。提案行不算。"""

    from .db import get_conn

    with get_conn() as conn:
        ensure_mybot_task_approval_table(conn)
        row = conn.execute(
            "SELECT * FROM mybot_task_approval "
            "WHERE user_id = ? AND bot_id = ? AND kind = ? AND fingerprint = ? "
            "AND status = 'approved' AND actor = ? AND consumed_at IS NULL "
            "ORDER BY id DESC LIMIT 1",
            (int(user_id), int(bot_id), str(kind), str(fingerprint), _ACTOR_USER),
        ).fetchone()
    return _row_dict(row) if row is not None else None


def consume_approval(approval_id: int, task_id: int) -> None:
    from .db import get_conn
    from .time_semantics import format_utc_storage

    with get_conn() as conn:
        ensure_mybot_task_approval_table(conn)
        conn.execute(
            "UPDATE mybot_task_approval SET status = 'consumed', consumed_at = ?, "
            "task_id = ? WHERE id = ? AND status = 'approved'",
            (format_utc_storage(), int(task_id), int(approval_id)),
        )


def _linked_run_id(run_id: int | None) -> int | None:
    if not run_id:
        return None
    try:
        value = int(run_id)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def approval_card_view(row: dict) -> dict:
    """聊天里的任务确认卡。同一条审批记录始终是这个形状。

    ``pending`` 才能点确认 / 取消。已确认、已消费、已拒绝只展示结果。
    """

    status = str(row.get("status") or "pending")
    kind = str(row.get("kind") or "")
    summary = str(row.get("card_text") or row.get("message") or "").strip()
    if not summary:
        summary = "需要用户确认后才能写入自动化任务。"
    if kind == "price_alert":
        from .price_alert_compile import humanize_stored_price_alert_card

        summary = humanize_stored_price_alert_card(
            summary,
            row.get("payload_json") if row.get("payload_json") is not None else row.get("payload"),
            status=status,
        )
    pending = status == "pending"
    try:
        approval_id = int(row.get("id") if row.get("id") is not None else row.get("approval_id"))
    except (TypeError, ValueError):
        approval_id = 0
    reuse = row.get("reuse_task_id")
    try:
        reuse_id = int(reuse) if reuse else None
    except (TypeError, ValueError):
        reuse_id = None
    card = {
        "type": "task_approval",
        "ok": False,
        "created": status == "consumed",
        "approval_required": pending,
        "code": "approval_required" if pending else status,
        "approval_id": approval_id,
        "status": status,
        "kind": kind,
        "title": _KIND_TITLES.get(kind, "任务确认"),
        "summary": summary,
        "message": summary,
        "actions": [dict(item) for item in _PENDING_ACTIONS] if pending else [],
        "reuse_task_id": reuse_id,
    }
    task_id = row.get("task_id")
    try:
        if task_id:
            card["task_id"] = int(task_id)
    except (TypeError, ValueError):
        pass
    return card


def stage_approval(
    *,
    user_id: int,
    bot_id: int,
    kind: str,
    fingerprint: str,
    payload: dict,
    message: str,
    reuse_task_id: int | None = None,
    run_id: int | None = None,
) -> dict:
    """同一条件已有待确认记录时复用那一行，不堆重复提案，也不写任务。"""

    from .db import get_conn

    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    text = str(message or "").strip() or "需要用户确认后才能写入自动化任务。"
    reuse = int(reuse_task_id) if reuse_task_id else None
    linked_run = _linked_run_id(run_id)
    with get_conn() as conn:
        ensure_mybot_task_approval_table(conn)
        from .mybot_delete import lock_owned_bot
        lock_owned_bot(conn, int(user_id), int(bot_id))
        existing = conn.execute(
            "SELECT id FROM mybot_task_approval "
            "WHERE user_id = ? AND bot_id = ? AND kind = ? AND fingerprint = ? "
            "AND status = 'pending' ORDER BY id DESC LIMIT 1",
            (int(user_id), int(bot_id), str(kind), str(fingerprint)),
        ).fetchone()
        if existing is not None:
            approval_id = int(existing["id"])
            # 没有新的对话回合时保留原来的 run_id，避免旁路提案把聊天卡摘掉。
            if linked_run is None:
                conn.execute(
                    "UPDATE mybot_task_approval SET payload_json = ?, card_text = ?, "
                    "reuse_task_id = ? WHERE id = ? AND status = 'pending'",
                    (body, text, reuse, approval_id),
                )
            else:
                conn.execute(
                    "UPDATE mybot_task_approval SET payload_json = ?, card_text = ?, "
                    "reuse_task_id = ?, run_id = ? WHERE id = ? AND status = 'pending'",
                    (body, text, reuse, linked_run, approval_id),
                )
        else:
            cur = conn.execute(
                "INSERT INTO mybot_task_approval ("
                "user_id, bot_id, kind, fingerprint, payload_json, card_text, "
                "status, reuse_task_id, actor, run_id"
                ") VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
                (
                    int(user_id),
                    int(bot_id),
                    str(kind),
                    str(fingerprint),
                    body,
                    text,
                    reuse,
                    _ACTOR_PROPOSAL,
                    linked_run,
                ),
            )
            approval_id = int(cur.lastrowid)
    return approval_card_view(
        {
            "id": approval_id,
            "kind": str(kind),
            "status": "pending",
            "card_text": text,
            "reuse_task_id": reuse,
        }
    )


def open_user_approval(user_id: int, bot_id: int, approval_id: int) -> dict:
    """用户确认接口把提案标成 ``user_http``。模型调不到这里。"""

    from .db import get_conn
    from .time_semantics import format_utc_storage

    with get_conn() as conn:
        ensure_mybot_task_approval_table(conn)
        row = conn.execute(
            "SELECT * FROM mybot_task_approval WHERE id = ? AND user_id = ? AND bot_id = ?",
            (int(approval_id), int(user_id), int(bot_id)),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="确认记录不存在")
        current = _row_dict(row)
        status = str(current.get("status") or "")
        if status == "consumed" and current.get("task_id"):
            current["already_consumed"] = True
            return current
        if status == "pending":
            conn.execute(
                "UPDATE mybot_task_approval SET status = 'approved', actor = ?, "
                "approved_at = ? WHERE id = ? AND user_id = ? AND status = 'pending'",
                (
                    _ACTOR_USER,
                    format_utc_storage(),
                    int(approval_id),
                    int(user_id),
                ),
            )
        elif status != "approved":
            raise HTTPException(status_code=409, detail="这条确认不能再用")
        fresh = conn.execute(
            "SELECT * FROM mybot_task_approval WHERE id = ?",
            (int(approval_id),),
        ).fetchone()
    opened = _row_dict(fresh)
    if str(opened.get("actor") or "") != _ACTOR_USER or str(opened.get("status") or "") != "approved":
        raise HTTPException(status_code=409, detail="用户确认没有生效")
    return opened


def confirm_task_approval(user_id: int, bot_id: int, approval_id: int) -> dict:
    """用户确认后落库。已消费过则返回当时的任务，不另建。"""

    from .db import _is_mysql_conn, get_conn, transaction_scope

    with get_conn() as conn:
        ensure_mybot_task_approval_table(conn)
    with transaction_scope() as conn:
        # SQLite BEGIN IMMEDIATE serializes writers. MySQL locks this owner's
        # approval row; another process waits and then sees consumed, not approved.
        conn.execute(
            "SELECT id FROM mybot_task_approval WHERE id = ? AND user_id = ? AND bot_id = ?"
            + (" FOR UPDATE" if _is_mysql_conn(conn) else ""),
            (int(approval_id), int(user_id), int(bot_id)),
        ).fetchone()
        return _commit_task_approval(user_id, bot_id, approval_id)


def _commit_task_approval(user_id: int, bot_id: int, approval_id: int) -> dict:
    """Called under the same transaction as approval consumption and task writes."""

    approval = open_user_approval(user_id, bot_id, approval_id)
    if approval.get("already_consumed") and approval.get("task_id"):
        return _consumed_task_view(int(user_id), int(bot_id), approval)
    payload = _payload(approval)
    kind = str(approval.get("kind") or "")
    if kind == "price_alert":
        from .price_alert_compile import commit_approved_price_alert

        return commit_approved_price_alert(int(user_id), int(bot_id), payload, approval)
    if kind == "schedule":
        from .mybot_schedules import commit_approved_schedule

        return commit_approved_schedule(int(user_id), int(bot_id), payload, approval)
    if kind == "migrate":
        from .price_alert_migrate import commit_approved_migration

        return commit_approved_migration(int(user_id), int(bot_id), payload, approval)
    raise HTTPException(status_code=400, detail="未知的确认类型")


def reject_task_approval(user_id: int, bot_id: int, approval_id: int) -> dict:
    """用户取消一张还没落库的确认卡。已拒绝再点一次仍返回这张卡。"""

    from .db import get_conn

    with get_conn() as conn:
        ensure_mybot_task_approval_table(conn)
        row = conn.execute(
            "SELECT * FROM mybot_task_approval WHERE id = ? AND user_id = ? AND bot_id = ?",
            (int(approval_id), int(user_id), int(bot_id)),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="确认记录不存在")
        current = _row_dict(row)
        status = str(current.get("status") or "")
        if status == "pending":
            conn.execute(
                "UPDATE mybot_task_approval SET status = 'rejected' "
                "WHERE id = ? AND user_id = ? AND status = 'pending'",
                (int(approval_id), int(user_id)),
            )
        elif status != "rejected":
            raise HTTPException(status_code=409, detail="这条确认已经处理过，不能取消")
        fresh = conn.execute(
            "SELECT * FROM mybot_task_approval WHERE id = ?",
            (int(approval_id),),
        ).fetchone()
    return approval_card_view(_row_dict(fresh))


def task_approvals_for_runs(
    user_id: int,
    bot_id: int,
    run_ids: list[int],
    *,
    include_unlinked_pending: bool = False,
) -> dict[int, list[dict]]:
    """按对话回合挂确认卡。同一 ``approval_id`` 只挂在当前 ``run_id`` 上。

    旧数据没有 ``run_id`` 时，待确认的卡挂到本页最新一条，避免刷不出来。
    翻更早的历史页不再重复挂，前端也会按 ``approval_id`` 去重。
    """

    ids: list[int] = []
    for raw in run_ids:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value > 0:
            ids.append(value)
    if not ids:
        return {}
    from .db import get_conn

    placeholders = ",".join("?" for _ in ids)
    with get_conn() as conn:
        ensure_mybot_task_approval_table(conn)
        rows = conn.execute(
            "SELECT * FROM mybot_task_approval "
            f"WHERE user_id = ? AND bot_id = ? AND run_id IN ({placeholders}) "
            "ORDER BY id",
            (int(user_id), int(bot_id), *ids),
        ).fetchall()
        unlinked = []
        if include_unlinked_pending:
            unlinked = conn.execute(
                "SELECT * FROM mybot_task_approval "
                "WHERE user_id = ? AND bot_id = ? AND run_id IS NULL "
                "AND status = 'pending' ORDER BY id LIMIT 20",
                (int(user_id), int(bot_id)),
            ).fetchall()
    grouped: dict[int, list[dict]] = {}
    seen: set[int] = set()
    for row in rows:
        item = _row_dict(row)
        try:
            rid = int(item.get("run_id") or 0)
            approval_id = int(item.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if rid <= 0 or approval_id <= 0 or approval_id in seen:
            continue
        seen.add(approval_id)
        grouped.setdefault(rid, []).append(approval_card_view(item))
    if unlinked:
        host = max(ids)
        for row in unlinked:
            item = _row_dict(row)
            try:
                approval_id = int(item.get("id") or 0)
            except (TypeError, ValueError):
                continue
            if approval_id <= 0 or approval_id in seen:
                continue
            seen.add(approval_id)
            grouped.setdefault(host, []).append(approval_card_view(item))
    return grouped


def find_reusable_task_id(
    user_id: int,
    bot_id: int,
    kind: str,
    fingerprint: str,
    *,
    exclude_task_id: int | None = None,
) -> int | None:
    """同条件的 active / paused 任务。命中后仍须写进确认卡，确认后才复用。"""

    if kind not in {"price_alert", "schedule"}:
        return None
    from .db import get_conn

    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM automation_task "
            "WHERE user_id = ? AND bot_id = ? AND status IN ('active', 'paused') "
            "ORDER BY id DESC",
            (int(user_id), int(bot_id)),
        ).fetchall()
    for row in rows:
        task_id = int(row["id"])
        if exclude_task_id is not None and task_id == int(exclude_task_id):
            continue
        if _task_fingerprint(row, kind) == fingerprint:
            return task_id
    return None


def schedule_material(schedule_value: str, plan_type: str, prompt: str) -> str:
    return "\n".join(
        [
            "schedule",
            str(schedule_value or "").strip(),
            str(plan_type or "").strip().lower(),
            " ".join(str(prompt or "").split()),
        ]
    )


def assert_user_grant(approval: dict, *, kind: str, fingerprint: str) -> None:
    if str(approval.get("actor") or "") != _ACTOR_USER:
        raise ApprovalRequired(
            {"message": "模型不能代替用户确认。需要用户确认后才能写入自动化任务。"}
        )
    if str(approval.get("status") or "") != "approved":
        raise ApprovalRequired(
            {"message": "需要用户确认后才能写入自动化任务。"}
        )
    if str(approval.get("kind") or "") != kind or str(approval.get("fingerprint") or "") != fingerprint:
        raise HTTPException(status_code=409, detail="确认内容与要写入的任务不一致")


def _payload(approval: dict) -> dict:
    raw = approval.get("payload_json") or approval.get("payload") or "{}"
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(str(raw))
    except json.JSONDecodeError:
        parsed = {}
    return parsed if isinstance(parsed, dict) else {}


def _row_dict(row) -> dict:
    if row is None:
        return {}
    if isinstance(row, dict):
        return dict(row)
    return {key: row[key] for key in row.keys()}


def _parse_json(raw: Any) -> Any:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _task_fingerprint(row, kind: str) -> str | None:
    keys = row.keys() if hasattr(row, "keys") else []
    definition = _parse_json(row["definition"]) if "definition" in keys else None
    if isinstance(definition, dict):
        stored = str(definition.get("mybot_condition_key") or "").strip()
        if stored:
            return stored
    if kind != "schedule":
        return None
    value = str(row["schedule_value"] or "").strip() if "schedule_value" in keys else ""
    if not value:
        return None
    plan = ""
    if "plan_type" in keys:
        plan = str(row["plan_type"] or "").strip().lower()
    if plan not in {"once", "repeat", "manual"} and isinstance(definition, dict):
        plan = str(definition.get("plan_type") or "").strip().lower()
    if plan not in {"once", "repeat", "manual"}:
        plan = "repeat"
    prompt = str(row["prompt"] or "") if "prompt" in keys else ""
    return condition_key(schedule_material(value, plan, prompt))


def _consumed_task_view(user_id: int, bot_id: int, approval: dict) -> dict:
    from .automation import _row_to_dict
    from .db import get_conn
    from .mybot_schedules import _schedule_item

    task_id = int(approval["task_id"])
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ? AND user_id = ? AND bot_id = ?",
            (task_id, int(user_id), int(bot_id)),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="确认过的任务已经不在了")
    item = _schedule_item(_row_to_dict(row))
    item["reused"] = True
    item["approval_id"] = int(approval["id"])
    item["message"] = f"已按确认处理任务 {task_id}，没有另建。"
    if str(approval.get("kind") or "") == "migrate":
        item["applied"] = True
        item["new_task_id"] = task_id
    return item
