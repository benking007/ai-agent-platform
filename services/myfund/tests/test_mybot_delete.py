"""Bot deletion is owner scoped, complete, and rolls back on failure."""
import os
import json
import sqlite3
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

from fastapi import FastAPI, Header
from fastapi.testclient import TestClient

from app import config
from app.auth import get_current_user
from app.db import get_conn, init_db, table_columns
from app.mybot import router
from app.uploads import resolve_upload_path, save_bytes


class MybotDeleteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.settings = patch.multiple(
            config, DB_ENGINE='sqlite', DB_PATH=str(self.root / 'test.db'),
            UPLOAD_DIR=str(self.root / 'uploads'), ARTIFACTS_ROOT=self.root / 'workspaces',
        )
        self.settings.start()
        self.env = patch.dict(os.environ, {
            'MYFUND_TASKS_ROOT': str(self.root / 'tasks'),
            'MYFUND_SESSIONS_DIR': str(self.root / 'sessions'),
        })
        self.env.start()
        init_db()
        with get_conn() as conn:
            for uid in (1, 2):
                conn.execute('INSERT INTO user (id, username, password_hash) VALUES (?, ?, ?)', (uid, f'user{uid}', 'unused'))
        app = FastAPI()
        app.include_router(router)

        def user(x_user: int = Header(default=1)):
            return {'id': x_user}

        app.dependency_overrides[get_current_user] = user
        self.client = TestClient(app)
        self.bot = self.create_bot('delete me')
        self.kept = self.create_bot('keep me')

    def tearDown(self):
        self.client.close()
        self.env.stop()
        self.settings.stop()
        self.temp.cleanup()

    def create_bot(self, name):
        response = self.client.post('/api/mybots', json={'name': name})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()['id']

    def insert(self, table, **values):
        with get_conn() as conn:
            result = conn.execute(
                f"INSERT INTO {table} ({','.join(values)}) VALUES ({','.join('?' for _ in values)})",
                tuple(values.values()),
            )
            return int(result.lastrowid)

    def upload(self, bot_id, text=b'private bot file'):
        from app.mybot_library import record_upload
        saved = save_bytes(text, 'notes.txt', 'text/plain', 1)
        with get_conn() as conn:
            record_upload(conn, 1, bot_id, saved)
        return saved, resolve_upload_path(saved['id'], 1)

    def count(self, table, where='1=1', params=()):
        with get_conn() as conn:
            return conn.execute(f'SELECT COUNT(*) AS n FROM {table} WHERE {where}', params).fetchone()['n']

    def delete(self, **kwargs):
        return self.client.delete(f'/api/mybots/{self.bot}', **kwargs)

    def checkpoint(self, *, bot_id=None, user_id=1, run_id=1, scope='run'):
        return self.insert('mybot_transcript_compaction', user_id=user_id,
            bot_id=self.bot if bot_id is None else bot_id, run_id=run_id, scope=scope,
            source_digest=uuid.uuid4().hex * 2, summary='private transcript summary',
            tokens_before=250000, reason='mid_turn', source_json='{"source":"private protocol"}')

    def workspace_file(self, *, bot_id=None, user_id=1, run_id=1):
        path = (self.root / 'workspaces' / str(user_id) / 'mybot'
                / str(self.bot if bot_id is None else bot_id) / str(run_id) / 'derived' / 'tool_outputs' / 'full.txt')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('private complete tool output')
        return path

    def test_startup_installs_checkpoint_schema_idempotently(self):
        self.checkpoint()
        with patch.object(config, 'MYBOT_CTX_COMPACT', False):
            init_db()
        with get_conn() as conn:
            self.assertTrue({'user_id', 'bot_id', 'run_id', 'scope', 'source_json'}.issubset(
                table_columns(conn, 'mybot_transcript_compaction')))
        self.assertEqual(self.count('mybot_transcript_compaction'), 1)

    def test_private_transcript_records_and_bot_workspace_are_owner_scoped(self):
        foreign = self.client.post('/api/mybots', json={'name': 'other account'}, headers={'x-user': '2'}).json()['id']
        self.checkpoint(scope='session')
        self.checkpoint(run_id=2)
        self.checkpoint(bot_id=self.kept)
        self.checkpoint(bot_id=foreign, user_id=2)
        private = self.workspace_file()
        kept = self.workspace_file(bot_id=self.kept)
        other_account = self.workspace_file(bot_id=foreign, user_id=2)
        private_root = self.root / 'workspaces' / '1' / 'mybot' / str(self.bot)
        self.assertEqual(self.delete().status_code, 204)
        self.assertEqual(self.count('mybot_transcript_compaction', 'user_id=1 AND bot_id=?', (self.bot,)), 0)
        self.assertEqual(self.count('mybot_transcript_compaction'), 2)
        self.assertFalse(private.exists())
        self.assertFalse(private_root.exists())
        self.assertTrue(kept.exists())
        self.assertTrue(other_account.exists())

    def test_private_transcript_and_workspace_rollback_with_bot_deletion(self):
        self.checkpoint()
        private = self.workspace_file()
        with get_conn() as conn:
            conn.execute("CREATE TRIGGER reject_delete BEFORE DELETE ON mybot BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.delete()
        self.assertEqual(self.count('mybot_transcript_compaction'), 1)
        self.assertTrue(private.exists())
        self.assertEqual(list(private.parents[4].glob('.mybot-delete-*')), [])

    def test_private_workspace_cleanup_never_follows_bot_symlink(self):
        kept = self.workspace_file(bot_id=self.kept)
        private_root = self.root / 'workspaces' / '1' / 'mybot' / str(self.bot)
        private_root.symlink_to(kept.parents[3], target_is_directory=True)
        self.assertEqual(self.delete().status_code, 204)
        self.assertTrue(kept.exists())
        self.assertTrue(private_root.is_symlink())

    def test_private_workspace_cleanup_never_follows_owner_symlink(self):
        foreign = self.workspace_file(user_id=2)
        owner_root = self.root / 'workspaces' / '1'
        owner_root.symlink_to(self.root / 'workspaces' / '2', target_is_directory=True)
        self.assertEqual(self.delete().status_code, 204)
        self.assertTrue(foreign.exists())
        self.assertTrue(owner_root.is_symlink())

    def test_late_compaction_or_tool_bypass_cannot_recreate_deleted_private_data(self):
        from app.mybot_tool_results import prepare_mybot_tool_result
        from app.mybot_transcript_store import append_run_compaction
        self.checkpoint()
        private = self.workspace_file()
        self.assertEqual(self.delete().status_code, 204)
        context = {'user_id': 1, 'bot_id': self.bot, 'run_id': 1, 'surface': 'mybot_local'}
        self.assertIsNone(append_run_compaction(context, {'summary': 'late summary', 'source': []}))
        raw = 'complete result ' * 500
        self.assertEqual(prepare_mybot_tool_result(raw, name='web_fetch', context=context), raw)
        self.assertFalse(private.parents[3].exists())
        self.assertEqual(self.count('mybot_transcript_compaction'), 0)

    def test_deletes_associated_data_and_files_but_keeps_other_bot_and_account(self):
        run = self.insert('mybot_run', user_id=1, bot_id=self.bot, status='succeeded', user_message='private question')
        kept_run = self.insert('mybot_run', user_id=1, bot_id=self.kept, status='succeeded', user_message='keep question', peer_bot_id=self.bot)
        self.insert('mybot_memo', user_id=1, bot_id=self.bot, what='private memo', source='agent', created_at='2026-10-30', updated_at='2026-10-30')
        self.insert('mybot_history_summary', user_id=1, bot_id=self.bot, summary_text='private summary')
        session = self.insert('mybot_session', user_id=1, bot_id=self.bot)
        self.insert('mybot_session_entry', session_id=session, run_id=run, role='user', content='private transcript')
        task = self.insert('automation_task', user_id=1, bot_id=self.bot, name='schedule', task_type='W3_CONDITION', schedule_type='daily', schedule_value='09:00', status='active')
        artifact = self.root / 'workspaces' / '1' / 'artifacts' / 'report.md'
        artifact.parent.mkdir(parents=True)
        artifact.write_text('private report')
        task_run = self.insert('automation_run', task_id=task, user_id=1, status='success', output_path='1/artifacts/report.md')
        task_path = self.root / 'tasks' / str(task)
        task_path.mkdir(parents=True)
        (task_path / 'task.json').write_text('{}')
        self.insert('artifact_share', token='a' * 32, user_id=1, task_id=task, run_id=task_run, rel_path='report.md')
        self.insert('notification_outbox', user_id=1, kind='automation', payload='private report', idempotency_key='delete-test', automation_run_id=task_run)
        self.insert('notification_outbox', user_id=1, kind='mybot_email', payload=json.dumps({'bot_id': self.bot, 'body': 'private email'}), idempotency_key='delete-bot-email', status='sent')
        self.insert('notification_outbox', user_id=1, kind='mybot_im_message', payload=json.dumps({'bot_id': self.kept, 'body': 'kept IM'}), idempotency_key='keep-bot-im', status='sent')
        self.insert('notification_outbox', user_id=2, kind='mybot_email', payload=json.dumps({'bot_id': self.bot, 'body': 'other account'}), idempotency_key='other-account-email', status='sent')
        sid = str(uuid.uuid4())
        chat = self.insert('chat_session', user_id=1, session_uuid=sid, message='private expert question')
        self.insert('expert_call', id='call_delete', user_id=1, bot_id=self.bot, session_id=sid, idempotency_key='delete-call', request_hash='b' * 64, status='succeeded')
        self.insert('chat_message', session_id=chat, role='assistant', content='private expert answer')
        self.insert('chat_share', token='share-deleted', user_id=1, session_id=sid, message_ids='[]')
        from app.session_store import default_store
        default_store().append_message(sid, 'user', 'private file transcript', user_id=1)
        session_file = default_store().session_path(sid)
        _, private_file = self.upload(self.bot)
        _, kept_file = self.upload(self.kept)
        with get_conn() as conn:
            conn.execute('UPDATE mybot SET delivery_peer_bot_id = ? WHERE id = ?', (self.bot, self.kept))

        response = self.delete()
        self.assertEqual(response.status_code, 204, response.text)
        for table in ('mybot_run', 'mybot_memo', 'mybot_history_summary', 'mybot_session', 'library_item', 'expert_call', 'automation_task'):
            self.assertEqual(self.count(table, 'bot_id = ?', (self.bot,)), 0, table)
        for table in ('mybot_session_entry', 'chat_message', 'chat_share', 'chat_session', 'artifact_share'):
            self.assertEqual(self.count(table), 0, table)
        self.assertEqual(self.count('notification_outbox'), 2)
        self.assertEqual(self.count('notification_outbox', 'idempotency_key = ?', ('delete-bot-email',)), 0)
        self.assertEqual(self.count('notification_outbox', 'idempotency_key = ?', ('keep-bot-im',)), 1)
        self.assertEqual(self.count('notification_outbox', 'idempotency_key = ?', ('other-account-email',)), 1)
        self.assertEqual(self.count('automation_run', 'task_id = ?', (task,)), 0)
        self.assertFalse(private_file.exists())
        self.assertFalse(artifact.exists())
        self.assertFalse(task_path.exists())
        self.assertFalse(session_file.exists())
        self.assertTrue(kept_file.exists())
        self.assertEqual(self.count('mybot', 'id = ?', (self.kept,)), 1)
        self.assertEqual(self.count('mybot_run', 'id = ?', (kept_run,)), 1)
        self.assertEqual(self.count('user'), 2)
        with get_conn() as conn:
            self.assertIsNone(conn.execute('SELECT delivery_peer_bot_id FROM mybot WHERE id = ?', (self.kept,)).fetchone()[0])

    def test_foreign_owner_and_missing_bot_return_404_without_deleting_anything(self):
        _, file = self.upload(self.bot)
        self.assertEqual(self.delete(headers={'x-user': '2'}).status_code, 404)
        self.assertTrue(file.exists())
        self.assertEqual(self.count('mybot'), 2)
        self.assertEqual(self.client.delete('/api/mybots/999999').status_code, 404)

    def test_running_work_blocks_deletion_without_partial_cleanup(self):
        self.insert('mybot_run', user_id=1, bot_id=self.bot, status='running', user_message='still running')
        _, file = self.upload(self.bot)
        response = self.delete()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertTrue(file.exists())
        self.assertEqual(self.count('mybot'), 2)
        self.assertEqual(self.count('library_item'), 1)

    def test_transaction_failure_restores_records_and_staged_files(self):
        _, file = self.upload(self.bot)
        with get_conn() as conn:
            conn.execute("CREATE TRIGGER reject_delete BEFORE DELETE ON mybot BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.delete()
        self.assertTrue(file.exists())
        self.assertEqual(self.count('mybot'), 2)
        self.assertEqual(self.count('library_item'), 1)
        self.assertEqual(list(file.parent.glob('.mybot-delete-*')), [])

    def test_shared_files_and_sessions_are_preserved_for_other_bot(self):
        from app.mybot_library import record_upload
        saved, file = self.upload(self.bot)
        with get_conn() as conn:
            record_upload(conn, 1, self.kept, saved)
        sid = str(uuid.uuid4())
        self.insert('chat_session', user_id=1, session_uuid=sid, message='shared')
        for bid in (self.bot, self.kept):
            self.insert('expert_call', id=f'call_{bid}', user_id=1, bot_id=bid, session_id=sid, idempotency_key=f'key_{bid}', request_hash='c' * 64, status='succeeded')
        self.assertEqual(self.delete().status_code, 204)
        self.assertTrue(file.exists())
        self.assertEqual(self.count('chat_session'), 1)
        self.assertEqual(self.count('expert_call'), 1)

    def test_stored_paths_cannot_delete_outside_the_owner_directory(self):
        outside = self.root / 'someone-elses-data.txt'
        outside.write_text('keep')
        task = self.insert('automation_task', user_id=1, bot_id=self.bot, name='task', task_type='W3_CONDITION', schedule_type='daily', schedule_value='09:00')
        self.insert('automation_run', task_id=task, user_id=1, status='success', output_path=str(outside))
        self.assertEqual(self.delete().status_code, 204)
        self.assertTrue(outside.exists())

    def test_shared_artifact_is_preserved_for_another_bots_task(self):
        artifact = self.root / 'workspaces' / '1' / 'artifacts' / 'shared.md'
        artifact.parent.mkdir(parents=True)
        artifact.write_text('shared report')
        for bid in (self.bot, self.kept):
            task = self.insert('automation_task', user_id=1, bot_id=bid, name='task', task_type='W3_CONDITION', schedule_type='daily', schedule_value='09:00')
            self.insert('automation_run', task_id=task, user_id=1, status='success', output_path='1/artifacts/shared.md')
        self.assertEqual(self.delete().status_code, 204)
        self.assertTrue(artifact.exists())
        self.assertEqual(self.count('automation_run'), 1)

    def test_late_background_writes_cannot_recreate_deleted_bot_data(self):
        from fastapi import HTTPException
        from app.mybot_memo import create_memo
        from app.mybot_session import open_primary_session, record_succeeded_user_turn
        from app.mybot_history import save_session_focus, save_session_summary
        from app.automation import insert_automation
        self.assertEqual(self.delete().status_code, 204)
        with self.assertRaises(HTTPException):
            create_memo(user_id=1, bot_id=self.bot, what='late memo')
        with self.assertRaises(HTTPException):
            open_primary_session(user_id=1, bot_id=self.bot)
        with self.assertRaises(HTTPException):
            insert_automation(1, name='late proposal', description='', task_type='W3_CONDITION', schedule_type='daily', schedule_value='09:00', bot_id=self.bot)
        self.assertFalse(record_succeeded_user_turn(user_id=1, bot_id=self.bot, run_id=99, user_text='late question', answer='late answer'))
        save_session_summary(user_id=1, bot_id=self.bot, summary_text='late summary', covered_run_id=99)
        save_session_focus(user_id=1, bot_id=self.bot, items=())
        for table in ('automation_task', 'mybot_memo', 'mybot_session', 'mybot_history_summary', 'mybot_history_focus'):
            self.assertEqual(self.count(table, 'bot_id = ?', (self.bot,)), 0, table)


if __name__ == '__main__':
    unittest.main()
