# -*- coding: utf-8 -*-
"""mybot 独立站点的注册表和运行记录。

bot_id 只来自路径和数据库，不接受请求体里的 bot 身份。
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .auth import get_current_user
from .background_tasks import spawn_background_task
from .db import get_conn, table_columns
from .expert import ExpertCallError, create_expert_call
from .mybot_local import execute_local_turn
from .mybot_route import classify_mybot_intent, local_routing_enabled

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/mybots", tags=["mybot"])

_ANSWER_LIMIT = 200_000
_ERROR_LIMIT = 800


class BotIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    persona: str = Field(default="", max_length=4000)
    enabled: bool = True
    expert_mounted: bool = True


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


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


def _bot_dict(row) -> dict:
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "persona": row["persona"] or "",
        "enabled": _row_bool(row, "enabled", True),
        "expert_mounted": _row_bool(row, "expert_mounted", True),
        "created_at": row["created_at"],
    }


def _run_dict(row) -> dict:
    return {
        "id": int(row["id"]),
        "bot_id": int(row["bot_id"]),
        "status": row["status"],
        "user_message": row["user_message"],
        "answer": row["answer"] or "",
        "error": row["error"] or "",
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
    }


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
    return {"bots": [_bot_dict(row) for row in rows]}


@router.post("", status_code=201)
def create_bot(body: BotIn, user: dict = Depends(get_current_user)):
    uid = _user_id(user)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="名称不能为空")
    with get_conn() as conn:
        if "expert_mounted" in table_columns(conn, "mybot"):
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    uid,
                    name,
                    body.persona.strip(),
                    1 if body.enabled else 0,
                    1 if body.expert_mounted else 0,
                ),
            )
        else:
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled) VALUES (?, ?, ?, ?)",
                (uid, name, body.persona.strip(), 1 if body.enabled else 0),
            )
        bot_id = int(cur.lastrowid)
        row = conn.execute(
            "SELECT * FROM mybot WHERE id = ? AND user_id = ?",
            (bot_id, uid),
        ).fetchone()
    return _bot_dict(row)


@router.get("/{bot_id}")
def get_bot(bot_id: int, user: dict = Depends(get_current_user)):
    uid = _user_id(user)
    with get_conn() as conn:
        row = _own_bot(conn, uid, bot_id)
    return _bot_dict(row)


@router.get("/{bot_id}/runs")
def list_runs(bot_id: int, user: dict = Depends(get_current_user)):
    uid = _user_id(user)
    with get_conn() as conn:
        _own_bot(conn, uid, bot_id)
        rows = conn.execute(
            "SELECT * FROM mybot_run WHERE bot_id = ? AND user_id = ? ORDER BY id",
            (int(bot_id), uid),
        ).fetchall()
    return {"runs": [_run_dict(row) for row in rows]}


@router.post("/{bot_id}/messages", status_code=202)
async def post_message(
    bot_id: int,
    body: MessageIn,
    user: dict = Depends(get_current_user),
):
    uid = _user_id(user)
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="消息不能为空")
    with get_conn() as conn:
        bot = _own_bot(conn, uid, bot_id)
        if not _row_bool(bot, "enabled", True):
            raise HTTPException(status_code=409, detail="bot 已停用")
        # 本地分流开启时，未挂载专家仍可走行情/持仓等日常路径。
        if not _row_bool(bot, "expert_mounted", True) and not local_routing_enabled():
            raise HTTPException(status_code=409, detail="未开通专家")
        cur = conn.execute(
            "INSERT INTO mybot_run (user_id, bot_id, status, user_message) "
            "VALUES (?, ?, 'running', ?)",
            (uid, int(bot["id"]), text),
        )
        run_id = int(cur.lastrowid)
    spawn_background_task(
        execute_mybot_run(run_id),
        name=f"mybot-run-{run_id}",
    )
    return {"run_id": run_id, "bot_id": int(bot["id"]), "status": "running"}


def _finish_from_expert(run_id: int, envelope: dict) -> None:
    status = str(envelope.get("status") or "")
    answer = ""
    payload = envelope.get("answer") or {}
    if isinstance(payload, dict):
        answer = str(payload.get("text") or "")
    error = envelope.get("error") or {}
    if isinstance(error, dict):
        error_text = str(error.get("detail") or error.get("code") or "")
        code = str(error.get("code") or "")
    else:
        error_text = str(error or "")
        code = ""
    if status in {"succeeded", "partial"} and answer:
        _finish_run(run_id, status="succeeded", answer=answer)
        return
    if code:
        error_text = f"{code}: {error_text}" if error_text and code not in error_text else (error_text or code)
    _finish_run(run_id, status="failed", error=error_text or status or "expert_internal")


async def execute_mybot_run(run_id: int) -> None:
    """执行已落库的运行。bot_id 只从这一行读取。

    日常意图走 L1 本地工具；深度工作仍经 L2 ``create_expert_call``，不直调 run_agent。
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT r.id, r.user_id, r.bot_id, r.user_message, r.status, "
            "b.persona, b.enabled, b.name "
            "FROM mybot_run r JOIN mybot b ON b.id = r.bot_id AND b.user_id = r.user_id "
            "WHERE r.id = ?",
            (int(run_id),),
        ).fetchone()
    if row is None or row["status"] != "running":
        return
    bot_id = int(row["bot_id"])
    user_id = int(row["user_id"])
    text = str(row["user_message"] or "")
    if local_routing_enabled():
        decision = classify_mybot_intent(text)
        logger.info(
            "mybot route run_id=%s dest=%s intent=%s reason=%s",
            run_id,
            decision.destination,
            decision.intent,
            decision.reason,
        )
        if decision.destination == "local":
            try:
                answer = await execute_local_turn(
                    decision,
                    user_id=user_id,
                    bot_id=bot_id,
                    text=text,
                    persona=(row["persona"] or "").strip(),
                    bot_name=(row["name"] or "").strip(),
                )
            except Exception as exc:  # noqa: BLE001 - 运行失败要落成终态
                logger.exception("mybot local run failed run_id=%s", run_id)
                _finish_run(run_id, status="failed", error=str(exc))
                return
            _finish_run(run_id, status="succeeded", answer=answer)
            return
    try:
        result = await create_expert_call(
            user_id=user_id,
            bot_id=bot_id,
            idempotency_key=f"mybot:{bot_id}:{int(run_id)}",
            input_kind="text",
            input_text=text,
            session_id=f"mybot:{bot_id}:{int(run_id)}",
            persona=(row["persona"] or "").strip() or None,
            system_extra=(
                "你是用户在 mybot 里创建的一个 bot，只服务当前这条对话。"
                "解释和盯盘，不替用户下单，不承诺收益。"
            ),
        )
    except ExpertCallError as exc:
        _finish_run(run_id, status="failed", error=f"{exc.code}: {exc.detail}")
        return
    except Exception as exc:  # noqa: BLE001 - 运行失败要落成终态
        logger.exception("mybot run failed run_id=%s", run_id)
        _finish_run(run_id, status="failed", error=str(exc))
        return
    _finish_from_expert(run_id, result.envelope)


def _finish_run(
    run_id: int,
    *,
    status: str,
    answer: str = "",
    error: str = "",
) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE mybot_run SET status = ?, answer = ?, error = ?, "
            "finished_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND status = 'running'",
            (
                status,
                (answer or "")[:_ANSWER_LIMIT],
                (error or "")[:_ERROR_LIMIT],
                int(run_id),
            ),
        )
