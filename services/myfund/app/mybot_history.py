# -*- coding: utf-8 -*-
"""H0 HistoryPack：同一 user×bot 的近窗原文 + 启发式焦点，注入 L1 ``run_agent``。

不引入 Hindsight / 向量库 / 摘要表。历史只服务指代与连贯，不替用户下买卖结论。
影子 classify / Jev 热路径不得加载整段近窗（见 ``classify_context``）。
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from . import config
from .db import get_conn
from .mybot_route import extract_symbols

logger = logging.getLogger(__name__)

NEAR_WINDOW_TURNS = 8
TOKEN_BUDGET = 3000
FOCUS_MAX = 3
_FETCH_RUN_LIMIT = 24
_CLEAR_FOCUS_PHRASES = ("忘掉刚才", "换个话题")
_NAME_TO_CODE: dict[str, str] = {
    "恒生电子": "600570",
    "贵州茅台": "600519",
    "茅台": "600519",
    "五粮液": "000858",
    "宁德时代": "300750",
    "比亚迪": "002594",
}
_CODE_NAME_RE = re.compile(
    r"(?P<code>(?:sz|sh|bj)?\d{6}(?:\.(?:SH|SZ|BJ))?)\s*[（(]?\s*"
    r"(?P<name>[\u4e00-\u9fff]{2,8})"
    r"|(?P<name2>[\u4e00-\u9fff]{2,8})\s*[（(]?\s*"
    r"(?P<code2>(?:sz|sh|bj)?\d{6}(?:\.(?:SH|SZ|BJ))?)",
    re.IGNORECASE,
)
_A_DIGITS_RE = re.compile(r"(\d{6})")
_TOOL_JSON_KEYS = frozenset(
    {
        "tool",
        "tool_calls",
        "arguments",
        "function",
        "ok",
        "data",
        "result",
        "output",
    }
)


@dataclass(frozen=True)
class HistoryPack:
    """近窗 messages + 焦点提示 + 审计字段。``summary_used`` 在 H0 恒为 False。"""

    messages: tuple[dict[str, str], ...]
    focus_symbols: tuple[str, ...]
    focus_hint: str
    focus_cleared: bool = False
    history_turns: int = 0
    summary_used: bool = False
    approx_tokens: int = 0

    def as_audit(self) -> dict[str, Any]:
        return {
            "history_turns": int(self.history_turns),
            "focus": list(self.focus_symbols) if self.focus_hint else [],
            "summary_used": bool(self.summary_used),
            "approx_tokens": int(self.approx_tokens),
            "focus_cleared": bool(self.focus_cleared),
        }

    @property
    def focus_codes(self) -> tuple[str, ...]:
        return tuple(
            item
            for item in self.focus_symbols
            if isinstance(item, str) and _A_DIGITS_RE.fullmatch(item)
        )

    def expert_brief_context(self, *, turns: int = 2) -> tuple[str, ...]:
        """ExpertCall brief：焦点一行 + 最近 1～2 轮，不塞整窗。"""
        lines: list[str] = []
        if self.focus_hint:
            lines.append(f"焦点：{self.focus_hint}")
        cap = max(0, int(turns))
        for item in self.messages[-cap:]:
            role = "用户" if item.get("role") == "user" else "助手"
            content = str(item.get("content") or "").strip()
            if content:
                lines.append(f"{role}：{content}")
        return tuple(lines)

    def classify_context(self) -> tuple[str, ...]:
        """影子 classify 最多一行焦点；禁止整段近窗。"""
        if self.focus_hint:
            return (f"焦点：{self.focus_hint}",)
        return ()


def history_pack_enabled() -> bool:
    """``MYBOT_HISTORY_PACK`` 默认开；``0/false/off`` 关闭注入。"""
    return config._env_bool("MYBOT_HISTORY_PACK", True)


def clears_focus_hint(text: str) -> bool:
    message = text or ""
    return any(phrase in message for phrase in _CLEAR_FOCUS_PHRASES)


def assemble_history_pack(
    *,
    user_id: int,
    bot_id: int,
    before_run_id: int | None = None,
    current_text: str = "",
    near_window: int = NEAR_WINDOW_TURNS,
    token_budget: int = TOKEN_BUDGET,
    turns: Sequence[Mapping[str, Any]] | None = None,
) -> HistoryPack:
    """从同一 user×bot 已成功时间线组装 HistoryPack。

    失败 run / 空答 / 纯系统不进窗。超预算先砍更早轮次。
    「忘掉刚才 / 换个话题」只清焦点提示，不截断已存历史。
    """
    raw_turns = (
        list(turns)
        if turns is not None
        else _load_succeeded_turns(
            user_id=int(user_id),
            bot_id=int(bot_id),
            before_run_id=before_run_id,
        )
    )
    window = _select_near_window(
        raw_turns, near_window=near_window, token_budget=token_budget
    )
    messages = tuple(
        {"role": str(item["role"]), "content": str(item["content"])} for item in window
    )
    texts = [str(item["content"]) for item in window]
    focus = extract_focus_symbols(texts)
    cleared = clears_focus_hint(current_text)
    hint = "" if cleared else _format_focus_hint(focus)
    approx = sum(len(item["content"]) for item in messages)
    return HistoryPack(
        messages=messages,
        focus_symbols=focus,
        focus_hint=hint,
        focus_cleared=cleared,
        history_turns=len(messages),
        summary_used=False,
        approx_tokens=approx,
    )


def extract_focus_symbols(texts: Sequence[str], *, limit: int = FOCUS_MAX) -> tuple[str, ...]:
    """近窗内最近 1～3 个 A 股代码 / 简称。不写焦点表。"""
    ordered: list[str] = []
    for text in texts:
        for token in _scan_focus_tokens(text):
            if token in ordered:
                ordered.remove(token)
            ordered.append(token)
    cap = max(0, int(limit))
    return tuple(ordered[-cap:])


def merge_history_pack_audit(run_id: int, pack: HistoryPack) -> None:
    """把审计并进已有 ``answers_json``。不新建行（routing=off 保持空表）。"""
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id, answers_json FROM mybot_route_decision "
                "WHERE run_id = ? ORDER BY id DESC LIMIT 1",
                (int(run_id),),
            ).fetchone()
            if row is None:
                return
            try:
                payload = json.loads(row["answers_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            payload["history_pack"] = pack.as_audit()
            conn.execute(
                "UPDATE mybot_route_decision SET answers_json = ? WHERE id = ?",
                (json.dumps(payload, ensure_ascii=False), int(row["id"])),
            )
    except Exception:  # noqa: BLE001 - 审计失败不得挡应答
        logger.exception("history_pack audit merge failed run_id=%s", run_id)


def _load_succeeded_turns(
    *,
    user_id: int,
    bot_id: int,
    before_run_id: int | None,
) -> list[dict[str, str]]:
    params: list[Any] = [int(bot_id), int(user_id)]
    sql = (
        "SELECT id, user_message, answer, status FROM mybot_run "
        "WHERE bot_id = ? AND user_id = ? AND status = 'succeeded' "
    )
    if before_run_id is not None:
        sql += "AND id < ? "
        params.append(int(before_run_id))
    sql += "ORDER BY id DESC LIMIT ?"
    params.append(_FETCH_RUN_LIMIT)
    try:
        with get_conn() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
    except Exception:  # noqa: BLE001 - 近窗失败则空包，不挡本轮
        logger.exception(
            "load history turns failed bot_id=%s user_id=%s run_id=%s",
            bot_id,
            user_id,
            before_run_id,
        )
        return []
    turns: list[dict[str, str]] = []
    for row in reversed(list(rows or ())):
        user = clip_window_text(str(row["user_message"] or ""), role="user")
        if user:
            turns.append({"role": "user", "content": user})
        answer = clip_window_text(str(row["answer"] or ""), role="assistant")
        if answer:
            turns.append({"role": "assistant", "content": answer})
    return turns


def clip_window_text(text: str, *, role: str = "assistant") -> str:
    """近窗正文：丢掉工具 JSON；专家长文只留标题 / 一行结论。"""
    raw = (text or "").strip()
    if not raw:
        return ""
    if role == "assistant" and _looks_like_tool_json(raw):
        return ""
    if role == "assistant" and _is_long_form(raw):
        return _expert_one_liner(raw)
    return raw


def _select_near_window(
    turns: Sequence[Mapping[str, Any]],
    *,
    near_window: int,
    token_budget: int,
) -> list[dict[str, str]]:
    cleaned: list[dict[str, str]] = []
    for item in turns:
        role = str(item.get("role") or "").strip()
        content = str(item.get("content") or "").strip()
        if role not in {"user", "assistant"} or not content:
            continue
        cleaned.append({"role": role, "content": content})
    cap = max(0, int(near_window))
    selected = cleaned[-cap:] if cap else []
    budget = max(0, int(token_budget))
    while selected and _approx_tokens(selected) > budget:
        selected = selected[1:]
    if selected and _approx_tokens(selected) > budget:
        last = selected[-1]
        room = max(0, budget - _approx_tokens(selected[:-1]))
        selected[-1] = {
            "role": last["role"],
            "content": _clip_chars(last["content"], room),
        }
        if not selected[-1]["content"]:
            selected = selected[:-1]
    return selected


def _scan_focus_tokens(text: str) -> list[str]:
    message = text or ""
    tokens: list[str] = []
    symbols, market = extract_symbols(message)
    if market == "a":
        tokens.extend(symbols)
    else:
        tokens.extend(item for item in symbols if _A_DIGITS_RE.fullmatch(item or ""))
    for match in _CODE_NAME_RE.finditer(message):
        code = _norm_a_code(match.group("code") or match.group("code2") or "")
        name = (match.group("name") or match.group("name2") or "").strip()
        if code:
            tokens.append(code)
        if name and name not in _FOCUS_NAME_STOP:
            tokens.append(name)
    for name, code in _NAME_TO_CODE.items():
        if name in message:
            tokens.append(code)
            tokens.append(name)
    return tokens


def _format_focus_hint(symbols: Sequence[str]) -> str:
    labels = [item.strip() for item in symbols if str(item).strip()]
    if not labels:
        return ""
    return "、".join(labels)


def _norm_a_code(raw: str) -> str:
    digits = re.sub(r"[^0-9]", "", raw or "")
    return digits[-6:] if len(digits) >= 6 else ""


def _looks_like_tool_json(text: str) -> bool:
    body = (text or "").strip()
    if not body or body[0] not in "{[":
        return False
    try:
        loaded = json.loads(body)
    except (TypeError, ValueError, json.JSONDecodeError):
        return False
    if isinstance(loaded, list):
        return True
    if isinstance(loaded, dict):
        keys = {str(key) for key in loaded}
        return bool(keys & _TOOL_JSON_KEYS)
    return False


def _is_long_form(text: str) -> bool:
    try:
        from .answer_cards import is_long_form

        return bool(is_long_form(text))
    except Exception:  # noqa: BLE001
        return len(text) >= 360


def _expert_one_liner(text: str) -> str:
    try:
        from .answer_cards import reader_card_from_markdown

        card = reader_card_from_markdown(text)
    except Exception:  # noqa: BLE001
        card = None
    if isinstance(card, Mapping):
        title = str(card.get("title") or "").strip()
        excerpt = str(card.get("excerpt") or "").strip()
        if title and excerpt and excerpt not in title:
            return f"{title}：{excerpt}"
        return title or excerpt
    first = next((line.strip() for line in (text or "").splitlines() if line.strip()), "")
    return _clip_chars(first, 80)


def _approx_tokens(items: Iterable[Mapping[str, Any]]) -> int:
    return sum(len(str(item.get("content") or "")) for item in items)


def _clip_chars(text: str, limit: int) -> str:
    body = (text or "").strip()
    if limit <= 0:
        return ""
    if len(body) <= limit:
        return body
    if limit <= 1:
        return body[:limit]
    return body[: limit - 1].rstrip() + "…"


_FOCUS_NAME_STOP = frozenset(
    {
        "现在",
        "多少",
        "行情",
        "现价",
        "适合",
        "买入",
        "看看",
        "今天",
        "这个",
        "那个",
        "价格",
        "多少钱",
        "请问",
        "可以",
    }
)
