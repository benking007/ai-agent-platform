"""Append-only, owned L2 transcript checkpoints, separate from the UI history.

All functions are synchronous and belong on a database worker thread. Preparing
a summary holds no transaction across model I/O. A caller may replace its model
view only after append succeeds; storage, lease or CAS failures leave it intact.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
import hashlib
import json
import logging
from typing import Any

from . import config
from .db import (_TRANSACTION_CONNECTION, _is_mysql_conn, get_conn,
                 table_columns, transaction_scope)
from .mybot_session import (TranscriptEntry, _hydrate_session_entries,
                            _meta_from_row, entry_tokens, session_transcript_enabled)
from .mybot_transcript_schema import MYSQL_DDL, SQLITE_DDL, SQLITE_INDEX_DDL
from .time_semantics import parse_timestamp, utc_now

logger = logging.getLogger(__name__)
_MAX_RECORD_BYTES = 16 * 1024 * 1024

def transcript_compaction_enabled() -> bool:
    return bool(getattr(config, "MYBOT_CTX_COMPACT", config._env_bool("MYBOT_CTX_COMPACT", True)))


def ensure_mybot_transcript_compaction_schema(conn=None) -> bool:
    """Create-only migration. Never issue DDL inside an owned transaction."""
    try:
        if conn is None:
            with get_conn() as opened:
                return ensure_mybot_transcript_compaction_schema(opened)
        if table_columns(conn, "mybot_transcript_compaction"):
            return True
        if _TRANSACTION_CONNECTION.get() is not None:
            return False
        conn.execute(MYSQL_DDL if _is_mysql_conn(conn) else SQLITE_DDL)
        if not _is_mysql_conn(conn):
            for statement in SQLITE_INDEX_DDL:
                conn.execute(statement)
        return True
    except Exception:
        logger.warning("mybot transcript checkpoint schema unavailable", exc_info=True)
        return False


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SessionCompactionPreparation:
    user_id: int
    bot_id: int
    run_id: int
    session_id: int
    expected_summary: str
    expected_cursor: int
    # Existing session loading uses id > cursor. This is the last folded ID,
    # not the first retained ID used by Agim's inclusive checkpoint reference.
    new_cursor: int
    first_kept_entry_id: int
    raw_entries: tuple[TranscriptEntry, ...]
    entries: tuple[TranscriptEntry, ...]
    folded_entries: tuple[TranscriptEntry, ...]
    retained_entries: tuple[TranscriptEntry, ...]
    source_digest: str

    @property
    def previous_summary(self) -> str:
        return self.expected_summary

    @property
    def kept_entries(self) -> tuple[TranscriptEntry, ...]:
        return self.retained_entries

    @property
    def cursor_exclusive(self) -> int:
        return self.new_cursor

    def source(self) -> dict[str, Any]:
        return {
            "schema_version": 1, "scope": "session", "user_id": self.user_id,
            "bot_id": self.bot_id, "run_id": self.run_id, "session_id": self.session_id,
            "previous_summary": self.expected_summary,
            "previous_cursor_exclusive": self.expected_cursor,
            "cursor_exclusive": self.new_cursor,
            "first_kept_entry_id": self.first_kept_entry_id,
            "raw_entries": [asdict(entry) for entry in self.raw_entries],
            "entries": [asdict(entry) for entry in self.entries],
            "folded_entry_ids": [entry.id for entry in self.folded_entries],
            "retained_entry_ids": [entry.id for entry in self.retained_entries],
        }


def _entry_groups(entries: list[TranscriptEntry]) -> list[list[TranscriptEntry]]:
    """Keep each completed user/assistant turn together, including old imports."""
    groups: list[list[TranscriptEntry]] = []
    for entry in entries:
        if not groups or entry.role == "user" or (entry.run_id and groups[-1][-1].run_id != entry.run_id):
            groups.append([entry])
        else:
            groups[-1].append(entry)
    return groups


def _owned_running(conn, uid: int, bid: int, rid: int, *, locking=False):
    suffix = " FOR UPDATE" if locking and _is_mysql_conn(conn) else ""
    bot = conn.execute("SELECT id,enabled FROM mybot WHERE id=? AND user_id=?" + suffix,
                       (bid, uid)).fetchone()
    if bot is None or not bot["enabled"]:
        return None
    row = conn.execute("SELECT * FROM mybot_run WHERE id=? AND user_id=? AND bot_id=?" + suffix,
                       (rid, uid, bid)).fetchone()
    return dict(row) if row is not None and row["status"] == "running" else None


def prepare_session_compaction(user_id: int, bot_id: int, run_id: int,
                               keep_recent_tokens: int = 32_000, *,
                               allow_fold_latest: bool = False) -> SessionCompactionPreparation | None:
    """Read the complete source without prompt fitting, pending flags or writes.

    The recent raw tail retains complete turns and at least the newest turn,
    even when that turn itself exceeds the requested tail budget. Full raw and
    Page-hydrated entries are retained privately for audit/recovery.
    """
    if not transcript_compaction_enabled() or not session_transcript_enabled():
        return None
    try:
        uid, bid, rid = int(user_id), int(bot_id), int(run_id)
        if min(uid, bid, rid) <= 0:
            return None
        with get_conn() as conn:
            if _owned_running(conn, uid, bid, rid) is None or not table_columns(conn, "mybot_session"):
                return None
            row = conn.execute("SELECT * FROM mybot_session WHERE user_id=? AND bot_id=?", (uid, bid)).fetchone()
            if row is None:
                return None
            session = _meta_from_row(row)
            rows = conn.execute("SELECT id,session_id,run_id,role,content FROM mybot_session_entry WHERE session_id=? AND id>? ORDER BY id",
                                (session.session_id, session.first_kept_entry_id)).fetchall()
        # Do not silently omit an unexpected role/corrupt row and then advance
        # the cursor over it. No old source may disappear from a summary input.
        if any(row["role"] not in {"user", "assistant"} for row in rows):
            return None
        raw = [TranscriptEntry(int(row["id"]), int(row["session_id"]),
                               int(row["run_id"] or 0), str(row["role"]), str(row["content"] or "")) for row in rows]
        entries = _hydrate_session_entries(session, raw)
        groups = _entry_groups(entries)
        if not groups or (len(groups) < 2 and not allow_fold_latest):
            return None
        # Only successful completed prior turns may be summarized. A partially
        # imported/pending current-run user must not become historical evidence.
        if allow_fold_latest and (any(entry.run_id == rid for entry in entries)
                or any(group[-1].role != "assistant" for group in groups)):
            return None
        tail_count, tail_tokens = 0, 0
        keep = max(0, int(keep_recent_tokens))
        for group in reversed(groups):
            cost = sum(entry_tokens(entry.content) for entry in group)
            if allow_fold_latest:
                from .agent_runtime_context import estimate_mybot_request_tokens, mybot_history_evidence
                cost = max(0, estimate_mybot_request_tokens([
                    mybot_history_evidence(entry.content, speaker=entry.role) for entry in group
                ], None) - estimate_mybot_request_tokens([], None))
            if (tail_count or allow_fold_latest) and tail_tokens + cost > keep:
                break
            tail_count += len(group)
            tail_tokens += cost
        folded, retained = (entries[:-tail_count], entries[-tail_count:]) if tail_count else (entries, [])
        if not folded:
            return None
        prepared = SessionCompactionPreparation(
            uid, bid, rid, session.session_id, session.compact_summary,
            session.first_kept_entry_id, folded[-1].id, retained[0].id if retained else 0,
            tuple(raw), tuple(entries), tuple(folded), tuple(retained), "",
        )
        return SessionCompactionPreparation(**{**prepared.__dict__, "source_digest": _digest(prepared.source())})
    except Exception:
        logger.warning("mybot transcript checkpoint preparation failed bot_id=%s run_id=%s", bot_id, run_id, exc_info=True)
        return None


def _context_ids(context: Mapping[str, Any]) -> tuple[int, int, int]:
    return tuple(int(context.get(key) or 0) for key in ("user_id", "bot_id", "run_id"))


def _execution_is_current(conn, uid: int, bid: int, rid: int, context: Mapping[str, Any]) -> bool:
    """Called inside the committing transaction, with the normal lock order."""
    if _context_ids(context) != (uid, bid, rid):
        return False
    row = _owned_running(conn, uid, bid, rid, locking=True)
    if row is None:
        return False
    from .mybot_turn_context import current_turn_controller
    controller = current_turn_controller()
    supplied = context.get("_mybot_work_turn")
    if supplied is not None and supplied is not controller:
        return False
    if controller is not None:
        if (controller.user_id, controller.bot_id, controller.run_id) != (uid, bid, rid):
            return False
        # Includes the durable cancellation state, fence and lease expiry.
        controller._guard(conn)
        return True
    if table_columns(conn, "mybot_turn_state") and conn.execute(
            "SELECT run_id FROM mybot_turn_state WHERE run_id=?", (rid,)).fetchone():
        return False
    from .mybot_run_lifecycle import legacy_execution_owner
    owner = legacy_execution_owner(rid)
    lease = parse_timestamp(row.get("execution_lease_until"))
    return bool(owner and row.get("execution_owner") == owner and lease and lease > utc_now())


def _source_json(record: Mapping[str, Any]) -> str | None:
    text = _json(record)
    # No byte/content truncation. If the complete durable source cannot fit,
    # the caller must retain its original model view instead of losing data.
    return text if len(text.encode("utf-8")) <= _MAX_RECORD_BYTES else None


def _existing(conn, uid, bid, rid, scope, digest):
    return conn.execute("SELECT id,summary,source_json FROM mybot_transcript_compaction WHERE user_id=? AND bot_id=? AND run_id=? AND scope=? AND source_digest=?",
                        (uid, bid, rid, scope, digest)).fetchone()


def _insert(conn, *, uid, bid, rid, session_id, scope, digest, summary,
            first_kept_entry_id, cursor_exclusive, tokens_before, reason, source_json) -> str:
    cur = conn.execute("INSERT INTO mybot_transcript_compaction(user_id,bot_id,run_id,session_id,scope,source_digest,summary,first_kept_entry_id,cursor_exclusive,tokens_before,reason,source_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (uid, bid, rid, session_id, scope, digest, summary,
                        first_kept_entry_id, cursor_exclusive, max(0, int(tokens_before)), str(reason or "")[:128], source_json))
    return f"mybot-transcript-compaction:{int(cur.lastrowid)}"


def append_session_compaction(prepared: SessionCompactionPreparation, summary: str,
                              tokens_before: int, reason: str,
                              context: Mapping[str, Any]) -> bool:
    """Append the full source and CAS the session summary/cursor atomically."""
    # An enclosing transaction could swallow a nested storage error and commit
    # only the cursor update. Own the complete commit/rollback boundary here.
    if (_TRANSACTION_CONNECTION.get() is not None or not transcript_compaction_enabled()
            or not isinstance(prepared, SessionCompactionPreparation)):
        return False
    try:
        if not isinstance(summary, str) or not summary.strip() or not isinstance(context, Mapping):
            return False
        source = prepared.source()
        if _digest(source) != prepared.source_digest or prepared.new_cursor <= prepared.expected_cursor:
            return False
        source.update(summary=summary, tokens_before=max(0, int(tokens_before)), reason=str(reason or ""))
        serialized = _source_json(source)
        if serialized is None or not ensure_mybot_transcript_compaction_schema():
            return False
        uid, bid, rid = prepared.user_id, prepared.bot_id, prepared.run_id
        with transaction_scope() as conn:
            if not _execution_is_current(conn, uid, bid, rid, context):
                return False
            suffix = " FOR UPDATE" if _is_mysql_conn(conn) else ""
            row = conn.execute("SELECT * FROM mybot_session WHERE id=? AND user_id=? AND bot_id=?" + suffix,
                               (prepared.session_id, uid, bid)).fetchone()
            if row is None:
                return False
            existing = _existing(conn, uid, bid, rid, "session", prepared.source_digest)
            if existing is not None:
                # A retry is accepted only while its exact committed projection
                # is current. A later checkpoint must not be replaced in memory.
                return (existing["source_json"] == serialized and row["compact_summary"] == summary
                        and int(row["first_kept_entry_id"]) == prepared.new_cursor)
            if (str(row["compact_summary"] or "") != prepared.expected_summary
                    or int(row["first_kept_entry_id"] or 0) != prepared.expected_cursor):
                return False
            # Locking reads plus both CAS fields protect against same-cursor
            # rewrites as well as concurrent newer summaries.
            # Old workers can leave this non-leased flag set across SIGKILL.
            # Cursor/summary CAS, not that stale boolean, serializes summaries;
            # a rolling old worker's cursor CAS also loses after this advance.
            changed = conn.execute("UPDATE mybot_session SET compact_summary=?,first_kept_entry_id=?,compact_pending=0,updated_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=? AND bot_id=? AND first_kept_entry_id=? AND compact_summary=?",
                                   (summary, prepared.new_cursor, prepared.session_id, uid, bid,
                                    prepared.expected_cursor, prepared.expected_summary)).rowcount
            if changed != 1:
                return False
            _insert(conn, uid=uid, bid=bid, rid=rid, session_id=prepared.session_id,
                    scope="session", digest=prepared.source_digest, summary=summary,
                    first_kept_entry_id=prepared.first_kept_entry_id,
                    cursor_exclusive=prepared.new_cursor, tokens_before=tokens_before,
                    reason=reason, source_json=serialized)
        return True
    except Exception:
        logger.warning("mybot session checkpoint append rejected run_id=%s", getattr(prepared, "run_id", None), exc_info=True)
        return False


def append_run_compaction(context: Mapping[str, Any], record: Mapping[str, Any]) -> str | None:
    """Persist an entire mid-turn protocol checkpoint without moving session prose.

    The runtime supplies the full prefix/summary/raw-tail record. It may include
    private reasoning required by the tool protocol. Context itself is never
    serialized, so executor objects and credentials cannot enter the record.
    """
    if (_TRANSACTION_CONNECTION.get() is not None or not transcript_compaction_enabled()
            or not isinstance(context, Mapping) or not isinstance(record, Mapping)):
        return None
    try:
        uid, bid, rid = _context_ids(context)
        summary = record.get("summary")
        if min(uid, bid, rid) <= 0 or not isinstance(summary, str) or not summary.strip():
            return None
        # Recompute from the complete source rather than trusting a supplied
        # source_digest. Do not project caller owner/run identifiers to storage.
        source = {key: value for key, value in record.items()
                  if key not in {"user_id", "bot_id", "run_id", "source_digest"}}
        payload = {**source, "schema_version": 1, "scope": "run",
                   "user_id": uid, "bot_id": bid, "run_id": rid}
        # The model runtime's digest refers to the folded protocol, whereas
        # the table's idempotency digest also includes its retained tail. Never
        # trust a caller-provided digest for either purpose.
        protocol = payload.get("source", payload.get("prefix_messages"))
        if isinstance(protocol, list):
            payload["source_digest"] = _digest(protocol)
        serialized = _source_json(payload)
        digest = _digest({key: value for key, value in payload.items()
                          if key not in {"summary", "tokens_before", "tokens_after", "reason"}})
        if serialized is None or not ensure_mybot_transcript_compaction_schema():
            return None
        with transaction_scope() as conn:
            if not _execution_is_current(conn, uid, bid, rid, context):
                return None
            existing = _existing(conn, uid, bid, rid, "run", digest)
            if existing is not None:
                return f"mybot-transcript-compaction:{int(existing['id'])}" if existing["source_json"] == serialized else None
            return _insert(conn, uid=uid, bid=bid, rid=rid, session_id=None,
                           scope="run", digest=digest, summary=summary,
                           first_kept_entry_id=None, cursor_exclusive=None,
                           tokens_before=record.get("tokens_before", 0),
                           reason=record.get("reason", "mid_turn"), source_json=serialized)
    except Exception:
        logger.warning("mybot run checkpoint append rejected", exc_info=True)
        return None


def load_run_compactions(context: Mapping[str, Any], limit: int = 16) -> list[dict[str, Any]]:
    """Load a bounded owned chain for exact-match crash-window replay.

    Each record is verified before it leaves the database boundary. A runtime
    may apply only records whose original source and retained tail exactly
    match its current checkpoint; unrelated phases cannot overwrite it.
    """
    if (_TRANSACTION_CONNECTION.get() is not None or not transcript_compaction_enabled()
            or not isinstance(context, Mapping)):
        return []
    try:
        uid, bid, rid = _context_ids(context)
        if min(uid, bid, rid) <= 0:
            return []
        with transaction_scope() as conn:
            if not _execution_is_current(conn, uid, bid, rid, context):
                return []
            if not table_columns(conn, "mybot_transcript_compaction"):
                return []
            # Read metadata first. Fetching 16 full 16MiB records would turn a
            # bounded protocol history into a 256MiB recovery-memory spike.
            metadata = conn.execute("SELECT id,LENGTH(source_json) AS source_size FROM mybot_transcript_compaction WHERE user_id=? AND bot_id=? AND run_id=? AND scope='run' ORDER BY id DESC LIMIT ?",
                                   (uid, bid, rid, max(1, min(64, int(limit))))).fetchall()
            selected, size_bound = [], 0
            mysql = _is_mysql_conn(conn)
            for item in metadata:
                size = int(item["source_size"] or 0)
                if size < 0 or size > _MAX_RECORD_BYTES:
                    return []
                # MySQL LENGTH counts bytes, SQLite LENGTH counts characters.
                bound = size if mysql else min(_MAX_RECORD_BYTES, size * 4)
                if size_bound + bound > _MAX_RECORD_BYTES:
                    break
                selected.append(int(item["id"]))
                size_bound += bound
            if not selected:
                return []
            placeholders = ",".join("?" for _ in selected)
            rows = conn.execute("SELECT id,source_digest,source_json,summary FROM mybot_transcript_compaction WHERE user_id=? AND bot_id=? AND run_id=? AND scope='run' AND id IN (" + placeholders + ") ORDER BY id",
                               (uid, bid, rid, *selected)).fetchall()
            records = []
            read_bytes = 0
            for row in rows:
                read_bytes += len(row["source_json"].encode("utf-8"))
                if read_bytes > _MAX_RECORD_BYTES:
                    return []
                payload = json.loads(row["source_json"])
                if (not isinstance(payload, dict) or payload.get("scope") != "run"
                        or _context_ids(payload) != (uid, bid, rid)
                        or payload.get("summary") != row["summary"]):
                    return []
                digest = _digest({key: value for key, value in payload.items()
                                  if key not in {"summary", "tokens_before", "tokens_after", "reason"}})
                if digest != row["source_digest"]:
                    return []
                protocol = payload.get("source", payload.get("prefix_messages"))
                if isinstance(protocol, list) and payload.get("source_digest") != _digest(protocol):
                    return []
                records.append({**payload, "reference": f"mybot-transcript-compaction:{int(row['id'])}"})
            return records
    except Exception:
        logger.warning("mybot run checkpoint restore unavailable", exc_info=True)
        return []


def load_run_compaction(context: Mapping[str, Any]) -> dict[str, Any] | None:
    """Compatibility reader for callers that require only the latest record."""
    records = load_run_compactions(context, limit=1)
    return records[-1] if records else None
