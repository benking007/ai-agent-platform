# -*- coding: utf-8 -*-
"""MYFUND_KEY_ENC_KEY 真正落地：model.api_key 与通知通道密钥字段密文落库、读侧透明。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import config, secret_store  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from app.llm import LLMError, _load_model  # noqa: E402
from app.main import app  # noqa: E402
from app.models import UNDECRYPTABLE_API_KEY_MASK  # noqa: E402
from app.notify import _load_channel  # noqa: E402
from app.secret_store import (  # noqa: E402
    ENC_PREFIX,
    SecretDecryptError,
    decrypt_secret,
    encrypt_secret,
    is_encrypted,
    migrate_plaintext_secrets,
)

PASSPHRASE = "unit-test-enc-passphrase-2026"


def tearDownModule() -> None:
    try:
        os.unlink(_db.name)
    except OSError:
        pass


class SecretStorePrimitiveTests(unittest.TestCase):
    def test_roundtrip_prefix_and_random_nonce(self):
        with patch.object(config, "KEY_ENC_KEY", PASSPHRASE):
            first = encrypt_secret("sk-live-0123456789")
            second = encrypt_secret("sk-live-0123456789")
            self.assertTrue(first.startswith(ENC_PREFIX))
            self.assertNotEqual(first, second)
            self.assertNotIn("sk-live", first)
            self.assertEqual(decrypt_secret(first), "sk-live-0123456789")
            self.assertEqual(decrypt_secret(second), "sk-live-0123456789")
            # 已是密文的值不会被二次加密。
            self.assertEqual(encrypt_secret(first), first)

    def test_empty_and_plaintext_passthrough(self):
        with patch.object(config, "KEY_ENC_KEY", PASSPHRASE):
            self.assertEqual(encrypt_secret(""), "")
            self.assertEqual(encrypt_secret(None), "")
            # 历史明文读侧透明。
            self.assertEqual(decrypt_secret("legacy-plain-key"), "legacy-plain-key")
        with patch.object(config, "KEY_ENC_KEY", ""):
            # 未配置口令：明文直通，行为与加密前一致。
            self.assertEqual(encrypt_secret("sk-dev"), "sk-dev")
            self.assertFalse(is_encrypted(encrypt_secret("sk-dev")))

    def test_wrong_passphrase_or_missing_key_raises(self):
        with patch.object(config, "KEY_ENC_KEY", PASSPHRASE):
            sealed = encrypt_secret("sk-live-0123456789")
        with patch.object(config, "KEY_ENC_KEY", "another-passphrase"):
            with self.assertRaises(SecretDecryptError):
                decrypt_secret(sealed)
            self.assertIsNone(secret_store.try_decrypt_secret(sealed))
        with patch.object(config, "KEY_ENC_KEY", ""):
            with self.assertRaises(SecretDecryptError):
                decrypt_secret(sealed)

    def test_config_secret_fields_only(self):
        with patch.object(config, "KEY_ENC_KEY", PASSPHRASE):
            sealed = secret_store.encrypt_config_secrets(
                {
                    "smtpHost": "smtp.example.com",
                    "authCode": "mail-pass",
                    "recipients": ["a@example.com"],
                    "secret": "",
                }
            )
            self.assertEqual(sealed["smtpHost"], "smtp.example.com")
            self.assertEqual(sealed["recipients"], ["a@example.com"])
            self.assertEqual(sealed["secret"], "")
            self.assertTrue(is_encrypted(sealed["authCode"]))
            opened = secret_store.decrypt_config_secrets(sealed)
            self.assertEqual(opened["authCode"], "mail-pass")
        with patch.object(config, "KEY_ENC_KEY", "rotated"):
            broken = secret_store.decrypt_config_secrets(sealed)
            # 口令变更：字段置空 → UI 显示未配置，而不是把密文当明文用。
            self.assertEqual(broken["authCode"], "")


def _register_admin(client: TestClient, username: str) -> tuple[int, dict[str, str]]:
    res = client.post(
        "/api/auth/register", json={"username": username, "password": "pass1234"}
    )
    assert res.status_code == 201, res.text
    user_id = int(res.json()["id"])
    with get_conn() as conn:
        conn.execute("UPDATE user SET role = 'admin' WHERE id = ?", (user_id,))
    return user_id, {"Authorization": f"Bearer {res.json()['token']}"}


class EncryptedStorageApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._enc = patch.object(config, "KEY_ENC_KEY", PASSPHRASE)
        cls._enc.start()
        init_db()
        cls.client = TestClient(app)
        cls.admin_id, cls.headers = _register_admin(cls.client, "enc_admin")

    @classmethod
    def tearDownClass(cls):
        cls._enc.stop()

    def test_model_api_key_is_ciphertext_at_rest_and_plaintext_at_runtime(self):
        body = {
            "key": "enc-model",
            "name": "加密模型",
            "backend": "enc-backend",
            "provider": "custom",
            "base_url": "https://llm.example.com/v1",
            "api_key": "sk-live-0123456789",
            "enabled": True,
        }
        created = self.client.post("/api/models", headers=self.headers, json=body)
        self.assertEqual(created.status_code, 201, created.text)
        item = created.json()
        self.assertEqual(item["api_key_masked"], "sk-l***6789")
        self.assertNotIn("sk-live", created.text)

        with get_conn() as conn:
            stored = conn.execute(
                "SELECT api_key FROM model WHERE id = ?", (item["id"],)
            ).fetchone()["api_key"]
        self.assertTrue(stored.startswith(ENC_PREFIX), stored)
        self.assertNotIn("sk-live", stored)

        # 运行期 LLM 读取拿到明文。
        self.assertEqual(_load_model("enc-model")["api_key"], "sk-live-0123456789")

        # 回传掩码再提交：视为未修改，不会把掩码写进库。
        masked_update = self.client.put(
            f"/api/models/{item['id']}",
            headers=self.headers,
            json={"api_key": item["api_key_masked"], "timeout_sec": 90},
        )
        self.assertEqual(masked_update.status_code, 200, masked_update.text)
        self.assertEqual(masked_update.json()["api_key_masked"], "sk-l***6789")
        self.assertEqual(_load_model("enc-model")["api_key"], "sk-live-0123456789")

        # 改密钥：新值同样密文落库。
        rotated = self.client.put(
            f"/api/models/{item['id']}",
            headers=self.headers,
            json={"api_key": "sk-live-9876543210"},
        )
        self.assertEqual(rotated.status_code, 200, rotated.text)
        self.assertEqual(rotated.json()["api_key_masked"], "sk-l***3210")
        with get_conn() as conn:
            stored = conn.execute(
                "SELECT api_key FROM model WHERE id = ?", (item["id"],)
            ).fetchone()["api_key"]
        self.assertTrue(stored.startswith(ENC_PREFIX))
        self.assertEqual(_load_model("enc-model")["api_key"], "sk-live-9876543210")

    def test_passphrase_change_fails_closed_with_hint_and_can_be_repaired(self):
        body = {
            "key": "enc-rotate",
            "name": "口令轮换",
            "backend": "enc-rotate-backend",
            "base_url": "https://llm.example.com/v1",
            "api_key": "sk-live-rotate-000111",
        }
        created = self.client.post("/api/models", headers=self.headers, json=body)
        self.assertEqual(created.status_code, 201, created.text)
        model_id = created.json()["id"]

        with patch.object(config, "KEY_ENC_KEY", "rotated-passphrase"):
            with self.assertRaises(LLMError) as ctx:
                _load_model("enc-rotate")
            self.assertEqual(ctx.exception.status_code, 503)
            self.assertIn("MYFUND_KEY_ENC_KEY", str(ctx.exception))

            listed = self.client.get("/api/models", headers=self.headers)
            self.assertEqual(listed.status_code, 200)
            row = next(x for x in listed.json()["items"] if x["id"] == model_id)
            self.assertEqual(row["api_key_masked"], UNDECRYPTABLE_API_KEY_MASK)

            repaired = self.client.put(
                f"/api/models/{model_id}",
                headers=self.headers,
                json={"api_key": "sk-live-rotate-new222"},
            )
            self.assertEqual(repaired.status_code, 200, repaired.text)
            self.assertEqual(
                _load_model("enc-rotate")["api_key"], "sk-live-rotate-new222"
            )

    def test_notification_channel_secrets_are_ciphertext_at_rest(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM notification_channel")
        created = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={
                "platform": "feishu",
                "config": {
                    "mode": "app_oauth",
                    "appId": "cli_a1b2c3",
                    "appSecret": "feishu-app-secret-xyz",
                },
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        channel_id = created.json()["id"]
        self.assertTrue(created.json()["config_meta"]["has_app_secret"])
        self.assertNotIn("feishu-app-secret", created.text)

        with get_conn() as conn:
            raw = conn.execute(
                "SELECT config FROM notification_channel WHERE id = ?", (channel_id,)
            ).fetchone()["config"]
            stored = json.loads(raw)
            self.assertEqual(stored["appId"], "cli_a1b2c3")
            self.assertTrue(stored["appSecret"].startswith(ENC_PREFIX))
            self.assertNotIn("feishu-app-secret", raw)
            channel = _load_channel(conn, channel_id, self.admin_id)
        self.assertEqual(channel.config["appSecret"], "feishu-app-secret-xyz")

        patched = self.client.patch(
            f"/api/channels/{channel_id}",
            headers=self.headers,
            json={
                "config": {
                    "mode": "app_oauth",
                    "appId": "cli_a1b2c3",
                    "appSecret": "feishu-app-secret-new",
                }
            },
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        with get_conn() as conn:
            raw = conn.execute(
                "SELECT config FROM notification_channel WHERE id = ?", (channel_id,)
            ).fetchone()["config"]
            channel = _load_channel(conn, channel_id, self.admin_id)
        self.assertNotIn("feishu-app-secret", raw)
        self.assertEqual(channel.config["appSecret"], "feishu-app-secret-new")


class StartupMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._plain = patch.object(config, "KEY_ENC_KEY", "")
        cls._plain.start()
        init_db()
        cls.client = TestClient(app)
        cls.admin_id, cls.headers = _register_admin(cls.client, "plain_admin")

    @classmethod
    def tearDownClass(cls):
        cls._plain.stop()

    def _create_plaintext_rows(self) -> int:
        """口令未配置时通过正常 API 写入 → 库里就是历史明文数据。"""
        with get_conn() as conn:
            conn.execute("DELETE FROM notification_channel")
            conn.execute("DELETE FROM model WHERE key LIKE 'legacy-plain%'")
        for key, api_key in (
            ("legacy-plain", "sk-plain-legacy-123456"),
            ("legacy-plain-empty", ""),
        ):
            res = self.client.post(
                "/api/models",
                headers=self.headers,
                json={
                    "key": key,
                    "backend": key,
                    "base_url": "https://llm.example.com/v1",
                    "api_key": api_key,
                },
            )
            self.assertEqual(res.status_code, 201, res.text)
        res = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={
                "platform": "telegram",
                "config": {"botToken": "123456:plain-token", "chatId": "9"},
            },
        )
        self.assertEqual(res.status_code, 201, res.text)
        channel_id = int(res.json()["id"])
        with get_conn() as conn:
            api_key = conn.execute(
                "SELECT api_key FROM model WHERE key = 'legacy-plain'"
            ).fetchone()["api_key"]
            raw = conn.execute(
                "SELECT config FROM notification_channel WHERE id = ?", (channel_id,)
            ).fetchone()["config"]
        self.assertEqual(api_key, "sk-plain-legacy-123456")
        self.assertEqual(json.loads(raw)["botToken"], "123456:plain-token")
        return channel_id

    def test_plaintext_rows_are_encrypted_once_and_readable(self):
        channel_id = self._create_plaintext_rows()

        with get_conn() as conn:
            # 口令未配置：迁移是 no-op，明文继续可用。
            self.assertEqual(
                migrate_plaintext_secrets(conn),
                {"model": 0, "notification_channel": 0},
            )
        self.assertEqual(
            _load_model("legacy-plain")["api_key"], "sk-plain-legacy-123456"
        )

        with patch.object(config, "KEY_ENC_KEY", PASSPHRASE):
            with get_conn() as conn:
                first = migrate_plaintext_secrets(conn)
            self.assertEqual(first, {"model": 1, "notification_channel": 1})
            with get_conn() as conn:
                second = migrate_plaintext_secrets(conn)
                api_key = conn.execute(
                    "SELECT api_key FROM model WHERE key = 'legacy-plain'"
                ).fetchone()["api_key"]
                empty = conn.execute(
                    "SELECT api_key FROM model WHERE key = 'legacy-plain-empty'"
                ).fetchone()["api_key"]
                raw = conn.execute(
                    "SELECT config FROM notification_channel WHERE id = ?",
                    (channel_id,),
                ).fetchone()["config"]
            self.assertEqual(second, {"model": 0, "notification_channel": 0})
            self.assertTrue(api_key.startswith(ENC_PREFIX))
            self.assertEqual(empty, "")
            self.assertEqual(decrypt_secret(api_key), "sk-plain-legacy-123456")
            stored = json.loads(raw)
            self.assertTrue(stored["botToken"].startswith(ENC_PREFIX))
            self.assertEqual(stored["chatId"], "9")
            self.assertEqual(decrypt_secret(stored["botToken"]), "123456:plain-token")
            self.assertEqual(
                _load_model("legacy-plain")["api_key"], "sk-plain-legacy-123456"
            )

            # 再跑一次 init_db（生产启动路径）也幂等，不会二次加密。
            init_db()
            with get_conn() as conn:
                again = conn.execute(
                    "SELECT api_key FROM model WHERE key = 'legacy-plain'"
                ).fetchone()["api_key"]
            self.assertEqual(again, api_key)


if __name__ == "__main__":
    unittest.main()
