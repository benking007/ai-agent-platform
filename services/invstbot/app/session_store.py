# -*- coding: utf-8 -*-
"""本地 JSONL 会话存储：会话史落文件，MySQL 只保留投递（chat_job）。

文件：{config.SERVICE_DIR}/data/sessions/<session_uuid>.jsonl
首行 session 头，之后每行一条 message。waitress 多线程写入加锁。

read_messages 在 jsonl 不存在时返回 None，留给调用方走 MySQL chat_message 兜底
（本模块不读 MySQL）。session_id 对外是 session_uuid 字符串。
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from . import config
from .time_semantics import format_utc_iso, normalize_legacy_local_timestamp

_VALID_ROLES = frozenset({"user", "assistant"})
# 允许 uuid / 旧数字 id；拒绝路径分隔与穿越。
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# default_store() 每次新建实例；按 session 分锁，避免全局一把锁串行所有会话。
_SESSION_LOCKS_GUARD = threading.Lock()
_SESSION_LOCKS: dict[str, threading.Lock] = {}
_SESSION_LOCKS_MAX = 256


def _session_lock(session_id: str) -> threading.Lock:
    with _SESSION_LOCKS_GUARD:
        lock = _SESSION_LOCKS.get(session_id)
        if lock is None:
            lock = threading.Lock()
            _SESSION_LOCKS[session_id] = lock
            extra = len(_SESSION_LOCKS) - _SESSION_LOCKS_MAX
            if extra > 0:
                for stale in list(_SESSION_LOCKS)[:extra]:
                    candidate = _SESSION_LOCKS.get(stale)
                    if candidate is not None and not candidate.locked():
                        _SESSION_LOCKS.pop(stale, None)
        return lock


def _now_ts() -> str:
    return format_utc_iso()


def _normalize_record_timestamps(
    record: dict[str, Any], *, legacy: bool
) -> dict[str, Any]:
    if not legacy:
        return record
    normalized = dict(record)
    for key in ("created_at", "timestamp"):
        if key in normalized:
            normalized[key] = normalize_legacy_local_timestamp(normalized[key])
    return normalized


def _coerce_session_id(session_id: int | str) -> str:
    """规范化会话文件名：uuid 或数字字符串，禁止路径穿越。"""
    if session_id is None:
        raise ValueError("invalid session_id: None")
    text = str(session_id).strip()
    if not text or not _SESSION_ID_RE.fullmatch(text):
        raise ValueError(f"invalid session_id: {session_id!r}")
    return text


class SessionStore:
    """会话 JSONL 的追加写 / 按行读。"""

    def __init__(self, root: Path | None = None) -> None:
        if root is None:
            env_root = os.getenv("MYFUND_SESSIONS_DIR", "").strip()
            root = Path(env_root) if env_root else config.SERVICE_DIR / "data" / "sessions"
        self._root = Path(root)

    def session_path(self, session_id: int | str) -> Path:
        """返回会话文件路径（不创建文件）。"""
        return self._root / f"{_coerce_session_id(session_id)}.jsonl"

    def session_exists(self, session_id: int | str) -> bool:
        """jsonl 是否已存在。"""
        return self.session_path(session_id).is_file()

    def get_session_head(self, session_id: int | str) -> dict[str, Any] | None:
        """读首行 session 头；文件不存在或首行不是 session 则 None。"""
        path = self.session_path(session_id)
        if not path.is_file():
            return None
        with path.open("r", encoding="utf-8") as handle:
            first = handle.readline()
        text = first.strip()
        if not text:
            return None
        try:
            rec = json.loads(text)
        except json.JSONDecodeError:
            return None
        if not isinstance(rec, dict) or rec.get("type") != "session":
            return None
        return _normalize_record_timestamps(
            rec, legacy=int(rec.get("version") or 1) < 2
        )

    def append_message(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        session_id: int | str,
        role: str,
        content: str,
        events: list[Any] | None = None,
        job_id: str | None = None,
        user_id: int | None = None,
        orchestration: dict[str, Any] | None = None,
        research_decision: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """追加一条消息；文件不存在时先写 session 头。返回写入的 message 记录。"""
        if role not in _VALID_ROLES:
            raise ValueError(f"invalid role: {role!r}")
        sid = _coerce_session_id(session_id)
        record: dict[str, Any] = {
            "type": "message",
            "id": str(uuid.uuid4()),
            "role": role,
            "content": content,
            "events": events,
            "job_id": job_id,
            "timestamp": _now_ts(),
        }
        if isinstance(orchestration, dict):
            record["orchestration"] = dict(orchestration)
        if isinstance(research_decision, dict):
            record["research_decision"] = dict(research_decision)
        path = self.session_path(sid)
        with _session_lock(sid):
            self._root.mkdir(parents=True, exist_ok=True)
            is_new = not path.is_file()
            with path.open("a", encoding="utf-8") as handle:
                if is_new:
                    head = {
                        "type": "session",
                        "version": 2,
                        "id": sid,
                        "user_id": user_id,
                        "created_at": record["timestamp"],
                    }
                    handle.write(json.dumps(head, ensure_ascii=False) + "\n")
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                handle.flush()
        return record

    def read_messages(
        self,
        session_id: int | str,
        limit: int = 20,
        include_events: bool = False,
    ) -> list[dict[str, Any]] | None:
        """按行读取 message。文件不存在返回 None（调用方走 MySQL 兜底）。

        limit 取最近 N 条，按时间正序返回。include_events=False 时 events 置 None。
        """
        path = self.session_path(session_id)
        if not path.is_file():
            return None
        messages: list[dict[str, Any]] = []
        session_version = 1
        with path.open("r", encoding="utf-8") as handle:
            for raw in handle:
                line = raw.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if rec.get("type") == "session":
                    session_version = int(rec.get("version") or 1)
                    continue
                if rec.get("type") != "message":
                    continue
                rec = _normalize_record_timestamps(
                    rec, legacy=session_version < 2
                )
                if not include_events:
                    rec = dict(rec)
                    rec["events"] = None
                messages.append(rec)
        cap = max(0, int(limit))
        if cap and len(messages) > cap:
            return messages[-cap:]
        return messages

    def update_message_events(
        self,
        session_id: int | str,
        message_id: str,
        events: list[Any] | None,
    ) -> bool:
        """按 message id 替换 events：读全文件 → 改该行 → tmp+rename。加锁。

        找到并写入返回 True；文件或消息不存在返回 False。
        """
        sid = _coerce_session_id(session_id)
        mid = str(message_id or "").strip()
        if not mid:
            return False
        path = self.session_path(sid)
        with _session_lock(sid):
            return _rewrite_message_events(path, mid, events)


def _replace_events_lines(
    raw_lines: list[str], message_id: str, events: list[Any] | None
) -> tuple[list[str], bool]:
    """扫描 jsonl 行，命中 message id 则替换 events。"""
    new_lines: list[str] = []
    found = False
    for line in raw_lines:
        text = line.strip()
        if not text:
            continue
        try:
            rec = json.loads(text)
        except json.JSONDecodeError:
            new_lines.append(text)
            continue
        if (
            isinstance(rec, dict)
            and rec.get("type") == "message"
            and str(rec.get("id")) == message_id
        ):
            rec["events"] = events
            new_lines.append(json.dumps(rec, ensure_ascii=False))
            found = True
        else:
            new_lines.append(text)
    return new_lines, found


def _rewrite_message_events(
    path: Path, message_id: str, events: list[Any] | None
) -> bool:
    """持锁调用：原子重写。文件或消息不存在返回 False。"""
    if not path.is_file():
        return False
    raw_lines = path.read_text(encoding="utf-8").splitlines()
    new_lines, found = _replace_events_lines(raw_lines, message_id, events)
    if not found:
        return False
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise
    return True


def default_store() -> SessionStore:
    """默认根目录：MYFUND_SESSIONS_DIR 或 config.SERVICE_DIR/data/sessions。"""
    return SessionStore()
