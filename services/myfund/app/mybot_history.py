# -*- coding: utf-8 -*-
"""HistoryPack：同一 user×bot 的近窗事实 + H1 滚动摘要。

注入给本地 agent / 专家简报的只有清洗后的近窗原文，以及可选的滚动摘要
（压缩更早轮次，不是「当前焦点 =」）。不从历史里用规则再判一次主题，
也不把「焦点：某标的」写进提示词。

H0：近窗 N=8，注入 L1 ``run_agent``。
H1：近窗装不下的更早轮次折进本地 ``mybot_history_summary``（user×bot 一行），
异步刷新，失败则退回 H0。
H2：``mybot_history_focus`` 表仍在。成功轮不再用规则把回答里的代码刮成焦点；
「忘掉刚才 / 换个话题」会清掉旧行。组装提示词时不读这张表。
不引入 Hindsight / 向量库 / 外部记忆服务。
历史只服务指代与连贯，不替用户下买卖结论。
影子 classify / Jev 热路径不得加载整段近窗，也不接收规则焦点
（见 ``classify_context``）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from . import config
from .db import _is_mysql_conn, get_conn, table_columns
from .mybot_route import extract_symbols

logger = logging.getLogger(__name__)

NEAR_WINDOW_TURNS = 8
TOKEN_BUDGET = 3000
FOCUS_MAX = 3
_FETCH_RUN_LIMIT = 24
_SUMMARY_FETCH_LIMIT = 48
SUMMARY_TARGET_CHARS = 600
SUMMARY_MAX_CHARS = 800
SUMMARY_SNIPPET_CHARS = 160
_SUMMARY_LLM_TIMEOUT_SEC = 8.0
_SUMMARY_MAX_TOKENS = 2048
_CLEAR_FOCUS_PHRASES = ("忘掉刚才", "换个话题")
# 只认「代码 + 紧挨着的简称」。不把代码前面的动词（先看 / 再看）当成名称。
_CODE_NAME_RE = re.compile(
    r"(?P<code>(?:sz|sh|bj)?\d{6}(?:\.(?:SH|SZ|BJ))?)\s*[（(]?\s*"
    r"(?P<name>[\u4e00-\u9fff]{2,8})",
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
_STALE_QUOTE_RE = re.compile(
    r"(?:现价|价格|昨收|最新|报)\s*[:：]?\s*[-+]?\d+(?:\.\d+)?%?"
    r"|[-+]?\d+\.\d+%?"
    r"|[-+]?\d+(?:\.\d+)?%",
)
_PRICE_TOKEN_RE = re.compile(r"^[-+]?\d+(?:\.\d+)?%?$")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_XML_DECL_RE = re.compile(r"(?is)<[!?][^>]*>")
_TAG_RE = re.compile(r"(?is)</?[A-Za-z][^<>]*?>")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)\s]+\)")
_BARE_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_FENCE_RE = re.compile(r"```([^\n`]*)\n?(.*?)```", re.DOTALL)
_MD_HEADING_RE = re.compile(r"(?m)^[ \t]{0,3}#{1,6}[ \t]*")
_MD_EMPH_RE = re.compile(r"(\*\*|__)(.+?)\1", re.DOTALL)
_ENTITY_RE = re.compile(
    r"&(?:nbsp|amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);",
    re.IGNORECASE,
)

_SQLITE_SUMMARY_DDL = """
CREATE TABLE IF NOT EXISTS mybot_history_summary (
    user_id INTEGER NOT NULL,
    bot_id INTEGER NOT NULL,
    summary_text TEXT NOT NULL DEFAULT '',
    covered_run_id INTEGER NOT NULL DEFAULT 0,
    summary_chars INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, bot_id)
);
CREATE INDEX IF NOT EXISTS idx_mybot_history_summary_bot
    ON mybot_history_summary(bot_id, covered_run_id);
"""

_MYSQL_SUMMARY_DDL = (
    "CREATE TABLE IF NOT EXISTS mybot_history_summary ("
    "user_id BIGINT NOT NULL, "
    "bot_id BIGINT NOT NULL, "
    "summary_text TEXT NOT NULL, "
    "covered_run_id BIGINT NOT NULL DEFAULT 0, "
    "summary_chars INT NOT NULL DEFAULT 0, "
    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
    "ON UPDATE CURRENT_TIMESTAMP, "
    "PRIMARY KEY (user_id, bot_id), "
    "KEY idx_mybot_history_summary_bot (bot_id, covered_run_id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)

_SQLITE_FOCUS_DDL = """
CREATE TABLE IF NOT EXISTS mybot_history_focus (
    user_id INTEGER NOT NULL,
    bot_id INTEGER NOT NULL,
    symbols_json TEXT NOT NULL DEFAULT '[]',
    last_run_id INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, bot_id)
);
"""

_MYSQL_FOCUS_DDL = (
    "CREATE TABLE IF NOT EXISTS mybot_history_focus ("
    "user_id BIGINT NOT NULL, "
    "bot_id BIGINT NOT NULL, "
    "symbols_json TEXT NOT NULL, "
    "last_run_id BIGINT NOT NULL DEFAULT 0, "
    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
    "ON UPDATE CURRENT_TIMESTAMP, "
    "PRIMARY KEY (user_id, bot_id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)


@dataclass(frozen=True)
class SessionSummary:
    """user×bot 一行滚动摘要。H2 可换存储，调用方只认这个形状。"""

    summary_text: str = ""
    covered_run_id: int = 0
    summary_chars: int = 0
    updated_at: str = ""


@dataclass(frozen=True)
class FocusSymbol:
    """结构化焦点：代码为规范键，简称为标签。不含价格。"""

    code: str
    name: str = ""

    def tokens(self) -> tuple[str, ...]:
        items: list[str] = []
        if self.code:
            items.append(self.code)
        if self.name:
            items.append(self.name)
        return tuple(items)

    def label(self) -> str:
        if self.code and self.name:
            return f"{self.code} {self.name}"
        return self.code or self.name


@dataclass(frozen=True)
class SessionFocus:
    """user×bot 一行结构化焦点。与 SessionSummary 并列，调用方只认这个形状。"""

    items: tuple[FocusSymbol, ...] = ()
    last_run_id: int = 0
    updated_at: str = ""


@dataclass(frozen=True)
class HistoryPack:
    """近窗 messages + 可选滚动摘要 + 审计字段。

    ``focus_hint`` / ``focus_items`` 组装时留空，避免把规则焦点写进提示词。
    """

    messages: tuple[dict[str, str], ...]
    focus_symbols: tuple[str, ...]
    focus_hint: str
    focus_cleared: bool = False
    history_turns: int = 0
    summary_used: bool = False
    summary_text: str = ""
    summary_chars: int = 0
    summary_watermark: int = 0
    approx_tokens: int = 0
    focus_items: tuple[FocusSymbol, ...] = ()
    focus_source: str = "near"
    stored_focus_used: bool = False

    def as_audit(self) -> dict[str, Any]:
        return {
            "history_turns": int(self.history_turns),
            "focus": list(self.focus_symbols) if self.focus_hint else [],
            "summary_used": bool(self.summary_used),
            "summary_chars": int(self.summary_chars),
            "summary_watermark": int(self.summary_watermark),
            "approx_tokens": int(self.approx_tokens),
            "focus_cleared": bool(self.focus_cleared),
            "focus_source": str(self.focus_source or "near"),
            "stored_focus_used": bool(self.stored_focus_used),
        }

    @property
    def focus_codes(self) -> tuple[str, ...]:
        """遗留形状。组装结果为空，不要拿它给本地 agent 或专家简报绑标的。"""
        return tuple(
            item
            for item in self.focus_symbols
            if isinstance(item, str) and _A_DIGITS_RE.fullmatch(item)
        )

    def expert_brief_context(self, *, turns: int = 2) -> tuple[str, ...]:
        """ExpertCall brief：摘要尾部（压缩）+ 最近 1～2 轮事实。

        不写「焦点：」。滚动摘要取尾部只是因为开头装不下，不是在判定当前主题。
        """
        lines: list[str] = []
        snippet = self.brief_summary_snippet()
        if snippet:
            lines.append(f"摘要：{snippet}")
        cap = max(0, int(turns))
        for item in self.messages[-cap:]:
            role = "用户" if item.get("role") == "user" else "助手"
            content = sanitize_history_text(str(item.get("content") or ""))
            if content:
                lines.append(f"{role}：{content}")
        return tuple(lines)

    def classify_context(self) -> tuple[str, ...]:
        """影子 classify 不接收规则焦点，也不加载近窗或摘要。"""
        return ()

    def summary_snippet(self, *, limit: int = SUMMARY_SNIPPET_CHARS) -> str:
        text = (self.summary_text or "").strip()
        if not text:
            return ""
        return _clip_chars(text, max(0, int(limit)))

    def brief_summary_snippet(self, *, limit: int = SUMMARY_SNIPPET_CHARS) -> str:
        """给专家简报的摘要：清洗后取尾部。不按规则删掉「非当前焦点」的句子。"""

        return _clip_tail(
            sanitize_history_text(self.summary_text or ""),
            max(0, int(limit)),
        )


def history_pack_enabled() -> bool:
    """``MYBOT_HISTORY_PACK`` 默认开；``0/false/off`` 关闭整包注入。"""
    return config._env_bool("MYBOT_HISTORY_PACK", True)


def history_summary_enabled() -> bool:
    """H1 滚动摘要。主开关仍是 ``MYBOT_HISTORY_PACK``；本旗默认开。"""
    if not history_pack_enabled():
        return False
    return config._env_bool("MYBOT_HISTORY_SUMMARY", True)


def history_summary_llm_enabled() -> bool:
    """摘要 LLM 润色。默认开；失败回退抽取折叠。单测未显式打开则跳过，避免挂网。"""
    if not history_summary_enabled():
        return False
    raw = os.getenv("MYBOT_HISTORY_SUMMARY_LLM")
    if raw is None or not str(raw).strip():
        if "unittest" in sys.modules:
            return False
        return True
    return config._env_bool("MYBOT_HISTORY_SUMMARY_LLM", True)


def history_focus_enabled() -> bool:
    """H2 焦点表清空开关。主开关仍是 ``MYBOT_HISTORY_PACK``；本旗默认开。

    打开时也只在「忘掉刚才 / 换个话题」时清空旧行，不把规则焦点写回提示词。
    """
    if not history_pack_enabled():
        return False
    return config._env_bool("MYBOT_HISTORY_FOCUS", True)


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
    summary_text: str | None = None,
    summary_watermark: int | None = None,
    stored_focus: Sequence[FocusSymbol] | Sequence[Mapping[str, Any]] | None = None,
) -> HistoryPack:
    """从同一 user×bot 的成功/明确标记的阶段性时间线组装 HistoryPack。

    失败 run / 空答 / 纯系统不进窗。超预算先砍更早轮次。
    近窗正文先去掉 HTML/XML、工具 JSON 和链接壳。
    「忘掉刚才 / 换个话题」只标记本轮要清已存焦点行，不截断已存历史，也不擦摘要。
    不读取 ``stored_focus``，也不从近窗刮代码当成当前焦点。
    摘要缺失时仍返回近窗（H0 安全）。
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
    # Page evidence is already bounded by its reader. Keep the reference and
    # useful body inside this rail's budget instead of folding it to a headline.
    page_budget = max(0, min(2400, int(token_budget)))
    raw_turns = [
        {**item, "content": _clip_chars(str(item.get("content") or ""), page_budget)}
        if item.get("_library_page") else item
        for item in raw_turns
    ]
    window = _select_near_window(
        raw_turns, near_window=near_window, token_budget=token_budget
    )
    messages = tuple(
        {"role": str(item["role"]), "content": str(item["content"])} for item in window
    )
    # stored_focus 保留给旧调用方。脏的已存焦点不得进入本包。
    del stored_focus
    cleared = clears_focus_hint(current_text)
    stored = _resolve_summary_for_pack(
        user_id=int(user_id),
        bot_id=int(bot_id),
        turns_provided=turns is not None,
        summary_text=summary_text,
        summary_watermark=summary_watermark,
    )
    used = bool(stored.summary_text)
    approx = sum(len(item["content"]) for item in messages) + stored.summary_chars
    return HistoryPack(
        messages=messages,
        focus_symbols=(),
        focus_hint="",
        focus_cleared=cleared,
        history_turns=len(messages),
        summary_used=used,
        summary_text=stored.summary_text,
        summary_chars=stored.summary_chars,
        summary_watermark=stored.covered_run_id,
        approx_tokens=approx,
        focus_items=(),
        focus_source="cleared" if cleared else "none",
        stored_focus_used=False,
    )


def focus_items_from_texts(
    texts: Sequence[str], *, limit: int = FOCUS_MAX
) -> tuple[FocusSymbol, ...]:
    """从调用方已经选定的文本抽出代码。

    专家简报用它绑本轮问句里的显式代码。历史近窗不得用它再判一次「会话在谈什么」。
    不把简称映射成代码。港股 5 位由简报侧补上，这里不把 6 位 A 股过滤器当成主题。
    """

    tokens = extract_focus_symbols(texts, limit=max(int(limit) * 4, 12))
    return _structure_focus_tokens(tokens, limit=max(0, int(limit)))


def extract_focus_symbols(texts: Sequence[str], *, limit: int = FOCUS_MAX) -> tuple[str, ...]:
    """从给定文本抽出靠后的代码和紧挨着的简称。

    只认文本里写出的 6 位代码及相邻中文名，不查名称表。
    不用于给 agent 注入「当前焦点」。
    """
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


def ensure_history_summary_schema(conn=None) -> None:
    """幂等创建 ``mybot_history_summary``。缺表不得挡应答。"""

    def apply(owned) -> None:
        cols = table_columns(owned, "mybot_history_summary")
        if cols:
            return
        try:
            if _is_mysql_conn(owned):
                owned.execute(_MYSQL_SUMMARY_DDL)
            else:
                owned.executescript(_SQLITE_SUMMARY_DDL)
        except Exception as exc:  # noqa: BLE001 - 摘要缺表退回 H0
            logger.warning("mybot_history_summary table unavailable: %s", exc)

    if conn is not None:
        apply(conn)
        return
    try:
        with get_conn() as owned:
            apply(owned)
    except Exception:  # noqa: BLE001
        logger.warning("mybot_history_summary schema ensure failed", exc_info=True)


def ensure_history_focus_schema(conn=None) -> None:
    """幂等创建 ``mybot_history_focus``。缺表不得挡应答。"""

    def apply(owned) -> None:
        cols = table_columns(owned, "mybot_history_focus")
        if cols:
            return
        try:
            if _is_mysql_conn(owned):
                owned.execute(_MYSQL_FOCUS_DDL)
            else:
                owned.executescript(_SQLITE_FOCUS_DDL)
        except Exception as exc:  # noqa: BLE001 - 焦点缺表退回 H0 启发式
            logger.warning("mybot_history_focus table unavailable: %s", exc)

    if conn is not None:
        apply(conn)
        return
    try:
        with get_conn() as owned:
            apply(owned)
    except Exception:  # noqa: BLE001
        logger.warning("mybot_history_focus schema ensure failed", exc_info=True)


def ensure_history_pack_schema(conn=None) -> None:
    """H1 摘要表 + H2 焦点表。缺任一表不得挡应答。"""
    ensure_history_summary_schema(conn)
    ensure_history_focus_schema(conn)


def load_session_summary(*, user_id: int, bot_id: int) -> SessionSummary:
    """读 user×bot 摘要。H2 可换此后端。缺表/失败返回空。"""
    try:
        with get_conn() as conn:
            if not table_columns(conn, "mybot_history_summary"):
                return SessionSummary()
            row = conn.execute(
                "SELECT summary_text, covered_run_id, summary_chars, updated_at "
                "FROM mybot_history_summary WHERE user_id = ? AND bot_id = ?",
                (int(user_id), int(bot_id)),
            ).fetchone()
    except Exception:  # noqa: BLE001 - 摘要失败退回 H0
        logger.exception(
            "load history summary failed bot_id=%s user_id=%s", bot_id, user_id
        )
        return SessionSummary()
    if row is None:
        return SessionSummary()
    text = str(row["summary_text"] or "").strip()
    return SessionSummary(
        summary_text=text,
        covered_run_id=int(row["covered_run_id"] or 0),
        summary_chars=int(row["summary_chars"] or len(text)),
        updated_at=str(row["updated_at"] or ""),
    )


def save_session_summary(
    *,
    user_id: int,
    bot_id: int,
    summary_text: str,
    covered_run_id: int,
) -> SessionSummary:
    """写入 user×bot 摘要。H2 可换此后端。"""
    text = _clip_chars((summary_text or "").strip(), SUMMARY_MAX_CHARS)
    chars = len(text)
    watermark = max(0, int(covered_run_id))
    try:
        with get_conn() as conn:
            if not table_columns(conn, "mybot_history_summary"):
                ensure_history_summary_schema(conn)
            if not table_columns(conn, "mybot_history_summary"):
                return SessionSummary()
            from .mybot_delete import lock_owned_bot

            lock_owned_bot(conn, int(user_id), int(bot_id))
            conn.execute(
                "INSERT INTO mybot_history_summary "
                "(user_id, bot_id, summary_text, covered_run_id, summary_chars, "
                "updated_at) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP) "
                "ON CONFLICT(user_id, bot_id) DO UPDATE SET "
                "summary_text = excluded.summary_text, "
                "covered_run_id = excluded.covered_run_id, "
                "summary_chars = excluded.summary_chars, "
                "updated_at = CURRENT_TIMESTAMP",
                (int(user_id), int(bot_id), text, watermark, chars),
            )
    except Exception:  # noqa: BLE001 - 写失败不影响本轮
        logger.exception(
            "save history summary failed bot_id=%s user_id=%s", bot_id, user_id
        )
        return SessionSummary(
            summary_text=text,
            covered_run_id=watermark,
            summary_chars=chars,
        )
    return SessionSummary(
        summary_text=text,
        covered_run_id=watermark,
        summary_chars=chars,
    )


def load_session_focus(*, user_id: int, bot_id: int) -> SessionFocus:
    """读 user×bot 结构化焦点。缺表/失败返回空。"""
    try:
        with get_conn() as conn:
            if not table_columns(conn, "mybot_history_focus"):
                return SessionFocus()
            row = conn.execute(
                "SELECT symbols_json, last_run_id, updated_at "
                "FROM mybot_history_focus WHERE user_id = ? AND bot_id = ?",
                (int(user_id), int(bot_id)),
            ).fetchone()
    except Exception:  # noqa: BLE001 - 焦点失败退回启发式
        logger.exception(
            "load history focus failed bot_id=%s user_id=%s", bot_id, user_id
        )
        return SessionFocus()
    if row is None:
        return SessionFocus()
    return SessionFocus(
        items=_items_from_json(row["symbols_json"]),
        last_run_id=int(row["last_run_id"] or 0),
        updated_at=str(row["updated_at"] or ""),
    )


def save_session_focus(
    *,
    user_id: int,
    bot_id: int,
    items: Sequence[FocusSymbol],
    last_run_id: int = 0,
) -> SessionFocus:
    """写入 user×bot 结构化焦点。不含价格。"""
    cleaned = _cap_focus_items(items)
    payload = _items_to_json(cleaned)
    watermark = max(0, int(last_run_id))
    try:
        with get_conn() as conn:
            if not table_columns(conn, "mybot_history_focus"):
                ensure_history_focus_schema(conn)
            if not table_columns(conn, "mybot_history_focus"):
                return SessionFocus(items=cleaned, last_run_id=watermark)
            from .mybot_delete import lock_owned_bot
            lock_owned_bot(conn, int(user_id), int(bot_id))
            conn.execute(
                "INSERT INTO mybot_history_focus "
                "(user_id, bot_id, symbols_json, last_run_id, updated_at) "
                "VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP) "
                "ON CONFLICT(user_id, bot_id) DO UPDATE SET "
                "symbols_json = excluded.symbols_json, "
                "last_run_id = excluded.last_run_id, "
                "updated_at = CURRENT_TIMESTAMP",
                (int(user_id), int(bot_id), payload, watermark),
            )
    except Exception:  # noqa: BLE001 - 写失败不影响本轮
        logger.exception(
            "save history focus failed bot_id=%s user_id=%s", bot_id, user_id
        )
        return SessionFocus(items=cleaned, last_run_id=watermark)
    return SessionFocus(items=cleaned, last_run_id=watermark)


def clear_session_focus(
    *,
    user_id: int,
    bot_id: int,
    last_run_id: int = 0,
) -> SessionFocus:
    """清空已存焦点，不截近窗、不擦摘要。"""
    return save_session_focus(
        user_id=int(user_id),
        bot_id=int(bot_id),
        items=(),
        last_run_id=last_run_id,
    )


def persist_history_focus(
    *,
    user_id: int,
    bot_id: int,
    after_run_id: int,
    user_text: str = "",
    answer: str = "",
) -> bool:
    """成功轮之后不再把规则抽取的标的写成会话焦点。

    回答 URL、6 位数字和简称表都不再落成「当前在谈什么」。
    用户说「忘掉刚才 / 换个话题」时清掉旧行，避免以后误读。
    ``answer`` 保留给调用方，不参与写入。失败不得挡用户应答。
    """
    del answer
    if not history_focus_enabled():
        return False
    try:
        if clears_focus_hint(user_text):
            clear_session_focus(
                user_id=int(user_id),
                bot_id=int(bot_id),
                last_run_id=int(after_run_id),
            )
        return True
    except Exception:  # noqa: BLE001
        logger.exception(
            "persist history focus failed bot_id=%s run_id=%s",
            bot_id,
            after_run_id,
        )
        return False


def history_summary_refresh_needed(
    *,
    user_id: int,
    bot_id: int,
    after_run_id: int,
) -> bool:
    """DB-only eligibility check; async callers run this in a worker thread."""
    if not history_summary_enabled():
        return False
    try:
        if not _needs_summary_refresh(
            user_id=int(user_id),
            bot_id=int(bot_id),
            after_run_id=int(after_run_id),
        ):
            return False
    except Exception:  # noqa: BLE001
        logger.exception(
            "history summary refresh check failed bot_id=%s run_id=%s",
            bot_id,
            after_run_id,
        )
        return False
    return True


def schedule_history_summary_refresh(
    *,
    user_id: int,
    bot_id: int,
    after_run_id: int,
    _prechecked: bool = False,
) -> bool:
    """Spawn only on-loop after any DB eligibility check ran off-loop."""
    if not _prechecked and not history_summary_refresh_needed(
        user_id=user_id, bot_id=bot_id, after_run_id=after_run_id,
    ):
        return False

    async def _run() -> None:
        try:
            await refresh_history_summary(
                user_id=int(user_id),
                bot_id=int(bot_id),
                after_run_id=int(after_run_id),
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception(
                "history summary refresh failed bot_id=%s run_id=%s",
                bot_id,
                after_run_id,
            )

    try:
        from .background_tasks import spawn_background_task

        spawn_background_task(
            _run(),
            name=f"mybot-hist-sum-{int(bot_id)}-{int(after_run_id)}",
        )
        return True
    except Exception:  # noqa: BLE001 - 无 loop / 停机则放弃
        logger.info(
            "history summary refresh not scheduled bot_id=%s run_id=%s",
            bot_id,
            after_run_id,
            exc_info=True,
        )
        return False


async def refresh_history_summary(
    *,
    user_id: int,
    bot_id: int,
    after_run_id: int,
) -> SessionSummary | None:
    """把近窗之外、水位之后的成功轮折进摘要。失败返回 None，不抛给调用方。"""
    if not history_summary_enabled():
        return None
    try:
        older, watermark = await asyncio.to_thread(_older_turns_to_fold,
            user_id=int(user_id),
            bot_id=int(bot_id),
            after_run_id=int(after_run_id),
        )
        if not older or watermark <= 0:
            return await asyncio.to_thread(load_session_summary, user_id=int(user_id), bot_id=int(bot_id))
        previous = await asyncio.to_thread(load_session_summary, user_id=int(user_id), bot_id=int(bot_id))
        if previous.covered_run_id >= watermark:
            return previous
        new_turns = [
            item
            for item in older
            if int(item.get("run_id") or 0) > previous.covered_run_id
        ]
        if not new_turns:
            return previous
        text = await _compose_rolling_summary(previous.summary_text, new_turns)
        if not text:
            text = previous.summary_text
        return await asyncio.to_thread(save_session_summary,
            user_id=int(user_id),
            bot_id=int(bot_id),
            summary_text=text,
            covered_run_id=watermark,
        )
    except Exception:  # noqa: BLE001
        logger.exception(
            "refresh history summary crashed bot_id=%s run_id=%s",
            bot_id,
            after_run_id,
        )
        return None


def _resolve_summary_for_pack(
    *,
    user_id: int,
    bot_id: int,
    turns_provided: bool,
    summary_text: str | None,
    summary_watermark: int | None,
) -> SessionSummary:
    if not history_summary_enabled():
        return SessionSummary()
    if summary_text is not None:
        text = str(summary_text or "").strip()
        return SessionSummary(
            summary_text=text,
            covered_run_id=max(0, int(summary_watermark or 0)),
            summary_chars=len(text),
        )
    if turns_provided:
        return SessionSummary()
    return load_session_summary(user_id=user_id, bot_id=bot_id)


def _needs_summary_refresh(*, user_id: int, bot_id: int, after_run_id: int) -> bool:
    older, watermark = _older_turns_to_fold(
        user_id=user_id, bot_id=bot_id, after_run_id=after_run_id
    )
    if not older or watermark <= 0:
        return False
    stored = load_session_summary(user_id=user_id, bot_id=bot_id)
    return stored.covered_run_id < watermark


def _older_turns_to_fold(
    *,
    user_id: int,
    bot_id: int,
    after_run_id: int,
    near_window: int = NEAR_WINDOW_TURNS,
) -> tuple[list[dict[str, Any]], int]:
    turns = _load_succeeded_turns(
        user_id=user_id,
        bot_id=bot_id,
        before_run_id=int(after_run_id) + 1,
        fetch_limit=_SUMMARY_FETCH_LIMIT,
        include_run_id=True,
    )
    if len(turns) <= near_window:
        return [], 0
    older = turns[:-near_window]
    watermark = 0
    for item in older:
        watermark = max(watermark, int(item.get("run_id") or 0))
    return older, watermark


async def _compose_rolling_summary(
    previous: str, new_turns: Sequence[Mapping[str, Any]]
) -> str:
    extractive = _extractive_fold(previous, new_turns)
    if not history_summary_llm_enabled():
        return extractive
    try:
        polished = await asyncio.wait_for(
            _llm_summarize(previous, new_turns),
            timeout=_SUMMARY_LLM_TIMEOUT_SEC,
        )
    except Exception:  # noqa: BLE001 - LLM 失败用抽取折叠
        logger.info("history summary llm skipped; using extractive", exc_info=True)
        return extractive
    text = _clip_chars((polished or "").strip(), SUMMARY_MAX_CHARS)
    return text or extractive


def _extractive_fold(
    previous: str, new_turns: Sequence[Mapping[str, Any]]
) -> str:
    parts: list[str] = []
    prior = _strip_stale_quotes(sanitize_history_text(previous)).strip()
    if prior:
        parts.append(prior)
    for item in new_turns:
        role = "用户" if item.get("role") == "user" else "助手"
        content = _strip_stale_quotes(
            sanitize_history_text(str(item.get("content") or ""))
        ).strip()
        if not content:
            continue
        parts.append(f"{role}：{_clip_chars(content, 80)}")
    blob = "；".join(parts).strip()
    if len(blob) > SUMMARY_MAX_CHARS:
        blob = "…" + blob[-(SUMMARY_MAX_CHARS - 1) :]
    return blob


def _strip_stale_quotes(text: str) -> str:
    cleaned = _STALE_QUOTE_RE.sub(" ", text or "")
    return re.sub(r"\s+", " ", cleaned).strip()


async def _llm_summarize(
    previous: str, new_turns: Sequence[Mapping[str, Any]]
) -> str:
    """滚动摘要 LLM。不计费（不传 user_id，不走 consume_points）。"""
    from .agent_runtime import run_agent
    from .mybot_models import resolve_mybot_model

    model = resolve_mybot_model(None)
    lines = []
    if (previous or "").strip():
        lines.append(f"已有摘要：\n{previous.strip()}")
    folded = []
    for item in new_turns:
        role = "用户" if item.get("role") == "user" else "助手"
        content = _strip_stale_quotes(
            sanitize_history_text(str(item.get("content") or ""))
        ).strip()
        if content:
            folded.append(f"{role}：{content}")
    if folded:
        lines.append("待折入的更早对话：\n" + "\n".join(folded))
    prompt = (
        "请把下列材料压成一段中文滚动摘要，供后续指代，不要写成对用户的回复。\n"
        f"目标长度约 {SUMMARY_TARGET_CHARS} 字，最多 {SUMMARY_MAX_CHARS} 字。\n"
        "保留标的代码/简称、未决问题、用户偏好；不要保留具体价格或涨跌数字。"
        "阶段性结果必须保留未完成/待核验属性，不得压成已证实的完整结论。"
        "那些会过期，本轮工具新鲜数优先。\n\n" + "\n\n".join(lines)
    )
    writer = (
        "你是会话摘要器，只输出一段中文摘要正文。"
        "不要调用工具，不要输出 Markdown 标题，不要对用户说话。"
        "不要写入具体价格。"
    )
    result = await run_agent(
        model.key,
        prompt,
        role="invest",
        context={
            "surface": "mybot_history_summary",
            "_accept_short_final": True,
            "_skip_todo_plan": True,
            "_agent_run": {"surface": "mybot_history_summary"},
            "_input_gate_text": "滚动摘要",
        },
        system_extra=writer,
        max_iter=1,
        max_tokens=_SUMMARY_MAX_TOKENS,
        thinking={"type": "disabled"},
        tools_allowlist=[],
        image_paths=[],
    )
    return str(getattr(result, "answer", "") or "").strip()


def _load_succeeded_turns(
    *,
    user_id: int,
    bot_id: int,
    before_run_id: int | None,
    fetch_limit: int = _FETCH_RUN_LIMIT,
    include_run_id: bool = False,
) -> list[dict[str, Any]]:
    params: list[Any] = [int(bot_id), int(user_id)]
    try:
        with get_conn() as conn:
            cols = table_columns(conn, "mybot_run") or set()
            origin_sql = ", origin" if "origin" in cols else ""
            sql = (
                "SELECT id, user_message, answer, status"
                f"{origin_sql} FROM mybot_run "
                "WHERE bot_id = ? AND user_id = ? AND status IN ('succeeded','partial') "
            )
            if before_run_id is not None:
                sql += "AND id < ? "
                params.append(int(before_run_id))
            sql += "ORDER BY id DESC LIMIT ?"
            params.append(max(1, int(fetch_limit)))
            rows = conn.execute(sql, tuple(params)).fetchall()
    except Exception:  # noqa: BLE001 - 近窗失败则空包，不挡本轮
        logger.exception(
            "load history turns failed bot_id=%s user_id=%s run_id=%s",
            bot_id,
            user_id,
            before_run_id,
        )
        return []
    from .mybot_wake import wake_origin_stays_local
    from .uploads import attachment_marker_block, visible_user_text
    from .mybot_page_context import hydrate_turn_page_context, mark_partial_history, page_run_ids

    page_runs = page_run_ids(
        user_id=user_id, bot_id=bot_id, run_ids=[int(row["id"]) for row in rows],
    )

    turns: list[dict[str, Any]] = []
    for row in reversed(list(rows or ())):
        run_id = int(row["id"])
        # 到点唤醒的任务说明留在库里给模型，不写进「用户」近窗。
        # 助手那句提醒仍然留下，下一轮才知道已经说过。
        origin = ""
        try:
            origin = str(row["origin"] or "")
        except (KeyError, IndexError, TypeError):
            origin = ""
        raw_user = str(row["user_message"] or "")
        shown = "" if wake_origin_stays_local(origin) else visible_user_text(raw_user)
        if not shown and not wake_origin_stays_local(origin) and attachment_marker_block(raw_user):
            shown = "（附件）"
        user = clip_window_text(shown, role="user")
        if user:
            item: dict[str, Any] = {"role": "user", "content": user}
            if include_run_id:
                item["run_id"] = run_id
            turns.append(item)
        page_context = None
        if run_id in page_runs:
            page_context = hydrate_turn_page_context(
                user_id=user_id, bot_id=bot_id, run_id=run_id,
                answer=str(row["answer"] or ""), max_chars=2400,
            )
        answer = (
            sanitize_history_text(page_context) if page_context is not None
            else clip_window_text(str(row["answer"] or ""), role="assistant")
        )
        if answer:
            partial = str(row["status"] or "") == "partial"
            if partial:
                answer = mark_partial_history(answer)
            item = {"role": "assistant", "content": answer}
            if partial:
                item["_partial"] = True
            if page_context is not None:
                item["_library_page"] = True
            if include_run_id:
                item["run_id"] = run_id
            turns.append(item)
    return turns


def sanitize_history_text(text: str) -> str:
    """去掉 HTML/XML、链接壳和工具 JSON，留下可读事实。

    不改写句子在谈哪一只证券。Markdown 标题先留着，长文折叠还要靠它判断。
    """

    raw = str(text or "")
    if not raw.strip():
        return ""
    body = _HTML_COMMENT_RE.sub(" ", raw)
    body = _FENCE_RE.sub(_unwrap_fence, body)
    body = _MD_IMAGE_RE.sub(lambda match: f" {match.group(1)} ", body)
    body = _MD_LINK_RE.sub(lambda match: f" {match.group(1)} ", body)
    # 先剥标签，避免裸 URL 把标签后的正文一起吃掉。
    body = _XML_DECL_RE.sub(" ", body)
    body = _TAG_RE.sub(" ", body)
    body = _BARE_URL_RE.sub(" ", body)
    body = _strip_embedded_tool_json(body)
    body = _ENTITY_RE.sub(" ", body)
    body = re.sub(r"[ \t]*\n[ \t]*", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    body = re.sub(r"[ \t]{2,}", " ", body)
    return body.strip()


def _unwrap_fence(match: re.Match[str]) -> str:
    lang = (match.group(1) or "").strip().lower()
    inner = match.group(2) or ""
    stripped = inner.strip()
    if _looks_like_tool_json(stripped):
        return " "
    if lang in {"json", "tool"}:
        return " "
    if lang in {"html", "xml"} or _TAG_RE.search(inner):
        return " " + _TAG_RE.sub(" ", inner) + " "
    return " " + inner + " "


def _strip_embedded_tool_json(text: str) -> str:
    out: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        if text[index] not in "{[":
            out.append(text[index])
            index += 1
            continue
        end = _balanced_json_end(text, index)
        if end is None:
            out.append(text[index])
            index += 1
            continue
        blob = text[index:end]
        if _looks_like_tool_json(blob):
            index = end
            continue
        out.append(text[index])
        index += 1
    return "".join(out)


def _balanced_json_end(text: str, start: int) -> int | None:
    open_ch = text[start]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            continue
        if char == open_ch:
            depth += 1
        elif char == close_ch:
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def _strip_light_markdown(text: str) -> str:
    body = _MD_HEADING_RE.sub("", text or "")
    body = _MD_EMPH_RE.sub(r"\2", body)
    return re.sub(r"[ \t]{2,}", " ", body).strip()


def clip_window_text(text: str, *, role: str = "assistant") -> str:
    """近窗正文：先去掉标记和工具 JSON；专家长文只留标题 / 一行结论。"""
    raw = sanitize_history_text(text)
    if not raw:
        return ""
    if role == "assistant" and _looks_like_tool_json(raw):
        return ""
    if role == "assistant" and _is_long_form(raw):
        return _strip_light_markdown(sanitize_history_text(_expert_one_liner(raw)))
    return _strip_light_markdown(raw)


def _select_near_window(
    turns: Sequence[Mapping[str, Any]],
    *,
    near_window: int,
    token_budget: int,
) -> list[dict[str, str]]:
    from .mybot_page_context import PARTIAL_CONTEXT_NOTICE, mark_partial_history
    cleaned: list[dict[str, str]] = []
    for item in turns:
        role = str(item.get("role") or "").strip()
        content = (
            sanitize_history_text(str(item.get("content") or ""))
            if role == "assistant" and item.get("_library_page")
            else clip_window_text(str(item.get("content") or ""), role=role)
        )
        if role not in {"user", "assistant"} or not content:
            continue
        if role == "assistant" and (item.get("_partial") or PARTIAL_CONTEXT_NOTICE in str(item.get("content") or "")):
            content = mark_partial_history(content)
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
    """抽出文本里写出的 6 位代码和相邻简称。不查名称表，不扫港股来当主题。"""
    message = text or ""
    tokens: list[str] = []
    symbols, _market = extract_symbols(message)
    tokens.extend(item for item in symbols if _A_DIGITS_RE.fullmatch(item or ""))
    for match in _CODE_NAME_RE.finditer(message):
        code = _norm_a_code(match.group("code") or "")
        name = (match.group("name") or "").strip()
        if code:
            tokens.append(code)
        if name and not _is_noise_name(name):
            tokens.append(name)
    return tokens


def _structure_focus_tokens(
    tokens: Sequence[str], *, limit: int = FOCUS_MAX
) -> tuple[FocusSymbol, ...]:
    order: list[str] = []
    names: dict[str, str] = {}
    pending_name = ""
    for token in tokens:
        raw = str(token or "").strip()
        if not raw or _looks_like_price(raw):
            continue
        code = raw if _A_DIGITS_RE.fullmatch(raw) else ""
        if code:
            if code in order:
                order.remove(code)
            order.append(code)
            label = raw if raw != code and not _is_noise_name(raw) else pending_name
            if label and not _is_noise_name(label):
                names[code] = label
            elif code not in names:
                names[code] = ""
            pending_name = ""
            continue
        if _is_noise_name(raw):
            pending_name = ""
            continue
        pending_name = raw
        if order and not names.get(order[-1]):
            names[order[-1]] = raw
            pending_name = ""
    items = [
        FocusSymbol(code=code, name=names.get(code) or "")
        for code in order
        if code
    ]
    return _cap_focus_items(items, limit=limit)


def _cap_focus_items(
    items: Iterable[FocusSymbol], *, limit: int = FOCUS_MAX
) -> tuple[FocusSymbol, ...]:
    cleaned: list[FocusSymbol] = []
    seen: set[str] = set()
    for item in items:
        code = str(getattr(item, "code", "") or "").strip()
        if not code or code in seen or not _A_DIGITS_RE.fullmatch(code):
            continue
        name = str(getattr(item, "name", "") or "").strip()
        if name and (_is_noise_name(name) or _looks_like_price(name)):
            name = ""
        cleaned.append(FocusSymbol(code=code, name=name))
        seen.add(code)
    cap = max(0, int(limit))
    return tuple(cleaned[-cap:])


def _items_to_json(items: Sequence[FocusSymbol]) -> str:
    payload = [
        {"code": item.code, "name": item.name}
        for item in items
        if item.code and not _looks_like_price(item.code)
    ]
    return json.dumps(payload, ensure_ascii=False)


def _items_from_json(raw: Any) -> tuple[FocusSymbol, ...]:
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        return ()
    if not isinstance(data, list):
        return ()
    items: list[FocusSymbol] = []
    for row in data:
        if not isinstance(row, Mapping):
            continue
        code = _norm_a_code(str(row.get("code") or ""))
        name = str(row.get("name") or "").strip()
        if not code or _looks_like_price(code):
            continue
        if name and (_is_noise_name(name) or _looks_like_price(name)):
            name = ""
        items.append(FocusSymbol(code=code, name=name))
    return _cap_focus_items(items)


def _is_noise_name(name: str) -> bool:
    text = (name or "").strip()
    if not text:
        return True
    if text in _FOCUS_NAME_STOP:
        return True
    if _looks_like_price(text):
        return True
    return any(part and part in text for part in _FOCUS_NAME_NOISE_PARTS)


def _looks_like_price(text: str) -> bool:
    body = (text or "").strip()
    if not body or _A_DIGITS_RE.fullmatch(body):
        return False
    return bool(_PRICE_TOKEN_RE.fullmatch(body))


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


def _clip_tail(text: str, limit: int) -> str:
    body = (text or "").strip()
    if not body or limit <= 0:
        return ""
    if len(body) <= limit:
        return body
    budget = limit - 1
    if budget <= 0:
        return body[-limit:]
    tail = body[-budget:]
    # 只丢掉落在窗口开头的半句，避免为了对齐句号把尾部主题整段切掉。
    for sep in ("。", "！", "？", "；", "\n"):
        idx = tail.find(sep)
        if 0 <= idx <= 40 and idx < len(tail) - 1:
            candidate = tail[idx + 1 :].strip()
            if len(candidate) >= 8:
                tail = candidate
                break
    tail = tail.strip() or body[-budget:].strip()
    return f"…{tail}"


_FOCUS_NAME_STOP = frozenset(
    {
        "现在",
        "多少",
        "行情",
        "现价",
        "适合",
        "买入",
        "卖出",
        "看看",
        "今天",
        "昨天",
        "明天",
        "这个",
        "那个",
        "这只",
        "那只",
        "那支",
        "这支",
        "这票",
        "那票",
        "价格",
        "多少钱",
        "请问",
        "可以",
        "怎么",
        "怎样",
        "如何",
        "为什么",
        "刚才",
        "之前",
        "上次",
        "然后",
        "还是",
        "或者",
        "以及",
        "分析",
        "研报",
        "深度",
        "报告",
        "走势",
        "涨跌",
        "涨幅",
        "跌幅",
        "成交",
        "成交量",
        "换手",
        "市值",
        "估值",
        "开盘",
        "收盘",
        "最新",
        "目前",
        "当前",
        "帮我",
        "给我",
        "麻烦",
        "谢谢",
        "你好",
        "好的",
        "知道了",
        "股票",
        "标的",
        "自选",
        "理财",
        "投资",
        "持有",
        "加仓",
        "减仓",
        "一下",
        "一点",
        "一些",
        "我们",
        "你们",
        "他们",
        "闲聊",
        "天气",
        "适合买",
        "适合买吗",
        "现在适合",
        "价格多少",
        "价格多少钱",
    }
)
_FOCUS_NAME_NOISE_PARTS = (
    "价格",
    "现价",
    "多少",
    "适合",
    "行情",
    "买入",
    "卖出",
    "看看",
    "请问",
    "成交量",
    "涨跌",
    "研报",
    "闲聊",
    "天气",
)
