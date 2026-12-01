"""Micro-app cards in bot chat.

A bot turn can attach a card for an existing app ("show"), create a new app
("create") or edit an existing one ("edit"). Create and edit start generation
right away through the same path and billing as the micro-research panel (the
bot's or user's BYOK model costs 0 points); edits keep the app_id and continue
its version chain. Only user turns may do this. Publishing stays manual.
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
from .micro_research_sources import SOURCE_HINTS_SCHEMA, normalize_source_hints
from .mybot_task_gate import SelfTalkDenied, refuse_unless_user_turn, turn_from_tool_args
from .time_semantics import utc_now

INTENTS = ("show", "create", "edit")
MICRO_APP_READ_TOOLS = ("micro_app_list",)
MICRO_APP_WRITE_TOOLS = ("micro_app_card",)
MAX_CARDS_PER_TURN = 3
MAX_PROMPT_CHARS = 2000
MAX_TITLE_CHARS = 40
_LIST_CAP = 20


def _clean_prompt(intent: str, prompt: str | None) -> str:
    if intent not in INTENTS:
        raise ValueError("intent 只能是 show、create 或 edit")
    text = str(prompt or "").strip()
    if intent == "show":
        return ""
    if not 1 <= len(text) <= MAX_PROMPT_CHARS:
        raise ValueError(f"{'需求' if intent == 'create' else '修改说明'}需要 1-{MAX_PROMPT_CHARS} 字")
    return text


def _existing_cards(conn, uid: int, chat_run_id: int) -> list:
    return conn.execute("SELECT app_id,intent,prompt FROM micro_research_chat_card WHERE user_id=? AND chat_run_id=?",
                        (uid, chat_run_id)).fetchall()


def check_card_slot(uid: int, chat_run_id: int, *, intent: str, app_id: str | None, prompt: str) -> bool:
    """False when this exact card is already attached; raises when the turn is full."""
    store._ensure()
    with get_conn() as conn:
        rows = _existing_cards(conn, uid, chat_run_id)
    if any(row["app_id"] == app_id and row["intent"] == intent and (row["prompt"] or "") == prompt for row in rows):
        return False
    if intent != "show" and any(row["intent"] == intent and (row["prompt"] or "") == prompt for row in rows):
        return False
    if len(rows) >= MAX_CARDS_PER_TURN:
        raise ValueError(f"每条回复最多附 {MAX_CARDS_PER_TURN} 张微投研卡片")
    return True


def attach_card(uid: int, bot_id: int, chat_run_id: int, *, intent: str, app_id: str | None = None,
                prompt: str | None = None) -> dict:
    text = _clean_prompt(intent, prompt)
    if not app_id:
        raise ValueError("app_id 必填")
    store._ensure()
    with transaction_scope() as conn:
        store._own(conn, uid, app_id)
        rows = _existing_cards(conn, uid, chat_run_id)
        for row in rows:
            if row["app_id"] == app_id and row["intent"] == intent and (row["prompt"] or "") == text:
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


def _default_title(prompt: str) -> str:
    first = prompt.splitlines()[0].strip(" 。，,.;；:：")
    return (first[:MAX_TITLE_CHARS - 1] + "…") if len(first) > MAX_TITLE_CHARS else first or "微投研应用"


def _points_gate(uid: int, bot_id: int) -> dict:
    from .micro_research import generation_model
    from .mybot_models import resolve_mybot_model
    from .points import ensure_points_for_run

    model = generation_model(uid, bot_id)
    if not model["byok"]:
        ensure_points_for_run(uid, "mybot_local", resolve_mybot_model(None, user_id=uid, bot_id=bot_id).key,
                              reserve=False)
    return model


def chat_image_attachments(uid: int, bot_id: int, chat_run_id: int) -> list[dict] | None:
    """Images the user attached on this chat turn, in the generate-request shape.

    A turn with no image returns None so the generation request omits attachments.
    File attachments and paths outside this user's uploads are left out.
    """
    from .db import table_columns
    from .uploads import IMAGE_EXTS, IMAGE_PATH_RE, UPLOAD_ID_RE, resolve_owned_path, resolve_upload_path, sanitize_filename

    with get_conn() as conn:
        if "user_message" not in table_columns(conn, "mybot_run"):
            return None
        row = conn.execute(
            "SELECT user_message FROM mybot_run WHERE id=? AND user_id=? AND bot_id=?",
            (int(chat_run_id), int(uid), int(bot_id)),
        ).fetchone()
    if row is None:
        return None
    found: list[dict] = []
    seen: set[str] = set()
    for match in IMAGE_PATH_RE.finditer(row["user_message"] or ""):
        owned = resolve_owned_path(match.group(1).strip(), uid)
        if owned is None:
            continue
        file_id = owned.stem.lower()
        if file_id in seen or not UPLOAD_ID_RE.match(file_id):
            continue
        path = resolve_upload_path(file_id, uid)
        if path is None or path.suffix.lower().lstrip(".") not in IMAGE_EXTS:
            continue
        seen.add(file_id)
        found.append({"id": file_id, "kind": "image", "name": sanitize_filename(path.name)[:256]})
    return found or None


async def start_from_chat(uid: int, bot_id: int, chat_run_id: int, *, intent: str, app_id: str | None,
                          prompt: str, title: str | None = None, sources: list | None = None) -> dict:
    """Start a create/edit generation and attach its card. Raises ValueError/HTTPException."""
    import asyncio
    from .micro_research import start_generation
    from .points import InsufficientPointsError

    if intent == "edit":
        if not app_id:
            raise ValueError("app_id 必填")
        await asyncio.to_thread(store.get_app, uid, app_id)
    else:
        app_id = None
    if not await asyncio.to_thread(check_card_slot, uid, chat_run_id, intent=intent, app_id=app_id, prompt=prompt):
        return {"duplicate": True}
    try:
        model = await asyncio.to_thread(_points_gate, uid, bot_id)
    except InsufficientPointsError as exc:
        raise ValueError(f"积分不足，无法开始生成：{exc}") from None
    created = False
    if intent == "create":
        name = str(title or "").strip()[:MAX_TITLE_CHARS] or _default_title(prompt)
        app = await asyncio.to_thread(store.create_app, uid, name, prompt, bot_id)
        app_id, created = app["app_id"], True
    try:
        images = await asyncio.to_thread(chat_image_attachments, uid, bot_id, chat_run_id)
        run = await start_generation(uid, app_id, prompt=prompt if intent == "create" else None,
                                     instruction=prompt if intent == "edit" else None,
                                     source_hints=normalize_source_hints(sources) or None,
                                     attachments=images)
    except HTTPException:
        if created:
            await asyncio.to_thread(store.delete_app, uid, app_id)
        raise
    card = await asyncio.to_thread(attach_card, uid, bot_id, chat_run_id, intent=intent, app_id=app_id, prompt=prompt)
    return {**card, "app_id": app_id, "run_id": run["id"], "byok": model["byok"],
        **({'billing_owner':'model_proxy_attempt_v1'} if run.get('billing_owner')=='model_proxy_attempt_v1' else {})}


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
        return _tool_json({"ok": False, "code": "self_talk_forbidden", "message": "这一轮不是用户发出的消息，不能附微投研卡片或开始生成。"})
    if run_id is None:
        return _tool_json({"ok": False, "message": "当前回合没有可挂卡片的消息"})
    intent = str(args.get("intent") or "show")
    try:
        text = _clean_prompt(intent, args.get("prompt"))
        if intent == "show":
            result = attach_card(uid, bot_id, run_id, intent=intent, app_id=args.get("app_id"))
        else:
            result = await start_from_chat(uid, bot_id, run_id, intent=intent, app_id=args.get("app_id"),
                                           prompt=text, title=args.get("title"), sources=args.get("sources"))
    except HTTPException as exc:
        return _tool_json({"ok": False, "message": "应用不存在" if exc.status_code == 404 else str(exc.detail)})
    except ValueError as exc:
        return _tool_json({"ok": False, "message": str(exc)})
    if result.get("duplicate"):
        return _tool_json({"ok": True, "duplicate": True, "message": "这张卡片已经附过了，不要重复调用。"})
    cost = "使用用户自己的模型，不扣积分" if result.get("byok") else ("按实际模型用量计费" if result.get('billing_owner')=='model_proxy_attempt_v1' else "按实际模型用量扣积分，失败自动退还")
    message = {
        "show": "卡片已附在这条回复下方，用户可以预览、打开和分享（仅已发布版本可分享）。",
        "create": f"已开始生成，进度显示在卡片上（{cost}）。生成通常需要几分钟；完成后用户可预览和保存，发布后才能分享。",
        "edit": f"已开始在原应用上修改，完成后会成为新版本（{cost}）。发布后分享链接才会更新。",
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
    "intent=create 新建应用并立即开始生成，prompt 写清用户要的功能和数据，title 可选；"
    "intent=edit 立即在已有应用上开始修改（同一 app_id，生成新版本），prompt 写修改说明。"
    "create/edit 会消耗积分（用户自带模型时不扣），只在用户明确要做或要改应用时调用；生成需要几分钟，不要声称已经完成。"
    "不会自动发布。只在用户刚发来的这一轮调用。",
    _schema(
        {
            "intent": {"type": "string", "enum": list(INTENTS), "description": "show、create 或 edit"},
            "app_id": {"type": "string", "description": "show/edit 必填，来自 micro_app_list"},
            "prompt": {"type": "string", "description": "create/edit 必填：需求或修改说明"},
            "title": {"type": "string", "description": "create 可选：应用名称，40 字以内"},
            "sources": SOURCE_HINTS_SCHEMA,
        },
        ["intent"],
    ),
    _h_micro_app_card,
    "🧩",
    access="write",
    credential_scope="user",
)
