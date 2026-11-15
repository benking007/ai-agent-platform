"""Owner-scoped deletion of a bot and its private conversation/task data."""
from __future__ import annotations

import logging
import os
import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException

from . import config
from .db import _is_mysql_conn, table_columns, transaction_scope

logger = logging.getLogger(__name__)
_BUSY = "机器人仍有任务正在执行，请稍后再删除。"


def lock_owned_bot(conn, user_id: int, bot_id: int):
    """Serialize new bot-owned writes with deletion on both database engines."""
    mysql = _is_mysql_conn(conn)
    if not mysql and not conn.in_transaction:
        conn.execute('BEGIN IMMEDIATE')
    from .mybot_internal import internal_actor
    if internal_actor(conn,bot_id):raise HTTPException(404,'bot 不存在')
    row = conn.execute(
        'SELECT * FROM mybot WHERE id = ? AND user_id = ?'
        + (' FOR UPDATE' if mysql else ''), (int(bot_id), int(user_id)),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail='bot 不存在')
    return row


def _inside(root: Path, candidate: Path) -> Path | None:
    """Never follow a stored path outside its configured owner directory."""
    root = root.resolve()
    resolved = candidate.resolve()
    if resolved == root or not resolved.is_relative_to(root) or candidate.is_symlink():
        return None
    return resolved if resolved.exists() else None


def _private_mybot_root(user_id: int, bot_id: int) -> Path | None:
    """Only the canonical owned Bot directory; never follow owner symlinks."""
    base = Path(config.ARTIFACTS_ROOT).expanduser().resolve()
    candidate = base / str(int(user_id)) / 'mybot' / str(int(bot_id))
    current = base
    for part in candidate.relative_to(base).parts:
        current = current / part
        if current.is_symlink():
            return None
    return candidate if candidate.is_dir() else None


@contextmanager
def _staged_files():
    """Move files aside before commit; a failed transaction restores them."""
    moved: list[tuple[Path, Path]] = []

    def stage(path: Path):
        if not path.exists():
            return
        hidden = path.with_name(f".mybot-delete-{uuid.uuid4().hex}")
        os.replace(path, hidden)
        moved.append((path, hidden))

    try:
        yield stage
    except BaseException:
        for original, hidden in reversed(moved):
            os.replace(hidden, original)
        raise
    else:
        for _, hidden in moved:
            try:
                if hidden.is_dir():
                    shutil.rmtree(hidden)
                else:
                    hidden.unlink(missing_ok=True)
            except OSError:
                logger.exception("Could not purge staged bot file %s", hidden)


def delete_owned_bot(user_id: int, bot_id: int) -> None:
    """Delete only owned data; active execution must finish before deletion."""
    uid, bid = int(user_id), int(bot_id)
    files: set[Path] = set()
    with _staged_files() as stage:
        with transaction_scope() as conn:
            columns: dict[str, set[str]] = {}

            def cols(table):
                if table not in columns:
                    columns[table] = table_columns(conn, table)
                return columns[table]

            def rows(table, where, args=(), *, lock=False):
                if not cols(table):
                    return []
                suffix = ' FOR UPDATE' if lock and _is_mysql_conn(conn) else ''
                return [dict(row) for row in conn.execute(f"SELECT * FROM {table} WHERE {where}" + suffix, args).fetchall()]

            def remove(table, where, args=()):
                if cols(table):
                    conn.execute(f"DELETE FROM {table} WHERE {where}", args)

            def by_ids(table, column, values, *, delete=False, owner=False):
                if column not in cols(table):
                    return []
                found = []
                values = list(dict.fromkeys(values))
                for offset in range(0, len(values), 200):
                    batch = values[offset:offset + 200]
                    clause = f"{column} IN ({','.join('?' for _ in batch)})"
                    args = tuple(batch)
                    if owner and 'user_id' in cols(table):
                        clause += " AND user_id = ?"
                        args += (uid,)
                    if delete:
                        remove(table, clause, args)
                    else:
                        found.extend(rows(table, clause, args))
                return found

            lock_owned_bot(conn, uid, bid)
            bot_runs = rows('mybot_run', 'user_id = ? AND bot_id = ?', (uid, bid))
            calls = rows('expert_call', 'user_id = ? AND bot_id = ?', (uid, bid))
            tasks = rows('automation_task', 'user_id = ? AND bot_id = ?', (uid, bid), lock=True)
            # Older proposal tasks predate automation_task.bot_id.
            proposals = by_ids('automation_task', 'id', [row['proposal_id'] for row in bot_runs if row.get('proposal_id')], owner=True)
            tasks = list({row['id']: row for row in [*tasks, *proposals] if row.get('bot_id') in {None, bid}}.values())
            task_ids = [row['id'] for row in tasks]
            task_runs = by_ids('automation_run', 'task_id', task_ids)
            from .time_semantics import parse_timestamp, utc_now

            if any((lease := parse_timestamp(row.get('exec_lease_until'))) and lease > utc_now() for row in tasks):
                raise HTTPException(status_code=409, detail=_BUSY)
            if any(row.get('status') in {'running', 'queued', 'building', 'processing'} for row in [*bot_runs, *calls, *tasks, *task_runs]):
                raise HTTPException(status_code=409, detail=_BUSY)
            if 'peer_bot_id' in cols('mybot_run') and rows(
                'mybot_run', "user_id = ? AND peer_bot_id = ? AND status = 'running'", (uid, bid),
            ):
                raise HTTPException(status_code=409, detail=_BUSY)

            # Formal expert sessions may be shared with another bot; keep those.
            session_ids = []
            for sid in {str(row.get('session_id') or '') for row in calls}:
                if sid and not rows('expert_call', 'user_id = ? AND session_id = ? AND bot_id <> ?', (uid, sid, bid)):
                    session_ids.append(sid)
            sessions = by_ids('chat_session', 'session_uuid', session_ids, owner=True)
            sessions += by_ids('chat_session', 'automation_id', task_ids, owner=True)
            session_ids = list({row['session_uuid'] for row in sessions})
            jobs = by_ids('chat_job', 'session_id', session_ids, owner=True)
            docs = by_ids('knowledge_doc', 'task_id', task_ids, owner=True)
            if any(row.get('status') in {'running', 'queued', 'building', 'processing', 'pending'} for row in jobs):
                raise HTTPException(status_code=409, detail=_BUSY)
            if any(row.get('status') == 'processing' for row in docs):
                raise HTTPException(status_code=409, detail=_BUSY)

            # Uploaded/library files are account scoped. Preserve shared references.
            from .uploads import resolve_upload_path
            for item in rows('library_item', 'user_id = ? AND bot_id = ?', (uid, bid)):
                key = str(item.get('storage_key') or '')
                if item.get('source') not in {'upload', 'bot'} or not key:
                    continue
                if not rows('library_item', 'user_id = ? AND storage_key = ? AND bot_id <> ?', (uid, key, bid)):
                    path = resolve_upload_path(key, uid)
                    if path:
                        files.add(path)

            artifacts = Path(config.ARTIFACTS_ROOT) / str(uid) / 'artifacts'
            workspace = Path(config.ARTIFACTS_ROOT)
            private_root = _private_mybot_root(uid, bid)
            if private_root is not None:
                files.add(private_root)
            for run in task_runs:
                path = _inside(artifacts, workspace / str(run.get('output_path') or ''))
                if path and path.is_file():
                    files.add(path)
            for doc in docs:
                path = _inside(artifacts, artifacts / str(doc.get('rel_path') or ''))
                if path and path.is_file():
                    files.add(path)
                if cols('knowledge_edge'):
                    from .knowledge import _remove_document_contributions
                    _remove_document_contributions(conn, uid, int(doc['id']))
            by_ids('knowledge_doc', 'id', [row['id'] for row in docs], delete=True, owner=True)
            if docs and cols('knowledge_edge'):
                from .knowledge import _remove_orphan_entities
                _remove_orphan_entities(conn, uid)
            # A report can be referenced by another task/document in this account.
            removed_run_ids = {row['id'] for row in task_runs}
            for run in rows('automation_run', 'user_id = ?', (uid,)):
                if run['id'] not in removed_run_ids:
                    path = _inside(artifacts, workspace / str(run.get('output_path') or ''))
                    if path:
                        files.discard(path)
            for doc in rows('knowledge_doc', 'user_id = ?', (uid,)):
                path = _inside(artifacts, artifacts / str(doc.get('rel_path') or ''))
                if path:
                    files.discard(path)
            for task_id in task_ids:
                path = _inside(config.tasks_root(), config.tasks_root() / str(int(task_id)))
                if path:
                    files.add(path)
            from .session_store import default_store
            for sid in session_ids:
                path = default_store().session_path(sid)
                if path.exists() and not path.is_symlink():
                    files.add(path)

            run_ids = [row['id'] for row in bot_runs]
            task_run_ids = [row['id'] for row in task_runs]
            agent_rows = rows('mybot_agent', '(owner_user_id = ? AND ref_bot_id = ?) OR kind = ?', (uid, bid, f'peer_bot:{bid}')) if 'ref_bot_id' in cols('mybot_agent') else []
            by_ids('mybot_message_delivery', 'message_id', run_ids, delete=True)
            by_ids('mybot_message_delivery', 'expert_call_id', [row['id'] for row in calls], delete=True)
            by_ids('mybot_message_delivery', 'agent_id', [row['id'] for row in agent_rows], delete=True)
            by_ids('mybot_agent', 'id', [row['id'] for row in agent_rows], delete=True)
            by_ids('mybot_route_decision', 'run_id', run_ids, delete=True)
            transcripts = rows('mybot_session', 'user_id = ? AND bot_id = ?', (uid, bid))
            by_ids('mybot_session_entry', 'session_id', [row['id'] for row in transcripts], delete=True)
            by_ids('chat_message', 'session_id', [row['id'] for row in sessions], delete=True)
            by_ids('chat_share', 'session_id', session_ids, delete=True, owner=True)
            by_ids('chat_job', 'session_id', session_ids, delete=True, owner=True)
            by_ids('chat_session', 'id', [row['id'] for row in sessions], delete=True, owner=True)
            by_ids('notification_outbox', 'automation_run_id', task_run_ids, delete=True, owner=True)
            remove('mybot_page_share', 'user_id = ? AND bot_id = ?', (uid, bid))
            remove('notification_outbox', "user_id = ? AND kind IN ('mybot_im_message', 'mybot_email') AND CASE WHEN json_valid(payload) THEN json_extract(payload, '$.bot_id') END = ?", (uid, bid))
            by_ids('artifact_share', 'task_id', task_ids, delete=True, owner=True)
            hooks = by_ids('routine_webhook', 'task_id', task_ids, owner=True)
            by_ids('routine_webhook_delivery', 'hook_id', [row['hook_id'] for row in hooks], delete=True)
            for table in ('automation_confirm', 'automation_task_feedback', 'automation_task_version', 'screen_badcase', 'routine_webhook'):
                by_ids(table, 'task_id', task_ids, delete=True, owner=True)
            by_ids('strategy_evaluation', 'run_id', task_run_ids, delete=True, owner=True)
            by_ids('automation_run', 'task_id', task_ids, delete=True)
            by_ids('automation_task', 'id', task_ids, delete=True, owner=True)
            from .mybot_turn_schema import turn_tables
            for table in turn_tables():
                if {'user_id', 'bot_id'}.issubset(cols(table)):
                    remove(table, 'user_id = ? AND bot_id = ?', (uid, bid))
            for table in ('mybot_transcript_compaction', 'mybot_research_revision', 'mybot_task_approval', 'invstbot_tool_approval', 'invstbot_approval_policy', 'library_item', 'expert_call', 'mybot_memo', 'mybot_session', 'mybot_history_summary', 'mybot_history_focus', 'route_example', 'mybot_run'):
                if {'user_id', 'bot_id'}.issubset(cols(table)):
                    remove(table, 'user_id = ? AND bot_id = ?', (uid, bid))
            if 'bot_id' in cols('mybot_memo_config'):
                remove('mybot_memo_config', 'bot_id = ?', (bid,))
            if 'delivery_peer_bot_id' in cols('mybot'):
                conn.execute('UPDATE mybot SET delivery_peer_bot_id = NULL WHERE user_id = ? AND delivery_peer_bot_id = ?', (uid, bid))
            if 'peer_bot_id' in cols('mybot_run'):
                conn.execute('UPDATE mybot_run SET peer_bot_id = NULL, peer_call_id = NULL WHERE user_id = ? AND peer_bot_id = ?', (uid, bid))
            for path in sorted(files, key=lambda value: len(value.parts), reverse=True):
                stage(path)
            # Private packages and policies belong to this Bot; shared skills remain.
            if cols('skill_package'):
                for skill in rows('skill_package', 'user_id = ? AND bot_id = ?', (uid, bid)):
                    remove('skill_version', 'skill_id = ?', (skill['id'],))
                    remove('skill_audit', 'skill_id = ?', (skill['id'],))
                remove('skill_package', 'user_id = ? AND bot_id = ?', (uid, bid))
                remove('skill_bot_policy', 'user_id = ? AND bot_id = ?', (uid, bid))
                remove('skill_audit', 'user_id = ? AND bot_id = ?', (uid, bid))
            remove('mybot', 'id = ? AND user_id = ?', (bid, uid))
    from .mybot_stream import invalidate_run_stream
    for run_id in run_ids:
        invalidate_run_stream(int(run_id))
