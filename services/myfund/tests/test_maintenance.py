# -*- coding: utf-8 -*-
# pylint: disable=protected-access,wrong-import-position
"""系统维护模式：开关往返 / 缓存 TTL / 中间件 503 与放行。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as _db_file:
    os.environ["DB_PATH"] = _db_file.name
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["MYFUND_ALLOW_DEV_SECRET"] = "1"
os.environ["MYFUND_ALLOW_LEGACY_REGISTER"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app import maintenance as maint  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.maintenance import (  # noqa: E402
    ensure_app_settings_table,
    get_maintenance_mode,
    is_maintenance_mode,
    set_maintenance_mode,
)

DETAIL = "系统维护中，请稍后再访问"
ALLOW_GET_200 = (
    "/api/health",
    "/docs",
    "/openapi.json",
)


class MaintenanceModeTests(unittest.TestCase):
    """开关读写、缓存 TTL、中间件与管理接口。"""

    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)

    def setUp(self):
        set_maintenance_mode(False)
        maint._invalidate_cache()

    def tearDown(self):
        set_maintenance_mode(False)
        maint._invalidate_cache()

    def test_ensure_app_settings_table_idempotent(self):
        """ensure_app_settings_table 可重复执行。"""
        with get_conn() as conn:
            ensure_app_settings_table(conn)
            ensure_app_settings_table(conn)
            row = conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name='app_settings'"
            ).fetchone()
        self.assertIsNotNone(row)

    def test_set_get_roundtrip_and_default_off(self):
        """默认关闭；set/get/is_ 往返一致。"""
        self.assertFalse(get_maintenance_mode())
        self.assertFalse(is_maintenance_mode())
        self.assertTrue(set_maintenance_mode(True))
        self.assertTrue(get_maintenance_mode())
        self.assertTrue(is_maintenance_mode())
        self.assertFalse(set_maintenance_mode(False))
        self.assertFalse(get_maintenance_mode())

    def test_parse_true_string_as_on(self):
        """库内 'true' 视为开启。"""
        with get_conn() as conn:
            ensure_app_settings_table(conn)
            conn.execute(
                "INSERT INTO app_settings (k, v, updated_at) "
                "VALUES (?, ?, datetime('now')) "
                "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                ("maintenance_mode", "true"),
            )
        maint._invalidate_cache()
        self.assertTrue(get_maintenance_mode())

    def test_cache_ttl_with_monkeypatched_clock(self):
        """TTL 内读缓存；超过 30s 重新查库。"""
        clock = {"now": 1000.0}

        def _fake_now() -> float:
            return clock["now"]

        with patch.object(maint, "_monotonic", side_effect=_fake_now):
            set_maintenance_mode(True)
            with get_conn() as conn:
                conn.execute(
                    "UPDATE app_settings SET v = ? WHERE k = ?",
                    ("0", "maintenance_mode"),
                )
            clock["now"] += 10.0
            self.assertTrue(get_maintenance_mode())
            clock["now"] += 21.0
            self.assertFalse(get_maintenance_mode())

    def test_middleware_on_blocks_normal_api_with_detail(self):
        """开启后普通 API 返回 503 与固定 detail。"""
        set_maintenance_mode(True)
        blocked = self.client.get("/api/models")
        self.assertEqual(blocked.status_code, 503)
        self.assertEqual(blocked.json()["detail"], DETAIL)

    def test_middleware_allowlist_stays_reachable(self):
        """放行路径不被 503；health/docs/openapi 仍为 200。"""
        set_maintenance_mode(True)
        for path in ALLOW_GET_200:
            res = self.client.get(path)
            self.assertEqual(res.status_code, 200, f"{path}: {res.text}")
        login = self.client.post(
            "/api/auth/login",
            json={"username": "nobody_maint", "password": "pass1234"},
        )
        self.assertNotEqual(login.status_code, 503)
        register = self.client.post(
            "/api/auth/register",
            json={"username": "maint_allow_reg", "password": "pass1234"},
        )
        self.assertNotEqual(register.status_code, 503)
        status = self.client.get(
            "/api/chat/status",
            params={"job_id": "abcdefgh"},
        )
        self.assertNotEqual(status.status_code, 503)
        admin = self.client.get("/api/admin/maintenance")
        self.assertNotEqual(admin.status_code, 503)
        nested = self.client.get("/api/admin/maintenance/x")
        self.assertNotEqual(nested.status_code, 503)

    def test_middleware_allows_captcha_me_and_code_login_for_admin_recovery(self):
        """生产登录强制图形码：维护期间 captcha / me / 邮箱码登录必须可达。"""
        set_maintenance_mode(True)
        captcha = self.client.get("/api/auth/captcha")
        self.assertEqual(captcha.status_code, 200, captcha.text)
        me = self.client.get("/api/auth/me")
        self.assertIn(me.status_code, (401, 403), me.text)
        code = self.client.post("/api/auth/login/code", json={"email": "x@example.com"})
        self.assertNotEqual(code.status_code, 503)
        verify = self.client.post(
            "/api/auth/login/code/verify",
            json={"email": "x@example.com", "code": "000000"},
        )
        self.assertNotEqual(verify.status_code, 503)
        # 其它 auth 写接口仍被维护拦截。
        self.assertEqual(
            self.client.post("/api/auth/forgot", json={"email": "x@example.com"}).status_code,
            503,
        )

    def test_artifact_share_close_lives_under_api_and_is_blocked_in_maintenance(self):
        set_maintenance_mode(True)
        self.assertEqual(
            self.client.post("/api/shares/artifact/tok/close").status_code, 503
        )
        # 旧路径不再注册（落到 SPA 兜底 GET 路由，POST 为 405）。
        self.assertIn(
            self.client.post("/shares/artifact/tok/close").status_code, (404, 405)
        )

    def test_middleware_off_restores_normal_api(self):
        """关闭后普通 API 恢复非 503。"""
        set_maintenance_mode(True)
        self.assertEqual(self.client.get("/api/models").status_code, 503)
        set_maintenance_mode(False)
        restored = self.client.get("/api/models")
        self.assertNotEqual(restored.status_code, 503)

    def _register_admin(self) -> dict[str, str]:
        """注册并提升为管理员，返回 Authorization 头。"""
        created = self.client.post(
            "/api/auth/register",
            json={"username": "maint_admin", "password": "pass1234"},
        )
        if created.status_code >= 400:
            created = self.client.post(
                "/api/auth/login",
                json={"username": "maint_admin", "password": "pass1234"},
            )
        self.assertIn(created.status_code, {200, 201}, created.text)
        user_id = int(created.json()["id"])
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET role = 'admin' WHERE id = ?",
                (user_id,),
            )
        return {"Authorization": f"Bearer {created.json()['token']}"}

    def test_admin_get_post_roundtrip(self):
        """管理接口 GET/POST 往返并驱动中间件。"""
        headers = self._register_admin()
        listed = self.client.get("/api/admin/maintenance", headers=headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json(), {"enabled": False})
        enabled = self.client.post(
            "/api/admin/maintenance",
            headers=headers,
            json={"enabled": True},
        )
        self.assertEqual(enabled.status_code, 200, enabled.text)
        self.assertEqual(enabled.json(), {"enabled": True})
        self.assertEqual(self.client.get("/api/models").status_code, 503)
        disabled = self.client.post(
            "/api/admin/maintenance",
            headers=headers,
            json={"enabled": False},
        )
        self.assertEqual(disabled.status_code, 200)
        self.assertEqual(disabled.json(), {"enabled": False})
        self.assertNotEqual(self.client.get("/api/models").status_code, 503)

    def test_admin_requires_admin_role(self):
        """非管理员 403，未登录 401。"""
        regular = self.client.post(
            "/api/auth/register",
            json={"username": "maint_user", "password": "pass1234"},
        )
        if regular.status_code >= 400:
            regular = self.client.post(
                "/api/auth/login",
                json={"username": "maint_user", "password": "pass1234"},
            )
        self.assertIn(regular.status_code, {200, 201}, regular.text)
        headers = {"Authorization": f"Bearer {regular.json()['token']}"}
        denied = self.client.get("/api/admin/maintenance", headers=headers)
        self.assertEqual(denied.status_code, 403)
        anon = self.client.get("/api/admin/maintenance")
        self.assertEqual(anon.status_code, 401)
