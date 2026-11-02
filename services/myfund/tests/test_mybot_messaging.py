"""Agent-visible account channels, real outbox semantics and fixed-sender mail.

Provider transports are mocked throughout; these tests never send IM or email.
"""
import asyncio
import json
import threading
import unittest
import uuid
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.error import HTTPError

from app import config, agent_tools  # noqa: F401 - tool registrations
from app.agent_tool_registry import TOOL_REGISTRY, bind_tool_context_args, invoke_tool
from app.automation import insert_automation
from app.db import get_conn, init_db
from app.mybot_local import bot_chat_tool_allowlist
from app.mybot_messaging import MAIL_ADDRESS, messaging_runtime_hint
from app.mybot_wake import finalize_schedule_wake
from app.notify import SendResult, _dump_channel_config
from app.tests import patch_mybot_local_billing


class MessagingTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        patcher = patch.multiple(config, KEY_ENC_KEY='mybot-messaging-test-key', MAIL_PROVIDER='resend', RESEND_API_KEY='test-provider-secret', CF_EMAIL_API_TOKEN=None, CF_ACCOUNT_ID=None)
        patcher.start()
        cls.addClassCleanup(patcher.stop)
        init_db()

    def setUp(self):
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user (username, password_hash) VALUES (?, 'unused')", ('message_' + uuid.uuid4().hex,)).lastrowid)
            self.foreign_uid = int(conn.execute("INSERT INTO user (username, password_hash) VALUES (?, 'unused')", ('other_' + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot (user_id, name, enabled) VALUES (?, '发送助手', 1)", (self.uid,)).lastrowid)
        self.rid = self.run_record()
        self.context = {'user_id': self.uid, 'bot_id': self.bid, 'run_id': self.rid, 'surface': 'mybot_local', 'turn_origin': 'message'}
        self.mail = {'to': 'recipient@example.com', 'subject': '本周摘要', 'body': '仅用于本地回归的正文'}

    def run_record(self, *, origin='message', task_id=None):
        with get_conn() as conn:
            return int(conn.execute("INSERT INTO mybot_run (user_id, bot_id, status, user_message, origin, schedule_task_id) VALUES (?, ?, 'running', '明确的发送指令', ?, ?)", (self.uid, self.bid, origin, task_id)).lastrowid)

    def channel(self, platform='feishu', *, uid=None, enabled=True):
        configuration = {'mode': 'webhook', 'webhookUrl': 'https://open.feishu.cn/open-apis/bot/v2/hook/test-only', 'secret': 'channel-private-secret'}
        with get_conn() as conn:
            return int(conn.execute("INSERT INTO notification_channel (user_id, platform, enabled, config) VALUES (?, ?, ?, ?)", (uid or self.uid, platform, int(enabled), _dump_channel_config(configuration))).lastrowid)

    async def call(self, name, arguments=None, **context):
        return json.loads(await invoke_tool(name, arguments or {}, context={**self.context, **context}))

    def test_catalogue_and_write_tools_are_exposed_with_safe_schemas(self):
        for name in ('list_delivery_channels', 'send_im_message', 'send_email'):
            self.assertIn(name, bot_chat_tool_allowlist(allow_task_writes=True))
            self.assertIn(name, bot_chat_tool_allowlist(allow_task_writes=False))
        for name in ('send_im_message', 'send_email'):
            spec = TOOL_REGISTRY[name]
            self.assertEqual(spec.access, 'write')
            self.assertTrue(spec.external)
            parameters = spec.schema['parameters']
            self.assertFalse(parameters['additionalProperties'])
            for forbidden in ('user_id', 'bot_id', 'from', 'token', 'webhook'):
                self.assertNotIn(forbidden, parameters['properties'])
        self.assertIn(MAIL_ADDRESS, TOOL_REGISTRY['send_email'].description)

    async def test_bot_receives_delivery_capabilities_even_with_a_previously_saved_template(self):
        from app.agent_types import AgentResult
        from app.mybot_local import execute_local_turn
        from app.mybot_route import classify_mybot_intent

        runtime = AsyncMock(return_value=AgentResult(answer='本地演示回执'))
        with patch('app.agent_runtime.run_agent', runtime), patch_mybot_local_billing(), patch('app.mybot_local._mybot_local_system_base', return_value='旧版用户保存的系统模板'), patch('app.mybot_local.resolve_named_symbols', new=AsyncMock(return_value=([], 'a'))):
            await execute_local_turn(classify_mybot_intent('请发一封邮件'), user_id=self.uid, bot_id=self.bid, run_id=self.rid, text='把摘要发给 recipient@example.com', bot_name='发送助手')
        sent = runtime.await_args.kwargs
        self.assertIn('旧版用户保存的系统模板', sent['system_extra'])
        for tool in ('list_delivery_channels', 'send_im_message', 'send_email'):
            self.assertIn(tool, sent['system_extra'])
            self.assertIn(tool, sent['tools_allowlist'])
        self.assertIn(MAIL_ADDRESS, sent['system_extra'])
        self.assertEqual(sent['context']['run_id'], self.rid)

    async def test_account_catalogue_never_returns_channel_credentials_or_other_accounts(self):
        channel_id = self.channel()
        self.channel('dingtalk', uid=self.foreign_uid)
        result = await self.call('list_delivery_channels')
        self.assertEqual(result['scope'], 'user')
        self.assertEqual([item['id'] for item in result['channels']], [channel_id])
        self.assertTrue(result['channels'][0]['available'])
        self.assertEqual(result['email']['from'], MAIL_ADDRESS)
        self.assertNotIn('private-secret', json.dumps(result))
        self.assertNotIn('webhookUrl', json.dumps(result))
        hint = messaging_runtime_hint(self.uid)
        self.assertIn('send_im_message', hint)
        self.assertIn('send_email', hint)
        self.assertIn(MAIL_ADDRESS, hint)
        self.assertIn('未来时间', hint)

    async def test_context_cannot_be_spoofed_to_send_as_another_account(self):
        arguments = {**self.mail, '_user_id': 9999, '_bot_id': 9999, '_surface': 'mybot_local', '_run_id': 9999}
        bound = bind_tool_context_args('send_email', arguments, self.context)
        self.assertEqual(bound['_user_id'], self.uid)
        self.assertEqual(bound['_run_id'], self.rid)
        with patch('app.auth._post_mail_json', return_value=(201, b'{"id":"accepted"}')) as transport:
            self.assertEqual((await self.call('send_email', arguments))['status'], 'sent')
            self.assertEqual((await self.call('send_email', self.mail, user_id=self.uid + 1000))['code'], 'context_denied')
            self.assertEqual((await self.call('send_email', self.mail, surface='automation'))['code'], 'context_denied')
            self.assertEqual((await self.call('send_email', self.mail, run_id=999999))['code'], 'context_denied')
            self.assertEqual(transport.call_count, 1)

    async def test_im_sends_only_to_the_owned_selected_connection_and_deduplicates(self):
        cid = self.channel()
        adapter = MagicMock()
        adapter.send.return_value = SendResult(ok=True)
        with patch('app.notify.ADAPTER_REGISTRY', {'feishu': adapter}):
            first = await self.call('send_im_message', {'channel': 'feishu', 'channel_id': cid, 'message': '测试正文'})
            second = await self.call('send_im_message', {'channel': 'feishu', 'channel_id': cid, 'message': '测试正文'})
        self.assertEqual(first['status'], 'sent')
        self.assertTrue(second['duplicate'])
        self.assertEqual(adapter.send.call_count, 1)
        self.assertEqual(adapter.send.call_args.args[0].user_id, self.uid)
        self.assertEqual(adapter.send.call_args.args[2].body, '测试正文')

    async def test_disabled_or_foreign_im_channel_never_falls_back(self):
        foreign = self.channel(uid=self.foreign_uid)
        disabled = self.channel(enabled=False)
        with patch('app.notify.send_notification') as send:
            for cid in (foreign, disabled):
                response = await self.call('send_im_message', {'channel': 'feishu', 'channel_id': cid, 'message': '测试'})
                self.assertEqual(response['status'], 'not_sent')
            send.assert_not_called()

    async def test_im_retry_receipt_does_not_claim_it_was_sent_or_use_another_platform(self):
        self.channel()
        adapter = MagicMock()
        adapter.send.return_value = SendResult(ok=False, error='temporary provider failure')
        other = MagicMock()
        with patch('app.notify.ADAPTER_REGISTRY', {'feishu': adapter, 'email': other}):
            result = await self.call('send_im_message', {'channel': 'feishu', 'message': '测试'})
            self.assertEqual(result['status'], 'queued')
            self.assertFalse(result['ok'])
            self.assertNotIn('temporary provider failure', json.dumps(result))
            other.send.assert_not_called()

    async def test_email_uses_platform_identity_and_is_idempotent_per_run(self):
        with patch('app.auth._post_mail_json', return_value=(201, b'{"id":"accepted"}')) as transport:
            first = await self.call('send_email', {**self.mail, 'from': 'spoof@example.net'})
            again = await self.call('send_email', self.mail)
            self.assertEqual(first['status'], 'sent')
            self.assertTrue(again['duplicate'])
            self.assertEqual(transport.call_count, 1)
            self.assertEqual(transport.call_args.args[2]['from'], f'InvstBot <{MAIL_ADDRESS}>')
            self.assertEqual(transport.call_args.args[2]['to'], 'recipient@example.com')
            self.assertNotIn('provider-secret', json.dumps(first))
            next_run = self.run_record()
            self.assertEqual((await self.call('send_email', self.mail, run_id=next_run))['status'], 'sent')
            self.assertEqual(transport.call_count, 2)

    async def test_cloudflare_email_uses_the_same_fixed_sender(self):
        with patch.multiple(config, MAIL_PROVIDER='cloudflare', CF_EMAIL_API_TOKEN='test-cf-secret', CF_ACCOUNT_ID='test-account'), patch('app.auth._post_mail_json', return_value=(200, b'{"success":true}')) as transport:
            result = await self.call('send_email', self.mail)
        self.assertEqual(result['status'], 'sent')
        self.assertIn('/test-account/', transport.call_args.args[0])
        self.assertEqual(transport.call_args.args[2]['from'], f'InvstBot <{MAIL_ADDRESS}>')

    async def test_email_timeout_has_unknown_outcome_and_is_not_retried_or_cross_sent(self):
        with patch('app.auth._post_mail_json', side_effect=TimeoutError('provider-private-secret')) as transport:
            first = await self.call('send_email', self.mail)
            again = await self.call('send_email', self.mail)
        self.assertEqual(first['status'], 'outcome_unknown')
        self.assertFalse(first['ok'])
        self.assertTrue(again['duplicate'])
        self.assertEqual(transport.call_count, 1)
        self.assertNotIn('provider-private-secret', json.dumps(first))

    async def test_provider_rejection_is_a_failure_without_leaking_error_body(self):
        with patch('app.auth._post_mail_json', side_effect=HTTPError('https://mail.example', 403, 'private provider detail', {}, None)):
            result = await self.call('send_email', self.mail)
        self.assertEqual(result['status'], 'failed')
        self.assertNotIn('private provider detail', json.dumps(result))

    async def test_no_email_service_and_invalid_input_cannot_send(self):
        with patch.multiple(config, RESEND_API_KEY=None), patch('app.auth._post_mail_json') as transport:
            result = await self.call('send_email', self.mail)
            self.assertEqual(result['code'], 'email_not_configured')
            transport.assert_not_called()
        with patch('app.auth._post_mail_json') as transport:
            for changes in ({'to': 'a@example.com\r\nBcc:x@example.net'}, {'to': 'a@example.com,b@example.com'}, {'subject': '标题\r\n隐藏头'}, {'body': ''}):
                self.assertEqual((await self.call('send_email', {**self.mail, **changes}))['status'], 'not_sent')
            transport.assert_not_called()

    async def test_concurrent_identical_email_calls_claim_only_one_delivery(self):
        entered, release = threading.Event(), threading.Event()
        def transport(*_args):
            entered.set()
            release.wait(5)
            return 201, b'{"id":"accepted"}'
        with patch('app.auth._post_mail_json', side_effect=transport) as send:
            first = asyncio.create_task(self.call('send_email', self.mail))
            await asyncio.to_thread(entered.wait, 2)
            try:
                other = await self.call('send_email', self.mail)
                self.assertEqual(other['status'], 'outcome_unknown')
                self.assertTrue(other['duplicate'])
            finally:
                release.set()
            self.assertEqual((await first)['status'], 'sent')
        self.assertEqual(send.call_count, 1)

    async def test_peer_and_unlinked_wake_cannot_send_but_owned_schedule_can(self):
        task = insert_automation(self.uid, name='邮件任务', description='', task_type='CUSTOM', prompt='发邮件到 recipient@example.com', bot_id=self.bid, schedule_type='daily', schedule_value='09:00', enabled=True, status='active')
        with patch('app.auth._post_mail_json', return_value=(201, b'{"id":"accepted"}')) as transport:
            for origin in ('peer', 'workflow_notify', 'wake', 'system_retry'):
                rid = self.run_record(origin=origin)
                self.assertEqual((await self.call('send_email', self.mail, run_id=rid))['code'], 'context_denied')
            scheduled = self.run_record(origin='schedule', task_id=task['id'])
            self.assertEqual((await self.call('send_email', self.mail, run_id=scheduled))['status'], 'sent')
            self.assertEqual(transport.call_count, 1)

    async def test_task_finalization_does_not_send_the_same_email_again_over_smtp(self):
        task = insert_automation(self.uid, name='邮件任务', description='', task_type='CUSTOM', prompt='发邮件', bot_id=self.bid, schedule_type='daily', schedule_value='09:00', enabled=True, status='active', notify_channel='email')
        rid = self.run_record(origin='schedule', task_id=task['id'])
        with patch('app.auth._post_mail_json', return_value=(201, b'{"id":"accepted"}')):
            self.assertEqual((await self.call('send_email', self.mail, run_id=rid))['status'], 'sent')
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET status = 'succeeded', answer = '已受理邮件' WHERE id = ?", (rid,))
        with patch('app.notify.send_notification') as automatic:
            finalize_schedule_wake(rid, 'succeeded')
            automatic.assert_not_called()

    async def test_queued_im_suppresses_only_the_same_tasks_notification_channel(self):
        self.channel()
        task = insert_automation(self.uid, name='IM任务', description='', task_type='CUSTOM', prompt='发飞书', bot_id=self.bid, schedule_type='daily', schedule_value='09:00', enabled=True, status='active', notify_channel='feishu')
        rid = self.run_record(origin='schedule', task_id=task['id'])
        adapter = MagicMock()
        adapter.send.return_value = SendResult(ok=False, error='temporary failure')
        with patch('app.notify.ADAPTER_REGISTRY', {'feishu': adapter}):
            self.assertEqual((await self.call('send_im_message', {'channel': 'feishu', 'message': '测试'}, run_id=rid))['status'], 'queued')
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET status = 'succeeded', answer = '已排队' WHERE id = ?", (rid,))
        with patch('app.notify.send_notification') as automatic:
            finalize_schedule_wake(rid, 'succeeded')
            automatic.assert_not_called()
            with get_conn() as conn:
                conn.execute("UPDATE automation_task SET notify_channel = 'dingtalk' WHERE id = ?", (task['id'],))
            finalize_schedule_wake(rid, 'succeeded')
            self.assertEqual(automatic.call_args.kwargs['task_notify_channel'], 'dingtalk')
