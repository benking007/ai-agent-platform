# -*- coding: utf-8 -*-
"""mybot 独立站点的注册表和运行记录。

bot_id 只来自路径和数据库，不接受请求体里的 bot 身份。
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import mimetypes
import re
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .answer_cards import reader_markdown_from_cards
from .library_page import persist_turn_library_page, present_stored_answer, strip_library_page_markup
from .auth import get_current_user
from .background_tasks import spawn_background_task
from .chat_proposal import persist_proposal_from_answer, _proposal_view
from .db import _is_mysql_conn, get_conn, table_columns, transaction_scope
from .mybot_work_agreement import WorkAgreement, decode_agreement, validate_binding
from .expert import ExpertCallError, create_expert_call
from .invest_session import (
    finish_dispatch_invest_session,
    formal_session_ids_for_runs,
    release_unlinked_invest_session,
    resolve_dispatch_invest_session,
)
from .mybot_delivery import (
    deliveries_for_run,
    delivery_for_run,
    load_deliveries_for_messages,
    mybot_session_id,
)
from .mybot_expert_calls import expert_call_stats, list_expert_calls
from .automation import AutomationPatch
from .mybot_schedules import (
    ScheduleCreateIn,
    ScheduleEnabledPatch,
    list_schedules,
    propose_bot_schedule,
    set_schedule_enabled,
)
from .mybot_peer_message import PEER_ORIGIN
from .mybot_peer_thread import load_peer_thread
from .mybot_decision import (
    annotate_expert_gate,
    jev_demoted,
    maybe_record_shadow_decision,
    record_jev_demoted_audit,
)
from .mybot_llm_decision import confirm_expert_candidate
from .mybot_dispatch import (
    brief_request_meta,
    compose_dispatch_brief,
    expert_dispatch_system_extra,
    fallback_dispatch_brief,
)
from .mybot_progress import (
    PHASE_COMPLETE,
    PHASE_DISPATCH,
    emit_progress_ack,
    progress_notes_for_api,
)
from .mybot_history import (
    assemble_history_pack,
    history_pack_enabled,
    merge_history_pack_audit,
    persist_history_focus,
    schedule_history_summary_refresh,
)
from .mybot_local import execute_local_turn
from .mybot_memo import delete_memo, list_memos_for_owner, preview_for_owner
from .mybot_events import (
    publish_run_finished_for,
    publish_run_started_from_row,
    user_events_response,
)
from .mybot_push import (
    PushPrefIn,
    PushSubscriptionDeleteIn,
    PushSubscriptionIn,
    delete_push_subscription,
    push_overview,
    save_push_subscription,
    update_push_pref,
)
from .mybot_stream import RunEventSink, iter_run_sse
from .mybot_route import (
    RouteDecision,
    classify_mybot_intent,
    extract_symbols,
    local_routing_enabled,
)
from .mybot_route_correction import (
    apply_route_example,
    correction_answers,
    resolve_route_correction,
)
from .uploads import (
    IMAGE_EXTS,
    apply_attachments,
    attachment_marker_block,
    expand_file_attachments,
    owned_image_paths,
    resolve_upload_path,
    sanitize_filename,
    visible_user_text,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/mybots", tags=["mybot"])

_ANSWER_LIMIT = 200_000
_ERROR_LIMIT = 800
_RUN_PAGE_DEFAULT = 30
_RUN_PAGE_MAX = 100
_PLAN_UNSET = object()
_CALL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ICON_SHAPES = frozenset({
    "square",
    "diamond",
    "hexagon",
    "circle",
    "capsule",
    # Legacy ids stay valid so older rows are not rewritten to circle on read.
    "rounded",
    "pill",
    "bean",
    "squircle",
    "soft-square",
})
_ICON_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_ICON_JSON_MAX = 191


class BotIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    persona: str = Field(default="", max_length=4000)
    work_agreement: WorkAgreement = Field(default_factory=WorkAgreement)
    enabled: bool = True
    expert_mounted: bool = True
    delivery_peer_bot_id: int | None = Field(default=None, ge=1)
    icon: dict | None = None


class BotPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    persona: str | None = Field(default=None, max_length=4000)
    work_agreement: WorkAgreement | None = None
    enabled: bool | None = None
    expert_mounted: bool | None = None
    delivery_peer_bot_id: int | None = None
    icon: dict | None = None


_MAX_MESSAGE_ATTACHMENTS = 6


class MessageAttachmentIn(BaseModel):
    id: str = Field(min_length=8, max_length=64, pattern=r"^[0-9a-fA-F-]{8,64}$")
    kind: Literal["image", "file"] = "file"
    name: str | None = Field(default=None, max_length=256)


class MessageIn(BaseModel):
    text: str = Field(default="", max_length=8000)
    client_request_id: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"
    )
    attachments: list[MessageAttachmentIn] | None = Field(
        default=None,
        max_length=_MAX_MESSAGE_ATTACHMENTS,
    )

    @model_validator(mode="after")
    def _require_text_or_attachments(self):
        if not (self.text or "").strip() and not self.attachments:
            raise ValueError("消息或附件至少提供一项")
        return self


class WakeIn(BaseModel):
    text: str | None = Field(default=None, max_length=8000)
    task_id: int | None = Field(default=None, ge=1)


class TurnControlIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["pause", "resume", "steer", "cancel"]
    expected_plan_version: int = Field(ge=1)
    goal_revision: int | None = Field(default=None, ge=1)
    client_request_id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    text: str = Field(default="", max_length=8000)


def _user_id(user: dict) -> int:
    return int(user["id"])


def _row_bool(row, key: str, default: bool = True) -> bool:
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    try:
        return bool(int(value))
    except (TypeError, ValueError):
        return bool(value)


def _normalize_icon(value) -> str | None:
    """Compact JSON for mybot.icon, or None when empty/invalid."""

    if value in (None, "", {}, []):
        return None
    raw = value
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return None
    if not isinstance(raw, dict):
        return None
    shape = str(raw.get("shape") or "circle").strip().lower()
    if shape not in _ICON_SHAPES:
        shape = "circle"
    color = str(raw.get("color") or "").strip()
    if color and not _ICON_COLOR_RE.match(color):
        color = ""
    payload = {"shape": shape}
    if color:
        payload["color"] = color.upper()
    text = json.dumps(payload, separators=(",", ":"))
    if len(text) > _ICON_JSON_MAX:
        return None
    return text


def _icon_view(raw) -> dict | None:
    text = _normalize_icon(raw)
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


_REPLY_SNIPPET_CAP = 160


def _reply_snippet(raw) -> str:
    """折叠成一行卡片副文案。空的、只剩标记的回答不当作回复。"""

    from .mybot_history import sanitize_history_text
    from .mybot_public_delivery import public_run_text

    text = sanitize_history_text(public_run_text(str(raw or "")).text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^#{1,6}\s+", "", text).strip()
    if not text:
        return ""
    if len(text) <= _REPLY_SNIPPET_CAP:
        return text
    return text[: _REPLY_SNIPPET_CAP - 1].rstrip() + "…"


def _latest_reply_map(conn, user_id: int, bot_id: int | None = None) -> dict[int, str]:
    """每个 bot 最近一条非空回答。更新的空回答不会盖住上一条。"""

    if not table_columns(conn, "mybot_run"):
        return {}
    sql = (
        "SELECT r.bot_id, r.answer FROM mybot_run r "
        "JOIN ("
        " SELECT bot_id, MAX(id) AS id FROM mybot_run "
        " WHERE user_id = ? AND answer IS NOT NULL AND TRIM(answer) <> ''"
    )
    params: list = [int(user_id)]
    if bot_id is not None:
        sql += " AND bot_id = ?"
        params.append(int(bot_id))
    sql += " GROUP BY bot_id) latest ON latest.id = r.id"
    try:
        rows = conn.execute(sql, params).fetchall()
    except Exception:  # noqa: BLE001 - 卡片副文案不能挡住 bot 列表
        logger.exception("latest bot reply lookup failed user_id=%s", user_id)
        return {}
    out: dict[int, str] = {}
    for row in rows or ():
        snippet = _reply_snippet(row["answer"])
        if snippet:
            out[int(row["bot_id"])] = snippet
    return out


def _bot_dict(row, latest_reply: str = "") -> dict:
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "persona": row["persona"] or "",
        "work_agreement": decode_agreement(_row_get(row, "work_agreement_json")),
        "enabled": _row_bool(row, "enabled", True),
        "expert_mounted": _row_bool(row, "expert_mounted", True),
        "delivery_peer_bot_id": _optional_int(_row_get(row, "delivery_peer_bot_id")),
        "icon": _icon_view(_row_get(row, "icon")),
        "created_at": row["created_at"],
        "latest_reply": latest_reply or "",
    }


def _row_get(row, key, default=None):
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def _optional_int(value):
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _proposal_preview(task: dict | None) -> dict | None:
    if not task:
        return None
    view = _proposal_view(task)
    view["id"] = task.get("id")
    view["status"] = task.get("status") or "pending_approval"
    reason = str(task.get("rejected_reason") or "").strip()
    if reason:
        view["rejected_reason"] = reason
    if task.get("name") and not view.get("name"):
        view["name"] = task["name"]
    return view


def _expert_run_ids(user_id: int, rows) -> set[int]:
    """Runs that actually created an ExpertCall (``mybot:{bot_id}:{run_id}``)."""

    keys: dict[str, int] = {}
    for row in rows:
        try:
            run_id = int(row["id"])
            bot_id = int(row["bot_id"])
        except (KeyError, TypeError, ValueError):
            continue
        keys[f"mybot:{bot_id}:{run_id}"] = run_id
    if not keys:
        return set()
    placeholders = ",".join("?" for _ in keys)
    try:
        with get_conn() as conn:
            if not table_columns(conn, "expert_call"):
                return set()
            found = conn.execute(
                "SELECT idempotency_key FROM expert_call "
                f"WHERE user_id = ? AND idempotency_key IN ({placeholders})",
                (int(user_id), *keys.keys()),
            ).fetchall()
    except Exception:  # noqa: BLE001 - presentation lookup must not fail list
        logger.exception("expert_call lookup for reader cards failed")
        return set()
    out: set[int] = set()
    for row in found:
        run_id = keys.get(str(row["idempotency_key"] or ""))
        if run_id:
            out.add(run_id)
    return out


def _is_expert_execution(delivery: dict | None, execution: str | None) -> bool:
    if delivery:
        return True
    return str(execution or "").strip().lower() == "expert"


def _run_dict(
    row,
    task: dict | None = None,
    delivery: dict | None = None,
    execution: str | None = None,
    deliveries: list | None = None,
    peer: dict | None = None,
    task_approvals: list | None = None,
    turn_plan=_PLAN_UNSET,
) -> dict:
    proposal_id = _optional_int(_row_get(row, "proposal_id"))
    proposal = _proposal_preview(task) if task else None
    status = None
    if task:
        proposal_id = _optional_int(task.get("id")) or proposal_id
        status = task.get("status") or "pending_approval"
    stored = row["answer"] or ""
    is_expert = _is_expert_execution(delivery, execution)
    stored_user = str(row["user_message"] or "")
    origin = str(_row_get(row, "origin") or "")
    # 研报卡标题仍用库里的原文。schedule/wake 的 user_message 是任务说明，
    # 不是用户气泡；列表接口把它抹掉，避免前端画成红气泡。
    from .mybot_wake import visible_chat_user_text

    from .mybot_failure import failure_code_for_run
    from .mybot_public_delivery import public_reader_cards, public_run_text, public_turn_plan
    stored_status = str(row["status"])
    stored_error = str(row["error"] or "")
    failure_code = failure_code_for_run(status=stored_status, error=stored_error)
    display, cards = present_stored_answer(
        public_run_text(stored, status=stored_status, error=stored_error).text,
        allow_legacy_reader=is_expert,
        report_title=visible_user_text(stored_user) or None,
    )
    cards = public_reader_cards(cards)
    return {
        "id": int(row["id"]),
        "bot_id": int(row["bot_id"]),
        "status": row["status"],
        "failure_code": failure_code,
        "outcome": "completed" if row["status"] == "succeeded" else row["status"],
        "user_message": visible_chat_user_text(origin, stored_user),
        "origin": origin or "message",
        "answer": display,
        "cards": cards,
        "error": (row["error"] or "") if row["status"] == "cancelled" else "",
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
        "proposal_id": proposal_id,
        "proposal": proposal,
        "proposal_status": status,
        "execution": "expert" if is_expert else "local",
        "delivery": delivery,
        "deliveries": list(deliveries) if deliveries is not None else ([delivery] if delivery else []),
        "peer": peer,
        "progress_notes": progress_notes_for_api(_row_get(row, "progress_json")),
        "task_approvals": list(task_approvals or []),
        "turn_plan": public_turn_plan(_turn_plan_for_row(row) if turn_plan is _PLAN_UNSET else turn_plan),
    }


def _turn_plan_for_row(row):
    from .mybot_turn_worker import plan_for_run
    # Minimal legacy projections may not carry ownership fields.
    if not {"user_id", "bot_id", "id"}.issubset(set(row.keys())):
        return None
    return plan_for_run(row)


def _plans_for_run_page(uid: int, bid: int, rows: list) -> dict:
    """One membership query per page, not two legacy probes per run."""
    if not rows:
        return {}
    ids = [int(row["id"]) for row in rows]
    with get_conn() as conn:
        if not table_columns(conn, "mybot_turn_state"):
            return {}
        marks = ",".join("?" for _ in ids)
        pinned = conn.execute("SELECT run_id FROM mybot_turn_state WHERE user_id=? AND bot_id=? AND run_id IN (" + marks + ")",
                              (uid, bid, *ids)).fetchall()
    from .mybot_turn_store import get_turn
    # Ownership remains checked by get_turn for each actual durable plan.
    return {int(row["run_id"]): get_turn(uid, bid, int(row["run_id"])) for row in pinned}


def _own_bot(conn, user_id: int, bot_id: int):
    row = conn.execute(
        "SELECT * FROM mybot WHERE id = ? AND user_id = ?",
        (int(bot_id), int(user_id)),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="bot 不存在")
    return row


@router.get("")
def list_bots(user: dict = Depends(get_current_user)):
    uid = _user_id(user)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM mybot WHERE user_id = ? ORDER BY id",
            (uid,),
        ).fetchall()
        replies = _latest_reply_map(conn, uid)
    return {
        "bots": [
            _bot_dict(row, replies.get(int(row["id"]), ""))
            for row in rows
        ]
    }


@router.post("", status_code=201)
def create_bot(body: BotIn, user: dict = Depends(get_current_user)):
    uid = _user_id(user)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="名称不能为空")
    with transaction_scope() as conn:
        cols = table_columns(conn, "mybot") or set()
        peer_id = None
        if "delivery_peer_bot_id" in cols:
            peer_id = _optional_int(body.delivery_peer_bot_id)
            if peer_id is not None:
                peer = conn.execute(
                    "SELECT id FROM mybot WHERE id = ? AND user_id = ?",
                    (peer_id, uid),
                ).fetchone()
                if peer is None:
                    raise HTTPException(status_code=400, detail="投递目标 bot 不存在")
        fields = ["user_id", "name", "persona", "enabled"]
        values: list = [
            uid,
            name,
            body.persona.strip(),
            1 if body.enabled else 0,
        ]
        if "expert_mounted" in cols:
            fields.append("expert_mounted")
            values.append(1 if body.expert_mounted else 0)
        if "delivery_peer_bot_id" in cols:
            fields.append("delivery_peer_bot_id")
            values.append(peer_id)
        if "icon" in cols:
            fields.append("icon")
            values.append(_normalize_icon(body.icon))
        placeholders = ", ".join("?" for _ in fields)
        cur = conn.execute(
            "INSERT INTO mybot (" + ", ".join(fields) + ") VALUES (" + placeholders + ")",
            values,
        )
        bot_id = int(cur.lastrowid)
        agreement = body.work_agreement.model_dump()
        validate_binding(uid, bot_id, agreement)
        conn.execute(
            "UPDATE mybot SET work_agreement_json=? WHERE id=? AND user_id=?",
            (json.dumps(agreement, ensure_ascii=False), bot_id, uid),
        )
        row = conn.execute(
            "SELECT * FROM mybot WHERE id = ? AND user_id = ?",
            (bot_id, uid),
        ).fetchone()
    return _bot_dict(row)


@router.get("/{bot_id}/frameworks")
def bot_frameworks(bot_id: int, user: dict = Depends(get_current_user)):
    from .mybot_work_agreement import owned_agreement, framework_rows
    uid = _user_id(user)
    agreement = owned_agreement(uid, bot_id)
    rows = framework_rows(uid, bot_id, for_configuration=True)
    return {
        "items": [
            {key: row[key] for key in ("id", "name", "description", "scope")}
            | {"version": row["active_version"]}
            for row in rows
        ],
        "selected_available": not agreement["default_skill_id"]
        or any(row["id"] == agreement["default_skill_id"] for row in rows),
    }


@router.get("/events")
async def stream_user_events(request: Request, user: dict = Depends(get_current_user)):
    """登录后的用户级 SSE。覆盖该用户全部 bot，不替代单条 run 的 token 流。"""

    return await asyncio.to_thread(user_events_response, request, user)


@router.get("/push")
def get_web_push(user: dict = Depends(get_current_user)):
    """当前用户的关页推送配置。未配置 VAPID 时 configured 为 false，不报错。"""

    return push_overview(_user_id(user))


@router.put("/push/subscription")
def put_web_push_subscription(
    body: PushSubscriptionIn,
    user: dict = Depends(get_current_user),
):
    """显式订阅一台设备。同一 endpoint 只属于最后一次订阅的用户。"""

    return save_push_subscription(_user_id(user), body)


@router.delete("/push/subscription")
def delete_web_push_subscription(
    body: PushSubscriptionDeleteIn,
    user: dict = Depends(get_current_user),
):
    return delete_push_subscription(_user_id(user), body.endpoint)


@router.patch("/push")
def patch_web_push_pref(body: PushPrefIn, user: dict = Depends(get_current_user)):
    """全部终态也推。默认关，不影响定时 / 唤醒 / once。"""

    return update_push_pref(_user_id(user), all_finishes=body.all_finishes)


@router.get("/{bot_id}")
def get_bot(bot_id: int, user: dict = Depends(get_current_user)):
    uid = _user_id(user)
    with get_conn() as conn:
        row = _own_bot(conn, uid, bot_id)
        reply = _latest_reply_map(conn, uid, bot_id=int(bot_id)).get(int(bot_id), "")
    return _bot_dict(row, reply)


@router.patch("/{bot_id}")
def update_bot(bot_id: int, body: BotPatch, user: dict = Depends(get_current_user)):
    uid = _user_id(user)
    updates = body.model_dump(exclude_unset=True)
    if not updates:
        with get_conn() as conn:
            return _bot_dict(_own_bot(conn, uid, bot_id))
    with transaction_scope() as conn:
        owned = _own_bot(conn, uid, bot_id)
        cols = table_columns(conn, "mybot") or set()
        assignments: list[str] = []
        values: list = []
        if "name" in updates:
            name = str(updates["name"] or "").strip()
            if not name:
                raise HTTPException(status_code=400, detail="名称不能为空")
            assignments.append("name = ?")
            values.append(name)
        if "work_agreement" in updates:
            previous_agreement = decode_agreement(_row_get(owned, "work_agreement_json"))
            agreement = WorkAgreement.model_validate(
                {**previous_agreement, **updates["work_agreement"]}
                if updates["work_agreement"] is not None else {}
            ).model_dump()
            validate_binding(uid, bot_id, agreement, previous_agreement)
            assignments.append("work_agreement_json = ?")
            values.append(json.dumps(agreement, ensure_ascii=False))
        if "persona" in updates:
            assignments.append("persona = ?")
            values.append(str(updates["persona"] or "").strip())
        if "enabled" in updates:
            assignments.append("enabled = ?")
            values.append(1 if updates["enabled"] else 0)
        if "expert_mounted" in updates and "expert_mounted" in cols:
            assignments.append("expert_mounted = ?")
            values.append(1 if updates["expert_mounted"] else 0)
        if "delivery_peer_bot_id" in updates and "delivery_peer_bot_id" in cols:
            peer_id = _optional_int(updates["delivery_peer_bot_id"])
            if peer_id is not None and peer_id < 1:
                raise HTTPException(status_code=400, detail="投递目标 bot 无效")
            if peer_id is not None:
                peer = conn.execute(
                    "SELECT id FROM mybot WHERE id = ? AND user_id = ?",
                    (peer_id, uid),
                ).fetchone()
                if peer is None:
                    raise HTTPException(status_code=400, detail="投递目标 bot 不存在")
            assignments.append("delivery_peer_bot_id = ?")
            values.append(peer_id)
        if "icon" in updates and "icon" in cols:
            assignments.append("icon = ?")
            values.append(_normalize_icon(updates["icon"]))
        if assignments:
            if "updated_at" in cols:
                assignments.append("updated_at = CURRENT_TIMESTAMP")
            conn.execute(
                "UPDATE mybot SET " + ", ".join(assignments) + " WHERE id = ? AND user_id = ?",
                (*values, int(bot_id), uid),
            )
        row = _own_bot(conn, uid, bot_id)
    return _bot_dict(row)


@router.delete("/{bot_id}", status_code=204)
def delete_bot(bot_id: int, user: dict = Depends(get_current_user)):
    from .mybot_delete import delete_owned_bot

    delete_owned_bot(_user_id(user), int(bot_id))


def _store_run_proposal_id(run_id: int, proposal_id: int) -> None:
    with get_conn() as conn:
        if "proposal_id" not in table_columns(conn, "mybot_run"):
            return
        conn.execute(
            "UPDATE mybot_run SET proposal_id = ? WHERE id = ?",
            (int(proposal_id), int(run_id)),
        )


def _stamp_unscoped_task_bot(user_id: int, task_id: int, bot_id: int | None) -> None:
    """已有提案还没 bot_id 时，从当前 mybot 补打标。已属于别的 bot 则不动。"""
    if bot_id is None:
        return
    with get_conn() as conn:
        if "bot_id" not in table_columns(conn, "automation_task"):
            return
        owned = conn.execute(
            "SELECT id FROM mybot WHERE id = ? AND user_id = ?",
            (int(bot_id), int(user_id)),
        ).fetchone()
        if owned is None:
            return
        conn.execute(
            "UPDATE automation_task SET bot_id = ? "
            "WHERE id = ? AND user_id = ? AND bot_id IS NULL",
            (int(bot_id), int(task_id), int(user_id)),
        )


def _persist_run_proposal(
    user_id: int,
    run_id: int,
    answer: str,
    existing_id=None,
    bot_id: int | None = None,
):
    proposal_id = _optional_int(existing_id)
    if proposal_id:
        _stamp_unscoped_task_bot(user_id, proposal_id, bot_id)
        return proposal_id
    if not str(answer or "").strip():
        return None
    try:
        persisted = persist_proposal_from_answer(
            int(user_id), answer, bot_id=bot_id
        )
    except Exception:  # noqa: BLE001 - 提案落库失败不影响对话正文
        logger.exception("mybot persist proposal failed run_id=%s", run_id)
        return None
    if not persisted or persisted.get("id") is None:
        return None
    proposal_id = int(persisted["id"])
    _store_run_proposal_id(run_id, proposal_id)
    return proposal_id


def _tasks_by_id(conn, user_id: int, ids: list[int]) -> dict[int, dict]:
    if not ids:
        return {}
    from .automation import _row_to_dict

    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT * FROM automation_task WHERE user_id = ? AND id IN ({placeholders})",
        (int(user_id), *[int(item) for item in ids]),
    ).fetchall()
    return {int(row["id"]): _row_to_dict(row) for row in rows}


def _clamp_run_limit(limit: int) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return _RUN_PAGE_DEFAULT
    if value < 1:
        return 1
    if value > _RUN_PAGE_MAX:
        return _RUN_PAGE_MAX
    return value


def _select_run_page(conn, bot_id: int, user_id: int, limit: int, before_id: int | None):
    """一页 run：倒序 LIMIT 走 idx_mybot_run_bot，多取 1 行判断更早历史，再反转成升序。"""

    page_size = _clamp_run_limit(limit)
    clauses = ["bot_id = ?", "user_id = ?"]
    params: list = [int(bot_id), int(user_id)]
    if before_id is not None:
        clauses.append("id < ?")
        params.append(int(before_id))
    params.append(page_size + 1)
    rows = conn.execute(
        "SELECT * FROM mybot_run WHERE "
        + " AND ".join(clauses)
        + " ORDER BY id DESC LIMIT ?",
        tuple(params),
    ).fetchall()
    has_more = len(rows) > page_size
    return list(reversed(rows[:page_size])), has_more


@router.get("/{bot_id}/runs")
def list_runs(
    bot_id: int,
    limit: int = _RUN_PAGE_DEFAULT,
    before_id: int | None = None,
    user: dict = Depends(get_current_user),
):
    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
        rows, has_more = _select_run_page(conn, bot_id, uid, limit, before_id)
    bound: list[tuple] = []
    pending_ids: list[int] = []
    for row in rows:
        proposal_id = _persist_run_proposal(
            uid,
            int(row["id"]),
            row["answer"] or "",
            _row_get(row, "proposal_id"),
            bot_id=int(row["bot_id"]),
        )
        bound.append((row, proposal_id))
        if proposal_id:
            pending_ids.append(proposal_id)
    with get_conn() as conn:
        tasks = _tasks_by_id(conn, uid, pending_ids)
    run_rows = [row for row, _ in bound]
    turn_plans = _plans_for_run_page(uid, int(bot_id), run_rows)
    deliveries = load_deliveries_for_messages(
        (int(row["id"]) for row in run_rows),
        viewer_user_id=uid,
    )
    from .mybot_peer_message import peer_tips_for_runs

    peer_tips = peer_tips_for_runs(run_rows)
    expert_ids = _expert_run_ids(uid, run_rows)
    formal_sessions = formal_session_ids_for_runs(uid, run_rows)
    from .mybot_task_gate import task_approvals_for_runs

    approval_cards = task_approvals_for_runs(
        uid,
        int(bot_id),
        [int(row["id"]) for row in run_rows],
        include_unlinked_pending=before_id is None,
    )
    runs = []
    for row, proposal_id in bound:
        session_id = (
            formal_sessions.get(int(row["id"]))
            or mybot_session_id(row["bot_id"], row["id"])
        )
        bundled = deliveries.get(int(row["id"]), [])
        runs.append(
            _run_dict(
                row,
                tasks.get(proposal_id) if proposal_id else None,
                delivery=delivery_for_run(
                    int(row["id"]),
                    row["status"],
                    bundled=bundled,
                    session_id=session_id,
                ),
                deliveries=deliveries_for_run(
                    int(row["id"]),
                    row["status"],
                    bundled=bundled,
                    session_id=session_id,
                ),
                peer=peer_tips.get(int(row["id"])),
                execution="expert" if int(row["id"]) in expert_ids else "local",
                task_approvals=approval_cards.get(int(row["id"])),
                turn_plan=turn_plans.get(int(row["id"])),
            )
        )
    return {
        "runs": runs,
        "has_more": has_more,
    }


@router.get("/{bot_id}/expert-calls/stats")
def get_expert_call_stats(bot_id: int, user: dict = Depends(get_current_user)):
    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    return expert_call_stats(user_id=uid, bot_id=int(bot_id))


@router.get("/{bot_id}/expert-calls")
def get_expert_calls(
    bot_id: int,
    user: dict = Depends(get_current_user),
    limit: int = 30,
    cursor: str | None = None,
):
    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    return list_expert_calls(
        user_id=uid,
        bot_id=int(bot_id),
        limit=limit,
        cursor=cursor,
    )


@router.get("/{bot_id}/memos")
def get_memos(
    bot_id: int,
    user: dict = Depends(get_current_user),
    include_expired: bool = False,
):
    """当前用户在这个 bot 下的便签，并带上与实注入一致的预估。"""

    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    return list_memos_for_owner(uid, int(bot_id), include_expired=include_expired)


@router.get("/{bot_id}/memos/preview")
def get_memo_preview(bot_id: int, user: dict = Depends(get_current_user)):
    """按当前 N / 硬顶预估本次用户回合会注入的便签。"""

    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    return preview_for_owner(uid, int(bot_id))


@router.delete("/{bot_id}/memos/{memo_id}")
def delete_owned_memo(
    bot_id: int,
    memo_id: int,
    user: dict = Depends(get_current_user),
):
    """只删本用户、本 bot 的一条。管理页没有新建或编辑。"""

    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    if not delete_memo(uid, int(bot_id), int(memo_id)):
        raise HTTPException(status_code=404, detail="便签不存在")
    return {"ok": True, "deleted": True, "id": int(memo_id)}


@router.get("/{bot_id}/schedules")
def get_schedules(bot_id: int, user: dict = Depends(get_current_user)):
    """本 bot 的定时任务。只含 bot_id 匹配的行，不含未打标的账号级历史任务。"""
    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
        return list_schedules(conn, uid, int(bot_id))


@router.patch("/{bot_id}/schedules/{task_id}")
def patch_schedule(
    bot_id: int,
    task_id: int,
    body: ScheduleEnabledPatch,
    user: dict = Depends(get_current_user),
):
    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
        return set_schedule_enabled(
            conn, uid, int(bot_id), int(task_id), body.enabled
        )


def _own_schedule(bot_id: int, task_id: int, user: dict) -> None:
    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
        row = conn.execute(
            "SELECT id FROM automation_task WHERE id = ? AND user_id = ? AND bot_id = ?",
            (int(task_id), uid, int(bot_id)),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="定时任务不存在")


@router.get("/{bot_id}/schedules/{task_id}/editor")
def get_schedule_editor(bot_id: int, task_id: int, user: dict = Depends(get_current_user)):
    from .automation import get_automation

    _own_schedule(bot_id, task_id, user)
    return get_automation(task_id, user)


@router.patch("/{bot_id}/schedules/{task_id}/editor")
def patch_schedule_editor(
    bot_id: int,
    task_id: int,
    body: AutomationPatch,
    user: dict = Depends(get_current_user),
):
    from .automation import patch_automation

    _own_schedule(bot_id, task_id, user)
    return patch_automation(task_id, body, user)


@router.post("/{bot_id}/schedules/{task_id}/editor/run")
async def run_schedule_editor(bot_id: int, task_id: int, user: dict = Depends(get_current_user)):
    from .automation import run_automation_now

    _own_schedule(bot_id, task_id, user)
    return await run_automation_now(task_id, user)


@router.post("/{bot_id}/schedules", status_code=202)
def post_schedule(
    bot_id: int,
    body: ScheduleCreateIn,
    user: dict = Depends(get_current_user),
):
    """登记定时 / 到价确认卡。本接口不写 automation_task。

    管理页没有创建表单。用户在对话或本接口看到确认卡后，
    再调用 ``POST /task-approvals/{id}/confirm`` 才落库。
    """
    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    try:
        return propose_bot_schedule(
            uid,
            int(bot_id),
            text=body.text,
            cron=body.cron,
            plan=body.plan,
            name=body.name,
            prompt=body.prompt,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{bot_id}/task-approvals/{approval_id}/confirm", status_code=201)
def post_confirm_task_approval(
    bot_id: int,
    approval_id: int,
    user: dict = Depends(get_current_user),
):
    """用户确认一张定时、到价或迁移卡，然后才写入或复用任务。"""

    from .mybot_task_gate import confirm_task_approval

    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    return confirm_task_approval(uid, int(bot_id), int(approval_id))


@router.post("/{bot_id}/task-approvals/{approval_id}/cancel")
def post_cancel_task_approval(
    bot_id: int,
    approval_id: int,
    user: dict = Depends(get_current_user),
):
    """用户取消一张待确认的定时、到价或迁移卡。已落库的任务不能从这里撤销。"""

    from .mybot_task_gate import reject_task_approval

    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    return reject_task_approval(uid, int(bot_id), int(approval_id))


class PriceAlertPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=500)


class PriceAlertMigrateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: bool = True


@router.post("/{bot_id}/price-alerts/preview")
def post_price_alert_preview(
    bot_id: int,
    body: PriceAlertPreviewIn,
    user: dict = Depends(get_current_user),
):
    """编译预览，不落库。确认条件后再创建或试跑。"""
    from .price_alert_compile import preview_price_alert

    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    return preview_price_alert(body.text)


@router.post("/{bot_id}/schedules/{task_id}/watch-test")
def post_schedule_watch_test(
    bot_id: int,
    task_id: int,
    user: dict = Depends(get_current_user),
):
    """接到已有哨兵试跑：不建 run、不通知、不占冷却。"""
    from .automation import _row_to_dict
    from .workflow_sentinels import evaluate_sentinels, workflow_graph

    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
        row = conn.execute(
            "SELECT * FROM automation_task "
            "WHERE id = ? AND user_id = ? AND bot_id = ?",
            (int(task_id), uid, int(bot_id)),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="定时任务不存在")
    task = _row_to_dict(row)
    definition = task.get("definition")
    if workflow_graph(definition) is None:
        raise HTTPException(status_code=422, detail="任务没有 workflow 图")
    return evaluate_sentinels(
        definition,
        int(task_id),
        bypass_watch_hours=True,
        task_name=str(task.get("name") or ""),
        user_id=uid,
    )


@router.get("/{bot_id}/price-alert-migrations")
def get_price_alert_migrations(bot_id: int, user: dict = Depends(get_current_user)):
    """类 task 153 的提示词盯盘。只检测，不改任务。"""
    from .price_alert_migrate import list_price_alert_migrations

    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    return list_price_alert_migrations(uid, int(bot_id))


@router.post("/{bot_id}/price-alert-migrations/{task_id}")
def post_price_alert_migration(
    bot_id: int,
    task_id: int,
    body: PriceAlertMigrateIn,
    user: dict = Depends(get_current_user),
):
    """用户确认后，把一条提示词盯盘换成到价工作流。

    ``confirm=false`` 只预览。``confirm=true`` 会先写用户确认记录再落库，
    不把请求体里的布尔本身当成审批。
    """
    from .mybot_task_gate import confirm_task_approval
    from .price_alert_migrate import migrate_prompt_price_watch

    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    if not body.confirm:
        return migrate_prompt_price_watch(
            uid, int(bot_id), int(task_id), confirm=False
        )
    staged = migrate_prompt_price_watch(
        uid, int(bot_id), int(task_id), confirm=True, stage=True
    )
    if staged.get("applied"):
        return staged
    approval_id = staged.get("approval_id")
    if not approval_id:
        return staged
    return confirm_task_approval(uid, int(bot_id), int(approval_id))


@router.post("/{bot_id}/wake", status_code=202)
async def post_wake(
    bot_id: int,
    body: WakeIn,
    user: dict = Depends(get_current_user),
):
    """手动唤醒。调度器走同一套 prepare，不在这里强制专家。"""
    from .mybot_wake import wake_bot

    uid = _user_id(user)
    result = await wake_bot(
        user_id=uid,
        bot_id=int(bot_id),
        text=(body.text or "").strip() or None,
        task_id=body.task_id,
        origin="wake",
    )
    if result.get("skipped"):
        raise HTTPException(status_code=429, detail="唤醒被跳过")
    return {
        "run_id": result.get("run_id"),
        "bot_id": int(bot_id),
        "status": "running",
    }


@router.get("/{bot_id}/library")
def get_library(bot_id: int, user: dict = Depends(get_current_user)):
    from .mybot_library import list_library

    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
        return list_library(conn, uid, int(bot_id))


@router.get("/{bot_id}/library/{item_id}")
def get_library_item(
    bot_id: int,
    item_id: int,
    user: dict = Depends(get_current_user),
):
    from .mybot_library import library_preview

    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
        return library_preview(conn, uid, int(bot_id), int(item_id))


@router.get("/{bot_id}/library/{item_id}/file")
def get_library_file(
    bot_id: int,
    item_id: int,
    user: dict = Depends(get_current_user),
):
    from .mybot_library import library_file

    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
        return library_file(conn, uid, int(bot_id), int(item_id))


@router.post("/{bot_id}/upload")
async def post_upload(
    bot_id: int,
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
):
    """聊天附件落盘并进入该 bot 的资料库。"""
    from . import config
    from .mybot_library import store_upload

    uid = _user_id(user)
    with get_conn() as conn:
        bot = _own_bot(conn, uid, bot_id)
        if not _row_bool(bot, "enabled", True):
            raise HTTPException(status_code=409, detail="bot 已停用")
    chunks: list[bytes] = []
    total = 0
    limit = int(config.UPLOAD_MAX_BYTES)
    while True:
        piece = await file.read(1024 * 1024)
        if not piece:
            break
        total += len(piece)
        if total > limit:
            raise HTTPException(status_code=413, detail="文件超过 20MB 上限")
        chunks.append(piece)
    return store_upload(
        uid,
        int(bot_id),
        file.filename,
        file.content_type,
        b"".join(chunks),
    )


@router.get("/{bot_id}/uploads/{file_id}")
def get_upload_file(
    bot_id: int,
    file_id: str,
    user: dict = Depends(get_current_user),
):
    """本人上传目录里的原文件。前端用 Authorization 取 blob，不把令牌写进图片地址。"""
    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    path = resolve_upload_path(file_id, uid)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(
        path,
        media_type=media,
        filename=path.name,
        content_disposition_type="inline",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/{bot_id}/deliveries/{call_id}/thread")
def get_peer_thread(
    bot_id: int,
    call_id: str,
    user: dict = Depends(get_current_user),
):
    """bot↔被唤起代理的只读对话流。不替代研报 Reader，也不能在这里继续追问。"""

    if not _CALL_ID_RE.fullmatch(str(call_id or "")):
        raise HTTPException(status_code=404, detail="对话不存在")
    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
    thread = load_peer_thread(user_id=uid, bot_id=int(bot_id), call_id=call_id)
    if thread is None:
        raise HTTPException(status_code=404, detail="对话不存在")
    return thread


@router.get("/{bot_id}/runs/{run_id}/stream")
async def stream_run(
    bot_id: int,
    run_id: int,
    request: Request,
    user: dict = Depends(get_current_user),
):
    """本地回合的 SSE。事件带 seq，可用 Last-Event-ID 或 after 续传。

    专家路径只发 meta + done，研报 token 流不在这条通道里。
    """

    uid = _user_id(user)
    await asyncio.to_thread(_require_owned_run, uid, int(bot_id), int(run_id))
    raw_after = request.headers.get("last-event-id") or request.query_params.get("after") or "0"
    try:
        after = max(0, int(str(raw_after).strip() or "0"))
    except (TypeError, ValueError):
        after = 0
    return StreamingResponse(
        iter_run_sse(int(run_id), after),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{bot_id}/runs/{run_id}/plan")
def get_run_plan(bot_id: int, run_id: int, user: dict = Depends(get_current_user)):
    from .mybot_public_delivery import public_turn_plan
    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
        row = conn.execute("SELECT * FROM mybot_run WHERE id=? AND user_id=? AND bot_id=?",
                           (int(run_id), uid, int(bot_id))).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="运行不存在")
    plan = _turn_plan_for_row(row)
    return {"plan": public_turn_plan(plan), "run": _run_dict(row, turn_plan=plan)}


@router.post("/{bot_id}/runs/{run_id}/control")
async def control_run(bot_id: int, run_id: int, body: TurnControlIn,
                      user: dict = Depends(get_current_user)):
    from .mybot_public_delivery import public_turn_plan
    from .mybot_turn_store import TurnConflict, TurnError, TurnOwnershipError, control_turn
    from .mybot_turn_worker import interrupt_local, publish_plan, drain_queue
    uid = _user_id(user)
    try:
        plan, applied = await asyncio.to_thread(control_turn, uid, int(bot_id), int(run_id), body.action,
                            expected_plan_version=body.expected_plan_version,
                            client_request_id=body.client_request_id, text=body.text, return_applied=True)
    except TurnOwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TurnConflict as exc:
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc), "plan": public_turn_plan(exc.plan)}) from exc
    except TurnError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
    # The durable fence is committed before the old task is interrupted.
    if applied and body.action in {"pause", "cancel", "steer"}:
        interrupt_local(run_id)
        from .mybot_stream import invalidate_run_stream
        invalidate_run_stream(run_id)
    publish_plan(plan)
    if body.action == "cancel":
        await asyncio.to_thread(publish_run_finished_for, run_id=int(run_id), user_id=uid, bot_id=int(bot_id), status="cancelled")
    if body.action in {"resume", "steer", "pause", "cancel"}:
        await drain_queue(uid, int(bot_id))
    return {"plan": public_turn_plan(plan), "run": await asyncio.to_thread(_owned_run_dict, uid, int(bot_id), int(run_id))}


@router.post("/{bot_id}/runs/{run_id}/cancel")
async def cancel_run(bot_id: int, run_id: int, user: dict = Depends(get_current_user)):
    """Cancel exactly one owned legacy run; disconnecting SSE is not cancel."""
    from .mybot_run_lifecycle import (LegacyCancelNotFound, LegacyCancelRequiresPlan,
        cancel_legacy_run, interrupt_legacy_run)
    from .mybot_stream import invalidate_run_stream
    from .mybot_turn_worker import drain_queue
    uid = _user_id(user)
    try:
        row, applied = await asyncio.to_thread(cancel_legacy_run, uid, int(bot_id), int(run_id))
    except LegacyCancelNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LegacyCancelRequiresPlan as exc:
        raise HTTPException(status_code=409, detail={"code": "versioned_control_required", "message": str(exc)}) from exc
    # Commit the terminal status/revoked lease before interrupting any process.
    # A repeated request must not publish a second completion notification.
    if applied:
        interrupt_legacy_run(run_id)
        invalidate_run_stream(run_id)
        from .mybot_wake import finalize_schedule_wake
        try:
            await asyncio.to_thread(finalize_schedule_wake, int(run_id), "cancelled")
        except Exception:
            logger.exception("cancelled legacy wake finalization failed run_id=%s", run_id)
        await asyncio.to_thread(publish_run_finished_for, run_id=int(run_id), user_id=uid, bot_id=int(bot_id), status="cancelled")
    try:
        await drain_queue(uid, int(bot_id))
    except Exception:
        # Cancellation is already committed; the periodic drain can retry a
        # temporarily unavailable queue without hiding its authoritative ACK.
        logger.exception("legacy cancellation queue drain deferred run_id=%s", run_id)
    return {"run": await asyncio.to_thread(_run_dict, row), "cancelled": row["status"] == "cancelled",
            "already_terminal": not applied}


def _owned_run_dict(uid: int, bid: int, rid: int) -> dict:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM mybot_run WHERE id=? AND user_id=? AND bot_id=?", (rid, uid, bid)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="运行不存在")
    return _run_dict(row)


def _require_owned_run(uid: int, bid: int, rid: int) -> None:
    with get_conn() as conn:
        _own_bot(conn, uid, bid)
        row = conn.execute("SELECT id FROM mybot_run WHERE id=? AND user_id=? AND bot_id=?", (rid, uid, bid)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="运行不存在")


@router.post("/{bot_id}/messages", status_code=202)
async def post_message(
    bot_id: int,
    body: MessageIn,
    user: dict = Depends(get_current_user),
):
    uid = _user_id(user)
    visible = (body.text or "").strip()
    payload = [item.model_dump() for item in (body.attachments or [])]
    normalized = await asyncio.to_thread(_normalize_message_attachments, payload, uid) if payload else []
    stored, _has_image = await asyncio.to_thread(apply_attachments, visible, normalized or None, uid)
    if not stored.strip():
        raise HTTPException(status_code=400, detail="消息不能为空")
    fingerprint = hashlib.sha256(json.dumps(
        {"text": visible, "attachments": normalized},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    # If the HTTP request is disconnected during a committed DB submission,
    # finish its durable enqueue before leaving. A retry finds the same ID.
    submission = asyncio.create_task(_submit_message(uid, int(bot_id), body, stored, fingerprint))
    try:
        return await asyncio.shield(submission)
    except asyncio.CancelledError:
        await submission
        raise


def _accept_message(uid: int, bot_id: int, body: MessageIn, stored: str, fingerprint: str) -> dict:
    with transaction_scope() as conn:
        # The bot row is a cross-process serialization boundary. It also keeps
        # retries safe while a DBA-first rollout is still adding the unique index.
        conn.execute(
            "SELECT id FROM mybot WHERE id = ? AND user_id = ?"
            + (" FOR UPDATE" if _is_mysql_conn(conn) else ""),
            (int(bot_id), uid),
        ).fetchone()
        bot = _own_bot(conn, uid, bot_id)
        if body.client_request_id:
            existing = conn.execute(
                "SELECT id, status, request_fingerprint FROM mybot_run "
                "WHERE user_id = ? AND bot_id = ? AND client_request_id = ?",
                (uid, int(bot_id), body.client_request_id),
            ).fetchone()
            if existing is not None:
                if existing["request_fingerprint"] != fingerprint:
                    raise HTTPException(status_code=409, detail="请求标识已用于其他消息，请勿复用")
                return {
                    "run_id": int(existing["id"]), "bot_id": int(bot_id),
                    "status": str(existing["status"]), "duplicate": True,
                }
        if not _row_bool(bot, "enabled", True):
            raise HTTPException(status_code=409, detail="bot 已停用")
        # Jev 降级后每一轮都留在本地 agent，未挂载专家不再挡对话。
        # 回滚（MYBOT_JEV_DEMOTED=0）且关闭本地分流时，未挂载仍拒绝。
        if (
            not jev_demoted()
            and not _row_bool(bot, "expert_mounted", True)
            and not local_routing_enabled()
        ):
            raise HTTPException(status_code=409, detail="未开通专家")
        from .mybot_run_lifecycle import queued_lease_until

        cur = conn.execute(
            "INSERT INTO mybot_run (user_id, bot_id, status, user_message, "
            "client_request_id, request_fingerprint, execution_lease_until) "
            "VALUES (?, ?, 'running', ?, ?, ?, ?)",
            (uid, int(bot["id"]), stored, body.client_request_id, fingerprint, queued_lease_until()),
        )
        run_id = int(cur.lastrowid)
        from .mybot_turn_context import work_turn_enabled
        if work_turn_enabled(bot_id):
            from .mybot_turn_store import ensure_turn
            ensure_turn(uid, int(bot_id), run_id, text=stored)
            conn.execute("UPDATE mybot_run SET status='queued' WHERE id=?", (run_id,))
    return {"run_id": run_id, "bot_id": int(bot["id"]), "status": "queued" if work_turn_enabled(bot_id) else "running"}


async def _submit_message(uid: int, bot_id: int, body: MessageIn, stored: str, fingerprint: str) -> dict:
    accepted = await asyncio.to_thread(_accept_message, uid, bot_id, body, stored, fingerprint)
    if accepted.get("duplicate"):
        return accepted
    run_id = int(accepted["run_id"])
    await asyncio.to_thread(publish_run_started_from_row, run_id)
    await asyncio.to_thread(_prepare_run_enqueue, run_id)
    if not enqueue_mybot_run(run_id, name=f"mybot-run-{run_id}", _prepared=True):
        raise HTTPException(status_code=503, detail="暂时无法启动回复，请稍后重试")
    def read_status():
        with get_conn() as conn:
            row = conn.execute("SELECT status FROM mybot_run WHERE id=?", (run_id,)).fetchone()
        return str(row["status"])
    accepted["status"] = await asyncio.to_thread(read_status)
    return accepted

def _expert_visible_answer(envelope: dict) -> str:
    """代理人回包里用户能看见的正文：reader markdown，否则导语。"""

    payload = (envelope or {}).get("answer") or {}
    if not isinstance(payload, dict):
        return ""
    lead = str(payload.get("text") or "")
    return reader_markdown_from_cards(payload.get("cards"), lead)


def _record_invest_session_outcome(
    *,
    user_id: int,
    session_id: str,
    user_text: str,
    envelope: dict,
) -> None:
    """专家终态写入首页会话。解读气泡仍留在 mybot progress，不写进这份正文。"""

    status = str((envelope or {}).get("status") or "")
    ok = status in {"succeeded", "partial"}
    finish_dispatch_invest_session(
        user_id=user_id,
        session_id=session_id,
        user_text=user_text,
        answer=_expert_visible_answer(envelope) if ok else "",
        ok=ok,
    )


def _fail_minted_invest_session(
    *,
    user_id: int,
    minted_session_id: str,
    user_text: str,
) -> None:
    if not minted_session_id:
        return
    finish_dispatch_invest_session(
        user_id=user_id,
        session_id=minted_session_id,
        user_text=user_text,
        ok=False,
    )


def _expert_finish_values(envelope: dict) -> dict:
    from .mybot_failure import (
        FAILURE_INSUFFICIENT_POINTS,
        failure_code_from_envelope,
        insufficient_points_error_text,
    )

    status = str(envelope.get("status") or "")
    answer = _expert_visible_answer(envelope)
    error = envelope.get("error") or {}
    if isinstance(error, dict):
        error_text = str(error.get("detail") or error.get("code") or "")
        code = str(error.get("code") or "")
    else:
        error_text = str(error or "")
        code = ""
    if status in {"succeeded", "partial"} and answer:
        return {"status": status, "answer": answer, "error": error_text,
                "diagnostics": ({"kind": "research_partial"},) if status == "partial" else ()}
    if failure_code_from_envelope(envelope) == FAILURE_INSUFFICIENT_POINTS:
        return {
            "status": "failed",
            "answer": "",
            "error": insufficient_points_error_text(error_text or code or status),
        }
    if code:
        error_text = f"{code}: {error_text}" if error_text and code not in error_text else (error_text or code)
    return {"status": "failed", "error": error_text or status or "expert_internal"}


def _finish_from_expert(run_id: int, envelope: dict) -> None:
    _finish_run(run_id, **_expert_finish_values(envelope))


async def _finish_from_expert_async(run_id: int, envelope: dict) -> None:
    values = await asyncio.to_thread(_expert_finish_values, envelope)
    await _finish_run_async(run_id, **values)


def _normalize_message_attachments(attachments: list[dict], user_id: int) -> list[dict]:
    """附件种类以扩展名为准，不信客户端传来的 kind。"""
    out: list[dict] = []
    for item in attachments:
        file_id = str(item.get("id") or "").strip()
        path = resolve_upload_path(file_id, user_id)
        if path is None:
            raise HTTPException(status_code=400, detail="附件不存在或非法")
        ext = path.suffix.lower().lstrip(".")
        kind = "image" if ext in IMAGE_EXTS else "file"
        out.append({
            "id": file_id,
            "kind": kind,
            "name": sanitize_filename(item.get("name") or path.name),
        })
    return out


async def _execute_demoted_local_turn(
    *,
    run_id: int,
    sink: RunEventSink,
    bot_id: int,
    user_id: int,
    raw_message: str,
    text: str,
    persona: str,
    bot_name: str,
    schedule_wake: bool,
    peer_message: bool = False,
    origin: str = "",
    turn_origin: str = "message",
    schedule_requeue: bool = False,
) -> None:
    """Jev 降级后的对话路径：只跑 mybot agent。

    不调用到价预编译，不跑 embed / LLM shadow / CUTOVER，不自动开 ExpertCall。
    """
    history_pack = None
    if history_pack_enabled():
        try:
            history_pack = assemble_history_pack(
                user_id=user_id,
                bot_id=bot_id,
                before_run_id=int(run_id),
                current_text=text,
            )
        except Exception:  # noqa: BLE001 - 近窗失败不得挡应答
            logger.exception("mybot history pack assemble failed run_id=%s", run_id)
            history_pack = None
    record_jev_demoted_audit(run_id=int(run_id), text=text)
    if history_pack is not None:
        merge_history_pack_audit(int(run_id), history_pack)
    symbols, market = extract_symbols(text)
    decision = RouteDecision("local", "chat", "jev_demoted", symbols, market)
    try:
        await sink.aopen(execution="local")
        local_prompt, image_paths = await _model_turn_prompt(
            text, raw_message, user_id
        )
        if str(origin or "").strip().lower() == "peer":
            from .mybot_peer_message import model_text_for_peer, peer_sender_label

            local_prompt = model_text_for_peer(
                local_prompt,
                sender_name=peer_sender_label(int(run_id)),
            )
        answer = await execute_local_turn(
            decision,
            user_id=user_id,
            bot_id=bot_id,
            text=local_prompt,
            persona=persona,
            bot_name=bot_name,
            run_id=int(run_id),
            history_pack=history_pack,
            on_event=sink.handle,
            image_paths=image_paths,
            schedule_wake=schedule_wake,
            peer_message=peer_message,
            turn_origin=turn_origin,
            schedule_requeue=schedule_requeue,
        )
    except Exception as exc:  # noqa: BLE001 - 运行失败要落成终态
        logger.exception("mybot local run failed run_id=%s", run_id)
        await _finish_run_async(run_id, status="failed", error=str(exc))
        await sink.aclose_from_row()
        return
    await _finish_run_async(run_id, status=getattr(answer, "status", "succeeded"), answer=answer,
                error=getattr(answer, "error", ""), diagnostics=getattr(answer, "diagnostics", ()))
    await sink.aclose_from_row()


async def _model_turn_prompt(exec_text: str, raw: str, user_id: int) -> tuple[str, list[str]]:
    """可见问题留给路由；模型提示再拼回标记，并把文件正文展开。图片走 vision。"""
    base = visible_user_text(exec_text)
    if not base:
        base = visible_user_text(raw)
    markers = attachment_marker_block(raw) or attachment_marker_block(exec_text)
    joined = base
    if markers and markers not in joined:
        joined = f"{joined.rstrip()}\n\n{markers}".strip() if joined else markers
    if not joined:
        joined = "请看附件。"
    expanded = await asyncio.to_thread(expand_file_attachments, joined, user_id=user_id)
    return expanded, owned_image_paths(raw or exec_text, user_id)


def _prepare_run_enqueue(run_id: int) -> None:
    from .mybot_run_lifecycle import reserve_queued_run
    from .mybot_turn_worker import prepare_new_turn
    prepare_new_turn(int(run_id))
    reserve_queued_run(int(run_id))


def enqueue_mybot_run(run_id: int, *, name: str, spawner=None, _prepared=False) -> bool:
    """DB preparation may run off-loop; coroutine spawning stays on the loop."""
    from .mybot_run_lifecycle import RUN_INTERRUPTED_ERROR
    if not _prepared:
        _prepare_run_enqueue(int(run_id))
    coro = execute_mybot_run(int(run_id))
    try:
        task = (spawner or spawn_background_task)(coro, name=name)
    except Exception:
        coro.close()
        logger.warning("mybot enqueue rejected run_id=%s", run_id, exc_info=True)
        _finish_run(int(run_id), status="failed", error=RUN_INTERRUPTED_ERROR)
        return False
    if isinstance(task, asyncio.Task):
        def finish_unstarted(done):
            if not done.cancelled():
                return
            with get_conn() as conn:
                row = conn.execute(
                    "SELECT status, execution_owner FROM mybot_run WHERE id = ?", (int(run_id),),
                ).fetchone()
            if row is not None and row["status"] == "running" and row["execution_owner"] is None:
                _finish_run(int(run_id), status="failed", error=RUN_INTERRUPTED_ERROR)
        task.add_done_callback(finish_unstarted)
    return True


async def execute_mybot_run(run_id: int) -> None:
    # A peer message can spawn a new V2 run from a legacy parent's tool task.
    # Its independent lifecycle must never be cancelled with the parent's lease.
    from .mybot_run_lifecycle import detached_legacy_execution
    with detached_legacy_execution():
        await _execute_owned_mybot_run(int(run_id))


class _LegacyRunLease:
    """``mybot_run`` row lease driven by the harness supervisor."""

    def __init__(self, run_id: int, owner: str) -> None:
        from .mybot_run_lifecycle import RUN_CANCEL_CHECK_SECONDS, RUN_HEARTBEAT_SECONDS
        self.run_id = int(run_id)
        self.owner = owner
        self.label = f"mybot-lease-{int(run_id)}"
        self.interval_sec = RUN_CANCEL_CHECK_SECONDS
        self.renew_every_sec = RUN_HEARTBEAT_SECONDS
        self.sink = RunEventSink(int(run_id))
        self._token = None

    def check(self, renew: bool) -> bool:
        from .mybot_run_lifecycle import legacy_lease_check
        return legacy_lease_check(self.run_id, self.owner, renew)

    async def started(self) -> None:
        from .mybot_run_lifecycle import bind_legacy_execution, register_legacy_task
        self._token = bind_legacy_execution(self.run_id, self.owner)
        register_legacy_task(self.run_id, self.owner, asyncio.current_task())

    async def interrupted(self) -> None:
        from .mybot_run_lifecycle import RUN_INTERRUPTED_ERROR
        await _finish_run_async(self.run_id, status="failed", error=RUN_INTERRUPTED_ERROR)
        await self.sink.aclose_from_row()

    async def failed(self, exc: BaseException) -> None:
        await _finish_run_async(self.run_id, status="failed", error=str(exc))
        await self.sink.aclose_from_row()

    def is_conflict(self, exc: BaseException) -> bool:
        return False

    async def closed(self) -> None:
        from .mybot_run_lifecycle import reset_legacy_execution, unregister_legacy_task
        try:
            await self.sink.flush()
        finally:
            unregister_legacy_task(self.run_id, self.owner)
            if self._token is not None:
                reset_legacy_execution(self._token)
            from .mybot_turn_worker import drain_queue
            await drain_queue()


async def _interrupt_unstarted_legacy_claim(run_id: int, owner: str) -> None:
    from .mybot_run_lifecycle import RUN_INTERRUPTED_ERROR, bind_legacy_execution, reset_legacy_execution
    claim_token = bind_legacy_execution(int(run_id), owner)
    try:
        await _finish_run_async(int(run_id), status="failed", error=RUN_INTERRUPTED_ERROR)
    finally:
        reset_legacy_execution(claim_token)


async def _execute_owned_mybot_run(run_id: int) -> None:
    """Own the lease and all cancellation/error exits of one persisted run.

    WorkTurn V2 and the legacy row lease share :func:`agent_lease.supervise_run`;
    only the lease store differs.
    """
    from .mybot_turn_worker import execute_work_turn
    if await execute_work_turn(int(run_id)):
        return
    from .agent_lease import claim_shielded, supervise_run
    from .mybot_run_lifecycle import assert_legacy_execution_active, claim_run

    owner = await claim_shielded(
        lambda: claim_run(int(run_id)),
        on_cancelled_claim=lambda claimed: _interrupt_unstarted_legacy_claim(int(run_id), claimed),
    )
    if owner is None:
        return
    lease = _LegacyRunLease(int(run_id), owner)

    async def body() -> None:
        await asyncio.to_thread(assert_legacy_execution_active, int(run_id))
        await _execute_mybot_run(int(run_id), lease.sink)

    await supervise_run(lease, body)


async def _execute_mybot_run(run_id: int, sink: RunEventSink) -> None:
    """执行已落库的运行。bot_id 只从这一行读取。

    默认（Jev 已降级）每一轮只走 ``execute_local_turn``。不预编译到价，
    不为分流调模型，也不自动 ``create_expert_call``。
    ``MYBOT_JEV_DEMOTED=0`` 才恢复下面的关键词 / ROUTING / CUTOVER /
    到价短路 / ExpertCall 入口。定时唤醒在两条路径上都留在本地。
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT r.id, r.user_id, r.bot_id, r.user_message, r.status, r.origin, "
            "r.schedule_task_id, b.persona, b.enabled, b.name "
            "FROM mybot_run r JOIN mybot b ON b.id = r.bot_id AND b.user_id = r.user_id "
            "WHERE r.id = ?",
            (int(run_id),),
        ).fetchone()
    if row is None or row["status"] != "running":
        return
    bot_id = int(row["bot_id"])
    user_id = int(row["user_id"])
    raw_message = str(row["user_message"] or "")
    text = visible_user_text(raw_message)
    from .mybot_turn_context import current_turn_controller
    controller = current_turn_controller()
    if controller is not None and controller.run_id == int(run_id):
        additions = [str(item.get("text") or "") for item in controller.inputs() if item.get("origin") == "user_steer"]
        if additions:
            text += "\n\n[本工作回合内用户后续补充，按提交顺序]\n" + "\n\n".join(additions)
    if not text and attachment_marker_block(raw_message):
        text = "请看附件"
    persona = (row["persona"] or "").strip()
    bot_name = (row["name"] or "").strip()
    origin = str(row["origin"] or "") if "origin" in row.keys() else ""
    from .mybot_wake import wake_origin_stays_local

    schedule_wake = wake_origin_stays_local(origin)
    peer_message = str(origin or "").strip().lower() == PEER_ORIGIN
    turn_origin = str(origin or "").strip().lower() or "message"
    from .mybot_task_gate import task_requeue_pending

    schedule_task_id = _optional_int(_row_get(row, "schedule_task_id"))
    schedule_requeue = bool(schedule_wake and task_requeue_pending(schedule_task_id))
    if str(origin or "message").strip().lower() in {"", "message"}:
        try:
            from .mybot_peer_message import dispatch_explicit_mentions

            dispatch_explicit_mentions(
                user_id=user_id,
                bot_id=bot_id,
                run_id=int(run_id),
                text=text,
                sender_name=bot_name,
            )
        except Exception:  # noqa: BLE001 - @bot 投递失败不得挡住本轮回答
            logger.exception("peer mention dispatch failed run_id=%s", run_id)
    # peer 往来留在本地 agent。不读 ROUTING / CUTOVER，也不因此打开 ExpertCall。
    if controller is not None or jev_demoted() or peer_message:
        await _execute_demoted_local_turn(
            run_id=int(run_id),
            sink=sink,
            bot_id=bot_id,
            user_id=user_id,
            raw_message=raw_message,
            text=text,
            persona=persona,
            bot_name=bot_name,
            schedule_wake=schedule_wake,
            peer_message=peer_message,
            origin=origin,
            turn_origin=turn_origin,
            schedule_requeue=schedule_requeue,
        )
        return
    if not schedule_wake:
        # 仅回滚（MYBOT_JEV_DEMOTED=0）会走到这里。到价句在进专家之前本地编译。
        # 关键词仍可能把「盯着 / 提醒我」标成 expert，但能编成 watch 的原话
        # 不到 ExpertCall。点数不足也不会把提醒做成研报卡。
        # 没有到价阈值的深度走势分析仍走原来的分流。
        from .price_alert_compile import fulfill_price_alert_turn

        fulfilled = fulfill_price_alert_turn(user_id, bot_id, text)
        if fulfilled is not None:
            await sink.aopen(execution="local")
            if fulfilled.get("error"):
                await _finish_run_async(run_id, status="failed", error=str(fulfilled["error"]))
            else:
                await _finish_run_async(
                    run_id,
                    status="succeeded",
                    answer=str(fulfilled.get("answer") or ""),
                )
            await sink.aclose_from_row()
            return
    keyword_decision = None
    live_destination = "expert"
    exec_text = text
    correction = None
    if schedule_wake:
        # 「提醒 / 定时」在交互分流里是 expert_deep。喝水这类到点提醒
        # 若跟着走，会进 ExpertCall，再被人设或近窗焦点写成研报（例如黄金分析）。
        symbols, market = extract_symbols(text)
        keyword_decision = RouteDecision(
            "local", "chat", "schedule_wake", symbols, market
        )
        live_destination = "local"
        logger.info(
            "mybot schedule wake stays local run_id=%s origin=%s",
            run_id,
            origin,
        )
    else:
        try:
            correction = resolve_route_correction(
                text, bot_id=bot_id, user_id=user_id, run_id=int(run_id)
            )
        except Exception:  # noqa: BLE001 - 纠偏识别失败回退关键词
            logger.exception("mybot route correction detect failed run_id=%s", run_id)
            correction = None
        if local_routing_enabled():
            keyword_decision = classify_mybot_intent(text)
            live_destination = keyword_decision.destination
            logger.info(
                "mybot route run_id=%s dest=%s intent=%s reason=%s",
                run_id,
                keyword_decision.destination,
                keyword_decision.intent,
                keyword_decision.reason,
            )
        if correction is not None:
            live_destination = correction.live_destination
            exec_text = correction.execution_text
            logger.info(
                "mybot route correction run_id=%s gold=%s source=%s dest=%s",
                run_id,
                correction.gold_route,
                correction.source,
                live_destination,
            )
    history_pack = None
    extra_answers = correction_answers(correction) if correction else None
    if history_pack_enabled():
        try:
            history_pack = assemble_history_pack(
                user_id=user_id,
                bot_id=bot_id,
                before_run_id=int(run_id),
                current_text=text,
            )
        except Exception:  # noqa: BLE001 - 近窗失败不得挡分流
            logger.exception("mybot history pack assemble failed run_id=%s", run_id)
            history_pack = None
        if history_pack is not None:
            extra_answers = dict(extra_answers or {})
            extra_answers["history_pack"] = history_pack.as_audit()
    on_mode_tip = ""
    if schedule_wake:
        # 不调用决策路由 / CUTOVER。否则 on 模式仍可能把这一拍升成专家。
        live_destination = "local"
        live_decision = keyword_decision or RouteDecision(
            "local", "chat", "schedule_wake", (), None
        )
    else:
        routed = maybe_record_shadow_decision(
            run_id=run_id,
            text=text,
            bot_id=bot_id,
            user_id=user_id,
            live_destination=live_destination,
            live_decision=keyword_decision,
            persona=persona,
            bot_name=bot_name,
            corrected=correction is not None,
            gold_route=correction.gold_route if correction else None,
            extra_answers=extra_answers,
        )
        if correction is not None:
            live_destination = correction.live_destination
            apply_route_example(
                correction, bot_id=bot_id, user_id=user_id, run_id=int(run_id)
            )
            symbols, market = extract_symbols(exec_text)
            live_decision = RouteDecision(
                correction.live_destination,
                "correction",
                correction.source,
                symbols,
                market,
            )
        elif local_routing_enabled():
            live_destination = routed.destination
            live_decision = keyword_decision
            on_mode_tip = routed.tip
        else:
            live_decision = keyword_decision
        if live_destination == "expert":
            # 关键词 / JEV 只是专家候选。显式请专家会在门内直接放行。
            from dataclasses import replace

            candidate = routed
            if routed.destination != live_destination:
                candidate = replace(routed, destination=live_destination)
            gated = confirm_expert_candidate(
                candidate,
                text=exec_text or text,
                decision=live_decision,
                corrected=correction is not None,
                local_routing=local_routing_enabled(),
                persona=persona,
                bot_name=bot_name,
                bot_id=bot_id,
                user_id=user_id,
                run_id=int(run_id),
            )
            if gated.destination != live_destination:
                logger.info(
                    "mybot expert gate run_id=%s dest=%s reason=%s",
                    run_id,
                    gated.destination,
                    gated.reason,
                )
                annotate_expert_gate(int(run_id), gated)
            live_destination = gated.destination
            if gated.destination == "local" and gated.tip:
                on_mode_tip = gated.tip
    if history_pack is not None:
        merge_history_pack_audit(int(run_id), history_pack)
    if live_destination == "local":
        try:
            decision = live_decision or RouteDecision(
                "local", "chat", "jev", (), None
            )
            # 本地回合把 runtime 的计划 / 工具 / 思考增量 / 正文增量推到 SSE。
            await sink.aopen(execution="local")
            local_prompt, image_paths = await _model_turn_prompt(
                exec_text, raw_message, user_id
            )
            answer = await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=bot_id,
                text=local_prompt,
                persona=persona,
                bot_name=bot_name,
                run_id=int(run_id),
                history_pack=history_pack,
                on_event=sink.handle,
                image_paths=image_paths,
                schedule_wake=schedule_wake,
                peer_message=peer_message,
                turn_origin=turn_origin,
                schedule_requeue=schedule_requeue,
            )
        except Exception as exc:  # noqa: BLE001 - 运行失败要落成终态
            from .mybot_failure import (
                FAILURE_INSUFFICIENT_POINTS,
                insufficient_points_error_text,
            )
            from .points import InsufficientPointsError

            logger.exception("mybot local run failed run_id=%s", run_id)
            if isinstance(exc, InsufficientPointsError):
                await _finish_run_async(
                    run_id,
                    status="failed",
                    error=insufficient_points_error_text(str(exc)),
                )
            else:
                await _finish_run_async(run_id, status="failed", error=str(exc))
            await sink.aclose_from_row()
            return
        local_status, local_error = getattr(answer, "status", "succeeded"), getattr(answer, "error", "")
        local_diagnostics = getattr(answer, "diagnostics", ())
        if on_mode_tip and on_mode_tip not in answer:
            answer = f"{answer}\n\n{on_mode_tip}"
        await _finish_run_async(run_id, status=local_status, answer=answer, error=local_error, diagnostics=local_diagnostics)
        await sink.aclose_from_row()
        return
    system_extra = (
        "你是用户在 mybot 里创建的一个 bot，只服务当前这条对话。"
        "解释和盯盘，不替用户下单，不承诺收益。"
        "如果用户明确要盯盘、到价、跌破、涨过、高于或低于某个价格，"
        "或要盯均线、量能、MACD、KDJ、RSI、布林、换手、估值、贵金属六因子状态，"
        "调用 create_bot_price_alert，不要调用 create_bot_schedule，"
        "也不要只回确认话术、研报卡或提示词提案。"
        "标的可以是 A 股、港股或美股代码（如 600519、00700.HK、AAPL、BRK.B），"
        "也可以是伦敦金或伦敦银。"
        "工具在用户确认前不会创建任务。对话里会渲染可点的确认卡；"
        "返回 approval_required 时只转述条件，不要声称已经建好，"
        "也不要让用户去自动化或任务列表里确认。"
        "如果用户明确要定时提醒、周期任务或只提醒一次，调用 create_bot_schedule，"
        "同样只提交确认卡。到点唤醒默认留在这个 bot 本地，创建时不要指定专家。"
    )
    recent_context = (
        history_pack.expert_brief_context() if history_pack is not None else None
    )
    # 简报标的只从本轮问句解析。不把历史规则焦点或已存 H2 行填进 symbols。
    try:
        brief = await compose_dispatch_brief(
            user_text=text,
            exec_text=exec_text,
            persona=persona,
            bot_name=bot_name,
            bot_id=bot_id,
            user_id=user_id,
            run_id=int(run_id),
            recent_context=recent_context,
            system_extra=system_extra,
        )
    except Exception:  # noqa: BLE001 - 简报层异常仍用模板派发
        logger.exception("mybot dispatch brief crashed run_id=%s", run_id)
        brief = fallback_dispatch_brief(
            user_text=text,
            exec_text=exec_text,
            persona=persona,
            bot_name=bot_name,
            recent_context=recent_context or (),
        )
    await emit_progress_ack(
        run_id=int(run_id),
        phase=PHASE_DISPATCH,
        user_text=text,
        exec_text=exec_text,
        persona=persona,
        bot_name=bot_name,
        bot_id=bot_id,
        user_id=user_id,
        system_extra=system_extra,
    )
    # 专家研报的 token 流本轮不做。这里只标记 execution=expert，
    # 阶段气泡仍由 progress_json 轮询；SSE 在终态补一条 done。
    # 幂等键仍是 mybot:{bot}:{run}。session_id 换成首页投资会话 uuid，
    # 让这一轮出现在 myfund 最近会话里。pill 仍按 expert_call 打开站内对话。
    await sink.aopen(execution="expert")
    expert_prompt, image_paths = await _model_turn_prompt(
        brief.text, raw_message, user_id
    )
    idempotency_key = f"mybot:{bot_id}:{int(run_id)}"
    invest_session_id, minted_session_id = resolve_dispatch_invest_session(
        user_id=user_id,
        bot_id=bot_id,
        run_id=int(run_id),
        title=text,
        symbols=list(brief.symbols) or None,
        idempotency_key=idempotency_key,
    )
    try:
        result = await create_expert_call(
            user_id=user_id,
            bot_id=bot_id,
            idempotency_key=idempotency_key,
            input_kind="text",
            input_text=expert_prompt,
            session_id=invest_session_id,
            message_id=int(run_id),
            persona=(row["persona"] or "").strip() or None,
            symbols=list(brief.symbols) or None,
            system_extra=expert_dispatch_system_extra(system_extra, brief),
            request_meta=brief_request_meta(brief),
            image_paths=image_paths,
        )
        from .mybot_run_lifecycle import assert_legacy_execution_active
        await asyncio.to_thread(assert_legacy_execution_active, run_id)
    except ExpertCallError as exc:
        from .mybot_failure import (
            FAILURE_INSUFFICIENT_POINTS,
            insufficient_points_error_text,
        )

        detail = f"{exc.code}: {exc.detail}"
        if str(exc.code or "").strip().lower() == FAILURE_INSUFFICIENT_POINTS:
            detail = insufficient_points_error_text(str(exc.detail or exc.code))
        await _finish_run_async(run_id, status="failed", error=detail)
        _fail_minted_invest_session(
            user_id=user_id,
            minted_session_id=minted_session_id,
            user_text=text,
        )
        await sink.aclose_from_row()
        return
    except Exception as exc:  # noqa: BLE001 - 运行失败要落成终态
        logger.exception("mybot run failed run_id=%s", run_id)
        await _finish_run_async(run_id, status="failed", error=str(exc))
        _fail_minted_invest_session(
            user_id=user_id,
            minted_session_id=minted_session_id,
            user_text=text,
        )
        await sink.aclose_from_row()
        return
    envelope = result.envelope or {}
    returned_session_id = str(envelope.get("session_id") or "")
    release_unlinked_invest_session(
        user_id=user_id,
        minted=minted_session_id,
        kept=returned_session_id,
    )
    envelope_status = str(envelope.get("status") or "")
    if envelope_status in {"succeeded", "partial"}:
        # 有回包时 complete 槽写成 bot 解读，不再另加一条「已经完成」。
        await emit_progress_ack(
            run_id=int(run_id),
            phase=PHASE_COMPLETE,
            user_text=text,
            exec_text=exec_text,
            persona=persona,
            bot_name=bot_name,
            bot_id=bot_id,
            user_id=user_id,
            agent_answer=_expert_visible_answer(envelope),
            system_extra=system_extra,
        )
    await _finish_from_expert_async(run_id, envelope)
    _record_invest_session_outcome(
        user_id=user_id,
        session_id=returned_session_id or invest_session_id,
        user_text=text,
        envelope=envelope,
    )
    await sink.aclose_from_row()


def _finish_run(
    run_id: int,
    *,
    status: str,
    answer: str = "",
    error: str = "",
    diagnostics=(),
    _loop_callbacks: list | None = None,
) -> None:
    from .mybot_public_delivery import diagnostic_marker, public_run_text
    shown = public_run_text(answer, status=status, error=error)
    answer = shown.text
    output_diagnostics = [*diagnostics, *({"kind": category} for category in shown.issue_categories)]
    if error and status != "cancelled":
        output_diagnostics.append({"kind": "internal_diagnostics", "message": diagnostic_marker(error)})
    def on_loop(callback, *args, **kwargs):
        if _loop_callbacks is None:
            return callback(*args, **kwargs)
        _loop_callbacks.append((callback, args, kwargs))
    from .mybot_turn_context import current_turn_controller
    ctrl = current_turn_controller()
    ctrl = ctrl if ctrl is not None and ctrl.run_id == int(run_id) else None
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, user_id, bot_id, user_message, status, origin FROM mybot_run WHERE id = ?",
            (int(run_id),),
        ).fetchone()
    if ctrl is not None:
        phase = ctrl.snapshot()["phase"]
        if phase in {"completed", "partial", "cancelled", "failed"}:
            return  # Duplicate final delivery is an idempotent no-op.
        if phase == "waiting_user":
            # A clarification is a resumable waiting projection, not success
            # or failure. Only the controller that requested it may deliver.
            with transaction_scope():
                ctrl.deliver_waiting(answer=(answer or "")[:_ANSWER_LIMIT], error=(error or "")[:_ERROR_LIMIT])
            ctrl.flush_changes()
            return
        # Page rows and the final answer commit under the same Bot/run/fence
        # locks. A check before this transaction would allow a late Page write.
        with transaction_scope():
            ctrl.assert_active()
            pending_research = getattr(ctrl, "pending_research_result", None)
            if status in {"succeeded", "partial"} and pending_research:
                from .mybot_research_state import save_research_result
                save_research_result(ctrl.user_id, ctrl.bot_id, ctrl.run_id, **pending_research)
            if status in {"succeeded", "partial"} and answer and row is not None:
                answer = persist_turn_library_page(
                    user_id=int(row["user_id"]), bot_id=int(row["bot_id"]),
                    run_id=int(run_id), answer=answer,
                    user_message=str(row["user_message"] or ""),
                )
                from .library_page import library_page_failed
                if library_page_failed(answer):
                    output_diagnostics.append({"kind": "internal_diagnostics", "message": "library_page_persistence_failed"})
                    answer = public_run_text(answer, status=status).text
            result = ctrl.finalize(
                outcome=status if status in {"failed", "partial"} else None,
                answer=(answer or "")[:_ANSWER_LIMIT], error=(error or "")[:_ERROR_LIMIT],
            )
        ctrl.flush_changes()
        changed = int(bool(result.get("changed")))
        was_running = row is not None and str(row["status"] or "") == "running"
        status = "succeeded" if result["phase"] == "completed" else result["phase"]
    elif _turn_plan_for_row(row) is not None:
        # Unowned enqueue callbacks/old workers cannot bypass the V2 fence.
        return
    else:
        changed = None
    if ctrl is None:
        from .mybot_run_lifecycle import legacy_execution_owner
        expected_owner = legacy_execution_owner(run_id)
        with transaction_scope() as conn:
            if row is None:
                return
            suffix = " FOR UPDATE" if _is_mysql_conn(conn) else ""
            # Cancellation uses the same Bot -> run lock order. Page and answer
            # are one transaction, so a late worker cannot create a ghost Page.
            conn.execute("SELECT id FROM mybot WHERE id=? AND user_id=?" + suffix,
                         (row["bot_id"], row["user_id"])).fetchone()
            row = conn.execute("SELECT * FROM mybot_run WHERE id=?" + suffix, (int(run_id),)).fetchone()
            if row is None or row["status"] != "running":
                return
            if expected_owner is not None and row["execution_owner"] != expected_owner:
                return
            was_running = True
            if status in {"succeeded", "partial"} and answer:
                answer = persist_turn_library_page(
                    user_id=int(row["user_id"]), bot_id=int(row["bot_id"]),
                    run_id=int(run_id), answer=answer,
                    user_message=str(row["user_message"] or ""))
                from .library_page import library_page_failed
                if library_page_failed(answer):
                    output_diagnostics.append({"kind": "internal_diagnostics", "message": "library_page_persistence_failed"})
                    answer = public_run_text(answer, status=status).text
            cur = conn.execute(
                "UPDATE mybot_run SET status = ?, answer = ?, error = ?, "
                "finished_at = CURRENT_TIMESTAMP, execution_owner = NULL, execution_lease_until = NULL "
                "WHERE id = ? AND status = 'running'",
                (status, (answer or "")[:_ANSWER_LIMIT], (error or "")[:_ERROR_LIMIT], int(run_id)),
            )
            changed = int(getattr(cur, "rowcount", -1) if cur is not None else 0)
    memory_answer = strip_library_page_markup(answer)
    if status == "partial":
        from .mybot_page_context import mark_partial_history
        memory_answer = mark_partial_history(memory_answer)
    if not was_running or changed == 0:
        return
    if row is not None:
        from .mybot_output_badcase import record_mybot_output_badcase
        record_mybot_output_badcase(user_id=int(row["user_id"]), bot_id=int(row["bot_id"]),
            run_id=int(run_id), diagnostics=output_diagnostics, status=status)
    if was_running and changed != 0 and row is not None:
        on_loop(publish_run_finished_for,
            run_id=int(run_id),
            user_id=int(row["user_id"]),
            bot_id=int(row["bot_id"]),
            status=status,
        )
    try:
        from .mybot_wake import finalize_schedule_wake

        finalize_schedule_wake(int(run_id), status)
    except Exception:  # noqa: BLE001 - 收口失败不得挡住回答
        logger.exception("schedule wake finalize failed run_id=%s", run_id)
    if (
        status == "succeeded"
        and answer
        and row is not None
        and str(_row_get(row, "origin") or "") == "peer"
    ):
        try:
            from .mybot_peer_message import reply_peer_to_sender

            on_loop(reply_peer_to_sender, int(run_id), memory_answer)
        except Exception:  # noqa: BLE001 - 回执失败不得挡住接收方答案
            logger.exception("peer completion reply failed run_id=%s", run_id)
    if status in {"succeeded", "partial"} and answer and row is not None:
        _persist_run_proposal(
            int(row["user_id"]),
            int(run_id),
            answer,
            bot_id=int(row["bot_id"]),
        )
        try:
            persist_history_focus(
                user_id=int(row["user_id"]),
                bot_id=int(row["bot_id"]),
                after_run_id=int(run_id),
                user_text=visible_user_text(str(row["user_message"] or ""))
                or str(row["user_message"] or ""),
                answer=memory_answer,
            )
        except Exception:  # noqa: BLE001 - 焦点落库不得挡应答
            logger.exception("history focus persist failed run_id=%s", run_id)
        try:
            from .mybot_run_lifecycle import detached_legacy_execution
            with detached_legacy_execution():
                on_loop(schedule_history_summary_refresh,
                    user_id=int(row["user_id"]),
                    bot_id=int(row["bot_id"]),
                    after_run_id=int(run_id),
                )
        except Exception:  # noqa: BLE001 - 摘要刷新不得挡落库
            logger.exception(
                "history summary schedule failed run_id=%s", run_id
            )
        try:
            from .mybot_session import record_succeeded_user_turn

            transcript_inserted = record_succeeded_user_turn(
                user_id=int(row["user_id"]),
                bot_id=int(row["bot_id"]),
                run_id=int(run_id),
                user_text=str(row["user_message"] or ""),
                answer=memory_answer,
                origin=str(_row_get(row, "origin") or ""),
                _defer_compact=_loop_callbacks is not None,
            )
            if transcript_inserted and _loop_callbacks is not None:
                from .mybot_session import enqueue_session_compact
                on_loop(enqueue_session_compact, user_id=int(row["user_id"]), bot_id=int(row["bot_id"]))
        except Exception:  # noqa: BLE001 - transcript 失败不得挡落库
            logger.exception("session transcript append failed run_id=%s", run_id)


async def _finish_run_async(run_id: int, *, status: str, answer: str = "", error: str = "", diagnostics=()) -> None:
    """Keep guarded DB/Page commits off-loop and spawn follow-ups on-loop."""
    callbacks = []
    pending = asyncio.create_task(asyncio.to_thread(_finish_run, run_id, status=status,
        answer=answer, error=error, diagnostics=diagnostics, _loop_callbacks=callbacks))
    cancelled = False
    try:
        await asyncio.shield(pending)
    except asyncio.CancelledError:
        cancelled = True
        await pending
    finally:
        # Publication/peer delivery include SQL and are thread-safe. Only the
        # summary task spawn stays on-loop, after its DB eligibility check.
        from .mybot_run_lifecycle import detached_legacy_execution
        with detached_legacy_execution():
            for callback, args, kwargs in callbacks:
                try:
                    if callback is schedule_history_summary_refresh:
                        from .mybot_history import history_summary_refresh_needed
                        if await asyncio.to_thread(history_summary_refresh_needed, **kwargs):
                            callback(*args, **kwargs, _prechecked=True)
                    elif inspect.iscoroutinefunction(callback):
                        await callback(*args, **kwargs)
                    else:
                        await asyncio.to_thread(callback, *args, **kwargs)
                except Exception:
                    logger.exception("mybot completion side effect deferred run_id=%s", run_id)
    if cancelled:
        raise asyncio.CancelledError
