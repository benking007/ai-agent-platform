#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把存量 chat_message 按 session_uuid 导出为 jsonl。已存在文件则跳过。

用法:
  .venv/bin/python scripts/migrate_chat_message_to_jsonl.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import (  # noqa: E402  # pylint: disable=wrong-import-position
    ensure_chat_session_uuid_column,
    get_conn,
)
from app.session_store import SessionStore  # noqa: E402  # pylint: disable=wrong-import-position


def _parse_events(raw):
    if not raw:
        return None
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, list) else None


def main() -> int:
    """按 session 导出 jsonl；文件已存在则跳过（幂等）。"""
    store = SessionStore()
    exported = 0
    skipped = 0
    with get_conn() as conn:
        ensure_chat_session_uuid_column(conn)
        sessions = conn.execute(
            "SELECT id, session_uuid, user_id FROM chat_session "
            "WHERE session_uuid IS NOT NULL AND session_uuid != ''"
        ).fetchall()
        for sess in sessions:
            suid = str(sess["session_uuid"])
            if store.session_exists(suid):
                skipped += 1
                continue
            rows = conn.execute(
                "SELECT role, content, events FROM chat_message "
                "WHERE session_id = ? AND role IN ('user', 'assistant') "
                "ORDER BY id ASC",
                (sess["id"],),
            ).fetchall()
            uid = sess["user_id"] if "user_id" in sess.keys() else None
            for idx, row in enumerate(rows):
                store.append_message(
                    suid,
                    str(row["role"]),
                    row["content"] or "",
                    events=_parse_events(row["events"]),
                    user_id=int(uid) if uid is not None and idx == 0 else None,
                )
            exported += 1
    print(
        f"ok chat_message -> jsonl exported={exported} skipped={skipped}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
