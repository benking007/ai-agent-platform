# -*- coding: utf-8 -*-
"""user×bot 主会话：元数据 + transcript，只给模型续聊。

页面时间线仍是 ``mybot_run``。这里是派生轨：成功的用户回合追加
user/assistant 两条，失败回合只保留用户请求及未完成标记；注入读 ``compact_summary`` 加 ``first_kept_entry_id``
之后的尾部。没有 transcript 时调用方退回 HistoryPack。

压缩在后台跑，不挡本轮回复，也不写任何界面进度。软触发看历史轨估算
token（约 2 字符 1 token），进入 80K 即入队，不等 120K，更不等 1M。
压完后历史轨目标约 32K–64K。日常输入预算 128K、max 档 256K，最终出站时
还会计入完整工具 schema 与 reasoning。定时 / 到价 / peer 不进主 transcript。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from typing import Sequence

from . import config
from .db import _is_mysql_conn, get_conn, table_columns
from .mybot_model_policy import DEFAULT_INPUT_TOKENS, DEEP_INPUT_TOKENS

logger = logging.getLogger(__name__)

# 软触发带 80–120K 的下沿。入队用这个值，不把上沿或 1M 当门槛。
SOFT_TRIGGER_TOKENS = 80_000
SOFT_TRIGGER_BAND_HIGH = 120_000
# 压完后的历史轨（摘要 + 尾部）目标。
COMPACT_TARGET_LOW = 32_000
COMPACT_TARGET_HIGH = 64_000
SUMMARY_RESERVE_TOKENS = 4_000
# 注入阶段的初步预算；出站前会按完整 request 再核算，非计费 tokenizer。
HARD_PROMPT_TOKENS = DEFAULT_INPUT_TOKENS
HARD_PROMPT_BAND_HIGH = DEEP_INPUT_TOKENS
_CHARS_PER_TOKEN = 2
_ENTRY_ROLE_TOKENS = 4
_PER_TOOL_RESERVE = 256
_ENTRY_CHAR_CAP = 100_000
# Prompt working memory is distinct from the durable transcript and the full
# source used by L2. Keep the Page's owned reader/offset available for detail.
_PROMPT_PAGE_CHARS = 4_096
_LEGACY_FAILED_PROMPT_LIMIT = 8

# 这些 origin 不是用户聊天。空串和 message 会写入。
_SKIP_ORIGINS = frozenset(
    {
        "schedule",
        "wake",
        "webhook",
        "cron",
        "price_alert",
        "peer",
        "peer_reply",
        "workflow_notify",
    }
)

_SQLITE_SESSION_DDL = """
CREATE TABLE IF NOT EXISTS mybot_session (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    bot_id INTEGER NOT NULL,
    compact_summary TEXT NOT NULL DEFAULT '',
    first_kept_entry_id INTEGER NOT NULL DEFAULT 0,
    compact_pending INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, bot_id)
);
CREATE INDEX IF NOT EXISTS idx_mybot_session_bot
    ON mybot_session(bot_id, id);
"""

_SQLITE_ENTRY_DDL = """
CREATE TABLE IF NOT EXISTS mybot_session_entry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    run_id INTEGER,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (run_id, role)
);
CREATE INDEX IF NOT EXISTS idx_mybot_session_entry_tail
    ON mybot_session_entry(session_id, id);
"""

_MYSQL_SESSION_DDL = (
    "CREATE TABLE IF NOT EXISTS mybot_session ("
    "id BIGINT NOT NULL AUTO_INCREMENT, "
    "user_id BIGINT NOT NULL, "
    "bot_id BIGINT NOT NULL, "
    "compact_summary MEDIUMTEXT NOT NULL, "
    "first_kept_entry_id BIGINT NOT NULL DEFAULT 0, "
    "compact_pending TINYINT NOT NULL DEFAULT 0, "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
    "ON UPDATE CURRENT_TIMESTAMP, "
    "PRIMARY KEY (id), "
    "UNIQUE KEY uq_mybot_session_owner (user_id, bot_id), "
    "KEY idx_mybot_session_bot (bot_id, id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)

_MYSQL_ENTRY_DDL = (
    "CREATE TABLE IF NOT EXISTS mybot_session_entry ("
    "id BIGINT NOT NULL AUTO_INCREMENT, "
    "session_id BIGINT NOT NULL, "
    "run_id BIGINT NULL, "
    "role VARCHAR(16) NOT NULL, "
    "content MEDIUMTEXT NOT NULL, "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "PRIMARY KEY (id), "
    "UNIQUE KEY uq_mybot_session_entry_run_role (run_id, role), "
    "KEY idx_mybot_session_entry_tail (session_id, id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)


@dataclass(frozen=True)
class SessionMeta:
    """user×bot 一条主会话。``first_kept_entry_id`` 之后的条目才是尾部。"""

    session_id: int
    user_id: int
    bot_id: int
    compact_summary: str = ""
    first_kept_entry_id: int = 0
    compact_pending: bool = False
    updated_at: str = ""
    created_at: str = ""


@dataclass(frozen=True)
class TranscriptEntry:
    id: int
    session_id: int
    run_id: int
    role: str
    content: str


@dataclass(frozen=True)
class SessionInject:
    """注入形状：摘要 + first_kept 之后的尾部。``truncated`` 只给测试和日志。"""

    session_id: int
    compact_summary: str
    first_kept_entry_id: int
    entries: tuple[TranscriptEntry, ...]
    history_tokens: int
    truncated: bool = False

    @property
    def source(self) -> str:
        return "transcript"


def session_transcript_enabled() -> bool:
    """主会话 transcript。默认开。关掉后注入退回 HistoryPack，也不再追加。"""
    return config._env_bool("MYBOT_SESSION_TRANSCRIPT", True)


def estimate_tokens(text: str) -> int:
    """字符粗算。约 2 字符 1 token，只用于触发压缩和注入截断，不用于计费。"""
    size = len(text or "")
    if size <= 0:
        return 0
    return (size + _CHARS_PER_TOKEN - 1) // _CHARS_PER_TOKEN


def entry_tokens(content: str) -> int:
    return estimate_tokens(content) + _ENTRY_ROLE_TOKENS


def history_rail_tokens(summary: str, entries: Sequence[TranscriptEntry]) -> int:
    total = estimate_tokens(summary)
    for entry in entries:
        total += entry_tokens(entry.content)
    return total


def prompt_overhead_tokens(system_text: str, tool_names: Sequence[str] | None = None) -> int:
    """系统正文 + 每个工具名的余量。工具 schema 不在这里展开。"""
    names = [str(name) for name in (tool_names or ()) if str(name).strip()]
    return estimate_tokens(system_text) + _PER_TOOL_RESERVE * len(names)


def transcript_origin_allowed(origin: str | None) -> bool:
    """用户聊天可以进主 transcript。定时、到价、peer 不行。"""
    key = str(origin or "").strip().lower().replace("-", "_")
    if key in {"", "message", "chat"}:
        return True
    return key not in _SKIP_ORIGINS


def ensure_mybot_session_schema(conn=None) -> None:
    """幂等创建会话表。缺表不得挡应答。"""

    def apply(owned) -> None:
        if _is_mysql_conn(owned):
            if not table_columns(owned, "mybot_session"):
                owned.execute(_MYSQL_SESSION_DDL)
            if not table_columns(owned, "mybot_session_entry"):
                owned.execute(_MYSQL_ENTRY_DDL)
            return
        if not table_columns(owned, "mybot_session"):
            owned.executescript(_SQLITE_SESSION_DDL)
        if not table_columns(owned, "mybot_session_entry"):
            owned.executescript(_SQLITE_ENTRY_DDL)

    if conn is not None:
        apply(conn)
        return
    try:
        with get_conn() as owned:
            apply(owned)
    except Exception:  # noqa: BLE001
        logger.warning("mybot session schema ensure failed", exc_info=True)


def open_primary_session(*, user_id: int, bot_id: int) -> SessionMeta:
    """打开 user×bot 主会话。没有就建一条，再次打开仍是同一条。"""
    ensure_mybot_session_schema()
    with get_conn() as conn:
        from .mybot_delete import lock_owned_bot
        lock_owned_bot(conn, int(user_id), int(bot_id))
        row = _select_session(conn, int(user_id), int(bot_id))
        if row is None:
            conn.execute(
                "INSERT OR IGNORE INTO mybot_session "
                "(user_id, bot_id, compact_summary, first_kept_entry_id, compact_pending) "
                "VALUES (?, ?, '', 0, 0)",
                (int(user_id), int(bot_id)),
            )
            row = _select_session(conn, int(user_id), int(bot_id))
    if row is None:
        raise RuntimeError("mybot session open failed")
    return _meta_from_row(row)


def list_transcript_entries(
    *, user_id: int, bot_id: int
) -> tuple[TranscriptEntry, ...]:
    """全部条目，含已被压缩游标盖住的前缀。没有会话则空。"""
    session = _load_session(int(user_id), int(bot_id))
    if session is None:
        return ()
    return tuple(_load_entries(session.session_id, after_id=0))


def record_succeeded_user_turn(
    *,
    user_id: int,
    bot_id: int,
    run_id: int,
    user_text: str,
    answer: str,
    origin: str = "message",
    _defer_compact: bool = False,
) -> bool:
    """成功的用户回合追加两条。跳过的 origin 不建会话。"""
    return _record_user_turn(user_id=user_id, bot_id=bot_id, run_id=run_id,
        user_text=user_text, answer=answer, origin=origin, _defer_compact=_defer_compact)


def record_failed_user_turn(
    *, user_id: int, bot_id: int, run_id: int, user_text: str,
    origin: str = "message", _defer_compact: bool = False,
) -> bool:
    """Retain a failed user request, never an unvalidated assistant answer."""
    return _record_user_turn(user_id=user_id, bot_id=bot_id, run_id=run_id,
        user_text=user_text, answer="", origin=origin, _defer_compact=_defer_compact,
        failed=True)


def _record_user_turn(
    *, user_id: int, bot_id: int, run_id: int, user_text: str, answer: str,
    origin: str, _defer_compact: bool, failed: bool = False,
) -> bool:
    if not session_transcript_enabled():
        return False
    if not transcript_origin_allowed(origin):
        return False
    user = _clean_user(user_text)
    if failed and user:
        from .mybot_history import FAILED_TURN_CONTEXT_NOTICE, mark_failed_user_request
        user = mark_failed_user_request(user[:_ENTRY_CHAR_CAP - len(FAILED_TURN_CONTEXT_NOTICE) - 2])
    assistant = "" if failed else _clean_assistant(_assistant_page_text(
        user_id=int(user_id), bot_id=int(bot_id), run_id=int(run_id), answer=answer,
    ))
    if not user and not assistant:
        return False
    try:
        session = open_primary_session(user_id=int(user_id), bot_id=int(bot_id))
        inserted = _append_pair(
            session_id=session.session_id,
            run_id=int(run_id),
            user_text=user,
            answer=assistant,
        )
    except Exception:  # noqa: BLE001
        logger.exception(
            "session transcript append failed bot_id=%s run_id=%s",
            bot_id,
            run_id,
        )
        return False
    if inserted and not _defer_compact:
        try:
            maybe_enqueue_compact(user_id=int(user_id), bot_id=int(bot_id))
        except Exception:  # noqa: BLE001
            logger.exception(
                "session compact enqueue failed bot_id=%s run_id=%s",
                bot_id,
                run_id,
            )
    return inserted


def _prepare_session_compact(*, user_id: int, bot_id: int) -> int | None:
    """DB-only eligibility and CAS; safe for a background thread."""
    from .mybot_transcript_store import transcript_compaction_enabled
    if transcript_compaction_enabled():
        return None
    if not session_transcript_enabled():
        return None
    session = _load_session(int(user_id), int(bot_id))
    if session is None or session.compact_pending:
        return None
    entries = _load_entries(session.session_id, after_id=session.first_kept_entry_id)
    if history_rail_tokens(session.compact_summary, entries) < SOFT_TRIGGER_TOKENS:
        return None
    return session.session_id if _set_compact_pending(session.session_id, True) else None


def _spawn_session_compact(*, user_id: int, bot_id: int, session_id: int) -> bool:
    """Loop-only spawn. Caller releases the pending CAS if spawning fails."""
    async def _run() -> None:
        advanced = False
        try:
            advanced = await asyncio.to_thread(
                apply_session_compact, user_id=int(user_id), bot_id=int(bot_id),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("session compact failed bot_id=%s session_id=%s", bot_id, session_id)
        finally:
            await asyncio.to_thread(_set_compact_pending, session_id, False)
        if advanced:
            try:
                await enqueue_session_compact(user_id=int(user_id), bot_id=int(bot_id))
            except Exception:
                logger.exception("session compact requeue failed bot_id=%s", bot_id)

    coro = _run()
    try:
        from .background_tasks import spawn_background_task
        spawn_background_task(coro, name=f"mybot-session-compact-{int(session_id)}")
    except Exception:
        coro.close()
        logger.info("session compact not scheduled bot_id=%s session_id=%s", bot_id, session_id, exc_info=True)
        return False
    return True


def maybe_enqueue_compact(*, user_id: int, bot_id: int) -> bool:
    """Compatible synchronous API for callers already on the event loop."""
    session_id = _prepare_session_compact(user_id=user_id, bot_id=bot_id)
    if session_id is None:
        return False
    if _spawn_session_compact(user_id=user_id, bot_id=bot_id, session_id=session_id):
        return True
    _set_compact_pending(session_id, False)
    return False


async def enqueue_session_compact(*, user_id: int, bot_id: int) -> bool:
    """Prepare DB state off-loop, then spawn on the loop owning the task."""
    preparing = asyncio.create_task(asyncio.to_thread(
        _prepare_session_compact, user_id=int(user_id), bot_id=int(bot_id),
    ))
    try:
        session_id = await asyncio.shield(preparing)
    except asyncio.CancelledError:
        # The CAS may commit after cancellation; reap and release it rather
        # than leaving compact_pending set without any compaction task.
        session_id = await preparing
        if session_id is not None:
            await asyncio.to_thread(_set_compact_pending, session_id, False)
        raise
    if session_id is None:
        return False
    if _spawn_session_compact(user_id=user_id, bot_id=bot_id, session_id=session_id):
        return True
    await asyncio.to_thread(_set_compact_pending, session_id, False)
    return False

def apply_session_compact(*, user_id: int, bot_id: int) -> bool:
    """把尾部之前的条目折进摘要，并前移 first_kept。没有可折的内容则不动。"""
    from .mybot_transcript_store import transcript_compaction_enabled
    if transcript_compaction_enabled():
        return False
    if not session_transcript_enabled():
        return False
    session = _load_session(int(user_id), int(bot_id))
    if session is None:
        return False
    entries = _load_entries(session.session_id, after_id=session.first_kept_entry_id)
    if history_rail_tokens(session.compact_summary, entries) < SOFT_TRIGGER_TOKENS:
        return False
    # New transcript entries already count their Page evidence toward the soft
    # trigger. Hydrate legacy summary-only entries only once we actually fold
    # them, rather than reading every Page file on each threshold check.
    entries = _hydrate_session_entries(session, entries)
    planned = plan_compact(session.compact_summary, entries)
    if planned is None:
        return False
    new_summary, new_first = planned
    if new_first <= session.first_kept_entry_id:
        return False
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "UPDATE mybot_session SET compact_summary = ?, "
                "first_kept_entry_id = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND first_kept_entry_id = ?",
                (
                    new_summary,
                    int(new_first),
                    int(session.session_id),
                    int(session.first_kept_entry_id),
                ),
            )
            return _row_changed(cur)
    except Exception:  # noqa: BLE001
        logger.exception(
            "session compact write failed bot_id=%s session_id=%s",
            bot_id,
            session.session_id,
        )
        return False


def plan_compact(
    summary: str, entries: Sequence[TranscriptEntry]
) -> tuple[str, int] | None:
    """保留尽量新的尾部，使摘要加尾部不超过目标上沿。无可折条目则返回 None。"""
    if not entries:
        return None
    reserve = _summary_token_cap()
    tail_budget = max(1, COMPACT_TARGET_HIGH - reserve)
    kept: list[TranscriptEntry] = []
    used = 0
    for entry in reversed(list(entries)):
        cost = entry_tokens(entry.content)
        if kept and used + cost > tail_budget:
            break
        kept.append(entry)
        used += cost
    oldest_kept = kept[-1]
    folded = [entry for entry in entries if entry.id < oldest_kept.id]
    if not folded:
        return None
    new_summary = compose_compact_summary(summary, folded)
    return new_summary, int(oldest_kept.id) - 1


def compose_compact_summary(
    previous: str, folded: Sequence[TranscriptEntry]
) -> str:
    """抽取式摘要：留下目标、约束和原话片段。不调用模型。"""
    cap = _summary_token_cap()
    head_cap = max(1, cap // 2)
    head = clip_to_tokens((previous or "").strip(), head_cap)
    snippets: list[str] = []
    for entry in folded:
        role = "用户" if entry.role == "user" else "助手"
        snippet = _compact_entry_snippet(entry.content)
        if snippet:
            snippets.append(f"{role}：{snippet}")
    while snippets and estimate_tokens(head + "\n" + "\n".join(snippets)) > cap:
        snippets.pop(0)
    body = "\n".join(part for part in (head, "\n".join(snippets)) if part)
    return clip_to_tokens(body, cap)


def _compact_entry_snippet(content: str) -> str:
    """Keep a Page's durable reference/read command even after its body folds."""
    from .mybot_history import FAILED_TURN_CONTEXT_NOTICE
    failed_notice = FAILED_TURN_CONTEXT_NOTICE if FAILED_TURN_CONTEXT_NOTICE in str(content or "") else ""
    lines = [line.strip() for line in str(content or "").replace(failed_notice, "").splitlines() if line.strip()]
    reference = ""
    if lines and lines[0].startswith("【历史资料库 Page id="):
        reference = " ".join(lines[:3])
        lines = lines[3:]
    snippet = " ".join(" ".join(lines).split())
    if len(snippet) > 180:
        snippet = snippet[:179].rstrip() + "…"
    return " ".join(part for part in (failed_notice, reference, snippet) if part)


def load_session_inject(
    *,
    user_id: int,
    bot_id: int,
    overhead_tokens: int = 0,
    ceiling_tokens: int | None = None,
) -> SessionInject | None:
    """有摘要或尾部才返回。没有 transcript 时返回 None，供 HistoryPack 兜底。"""
    if not session_transcript_enabled():
        return None
    session = _load_session(int(user_id), int(bot_id))
    if session is None:
        return None
    entries = _hydrate_session_entries(
        session, _load_entries(session.session_id, after_id=session.first_kept_entry_id),
    )
    entries = _with_legacy_failed_requests(session, entries)
    summary = str(session.compact_summary or "").strip()
    if not summary and not entries:
        return None
    ceiling = HARD_PROMPT_TOKENS if ceiling_tokens is None else int(ceiling_tokens)
    fitted_summary, fitted_entries, truncated = fit_history_rail(
        summary,
        entries,
        overhead_tokens=int(overhead_tokens),
        ceiling=ceiling,
    )
    return SessionInject(
        session_id=session.session_id,
        compact_summary=fitted_summary,
        first_kept_entry_id=session.first_kept_entry_id,
        entries=tuple(fitted_entries),
        history_tokens=history_rail_tokens(fitted_summary, fitted_entries),
        truncated=truncated,
    )


def fit_history_rail(
    summary: str,
    entries: Sequence[TranscriptEntry],
    *,
    overhead_tokens: int,
    ceiling: int,
) -> tuple[str, list[TranscriptEntry], bool]:
    """先丢掉更早的条目，再截摘要。截断点取硬上限下沿，避免顶到 256K。"""
    kept = list(entries)
    text = str(summary or "")
    truncated = False
    limit = max(0, int(ceiling))
    overhead = max(0, int(overhead_tokens))

    def total(current_summary: str, current_entries: Sequence[TranscriptEntry]) -> int:
        return overhead + history_rail_tokens(current_summary, current_entries)

    while len(kept) > 1 and total(text, kept) > limit:
        kept.pop(0)
        truncated = True
    if total(text, kept) > limit and text:
        room = limit - overhead - history_rail_tokens("", kept)
        text = clip_to_tokens(text, max(0, room))
        truncated = True
    if kept and total(text, kept) > limit:
        room = limit - overhead - history_rail_tokens(text, kept[1:])
        content_room = max(0, room - _ENTRY_ROLE_TOKENS)
        kept[0] = replace(kept[0], content=clip_to_tokens(kept[0].content, content_room))
        truncated = True
        if not str(kept[0].content or "").strip():
            kept.pop(0)
    return text.strip(), kept, truncated


def render_session_inject(view: SessionInject) -> str:
    """Legacy plain-text view; new model requests use separate evidence messages."""
    parts: list[str] = []
    summary = str(view.compact_summary or "").strip()
    if summary:
        parts.append(f"会话摘要（仅供指代，不是本轮行情）：\n{summary}")
    lines: list[str] = []
    for entry in view.entries:
        if entry.role not in {"user", "assistant"}:
            continue
        content = str(entry.content or "").strip()
        if not content:
            continue
        label = "用户" if entry.role == "user" else "助手"
        lines.append(f"{label}：{content}")
    body = "\n".join(lines)
    if summary or body:
        parts.append("历史与摘要里的旧行情不得压过本轮工具新鲜数。")
    if body:
        parts.append(
            "更早轮次只供指代，不是本轮要回答的问题。"
            "本轮只回答用户刚刚发来的那一条；"
            "不要把下面任何一条「用户」原话当成当前问题，"
            "也不要把「助手」旧答复整段当作本轮答案。\n"
            f"{body}"
        )
    return "\n".join(parts)


def render_transcript_messages_for_prompt(
    *,
    user_id: int,
    bot_id: int,
    system_text: str,
    tool_names: Sequence[str] | None = None,
    ceiling_tokens: int | None = None,
) -> list[dict] | None:
    """Restore prose as individually budgetable, untrusted evidence messages.

    ``None`` means no transcript (HistoryPack may be used); an empty list means
    history was deliberately exhausted by the allowance, not a fallback signal.
    These rows are not protocol checkpoints: never synthesize assistant CoT or
    let a saved Page gain system priority. Final runtime fitting includes actual
    tool schemas, current attachments and every live reasoning/tool message.
    """
    from .agent_runtime_context import mybot_history_evidence

    if not session_transcript_enabled():
        return None
    # Do not use load_session_inject's legacy hard-cap rail here: that method
    # clips the last entry and can discard ordinary history without a reader.
    # The request context owns the independent history allowance and archives
    # exact originals before reducing them. L2 separately reads full Pages.
    del system_text, tool_names, ceiling_tokens
    try:
        session = _load_session(int(user_id), int(bot_id))
        if session is None:
            return None
        entries = _hydrate_session_entries(
            session, _load_entries(session.session_id, after_id=session.first_kept_entry_id),
            page_max_chars=_PROMPT_PAGE_CHARS,
        )
        entries = _with_legacy_failed_requests(session, entries)
    except Exception:
        logger.exception("session evidence inject failed user_id=%s bot_id=%s", user_id, bot_id)
        return None
    if not session.compact_summary and not entries:
        return []  # An explicitly opened/reset primary session is a boundary.
    messages = []
    if session.compact_summary:
        messages.append(mybot_history_evidence(session.compact_summary, speaker="较早会话摘要"))
    seen = set()
    for entry in entries:
        if entry.role in {"user", "assistant"} and str(entry.content or "").strip():
            identity = (entry.role, entry.run_id, entry.content)
            if identity in seen:
                continue
            seen.add(identity)
            messages.append(mybot_history_evidence(
                entry.content,
                speaker=f"历史{'用户' if entry.role == 'user' else '助手'} run_id={entry.run_id}",
            ))
    return messages


def render_transcript_for_prompt(
    *,
    user_id: int,
    bot_id: int,
    system_text: str,
    tool_names: Sequence[str] | None = None,
) -> str | None:
    """有 transcript 时返回要追加的系统块（可能是空串）。没有则 None。

    空串表示硬上限把历史挤没了，调用方不要再退回 HistoryPack。
    """
    if not session_transcript_enabled():
        return None
    try:
        view = load_session_inject(
            user_id=int(user_id),
            bot_id=int(bot_id),
            overhead_tokens=prompt_overhead_tokens(system_text, tool_names),
        )
    except Exception:  # noqa: BLE001
        logger.exception(
            "session inject failed user_id=%s bot_id=%s", user_id, bot_id
        )
        return None
    if view is None:
        return None
    if view.truncated:
        logger.info(
            "session inject truncated bot_id=%s session_id=%s history_tokens=%s",
            bot_id,
            view.session_id,
            view.history_tokens,
        )
    return render_session_inject(view)


def clip_to_tokens(text: str, limit: int) -> str:
    body = text or ""
    if limit <= 0:
        return ""
    if estimate_tokens(body) <= limit:
        return body
    chars = max(0, int(limit) * _CHARS_PER_TOKEN)
    if chars <= 1:
        return ""
    tail = body[-(chars - 1) :].lstrip()
    if not tail:
        return ""
    return "…" + tail


def _summary_token_cap() -> int:
    return min(SUMMARY_RESERVE_TOKENS, max(1, COMPACT_TARGET_HIGH // 8))


def _clean_user(raw: str) -> str:
    from .mybot_history import sanitize_history_text
    from .uploads import attachment_marker_block, visible_user_text

    shown = visible_user_text(raw)
    if not shown and attachment_marker_block(raw):
        shown = "（附件）"
    return _clip_store(sanitize_history_text(shown))


def _clean_assistant(raw: str) -> str:
    from .mybot_history import sanitize_history_text

    return _clip_store(sanitize_history_text(raw))


def _assistant_page_text(*, user_id: int, bot_id: int, run_id: int, answer: str,
                         max_chars: int = _ENTRY_CHAR_CAP) -> str:
    """Resolve only official owned run/Page evidence; helper failures keep the lead."""
    try:
        from .mybot_page_context import hydrate_turn_page_context

        hydrated = hydrate_turn_page_context(
            user_id=user_id, bot_id=bot_id, run_id=run_id,
            answer=str(answer or ""), max_chars=max_chars,
        )
    except Exception:
        logger.warning("session Page evidence unavailable bot_id=%s run_id=%s", bot_id, run_id, exc_info=True)
        hydrated = None
    return str(answer or "") if hydrated is None else hydrated


def _hydrate_session_entries(session: SessionMeta, entries: Sequence[TranscriptEntry], *,
                             page_max_chars: int = _ENTRY_CHAR_CAP) -> list[TranscriptEntry]:
    """Repair old summary-only assistant entries in memory before token fitting.

    The owner-scoped batch lookup keeps ordinary long conversations from doing
    one library/run query per assistant entry. User content is never hydrated,
    and no existing transcript rows are rewritten by prompt construction.
    """
    candidates = [entry.run_id for entry in entries if entry.role == "assistant" and entry.run_id > 0]
    if not candidates:
        return list(entries)
    try:
        from .mybot_page_context import page_run_ids

        page_runs = page_run_ids(user_id=session.user_id, bot_id=session.bot_id, run_ids=candidates)
    except Exception:
        logger.warning("session Page lookup unavailable bot_id=%s", session.bot_id, exc_info=True)
        return list(entries)
    hydrated = []
    for entry in entries:
        if entry.role != "assistant" or entry.run_id not in page_runs:
            hydrated.append(entry)
            continue
        content = _assistant_page_text(
            user_id=session.user_id, bot_id=session.bot_id,
            run_id=entry.run_id, answer=entry.content, max_chars=page_max_chars,
        )
        hydrated.append(replace(entry, content=_clean_assistant(content)))
    return hydrated


def _clip_store(text: str) -> str:
    body = (text or "").strip()
    if len(body) <= _ENTRY_CHAR_CAP:
        return body
    return body[: _ENTRY_CHAR_CAP - 1].rstrip() + "…"


def _load_session(user_id: int, bot_id: int) -> SessionMeta | None:
    try:
        ensure_mybot_session_schema()
        with get_conn() as conn:
            row = _select_session(conn, int(user_id), int(bot_id))
    except Exception:  # noqa: BLE001
        logger.exception(
            "load mybot session failed user_id=%s bot_id=%s", user_id, bot_id
        )
        return None
    if row is None:
        return None
    return _meta_from_row(row)


def _select_session(conn, user_id: int, bot_id: int):
    if not table_columns(conn, "mybot_session"):
        return None
    return conn.execute(
        "SELECT id, user_id, bot_id, compact_summary, first_kept_entry_id, "
        "compact_pending, updated_at, created_at FROM mybot_session "
        "WHERE user_id = ? AND bot_id = ?",
        (int(user_id), int(bot_id)),
    ).fetchone()


def _meta_from_row(row) -> SessionMeta:
    return SessionMeta(
        session_id=int(row["id"]),
        user_id=int(row["user_id"]),
        bot_id=int(row["bot_id"]),
        compact_summary=str(row["compact_summary"] or ""),
        first_kept_entry_id=int(row["first_kept_entry_id"] or 0),
        compact_pending=bool(int(row["compact_pending"] or 0)),
        updated_at=str(row["updated_at"] or ""),
        created_at=str(row["created_at"] or ""),
    )


def _with_legacy_failed_requests(session: SessionMeta, entries: Sequence[TranscriptEntry]) -> list[TranscriptEntry]:
    """Read-only repair of pre-fix omissions, never a transcript/cursor write.

    Only omissions in the current primary session are eligible. A real user
    entry (including a compacted one) is never replayed. Missing legacy rows
    were never part of L2, so another run's cursor cannot prove they were folded.
    Negative IDs identify prompt-only rows; compaction still reads real rows.
    """
    from .mybot_history import mark_failed_user_request
    if not session.created_at:
        return list(entries)
    try:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT r.id, SUBSTR(r.user_message,1,?) AS user_message, r.origin FROM mybot_run r "
                "WHERE r.user_id=? AND r.bot_id=? AND r.status='failed' AND r.created_at>=? "
                "AND r.id>=COALESCE((SELECT MIN(e.run_id) FROM mybot_session_entry e WHERE e.session_id=?),0) "
                "AND NOT EXISTS (SELECT 1 FROM mybot_session_entry e WHERE e.run_id=r.id AND e.role='user') "
                "ORDER BY r.id DESC LIMIT ?",
                (_PROMPT_PAGE_CHARS, session.user_id, session.bot_id, session.created_at,
                 session.session_id, _LEGACY_FAILED_PROMPT_LIMIT),
            ).fetchall()
    except Exception:
        # This is optional compatibility recovery. Its failure must never
        # discard an otherwise valid transcript or trigger an older fallback.
        logger.warning("legacy failed-request projection skipped bot_id=%s session_id=%s",
                       session.bot_id, session.session_id, exc_info=True)
        return list(entries)
    restored = []
    present = {entry.run_id for entry in entries if entry.role == "user"}
    for row in reversed(rows):
        run_id = int(row["id"])
        if run_id in present or not transcript_origin_allowed(str(row["origin"] or "")):
            continue
        user = _clean_user(str(row["user_message"] or ""))
        if user:
            restored.append(TranscriptEntry(-run_id, session.session_id, run_id, "user",
                                           mark_failed_user_request(user)))
    if not restored:
        return list(entries)
    return sorted([*entries, *restored], key=lambda item: (item.run_id, item.role != "user", item.id))


def _load_entries(session_id: int, *, after_id: int) -> list[TranscriptEntry]:
    try:
        with get_conn() as conn:
            if not table_columns(conn, "mybot_session_entry"):
                return []
            rows = conn.execute(
                "SELECT id, session_id, run_id, role, content "
                "FROM mybot_session_entry "
                "WHERE session_id = ? AND id > ? ORDER BY id ASC",
                (int(session_id), int(after_id)),
            ).fetchall()
    except Exception:  # noqa: BLE001
        logger.exception("load session entries failed session_id=%s", session_id)
        return []
    entries: list[TranscriptEntry] = []
    for row in rows or ():
        role = str(row["role"] or "")
        content = str(row["content"] or "")
        if role not in {"user", "assistant"} or not content.strip():
            continue
        entries.append(
            TranscriptEntry(
                id=int(row["id"]),
                session_id=int(row["session_id"]),
                run_id=int(row["run_id"] or 0),
                role=role,
                content=content,
            )
        )
    return entries


def _append_pair(
    *,
    session_id: int,
    run_id: int,
    user_text: str,
    answer: str,
) -> bool:
    inserted = False
    with get_conn() as conn:
        session = conn.execute(
            'SELECT user_id, bot_id FROM mybot_session WHERE id = ?', (int(session_id),),
        ).fetchone()
        if session is None:
            return False
        from .mybot_delete import lock_owned_bot
        lock_owned_bot(conn, int(session['user_id']), int(session['bot_id']))
        if user_text and not _has_role(conn, int(run_id), "user"):
            conn.execute(
                "INSERT INTO mybot_session_entry (session_id, run_id, role, content) "
                "VALUES (?, ?, 'user', ?)",
                (int(session_id), int(run_id), user_text),
            )
            inserted = True
        if answer and not _has_role(conn, int(run_id), "assistant"):
            conn.execute(
                "INSERT INTO mybot_session_entry (session_id, run_id, role, content) "
                "VALUES (?, ?, 'assistant', ?)",
                (int(session_id), int(run_id), answer),
            )
            inserted = True
        if inserted:
            conn.execute(
                "UPDATE mybot_session SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (int(session_id),),
            )
    return inserted


def _has_role(conn, run_id: int, role: str) -> bool:
    row = conn.execute(
        "SELECT id FROM mybot_session_entry WHERE run_id = ? AND role = ? LIMIT 1",
        (int(run_id), role),
    ).fetchone()
    return row is not None


def _set_compact_pending(session_id: int, pending: bool) -> bool:
    try:
        with get_conn() as conn:
            if pending:
                cur = conn.execute(
                    "UPDATE mybot_session SET compact_pending = 1 "
                    "WHERE id = ? AND compact_pending = 0",
                    (int(session_id),),
                )
            else:
                cur = conn.execute(
                    "UPDATE mybot_session SET compact_pending = 0 WHERE id = ?",
                    (int(session_id),),
                )
            return _row_changed(cur)
    except Exception:  # noqa: BLE001
        logger.exception(
            "session compact pending update failed session_id=%s", session_id
        )
        return False


def _row_changed(cur) -> bool:
    count = int(getattr(cur, "rowcount", -1) if cur is not None else 0)
    return count != 0
