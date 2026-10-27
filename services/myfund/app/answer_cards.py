# -*- coding: utf-8 -*-
"""Turn long expert Markdown into first-class ``answer.cards`` reader payloads."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .chat_ask_user import extract_ask_user
from .chat_proposal import strip_display_json

READER_MIN_CHARS = 360
READER_HEADING_MIN_CHARS = 200
READER_MIN_HEADINGS = 2
TOC_LIMIT = 5
TOC_BODY_LIMIT = 32
EXCERPT_LIMIT = 96
TITLE_LIMIT = 80

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.M)
_BOLD = re.compile(r"[*_`]+")
_MODULE_HEADING_RE = re.compile(r"^模块\s*[A-Za-z0-9]", re.I)
_TOC_SECTION_RE = re.compile(r"^##\s+目录\s*$", re.M | re.I)
_BRIEF_MARKERS = ("需求背景", "需求内容", "实现指引", "交付要求")


def extract_headings(markdown: str) -> list[str]:
    titles: list[str] = []
    for match in _HEADING.finditer(markdown or ""):
        title = _plain(match.group(2))
        if title:
            titles.append(title)
    return titles


def is_long_form(markdown: str) -> bool:
    body = str(markdown or "").strip()
    if not body:
        return False
    headings = extract_headings(body)
    n = len(body)
    if n >= READER_MIN_CHARS:
        return True
    if headings and n >= READER_HEADING_MIN_CHARS:
        return True
    return len(headings) >= READER_MIN_HEADINGS


def _plain(text: str) -> str:
    return _BOLD.sub("", str(text or "")).strip()


def _first_paragraph(markdown: str) -> str:
    for block in re.split(r"\n\s*\n", str(markdown or "").strip()):
        line = block.strip()
        if not line or _HEADING.match(line):
            continue
        if line.startswith("```"):
            continue
        first = line.splitlines()[0].strip()
        if first.startswith(("-", "*", ">")):
            first = first.lstrip("-*> ").strip()
        plain = _plain(first)
        if plain:
            return plain
    return ""


def _clip(text: str, limit: int) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def _is_module_heading(title: str) -> bool:
    return bool(_MODULE_HEADING_RE.match(str(title or "").strip()))


def _body_has_toc_section(body: str) -> bool:
    return bool(_TOC_SECTION_RE.search(body))


def _first_heading_level(body: str) -> tuple[int, str] | None:
    lines = str(body or "").lstrip().splitlines()
    if not lines:
        return None
    match = re.match(r"^(#{1,6})\s+(.+?)\s*$", lines[0].strip())
    if not match:
        return None
    return len(match.group(1)), _plain(match.group(2))


def _has_research_h1(body: str) -> bool:
    parsed = _first_heading_level(body)
    if parsed is None:
        return False
    level, title = parsed
    return level == 1 and bool(title) and not _is_module_heading(title)


def _toc_body_entries(body: str) -> list[str]:
    entries: list[str] = []
    for match in _HEADING.finditer(body):
        level = len(match.group(1))
        if level < 2:
            continue
        title = _plain(match.group(2))
        if not title or re.match(r"^目录\s*$", title, re.I):
            continue
        entries.append(title)
    return entries


def _toc_navigation(headings: list[str], title: str) -> list[str]:
    items: list[str] = []
    for item in headings:
        if item == title or re.match(r"^目录\s*$", item, re.I):
            continue
        items.append(item)
        if len(items) >= TOC_LIMIT:
            break
    return items


def resolve_report_title(body: str, report_title: str | None = None) -> str:
    explicit = _clip(_plain(report_title or ""), TITLE_LIMIT)
    if explicit:
        return explicit or "分析报告"
    parsed = _first_heading_level(body)
    if parsed and parsed[0] == 1 and parsed[1] and not _is_module_heading(parsed[1]):
        return _clip(parsed[1], TITLE_LIMIT) or "分析报告"
    return "分析报告"


def report_title_from_request_meta(
    request_meta: Any,
    *,
    input_text: str = "",
) -> str | None:
    if isinstance(request_meta, Mapping):
        for key in ("user_question", "user_text"):
            value = _clip(_plain(str(request_meta.get(key) or "")), TITLE_LIMIT)
            if value:
                return value
    text = str(input_text or "").strip()
    if not text or any(marker in text for marker in _BRIEF_MARKERS):
        return None
    first = _clip(_plain(text.splitlines()[0] if text else ""), TITLE_LIMIT)
    if first and len(first) >= 4:
        return first
    return None


def _replace_leading_h1(body: str, title: str) -> str:
    lines = body.splitlines()
    if not lines:
        return f"# {title}"
    if re.match(r"^#\s+\S", lines[0]):
        lines[0] = f"# {title}"
        return "\n".join(lines).strip()
    return body


def ensure_reader_report_body(
    markdown: str,
    *,
    report_title: str | None = None,
) -> str:
    """Ensure long expert reports open with a research H1 and in-body 目录."""

    body = str(markdown or "").strip()
    if not body or not is_long_form(body):
        return body

    explicit_title = _clip(_plain(report_title or ""), TITLE_LIMIT) if report_title else ""
    title = explicit_title or resolve_report_title(body, None)
    has_h1 = _has_research_h1(body)
    if explicit_title and has_h1:
        current = _first_heading_level(body)
        if current and current[1] != explicit_title:
            body = _replace_leading_h1(body, explicit_title)
    has_h1 = _has_research_h1(body)
    has_toc = _body_has_toc_section(body)
    toc_entries = _toc_body_entries(body)

    if has_h1 and has_toc:
        return body

    if has_h1 and not has_toc and toc_entries:
        lines = body.splitlines()
        insert_at = 1
        while insert_at < len(lines) and not lines[insert_at].strip():
            insert_at += 1
        block = ["## 目录", ""] + [f"- {item}" for item in toc_entries[:TOC_BODY_LIMIT]]
        block.append("")
        return "\n".join(lines[:insert_at] + block + lines[insert_at:]).strip()

    if not has_h1:
        parts = [f"# {title}", ""]
        if not has_toc and toc_entries:
            parts.extend(["## 目录", ""])
            parts.extend(f"- {item}" for item in toc_entries[:TOC_BODY_LIMIT])
            parts.append("")
        parts.append(body)
        return "\n".join(parts).strip()

    return body


def reader_card_from_markdown(
    markdown: str,
    *,
    report_title: str | None = None,
) -> dict[str, Any] | None:
    raw = str(markdown or "").strip()
    if not is_long_form(raw):
        return None
    body = ensure_reader_report_body(raw, report_title=report_title)
    headings = extract_headings(body)
    title = resolve_report_title(body, report_title)
    excerpt = _clip(_first_paragraph(raw), EXCERPT_LIMIT)
    toc = _toc_navigation(headings, title)
    if not toc:
        toc = [item for item in headings if item != title][:TOC_LIMIT]
    return {
        "type": "reader",
        "kind": "report",
        "title": _clip(title, TITLE_LIMIT) or "分析报告",
        "excerpt": excerpt,
        "toc": toc,
        "markdown": body,
    }


def build_answer_cards(
    text: str,
    *,
    allow_reader: bool = True,
    report_title: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Return ``(display_text, cards)``.

    Short answers keep the original body. Long expert Markdown becomes a
    ``reader`` card; ``display_text`` is then a brief lead-in.

    Local / light answers pass ``allow_reader=False`` so length or headings
    never mint a research page-card.
    """
    raw = str(text or "").strip()
    cards: list[dict[str, Any]] = []
    parsed = extract_ask_user(raw)
    if parsed:
        cards.append(
            {
                "type": "ask_user",
                "question": parsed.get("question") or "",
                "choices": list(parsed.get("choices") or []),
            }
        )
    if not allow_reader:
        return raw, cards
    body = strip_display_json(raw).strip()
    reader = reader_card_from_markdown(body, report_title=report_title)
    if reader:
        cards.insert(0, reader)
        lead = reader.get("excerpt") or reader.get("title") or ""
        return str(lead), cards
    return raw, cards


def reader_markdown_from_cards(cards: Any, fallback: str = "") -> str:
    if not isinstance(cards, list):
        return fallback
    for card in cards:
        if not isinstance(card, dict):
            continue
        if str(card.get("type") or "") != "reader":
            continue
        markdown = str(card.get("markdown") or "").strip()
        if markdown:
            return markdown
    return fallback
