"""通知 webhook / SMTP 目标只允许公网；内网部署可用环境变量显式放行。"""

from __future__ import annotations

import ipaddress
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
_prev_db = os.environ.get("DB_PATH")
os.environ["DB_PATH"] = _db_path
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db


from fastapi.testclient import TestClient

from app.agent_tools_web import _ip_blocked, public_host_error
from app.db import get_conn, init_db
from app.main import app
from app.notify import (
    Channel,
    DingtalkWebhookAdapter,
    EmailAdapter,
    FeishuWebhookAdapter,
    Message,
    smtp_target_error,
    webhook_target_error,
)


def _addrinfo(*addrs):
    def fake(host, port, *args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, port or 0))
            for addr in addrs
        ]

    return fake


class IpBlockedTests(unittest.TestCase):
    def test_non_global_ranges_blocked(self):
        for text in (
            "127.0.0.1",
            "10.0.0.5",
            "172.16.3.4",
            "192.168.1.1",
            "169.254.169.254",
            "100.64.0.1",
            "100.100.100.200",
            "192.0.0.8",
            "198.18.0.1",
            "0.0.0.0",
            "::1",
            "fc00::1",
            "fe80::1",
            "::ffff:127.0.0.1",
            "::ffff:100.64.1.1",
            "64:ff9b::7f00:1",
        ):
            with self.subTest(ip=text):
                self.assertTrue(_ip_blocked(ipaddress.ip_address(text)))

    def test_public_addresses_pass(self):
        for text in ("8.8.8.8", "1.1.1.1", "2001:4860:4860::8888", "::ffff:8.8.8.8"):
            with self.subTest(ip=text):
                self.assertFalse(_ip_blocked(ipaddress.ip_address(text)))

    def test_public_host_error_resolves_names(self):
        self.assertEqual(public_host_error("localhost"), "禁止访问内网地址")
        self.assertEqual(public_host_error("[::1]"), "禁止访问内网地址")
        self.assertIsNone(public_host_error("8.8.8.8"))
        with patch("app.agent_tools_web.socket.getaddrinfo", _addrinfo("10.0.0.9")):
            self.assertEqual(public_host_error("hook.example"), "禁止访问内网地址")
        with patch(
            "app.agent_tools_web.socket.getaddrinfo", _addrinfo("8.8.8.8", "10.0.0.9")
        ):
            self.assertEqual(public_host_error("hook.example"), "禁止访问内网地址")
        with patch(
            "app.agent_tools_web.socket.getaddrinfo", _addrinfo("93.184.216.34")
        ):
            self.assertIsNone(public_host_error("hook.example"))
        with patch(
            "app.agent_tools_web.socket.getaddrinfo", side_effect=socket.gaierror
        ):
            self.assertEqual(public_host_error("nx.example"), "无法解析主机")


class NotifyTargetPolicyTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("MYFUND_NOTIFY_ALLOW_PRIVATE_TARGETS", None)

    def test_webhook_rejects_internal_and_non_http(self):
        for url in (
            "http://127.0.0.1:8000/api/v1/cron/tasks/5/run",
            "http://169.254.169.254/latest/meta-data/",
            "http://100.100.100.200/latest/meta-data/",
            "http://[::ffff:127.0.0.1]:8000/x",
            "http://localhost/hook",
            "ftp://8.8.8.8/hook",
            "file:///etc/passwd",
            "http://user:pw@8.8.8.8/hook",
            "",
        ):
            with self.subTest(url=url):
                self.assertIsNotNone(webhook_target_error(url))

    def test_webhook_allows_public_and_unresolvable(self):
        self.assertIsNone(webhook_target_error("https://8.8.8.8/hook"))
        with patch(
            "app.agent_tools_web.socket.getaddrinfo", _addrinfo("101.226.103.106")
        ):
            self.assertIsNone(
                webhook_target_error("https://open.feishu.cn/open-apis/bot/v2/hook/x")
            )
        # DNS 抖动不能阻塞保存：解析失败交给真正发送时报错。
        with patch(
            "app.agent_tools_web.socket.getaddrinfo", side_effect=socket.gaierror
        ):
            self.assertIsNone(
                webhook_target_error("https://oapi.dingtalk.com/robot/send")
            )

    def test_smtp_rejects_internal_and_env_can_allow(self):
        self.assertIsNotNone(smtp_target_error("127.0.0.1", 8000))
        self.assertIsNotNone(smtp_target_error("10.0.0.25", 25))
        self.assertIsNone(smtp_target_error("8.8.8.8", 465))
        with patch(
            "app.agent_tools_web.socket.getaddrinfo", side_effect=socket.gaierror
        ):
            self.assertIsNone(smtp_target_error("smtp.example.com", 465))
        with patch.dict(os.environ, {"MYFUND_NOTIFY_ALLOW_PRIVATE_TARGETS": "1"}):
            self.assertIsNone(smtp_target_error("10.0.0.25", 25))
            self.assertIsNone(webhook_target_error("http://10.0.0.8/hook"))

    def test_adapters_refuse_internal_targets_without_network_io(self):
        message = Message(title="t", body="b")
        with (
            patch("app.notify.httpx.Client") as client,
            patch("app.notify.smtplib.SMTP_SSL") as smtp,
        ):
            for adapter, platform, config in (
                (
                    FeishuWebhookAdapter(),
                    "feishu",
                    {"mode": "webhook", "webhook": "http://127.0.0.1:8000/api/v1/x"},
                ),
                (
                    DingtalkWebhookAdapter(),
                    "dingtalk",
                    {"mode": "webhook", "webhook": "http://169.254.169.254/robot/send"},
                ),
                (
                    EmailAdapter(),
                    "email",
                    {
                        "smtpHost": "127.0.0.1",
                        "smtpPort": 8000,
                        "fromAddr": "a@example.com",
                        "recipients": ["b@example.com"],
                    },
                ),
            ):
                with self.subTest(platform=platform):
                    channel = Channel(
                        id=1, user_id=1, platform=platform, enabled=True, config=config
                    )
                    result = adapter.send(channel, None, message)
                    self.assertFalse(result.ok)
                    self.assertIn("内网/本机", result.error or "")
            client.assert_not_called()
            smtp.assert_not_called()


class NotifyChannelApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "ssrf_owner", "password": "pass1234"},
        )
        assert res.status_code < 400, res.text
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}

    def setUp(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM notification_outbox")
            conn.execute("DELETE FROM notification_binding")
            conn.execute("DELETE FROM notification_channel")

    def test_create_channel_with_internal_webhook_422(self):
        for platform, config in (
            (
                "dingtalk",
                {
                    "mode": "webhook",
                    "webhook": "http://127.0.0.1:8000/api/v1/cron/tasks/5/run",
                },
            ),
            ("feishu", {"mode": "webhook", "webhook": "http://100.100.100.200/latest"}),
            (
                "email",
                {
                    "smtpHost": "127.0.0.1",
                    "smtpPort": 8000,
                    "fromAddr": "a@example.com",
                    "recipients": ["b@example.com"],
                    "authCode": "x",
                },
            ),
        ):
            with self.subTest(platform=platform):
                res = self.client.post(
                    "/api/channels",
                    headers=self.headers,
                    json={"platform": platform, "config": config},
                )
                self.assertEqual(res.status_code, 422, res.text)
                self.assertIn("内网/本机", res.text)

    def test_public_dingtalk_webhook_still_created(self):
        with patch(
            "app.agent_tools_web.socket.getaddrinfo", _addrinfo("106.11.248.45")
        ):
            res = self.client.post(
                "/api/channels",
                headers=self.headers,
                json={
                    "platform": "dingtalk",
                    "config": {
                        "mode": "webhook",
                        "webhook": "https://oapi.dingtalk.com/robot/send?access_token=x",
                    },
                },
            )
        self.assertEqual(res.status_code, 201, res.text)


if __name__ == "__main__":
    unittest.main()
