# -*- coding: utf-8 -*-
"""HistoryPack：同一 user×bot 的近窗原文 + 启发式焦点 + H1 滚动摘要。

H0：近窗 N=8 + 焦点提示，注入 L1 ``run_agent``。
H1：近窗装不下的更早轮次折进本地 ``mybot_history_summary``（user×bot 一行），
异步刷新，失败则退回 H0。不引入 Hindsight / 向量库 / 外部记忆服务。
历史只服务指代与连贯，不替用户下买卖结论。
影子 classify / Jev 热路径不得加载整段近窗（见 ``classify_context``）。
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
_STALE_QUOTE_RE = re.compile(
    r"(?:现价|价格|昨收|最新|报)\s*[:：]?\s*[-+]?\d+(?:\.\d+)?%?"
    r"|[-+]?\d+\.\d+%?"
    r"|[-+]?\d+(?:\.\d+)?%",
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


@dataclass(frozen=True)
class SessionSummary:
    """user×bot 一行滚动摘要。H2 可换存储，调用方只认这个形状。"""

    summary_text: str = ""
    covered_run_id: int = 0
    summary_chars: int = 0
    updated_at: str = ""


@dataclass(frozen=True)
class HistoryPack:
    """近窗 messages + 焦点提示 + 可选滚动摘要 + 审计字段。"""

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

    def as_audit(self) -> dict[str, Any]:
        return {
            "history_turns": int(self.history_turns),
            "focus": list(self.focus_symbols) if self.focus_hint else [],
            "summary_used": bool(self.summary_used),
            "summary_chars": int(self.summary_chars),
            "summary_watermark": int(self.summary_watermark),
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
        """ExpertCall brief：短摘要 + 焦点 + 最近 1～2 轮，不塞整窗。"""
        lines: list[str] = []
        snippet = self.summary_snippet()
        if snippet:
            lines.append(f"摘要：{snippet}")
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
        """影子 classify 最多一行焦点；禁止整段近窗与摘要正文。"""
        if self.focus_hint:
            return (f"焦点：{self.focus_hint}",)
        return ()

    def summary_snippet(self, *, limit: int = SUMMARY_SNIPPET_CHARS) -> str:
        text = (self.summary_text or "").strip()
        if not text:
            return ""
        return _clip_chars(text, max(0, int(limit)))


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
) -> HistoryPack:
    """从同一 user×bot 已成功时间线组装 HistoryPack。

    失败 run / 空答 / 纯系统不进窗。超预算先砍更早轮次。
    「忘掉刚才 / 换个话题」只清焦点提示，不截断已存历史，也不擦摘要。
    摘要缺失/过期时仍返回近窗 + 焦点（H0 安全）。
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
        focus_symbols=focus,
        focus_hint=hint,
        focus_cleared=cleared,
        history_turns=len(messages),
        summary_used=used,
        summary_text=stored.summary_text,
        summary_chars=stored.summary_chars,
        summary_watermark=stored.covered_run_id,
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


def schedule_history_summary_refresh(
    *,
    user_id: int,
    bot_id: int,
    after_run_id: int,
) -> bool:
    """成功轮之后异步折更早轮次。不阻塞 light chat；热路径不得调用。"""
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
        older, watermark = _older_turns_to_fold(
            user_id=int(user_id),
            bot_id=int(bot_id),
            after_run_id=int(after_run_id),
        )
        if not older or watermark <= 0:
            return load_session_summary(user_id=int(user_id), bot_id=int(bot_id))
        previous = load_session_summary(user_id=int(user_id), bot_id=int(bot_id))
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
        return save_session_summary(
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
    prior = _strip_stale_quotes(previous).strip()
    if prior:
        parts.append(prior)
    for item in new_turns:
        role = "用户" if item.get("role") == "user" else "助手"
        content = _strip_stale_quotes(str(item.get("content") or "")).strip()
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

    lines = []
    if (previous or "").strip():
        lines.append(f"已有摘要：\n{previous.strip()}")
    folded = []
    for item in new_turns:
        role = "用户" if item.get("role") == "user" else "助手"
        content = _strip_stale_quotes(str(item.get("content") or "")).strip()
        if content:
            folded.append(f"{role}：{content}")
    if folded:
        lines.append("待折入的更早对话：\n" + "\n".join(folded))
    prompt = (
        "请把下列材料压成一段中文滚动摘要，供后续指代，不要写成对用户的回复。\n"
        f"目标长度约 {SUMMARY_TARGET_CHARS} 字，最多 {SUMMARY_MAX_CHARS} 字。\n"
        "保留标的代码/简称、未决问题、用户偏好；不要保留具体价格或涨跌数字。"
        "那些会过期，本轮工具新鲜数优先。\n\n" + "\n\n".join(lines)
    )
    writer = (
        "你是会话摘要器，只输出一段中文摘要正文。"
        "不要调用工具，不要输出 Markdown 标题，不要对用户说话。"
        "不要写入具体价格。"
    )
    result = await run_agent(
        "auto",
        prompt,
        role="invest",
        context={
            "surface": "mybot_history_summary",
            "_accept_short_final": True,
            "_agent_run": {"surface": "mybot_history_summary"},
            "_input_gate_text": "滚动摘要",
        },
        system_extra=writer,
        max_iter=1,
        tools_allowlist=[],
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
    sql = (
        "SELECT id, user_message, answer, status FROM mybot_run "
        "WHERE bot_id = ? AND user_id = ? AND status = 'succeeded' "
    )
    if before_run_id is not None:
        sql += "AND id < ? "
        params.append(int(before_run_id))
    sql += "ORDER BY id DESC LIMIT ?"
    params.append(max(1, int(fetch_limit)))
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
    turns: list[dict[str, Any]] = []
    for row in reversed(list(rows or ())):
        run_id = int(row["id"])
        user = clip_window_text(str(row["user_message"] or ""), role="user")
        if user:
            item: dict[str, Any] = {"role": "user", "content": user}
            if include_run_id:
                item["run_id"] = run_id
            turns.append(item)
        answer = clip_window_text(str(row["answer"] or ""), role="assistant")
        if answer:
            item = {"role": "assistant", "content": answer}
            if include_run_id:
                item["run_id"] = run_id
            turns.append(item)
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
