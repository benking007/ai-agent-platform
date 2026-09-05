# -*- coding: utf-8 -*-
"""跨会话用户记忆：CRUD + flash 蒸馏（失败静默，不阻断主链路）。"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from .db import _ensure_user_memory_table, get_conn

logger = logging.getLogger(__name__)

DISTILL_SYSTEM = (
    "提取 ≤3 条值得长期记住的用户事实（持仓/偏好/关注标的/风险态度），"
    "无则输出空数组，严格 JSON [{\"what\":\"..\",\"detail\":\"..\"}]"
)
DISTILL_MAX_CHARS = 8000
SEARCH_LIMIT = 20
_AUTOMATION_MARK = "\n\n【现有自动化】"
_TOKEN_RE = re.compile(r"[A-Za-z0-9.]+|[\u4e00-\u9fff]{2,}")
_CN_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_STOP = frozenset(
    {
        "我的",
        "我们",
        "一下",
        "这个",
        "那个",
        "什么",
        "怎么",
        "多少",
        "是否",
        "请问",
        "帮我",
        "告诉",
        "知道",
        "还有",
        "可以",
        "没有",
        "还是",
        "不是",
        "一个",
        "一些",
        "自己",
        "如何",
        "怎样",
        "现在",
        "今天",
        "目前",
    }
)
_JSON_ARRAY_RE = re.compile(r"\[.*\]", re.DOTALL)


def resolve_user_id(args: dict | None) -> int | None:
    """只认会话注入的 _user_id，拒绝回退 args.user_id（防模型伪造越权）。"""
    if not isinstance(args, dict):
        return None
    raw = args.get("_user_id")
    if raw is None or raw == "":
        return None
    try:
        uid = int(raw)
    except (TypeError, ValueError):
        return None
    if uid > 0:
        return uid
    return None


def extract_keywords(query: str) -> list[str]:
    """空白/标点切词 + 中文 2-gram，去掉停用词。"""
    raw = (query or "").strip()
    if not raw:
        return []
    found = _TOKEN_RE.findall(raw)
    extra: list[str] = []
    for token in found:
        if _CN_RE.fullmatch(token) and len(token) >= 4:
            extra.extend(token[i : i + 2] for i in range(len(token) - 1))
    out: list[str] = []
    seen: set[str] = set()
    for token in found + extra:
        if token in _STOP or token in seen:
            continue
        seen.add(token)
        out.append(token)
        if len(out) >= 12:
            break
    return out


def _like_term(term: str) -> str:
    """去掉 LIKE 通配符，避免用户输入当模式。"""
    return (term or "").replace("\\", "").replace("%", "").replace("_", "")


def _row_dict(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "what": row["what"],
        "detail": row["detail"],
        "source": row["source"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def upsert_user_memory(
    user_id: int,
    what: str,
    detail: str,
    source: str = "",
) -> dict[str, Any]:
    """同一 user + what 已存在则更新 detail/source，否则插入。"""
    uid = int(user_id)
    title = (what or "").strip()
    if uid <= 0:
        raise ValueError("user_id 无效")
    if not title:
        raise ValueError("what 不能为空")
    body = (detail or "").strip()
    src = (source or "").strip() or "manual"
    with get_conn() as conn:
        _ensure_user_memory_table(conn)
        existing = conn.execute(
            "SELECT id FROM user_memory WHERE user_id = ? AND what = ?",
            (uid, title),
        ).fetchone()
        if existing is None:
            cur = conn.execute(
                "INSERT INTO user_memory (user_id, what, detail, source) "
                "VALUES (?, ?, ?, ?)",
                (uid, title, body, src),
            )
            row = conn.execute(
                "SELECT * FROM user_memory WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            payload = _row_dict(row)
            payload["updated"] = False
            return payload
        conn.execute(
            "UPDATE user_memory SET detail = ?, source = ?, "
            "updated_at = datetime('now') WHERE id = ?",
            (body, src, existing["id"]),
        )
        row = conn.execute(
            "SELECT * FROM user_memory WHERE id = ?", (existing["id"],)
        ).fetchone()
        payload = _row_dict(row)
        payload["updated"] = True
        return payload


def search_user_memory(
    user_id: int,
    query: str,
    *,
    limit: int = SEARCH_LIMIT,
) -> list[dict[str, Any]]:
    """多关键词 LIKE；无命中则回退该用户最近 limit 条。"""
    uid = int(user_id)
    cap = max(1, min(int(limit), 50))
    keywords = extract_keywords(query)
    with get_conn() as conn:
        _ensure_user_memory_table(conn)
        if keywords:
            clauses: list[str] = []
            params: list[Any] = [uid]
            for kw in keywords:
                token = _like_term(kw)
                if not token:
                    continue
                like = f"%{token}%"
                clauses.append("(what LIKE ? OR detail LIKE ?)")
                params.extend([like, like])
            if clauses:
                rows = conn.execute(
                    "SELECT * FROM user_memory WHERE user_id = ? AND ("
                    + " OR ".join(clauses)
                    + ") ORDER BY updated_at DESC, id DESC LIMIT ?",
                    (*params, cap),
                ).fetchall()
                if rows:
                    return [_row_dict(r) for r in rows]
        rows = conn.execute(
            "SELECT * FROM user_memory WHERE user_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (uid, cap),
        ).fetchall()
        return [_row_dict(r) for r in rows]


def parse_distill_json(text: str) -> list[dict[str, str]]:
    """解析蒸馏模型输出为最多 3 条 {what, detail}；失败返回空列表。"""
    raw = (text or "").strip()
    if not raw:
        return []
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, re.IGNORECASE)
    if fence:
        raw = fence.group(1).strip()
    data: Any
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        match = _JSON_ARRAY_RE.search(raw)
        if not match:
            return []
        try:
            data = json.loads(match.group(0))
        except (TypeError, ValueError):
            return []
    if not isinstance(data, list):
        return []
    out: list[dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        what = str(item.get("what") or "").strip()
        detail = str(item.get("detail") or "").strip()
        if not what:
            continue
        out.append({"what": what, "detail": detail})
        if len(out) >= 3:
            break
    return out


def user_text_for_distill(message: str) -> str:
    """去掉 chat 注入的【现有自动化】附录，只留用户原文。"""
    raw = message or ""
    idx = raw.find(_AUTOMATION_MARK)
    return raw[:idx] if idx >= 0 else raw


async def distill_turn_memory(
    user_id: int,
    user_message: str,
    answer: str,
    source: str = "",
) -> list[dict[str, Any]]:
    """用 flash 非流式蒸馏本轮事实并 upsert。异常吞掉。"""
    try:
        uid = int(user_id)
        if uid <= 0:
            return []
        from .llm import chat_completion

        blob = (
            f"用户：{user_text_for_distill(user_message)}\n\n助理：{answer or ''}"
        )
        if len(blob) > DISTILL_MAX_CHARS:
            blob = blob[:DISTILL_MAX_CHARS]
        resp = await chat_completion(
            "flash",
            [
                {"role": "system", "content": DISTILL_SYSTEM},
                {"role": "user", "content": blob},
            ],
            stream=False,
            max_tokens=1024,
        )
        content = str(resp.get("content") or "") if isinstance(resp, dict) else ""
        facts = parse_distill_json(content)
        saved: list[dict[str, Any]] = []
        for fact in facts:
            saved.append(
                upsert_user_memory(
                    uid,
                    fact["what"],
                    fact["detail"],
                    source=source or "distill",
                )
            )
        return saved
    except Exception as exc:
        logger.warning("memory distill failed user_id=%s: %s", user_id, exc)
        return []


def schedule_turn_distill(
    user_id: int | None,
    user_message: str,
    answer: str,
    source: str = "",
) -> None:
    """在当前事件循环里异步蒸馏；无 loop / 无答案则跳过。"""
    if user_id is None or not (answer or "").strip():
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    from .background_tasks import BackgroundTaskRejected, spawn_background_task

    try:
        spawn_background_task(
            distill_turn_memory(
                int(user_id), user_message or "", answer or "", source=source
            ),
            name=f"memory-distill-{int(user_id)}",
        )
    except BackgroundTaskRejected:
        logger.debug("memory distill skipped during shutdown user_id=%s", user_id)
