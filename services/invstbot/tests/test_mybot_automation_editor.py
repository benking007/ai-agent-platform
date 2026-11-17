"""Bot-scoped editing, workflow dispatch and IM delivery regressions."""
import json
import unittest
import uuid
import urllib.parse
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from app import config
from app.main import app
from app.db import init_db, get_conn
from app.automation import insert_automation
from app.scheduler import dispatch_due_task
from app.mybot_wake import finalize_schedule_wake


def graph():
    return {"version": 1, "mode": "workflow", "nodes": [
        {"id": "p", "type": "prompt", "data": {"text": "分析公开资料"}, "position": {"x": 0, "y": 0}},
        {"id": "o", "type": "output", "data": {"format": "markdown"}, "position": {"x": 300, "y": 0}},
    ], "edges": [{"id": "e", "source": "p", "target": "o"}]}


class BotAutomationEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        legacy = patch.multiple(config, ALLOW_LEGACY_REGISTER=True, JWT_SECRET='mybot-editor-tests-only-secret-0123456789', KEY_ENC_KEY='mybot-editor-tests-only-encryption-key')
        legacy.start()
        cls.addClassCleanup(legacy.stop)
        init_db()
        cls.client = TestClient(app)
        cls.users = []
        for name in ("editor_alice", "editor_bob"):
            response = cls.client.post('/api/auth/register', json={"username": name + uuid.uuid4().hex[:8], "password": "pass1234"})
            assert response.status_code < 400, response.text
            row = response.json()
            cls.users.append((int(row['id']), {"Authorization": f"Bearer {row['token']}"}))

    def setUp(self):
        self.uid, self.headers = self.users[0]
        self.foreign_uid, self.foreign_headers = self.users[1]
        self.bot = self.client.post('/api/mybots', headers=self.headers, json={"name": "编辑测试"}).json()['id']
        self.task = insert_automation(self.uid, name='早报', description='原简介', task_type='W6_SCHEDULED_REPORT', schedule_type='daily', schedule_value='09:00', timezone='Asia/Shanghai', enabled=True, status='active', prompt='原提示词', bot_id=self.bot, params={"legacy": {"keep": True}})
        self.path = f'/api/mybots/{self.bot}/schedules/{self.task["id"]}/editor'

    def test_read_and_patch_preserve_bot_ownership_and_versioned_definition(self):
        fetched = self.client.get(self.path, headers=self.headers)
        self.assertEqual(fetched.status_code, 200, fetched.text)
        self.assertEqual(fetched.json()['params']['legacy'], {"keep": True})
        response = self.client.patch(self.path, headers=self.headers, json={"prompt": "新提示词", "schedule_value": "17:20", "notify_channel": "wechat"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['bot_id'], self.bot)
        self.assertEqual(response.json()['prompt'], '新提示词')
        self.assertEqual(response.json()['notify_channel'], 'wechat')
        self.assertEqual(response.json()['params']['legacy'], {"keep": True})
        versions = self.client.get(f'/api/automations/{self.task["id"]}/versions', headers=self.headers)
        self.assertEqual(versions.status_code, 200, versions.text)

    def test_wrong_bot_account_and_unowned_requests_cannot_read_or_edit(self):
        other = self.client.post('/api/mybots', headers=self.headers, json={"name": "另一个"}).json()['id']
        wrong = self.path.replace(f'/mybots/{self.bot}/', f'/mybots/{other}/')
        for path, headers in [(wrong, self.headers), (self.path, self.foreign_headers)]:
            self.assertEqual(self.client.get(path, headers=headers).status_code, 404)
            self.assertEqual(self.client.patch(path, headers=headers, json={"prompt": "越权"}).status_code, 404)
            self.assertEqual(self.client.post(path + '/run', headers=headers).status_code, 404)
        self.assertEqual(self.client.get(self.path).status_code, 401)
        self.assertEqual(self.client.patch(self.path, headers=self.headers, json={"bot_id": other}).status_code, 422)

    def test_manual_run_reuses_the_existing_runner_after_bot_ownership_check(self):
        with patch('app.automation.run_automation_now', new_callable=AsyncMock, return_value={"accepted": True}) as run:
            response = self.client.post(self.path + '/run', headers=self.headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(run.await_args.args[0], self.task['id'])
            self.assertEqual(run.await_args.args[1]['id'], self.uid)

    def test_workflow_round_trip_and_invalid_graph_roll_back(self):
        value = graph()
        response = self.client.patch(self.path, headers=self.headers, json={"task_type": "workflow", "params": {"legacy": {"keep": True}, "workflow": value}})
        self.assertEqual(response.status_code, 200, response.text)
        loaded = self.client.get(self.path, headers=self.headers).json()
        self.assertEqual(loaded['params']['workflow']['nodes'][0]['data']['text'], '分析公开资料')
        broken = {**value, "edges": [{"id": "bad", "source": "missing", "target": "o"}]}
        rejected = self.client.patch(self.path, headers=self.headers, json={"params": {"workflow": broken}})
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(self.client.get(self.path, headers=self.headers).json()['params'], loaded['params'])

    def test_terminal_task_remains_read_only(self):
        with get_conn() as conn:
            conn.execute('UPDATE automation_task SET status = ?, enabled = 0 WHERE id = ?', ('completed', self.task['id']))
        self.assertEqual(self.client.patch(self.path, headers=self.headers, json={"prompt": "修改"}).status_code, 409)

    def test_saved_workflow_dispatches_to_workflow_runner_and_honors_disabled_bot(self):
        self.client.patch(self.path, headers=self.headers, json={"task_type": "workflow", "params": {"workflow": graph()}})
        import asyncio
        item = {"id": self.task['id'], "user_id": self.uid, "bot_id": self.bot}
        with patch('app.automation_runner.run_automation_task_async', new_callable=AsyncMock, return_value={"ok": True}) as runner, patch('app.mybot_wake.wake_scheduled_bot', new_callable=AsyncMock) as wake:
            self.assertEqual(asyncio.run(dispatch_due_task(item)), {"ok": True})
            runner.assert_awaited_once_with(self.task['id'], 'schedule')
            wake.assert_not_awaited()
            with get_conn() as conn:
                conn.execute('UPDATE mybot SET enabled = 0 WHERE id = ?', (self.bot,))
            self.assertTrue(asyncio.run(dispatch_due_task(item))['skipped'])
            self.assertEqual(runner.await_count, 1)

    def test_prompt_task_keeps_bot_wake_execution(self):
        import asyncio
        with patch('app.mybot_wake.wake_scheduled_bot', new_callable=AsyncMock, return_value={"run_id": 1}) as wake:
            result = asyncio.run(dispatch_due_task({"id": self.task['id'], "user_id": self.uid, "bot_id": self.bot}))
            self.assertEqual(result['run_id'], 1)
            wake.assert_awaited_once()

    def test_successful_bot_schedule_uses_selected_im_channel_and_stable_delivery_key(self):
        with get_conn() as conn:
            conn.execute('UPDATE automation_task SET notify_channel = ? WHERE id = ?', ('wechat', self.task['id']))
            cursor = conn.execute('INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer, schedule_task_id) VALUES (?, ?, ?, ?, ?, ?)', (self.uid, self.bot, 'succeeded', '早报', '本次早报结论', self.task['id']))
            run_id = cursor.lastrowid
        with patch('app.notify.send_notification', return_value={"ok": True}) as send:
            finalize_schedule_wake(run_id, 'succeeded')
            self.assertEqual(send.call_args.kwargs['task_notify_channel'], 'wechat')
            self.assertEqual(send.call_args.kwargs['idempotency_key'], f'mybot_schedule:{run_id}')
            self.assertFalse(send.call_args.kwargs['allow_cross_channel_fallback'])
            self.assertIn('本次早报结论', send.call_args.args[2]['body'])
            send.reset_mock()
            finalize_schedule_wake(run_id, 'failed')
            send.assert_not_called()

    def test_workflow_without_notify_node_can_deliver_to_the_current_bot(self):
        from app.automation_runner import _notify_run_result

        task = {**self.task, "user_id": self.uid, "bot_id": self.bot, "notify_channel": "mybot"}
        with patch('app.automation_runner._read_output_content', return_value='本周报告'), patch('app.automation_runner._summarize_for_push', return_value='本周摘要'), patch('app.mybot_workflow_notify.deliver_mybot_workflow_summary', return_value={"ok": True}) as deliver, patch('app.notify.send_notification') as external:
            _notify_run_result(task, 'success', 901, 'report.md', 'report.md', None)
            self.assertEqual(deliver.call_args.kwargs['bot_id'], self.bot)
            self.assertEqual(deliver.call_args.kwargs['task_id'], self.task['id'])
            self.assertIn('本周摘要', deliver.call_args.kwargs['body'])
            external.assert_not_called()

    def test_feishu_oauth_completion_stays_out_of_myfund_and_surface_cannot_be_tampered(self):
        from app.notify import parse_feishu_oauth_state

        created = self.client.post('/api/channels', headers=self.headers, json={"platform": "feishu", "config": {"mode": "app_oauth", "appId": "cli_editor_test", "appSecret": "editor-test-secret"}})
        self.assertEqual(created.status_code, 201, created.text)
        channel_id = created.json()['id']
        with patch('app.notify.render_qr_data_url', return_value='data:image/png;base64,dGVzdA=='):
            response = self.client.post(f'/api/channels/{channel_id}/bind-start?surface=mybot', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn('editor-test-secret', response.text)
        state = urllib.parse.parse_qs(urllib.parse.urlparse(response.json()['authorize_url']).query)['state'][0]
        self.assertIn('.mybot.', state)
        self.assertEqual(parse_feishu_oauth_state(state), channel_id)
        self.assertIsNone(parse_feishu_oauth_state(state.replace('.mybot.', '.')))
        with patch('app.notify.exchange_feishu_user_token', return_value={"open_id": "editor-test-recipient", "name": "测试接收人"}):
            complete = self.client.get('/api/channels/feishu/callback', params={"state": state, "code": "demo-auth-code"}, follow_redirects=False)
        self.assertEqual(complete.status_code, 200, complete.text)
        self.assertIn('Return to InvstBot', complete.text)
        self.assertNotIn('location', complete.headers)
        self.assertEqual(self.client.get(f'/api/channels/{channel_id}/bind-status', headers=self.headers).json()['status'], 'bound')
        rejected = self.client.get('/api/channels/feishu/callback', params={"state": state.replace('.mybot.', '.'), "code": "demo-auth-code"})
        self.assertEqual(rejected.status_code, 403)
