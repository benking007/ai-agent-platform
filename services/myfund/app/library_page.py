# -*- coding: utf-8 -*-
"""回合结束后，把 Bot / Expert 的长回答收成一条资料库页面。

判定只看终态可见正文，不在流式过程中截断。超过 800 个 Unicode 码位，
或用户明确要求写入资料库 / 写成页面时，正文进 ``library_item``（source=bot）。
聊天里只留一两句导语和一张页面卡。保存失败则退回完整气泡，并附一句说明。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from .answer_cards import extract_headings, is_long_form
from .chat_proposal import strip_display_json
from .db import get_conn, table_columns
from .mybot_library import save_turn_library_page
from .orchestration_core import strip_unparsed_tool_call_xml
from .uploads import visible_user_text

logger = logging.getLogger(__name__)

LIBRARY_PAGE_MIN_CODEPOINTS = 800
LIBRARY_PAGE_FAIL_NOTICE = "资料页没有保存成功，下面是完整回答。"
_TITLE_LIMIT = 80
_SUMMARY_LIMIT = 280
_TOC_LIMIT = 32
_MARK_OPEN = "<!--library_page "
_MARK_CLOSE = "-->"
_FAIL_MARK = "<!--library_page_failed-->"
_EXPLICIT_RE = re.compile(r"资料库|写成页面|library\s*page", re.IGNORECASE)
_H1_RE = re.compile(r"^#(?!#)\s+(.+?)\s*$", re.M)
_THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>.*?</think>", re.IGNORECASE | re.DOTALL)
_THINK_OPEN_RE = re.compile(r"<think\b[^>]*>.*\Z", re.IGNORECASE | re.DOTALL)
_TOOL_FENCE_RE = re.compile(r"```tool\s*\n.*?```", re.IGNORECASE | re.DOTALL)
_BOLD_RE = re.compile(r"[*_`]+")
_FOLLOW_MARKS = ('"follow_up"', '"suggested_follow_up"')
_TAIL_MARKS = ('"ask_user"', '"proposal"', *_FOLLOW_MARKS)
_CUE = "你可以追问一句"


def visible_assistant_body(text: str) -> str:
    """去掉思考块和工具调用噪声，留下用户能读的回答。"""

    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return ""
    raw = _THINK_BLOCK_RE.sub("", raw)
    raw = _THINK_OPEN_RE.sub("", raw)
    raw = strip_unparsed_tool_call_xml(raw)
    raw = _TOOL_FENCE_RE.sub("", raw)
    return raw.strip()


def page_body(text: str) -> str:
    """资料页正文：可见回答去掉提案 / 追问 JSON。"""

    visible = visible_assistant_body(text)
    body = strip_display_json(visible)
    for mark in _FOLLOW_MARKS:
        blob = _raw_marked_object(body, mark)
        if blob:
            body = body.replace(blob, "", 1)
    return body.strip()


def user_asked_for_library_page(user_message: str) -> bool:
    text = visible_user_text(user_message) or str(user_message or "")
    return bool(_EXPLICIT_RE.search(text))


def should_persist_library_page(
    body: str,
    user_message: str,
    *,
    expert: bool = False,
) -> bool:
    """终态才调用。空正文不建页。专家沿用原来的长文判定，本地只看 800 码位和显式要求。"""

    text = str(body or "").strip()
    if not text:
        return False
    if user_asked_for_library_page(user_message):
        return True
    if len(text) > LIBRARY_PAGE_MIN_CODEPOINTS:
        return True
    return bool(expert and is_long_form(text))


def library_page_title(body: str, user_message: str) -> str:
    for match in _H1_RE.finditer(body or ""):
        title = _plain(match.group(1))
        if title and not re.match(r"^目录\s*$", title, re.I):
            return _clip(title, _TITLE_LIMIT) or "资料页"
    return _user_title(user_message)


def library_page_summary(body: str) -> str:
    paragraph = _first_paragraph(body)
    if not paragraph:
        return ""
    sentences: list[str] = []
    for match in re.finditer(r"[^。！？!?]+[。！？!?]?", paragraph):
        piece = match.group(0).strip()
        if not piece:
            continue
        sentences.append(piece)
        if len(sentences) >= 2:
            break
    text = "".join(sentences).strip() or paragraph
    return _clip(text, _SUMMARY_LIMIT)


def library_page_toc(body: str, title: str) -> list[str]:
    items: list[str] = []
    for heading in extract_headings(body):
        if heading == title or re.match(r"^目录\s*$", heading, re.I):
            continue
        items.append(heading)
        if len(items) >= _TOC_LIMIT:
            break
    return items


def encode_library_page_answer(lead: str, card: dict[str, Any], tail: str = "") -> str:
    payload = {
        "id": int(card["library_item_id"]),
        "title": str(card.get("title") or ""),
        "summary": str(card.get("excerpt") or ""),
        "toc": [str(item) for item in (card.get("toc") or []) if str(item).strip()],
    }
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    parts = [str(lead or "").strip()]
    extra = str(tail or "").strip()
    if extra:
        parts.append(extra)
    parts.append(f"{_MARK_OPEN}{blob}{_MARK_CLOSE}")
    return "\n\n".join(part for part in parts if part)


def split_library_page_marker(text: str) -> tuple[str, dict[str, Any] | None]:
    raw = str(text or "")
    start = raw.rfind(_MARK_OPEN)
    if start < 0:
        return raw, None
    json_start = start + len(_MARK_OPEN)
    while json_start < len(raw) and raw[json_start].isspace():
        json_start += 1
    blob = _extract_json_object(raw, json_start)
    if not blob:
        return raw, None
    end = json_start + len(blob)
    close = raw.find(_MARK_CLOSE, end)
    if close < 0:
        return raw, None
    between = raw[end:close]
    if between.strip():
        return raw, None
    try:
        payload = json.loads(blob)
    except ValueError:
        return raw, None
    if not isinstance(payload, dict):
        return raw, None
    cleaned = f"{raw[:start]}{raw[close + len(_MARK_CLOSE) :]}".strip()
    return cleaned, payload


def strip_library_page_markup(text: str) -> str:
    cleaned, _payload = split_library_page_marker(text)
    return cleaned.replace(_FAIL_MARK, "").strip()


def library_page_failed(text: str) -> bool:
    return _FAIL_MARK in str(text or "")


def library_card_from_payload(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    try:
        item_id = int(payload.get("id"))
    except (TypeError, ValueError):
        return None
    if item_id <= 0:
        return None
    title = _clip(_plain(str(payload.get("title") or "")), _TITLE_LIMIT) or "资料页"
    summary = _clip(
        _plain(str(payload.get("summary") or payload.get("excerpt") or "")),
        _SUMMARY_LIMIT,
    )
    toc_raw = payload.get("toc") if isinstance(payload.get("toc"), list) else []
    toc = [str(item).strip() for item in toc_raw if str(item).strip()][:_TOC_LIMIT]
    return {
        "type": "reader",
        "kind": "library",
        "title": title,
        "excerpt": summary,
        "toc": toc,
        "library_item_id": item_id,
        "markdown": "",
    }


def library_card_from_stored(text: str) -> tuple[str, dict[str, Any] | None]:
    cleaned, payload = split_library_page_marker(text)
    return strip_library_page_markup(cleaned), library_card_from_payload(payload)


def present_stored_answer(
    stored: str,
    *,
    allow_legacy_reader: bool = False,
    report_title: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """把库里的终态回答还原成气泡正文和卡片。

    新写入的资料页只带 id，不把全文塞进列表接口。
    没有标记的旧专家长文仍走原来的 reader 卡，避免历史对话倒出整篇正文。
    """

    from .answer_cards import build_answer_cards

    raw = str(stored or "")
    if library_page_failed(raw):
        cleaned = strip_library_page_markup(raw)
        return build_answer_cards(
            cleaned, allow_reader=False, report_title=report_title
        )
    cleaned, payload = split_library_page_marker(raw)
    card = library_card_from_payload(payload)
    if card is not None:
        display, cards = build_answer_cards(
            cleaned,
            allow_reader=False,
            report_title=report_title,
        )
        cards.insert(0, card)
        return display, cards
    return build_answer_cards(
        raw,
        allow_reader=allow_legacy_reader,
        report_title=report_title,
    )


def persist_turn_library_page(
    *,
    user_id: int,
    bot_id: int,
    run_id: int,
    answer: str,
    user_message: str,
) -> str:
    """成功则返回导语 + 页面标记；不该建页时原样返回；失败时保留全文并加一句说明。"""

    original = str(answer or "")
    body = page_body(original)
    expert = _turn_has_expert_call(user_id, bot_id, run_id)
    if not should_persist_library_page(body, user_message, expert=expert):
        return original
    title = library_page_title(body, user_message)
    summary = library_page_summary(body) or title
    try:
        item = save_turn_library_page(
            int(user_id),
            int(bot_id),
            int(run_id),
            title=title,
            body=body,
            summary=summary,
        )
    except Exception:  # noqa: BLE001 - 落库失败退回完整气泡
        logger.warning(
            "library page save failed run_id=%s",
            run_id,
            exc_info=True,
        )
        return _failed_answer(original)
    item_id = int(item.get("id") or 0)
    if item_id <= 0:
        return _failed_answer(original)
    card = {
        "library_item_id": item_id,
        "title": title,
        "excerpt": summary,
        "toc": library_page_toc(body, title),
    }
    return encode_library_page_answer(summary, card, _chat_tail(original, summary))


def _failed_answer(original: str) -> str:
    body = str(original or "").rstrip()
    if LIBRARY_PAGE_FAIL_NOTICE in body:
        text = body
    elif body:
        text = f"{LIBRARY_PAGE_FAIL_NOTICE}\n\n{body}"
    else:
        text = LIBRARY_PAGE_FAIL_NOTICE
    if _FAIL_MARK in text:
        return text
    return f"{text}\n\n{_FAIL_MARK}"


def _turn_has_expert_call(user_id: int, bot_id: int, run_id: int) -> bool:
    key = f"mybot:{int(bot_id)}:{int(run_id)}"
    try:
        with get_conn() as conn:
            if not table_columns(conn, "expert_call"):
                return False
            row = conn.execute(
                "SELECT id FROM expert_call "
                "WHERE user_id = ? AND bot_id = ? AND idempotency_key = ? LIMIT 1",
                (int(user_id), int(bot_id), key),
            ).fetchone()
    except Exception:  # noqa: BLE001 - 查不到专家记录就按本地回合处理
        logger.debug("library page expert lookup failed", exc_info=True)
        return False
    return row is not None


def _chat_tail(original: str, lead: str) -> str:
    """把追问和确认 JSON 留在气泡里，不写进资料页。"""

    pieces: list[str] = []
    lines = [line for line in str(original or "").splitlines() if line.strip()]
    cue = "\n".join(lines[-2:]) if lines else ""
    if _CUE in cue and cue not in lead:
        pieces.append(cue)
    seen = "\n".join(pieces)
    for mark in _TAIL_MARKS:
        blob = _raw_marked_object(original, mark)
        if blob and blob not in lead and blob not in seen:
            pieces.append(blob)
            seen = f"{seen}\n{blob}"
    return "\n\n".join(pieces).strip()


def _user_title(user_message: str) -> str:
    text = visible_user_text(user_message) or str(user_message or "")
    line = ""
    for raw in text.splitlines():
        line = _plain(raw)
        if line:
            break
    return _clip(line, _TITLE_LIMIT) or "资料页"


def _first_paragraph(markdown: str) -> str:
    """第一段正文。标题、目录列表和紧贴标题的那一行都跳过。"""

    in_fence = False
    paragraph: list[str] = []
    for raw in str(markdown or "").splitlines():
        line = raw.strip()
        if line.startswith("```"):
            if paragraph:
                break
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if not line:
            if paragraph:
                break
            continue
        if re.match(r"^#{1,6}\s+\S", line):
            if paragraph:
                break
            continue
        if re.match(r"^(?:[-*+]|\d+\.)\s+\S", line) or line.startswith(">"):
            if paragraph:
                break
            continue
        plain = _plain(line)
        if plain:
            paragraph.append(plain)
    return " ".join(paragraph)


def _plain(text: str) -> str:
    return _BOLD_RE.sub("", str(text or "")).strip()


def _clip(text: str, limit: int) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    if limit <= 1:
        return value[:limit]
    return value[: limit - 1].rstrip() + "…"


def _raw_marked_object(text: str, mark: str) -> str:
    raw = str(text or "")
    idx = raw.rfind(mark)
    if idx < 0:
        return ""
    start = raw.rfind("{", 0, idx + 1)
    if start < 0:
        return ""
    return _extract_json_object(raw, start) or ""


def _extract_json_object(text: str, start: int) -> str | None:
    if start < 0 or start >= len(text) or text[start] != "{":
        return None
    depth = 0
    in_str = False
    escape = False
    for index in range(start, len(text)):
        char = text[index]
        if in_str:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_str = False
            continue
        if char == '"':
            in_str = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None
