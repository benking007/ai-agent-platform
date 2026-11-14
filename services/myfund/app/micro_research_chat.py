"""Micro-app cards in bot chat.

A bot turn can attach a card for an existing app ("show"), or propose a new
app ("create") or an edit of an existing one ("edit"). Proposals never start a
generation: the user starts it from the card, through the same owner API and
billing as the micro-research panel, so a model cannot spend points on its own.
Cards are stored per chat turn and rendered from the live app row, so status,
version and share state are never a stale snapshot. Only the owner's run list
returns them; the public share page is unchanged and serves published versions
only.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import HTTPException

from . import micro_research_store as store
from .agent_tool_registry import _reg, _schema
from .db import get_conn, transaction_scope
from .mybot_task_gate import SelfTalkDenied, refuse_unless_user_turn, turn_from_tool_args
from .time_semantics import utc_now

INTENTS = ("show", "create", "edit")
MICRO_APP_READ_TOOLS = ("micro_app_list",)
MICRO_APP_WRITE_TOOLS = ("micro_app_card",)
MAX_CARDS_PER_TURN = 3
MAX_PROMPT_CHARS = 2000
_LIST_CAP = 20


def attach_card(uid: int, bot_id: int, chat_run_id: int, *, intent: str, app_id: str | None = None,
                prompt: str | None = None) -> dict:
    if intent not in INTENTS:
        raise ValueError("intent 只能是 show、create 或 edit")
    text = str(prompt or "").strip()
    if intent in {"create", "edit"} and not 1 <= len(text) <= MAX_PROMPT_CHARS:
        raise ValueError(f"{'需求' if intent == 'create' else '修改说明'}需要 1-{MAX_PROMPT_CHARS} 字")
    if intent == "show":
        text = ""
    if intent == "create":
        app_id = None
    elif not app_id:
        raise ValueError("app_id 必填")
    store._ensure()
    with transaction_scope() as conn:
        if app_id:
            store._own(conn, uid, app_id)
        rows = conn.execute("SELECT app_id,intent,prompt FROM micro_research_chat_card WHERE user_id=? AND chat_run_id=?",
                            (uid, chat_run_id)).fetchall()
        for row in rows:
            if row["app_id"] == app_id and row["intent"] == intent and row["prompt"] == text:
                return {"duplicate": True}
        if len(rows) >= MAX_CARDS_PER_TURN:
            raise ValueError(f"每条回复最多附 {MAX_CARDS_PER_TURN} 张微投研卡片")
        card_id = uuid.uuid4().hex
        conn.execute("INSERT INTO micro_research_chat_card(id,user_id,bot_id,chat_run_id,app_id,intent,prompt,created_at) "
                     "VALUES(?,?,?,?,?,?,?,?)",
                     (card_id, uid, bot_id, chat_run_id, app_id, intent, text, _card_stamp()))
    return {"card_id": card_id}


def _card_stamp() -> str:
    # Microseconds keep cards of one reply in the order they were attached.
    return utc_now().replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")


def _app_view(app: dict) -> dict:
    latest = app.get("latest_run") or {}
    share = app.get("share") if app["published_version"] > 0 else None
    return {
        "app_id": app["app_id"], "title": app["title"], "summary": app["summary"], "phase": app["phase"],
        "latest_version": app["latest_version"], "published_version": app["published_version"],
        "latest_run": {key: latest.get(key) for key in ("id", "status", "error", "lifecycle")} if latest else None,
        "share_path": share["share_path"] if share else None, "updated_at": app["updated_at"],
    }


def cards_for_runs(uid: int, bot_id: int, run_ids: list[int]) -> dict[int, list[dict]]:
    ids = sorted({int(value) for value in run_ids if int(value) > 0})
    if not ids:
        return {}
    store._ensure()
    placeholders = ",".join("?" for _ in ids)
    out: dict[int, list[dict]] = {}
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM micro_research_chat_card WHERE user_id=? AND bot_id=? "
            f"AND chat_run_id IN ({placeholders}) ORDER BY created_at, id",
            (uid, bot_id, *ids),
        ).fetchall()
        apps: dict[str, dict | None] = {}
        for row in rows:
            app_id = row["app_id"]
            if app_id and app_id not in apps:
                found = conn.execute("SELECT * FROM micro_research_app WHERE id=? AND user_id=? AND deleted_at IS NULL",
                                     (app_id, uid)).fetchone()
                apps[app_id] = _app_view(store._app_info(conn, found)) if found else None
            card: dict[str, Any] = {"type": "micro_app", "card_id": row["id"], "intent": row["intent"],
                                    "prompt": row["prompt"] or "", "app_id": app_id}
            if app_id:
                card["app"] = apps[app_id]
                if apps[app_id] is None:
                    card["state"] = "deleted"
            out.setdefault(int(row["chat_run_id"]), []).append(card)
    return out


def _tool_json(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _context(args: dict) -> tuple[int, int, int | None] | str:
    if str(args.get("_surface") or "").strip() != "mybot_local":
        return "这个工具只能在当前 bot 的对话里使用"
    try:
        uid, bot_id = int(args.get("_user_id")), int(args.get("_bot_id"))
    except (TypeError, ValueError):
        return "缺少当前用户或 bot"
    if uid <= 0 or bot_id <= 0:
        return "缺少当前用户或 bot"
    try:
        run_id = int(args.get("_run_id"))
    except (TypeError, ValueError):
        run_id = None
    return uid, bot_id, run_id if run_id and run_id > 0 else None


async def _h_micro_app_list(args: dict) -> str:
    context = _context(args)
    if isinstance(context, str):
        return context
    uid, bot_id, _run_id = context
    needle = str(args.get("query") or "").strip().casefold()[:80]
    apps = [app for app in store.list_apps(uid)
            if not needle or needle in f"{app['title']} {app['summary']}".casefold()]
    apps.sort(key=lambda app: app.get("bot_id") != bot_id)
    items = [{key: app[key] for key in ("app_id", "title", "summary", "phase", "latest_version", "published_version")}
             for app in apps[:_LIST_CAP]]
    return _tool_json({"ok": True, "total": len(apps), "items": items,
                       "hint": "用 micro_app_card 把某个应用以卡片形式放进回复；不要在正文里贴链接。"})


async def _h_micro_app_card(args: dict) -> str:
    context = _context(args)
    if isinstance(context, str):
        return context
    uid, bot_id, run_id = context
    try:
        refuse_unless_user_turn(turn_from_tool_args(args))
    except SelfTalkDenied:
        return _tool_json({"ok": False, "code": "self_talk_forbidden", "message": "这一轮不是用户发出的消息，不能附微投研卡片。"})
    if run_id is None:
        return _tool_json({"ok": False, "message": "当前回合没有可挂卡片的消息"})
    intent = str(args.get("intent") or "show")
    try:
        result = attach_card(uid, bot_id, run_id, intent=intent, app_id=args.get("app_id"), prompt=args.get("prompt"))
    except HTTPException:
        return _tool_json({"ok": False, "message": "应用不存在"})
    except ValueError as exc:
        return _tool_json({"ok": False, "message": str(exc)})
    message = {
        "show": "卡片已附在这条回复下方，用户可以预览、打开和分享（仅已发布版本可分享）。",
        "create": "已附上新建卡片。用户点击「开始生成」后才会生成并按实际用量扣积分，现在还没有开始。",
        "edit": "已附上修改卡片。用户点击「开始修改」后才会基于当前版本继续修改，现在还没有开始。",
    }[intent]
    return _tool_json({"ok": True, **result, "message": message})


_reg(
    "micro_app_list",
    "列出当前用户的微投研小应用（可运行的投研小工具），当前 bot 的排在前面。"
    "返回 app_id、标题、阶段 phase 和版本号。只读。",
    _schema({"query": {"type": "string", "description": "按标题或简介筛选，可选"}}),
    _h_micro_app_list,
    "🧩",
    access="write",
    credential_scope="user",
)
_reg(
    "micro_app_card",
    "在这条回复下方附一张微投研卡片。intent=show 展示已有应用（预览/打开/分享）；"
    "intent=create 提议新建应用，prompt 写清用户要的功能和数据；intent=edit 提议修改已有应用，prompt 写修改说明。"
    "create/edit 只生成提议卡片，用户点击后才会开始生成并扣积分，不要声称已经生成。只在用户刚发来的这一轮调用。",
    _schema(
        {
            "intent": {"type": "string", "enum": list(INTENTS), "description": "show、create 或 edit"},
            "app_id": {"type": "string", "description": "show/edit 必填，来自 micro_app_list"},
            "prompt": {"type": "string", "description": "create/edit 必填：需求或修改说明"},
        },
        ["intent"],
    ),
    _h_micro_app_card,
    "🧩",
    access="write",
    credential_scope="user",
)
