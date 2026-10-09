# -*- coding: utf-8 -*-
"""用户个人中心、密码、头像与点数 API。"""

from __future__ import annotations

import io
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_uploads = tempfile.mkdtemp(prefix="myfund-profile-uploads-")
_prev_db = os.environ.get("DB_PATH")
_prev_upload_dir = os.environ.get("MYFUND_UPLOAD_DIR")
_prev_scheduler = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_UPLOAD_DIR"] = _uploads
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.auth import hash_password, make_signed_file_qs  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.points import adjust_points, consume_points  # noqa: E402


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_upload_dir is None:
        os.environ.pop("MYFUND_UPLOAD_DIR", None)
    else:
        os.environ["MYFUND_UPLOAD_DIR"] = _prev_upload_dir
    if _prev_scheduler is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_scheduler


PNG_BYTES = b"\x89PNG\r\n\x1a\nprofile-avatar"


class UserProfileApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)

    def setUp(self):
        username = f"profile_{self._testMethodName}"[:60]
        self.username = username
        response = self.client.post(
            "/api/auth/register",
            json={"username": username, "password": "oldpass123"},
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.user_id = response.json()["id"]
        self.headers = {"Authorization": f"Bearer {response.json()['token']}"}

    def test_me_returns_personal_center_defaults(self):
        response = self.client.get("/api/user/me", headers=self.headers)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(),
            {
                "id": self.user_id,
                "username": self.username,
                "email": None,
                "role": "user",
                "created_at": response.json()["created_at"],
                "balance": 10000,
                "display_name": self.username,
                "avatar_type": "text",
                "avatar_text": "PR",
                "avatar_color": "#1f2937",
                "avatar_url": None,
                "avatar_file_qs": None,
                "google_sub": None,
                "has_password": True,
                "preferences": {"theme": "light", "language": "zh"},
            },
        )

    def test_me_invalid_preferences_fall_back_to_defaults(self):
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET preferences = ?, display_name = NULL, "
                "avatar_color = 'not-a-color' WHERE id = ?",
                ("{not-json", self.user_id),
            )

        response = self.client.get("/api/user/me", headers=self.headers)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["display_name"], self.username)
        self.assertEqual(response.json()["avatar_color"], "#1f2937")
        self.assertEqual(
            response.json()["preferences"], {"theme": "light", "language": "zh"}
        )

    def test_profile_update_and_partial_preferences(self):
        rejected_email = self.client.patch(
            "/api/user/profile",
            headers=self.headers,
            json={"email": "xiaoming@example.com"},
        )
        self.assertEqual(rejected_email.status_code, 400, rejected_email.text)
        self.assertIn("/api/user/email/request", rejected_email.json()["detail"])

        updated = self.client.patch(
            "/api/user/profile",
            headers=self.headers,
            json={
                "display_name": "小明",
                "avatar_type": "text",
                "avatar_text": "明",
                "avatar_color": "#ABC123",
                "preferences": {"theme": "dark", "language": "en"},
            },
        )

        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["display_name"], "小明")
        self.assertIsNone(updated.json()["email"])
        self.assertEqual(updated.json()["avatar_text"], "明")
        self.assertEqual(updated.json()["avatar_color"], "#ABC123")
        self.assertEqual(
            updated.json()["preferences"], {"theme": "dark", "language": "en"}
        )

        partial = self.client.patch(
            "/api/user/profile",
            headers=self.headers,
            json={"preferences": {"language": "zh"}},
        )
        self.assertEqual(partial.status_code, 200, partial.text)
        self.assertEqual(
            partial.json()["preferences"], {"theme": "dark", "language": "zh"}
        )

    def test_unchanged_email_does_not_block_profile_save(self):
        """编辑资料整表提交会带上只读邮箱；值未变时不得连带阻断保存。"""

        email = f"{self.username}@example.com"
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET email = ? WHERE id = ?", (email, self.user_id)
            )

        saved = self.client.patch(
            "/api/user/profile",
            headers=self.headers,
            json={
                "display_name": "整表提交",
                "email": email,
                "avatar_type": "text",
                "avatar_text": "整",
                "avatar_color": "#123456",
                "preferences": {"theme": "light", "language": "zh"},
            },
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["display_name"], "整表提交")
        self.assertEqual(saved.json()["email"], email)
        self.assertEqual(saved.json()["avatar_text"], "整")
        self.assertEqual(saved.json()["avatar_color"], "#123456")
        self.assertEqual(saved.json()["preferences"]["theme"], "light")

        # 大小写与首尾空白差异视为同一邮箱
        padded = self.client.patch(
            "/api/user/profile",
            headers=self.headers,
            json={"email": f"  {email.upper()}  ", "display_name": "整表提交2"},
        )
        self.assertEqual(padded.status_code, 200, padded.text)
        self.assertEqual(padded.json()["email"], email)
        self.assertEqual(padded.json()["display_name"], "整表提交2")

        # 真正要改邮箱仍然拒绝，且不落库
        changed = self.client.patch(
            "/api/user/profile",
            headers=self.headers,
            json={"email": "someone-else@example.com", "display_name": "不该保存"},
        )
        self.assertEqual(changed.status_code, 400, changed.text)
        self.assertIn("/api/user/email/request", changed.json()["detail"])
        current = self.client.get("/api/user/me", headers=self.headers).json()
        self.assertEqual(current["email"], email)
        self.assertEqual(current["display_name"], "整表提交2")

    def test_agent_persona_round_trip_and_me_patch_alias(self):
        updated = self.client.patch(
            "/api/user/me",
            headers=self.headers,
            json={"preferences": {"agent_persona": "  叫我阿财，语气轻松  "}},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["preferences"]["agent_persona"], "叫我阿财，语气轻松")

        me = self.client.get("/api/user/me", headers=self.headers)
        self.assertEqual(me.status_code, 200, me.text)
        self.assertEqual(me.json()["preferences"]["agent_persona"], "叫我阿财，语气轻松")

        cleared = self.client.patch(
            "/api/user/me",
            headers=self.headers,
            json={"preferences": {"agent_persona": ""}},
        )
        self.assertEqual(cleared.status_code, 200, cleared.text)
        self.assertIsNone(cleared.json()["preferences"]["agent_persona"])

    def test_profile_validates_fields(self):
        for body in (
            {"display_name": "  "},
            {"avatar_text": ""},
            {"avatar_type": "other"},
            {"avatar_color": "#12345"},
            {"email": "not-an-email"},
            {"preferences": {"theme": "sepia"}},
        ):
            response = self.client.patch(
                "/api/user/profile", headers=self.headers, json=body
            )
            self.assertEqual(response.status_code, 422, response.text)

    def test_password_rejects_old_password_and_allows_new_password(self):
        wrong = self.client.put(
            "/api/user/password",
            headers=self.headers,
            json={"old_password": "wrongpass", "new_password": "newpass123"},
        )
        self.assertEqual(wrong.status_code, 400, wrong.text)
        self.assertEqual(wrong.json(), {"detail": "旧密码不正确"})

        short = self.client.put(
            "/api/user/password",
            headers=self.headers,
            json={"old_password": "oldpass123", "new_password": "123"},
        )
        self.assertEqual(short.status_code, 422, short.text)

        changed = self.client.put(
            "/api/user/password",
            headers=self.headers,
            json={"old_password": "oldpass123", "new_password": "newpass123"},
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json(), {"ok": True})

        # 登录仅支持邮箱：给账号补 email 再验证旧/新密码
        email = f"{self.username}@example.com"
        with get_conn() as conn:
            conn.execute("UPDATE user SET email = ? WHERE id = ?", (email, self.user_id))
        old_login = self.client.post(
            "/api/auth/login",
            json={"email": email, "password": "oldpass123"},
        )
        new_login = self.client.post(
            "/api/auth/login",
            json={"email": email, "password": "newpass123"},
        )
        self.assertEqual(old_login.status_code, 401, old_login.text)
        self.assertEqual(new_login.status_code, 200, new_login.text)

    def test_avatar_upload_success_and_replaces_old_file(self):
        first = self.client.post(
            "/api/user/avatar",
            headers=self.headers,
            files={"file": ("first.png", io.BytesIO(PNG_BYTES), "image/png")},
        )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["avatar_url"], "/api/user/avatar")
        self.assertNotIn("/root/", first.text)
        first_path = Path(config.UPLOAD_DIR) / str(self.user_id) / "avatar.png"
        self.assertTrue(first_path.is_file())

        second = self.client.post(
            "/api/user/avatar",
            headers=self.headers,
            files={
                "file": (
                    "second.jpg",
                    io.BytesIO(b"\xff\xd8\xffjpeg-avatar"),
                    "image/jpeg",
                )
            },
        )
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["avatar_url"], "/api/user/avatar")
        second_path = Path(config.UPLOAD_DIR) / str(self.user_id) / "avatar.jpg"
        self.assertTrue(second_path.is_file())
        self.assertFalse(first_path.exists())

        me = self.client.get("/api/user/me", headers=self.headers)
        self.assertEqual(me.status_code, 200, me.text)
        self.assertEqual(me.json()["avatar_type"], "image")
        self.assertEqual(me.json()["avatar_url"], "/api/user/avatar")
        self.assertNotIn(str(second_path), me.text)

    def test_avatar_upload_rejects_oversize_non_image_and_missing_file(self):
        oversized = self.client.post(
            "/api/user/avatar",
            headers=self.headers,
            files={
                "file": (
                    "large.png",
                    io.BytesIO(b"x" * (5 * 1024 * 1024 + 1)),
                    "image/png",
                )
            },
        )
        self.assertEqual(oversized.status_code, 413, oversized.text)

        non_image = self.client.post(
            "/api/user/avatar",
            headers=self.headers,
            files={"file": ("notes.txt", io.BytesIO(b"text"), "text/plain")},
        )
        self.assertIn(non_image.status_code, {415, 422}, non_image.text)

        missing = self.client.post("/api/user/avatar", headers=self.headers)
        self.assertEqual(missing.status_code, 422, missing.text)

    def test_get_avatar_supports_bearer_and_signed_query(self):
        uploaded = self.client.post(
            "/api/user/avatar",
            headers=self.headers,
            files={"file": ("face.png", io.BytesIO(PNG_BYTES), "image/png")},
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.text)

        by_bearer = self.client.get("/api/user/avatar", headers=self.headers)
        self.assertEqual(by_bearer.status_code, 200, by_bearer.text)
        self.assertEqual(by_bearer.content, PNG_BYTES)
        self.assertIn("image/png", by_bearer.headers.get("content-type", ""))
        self.assertIn("inline", (by_bearer.headers.get("content-disposition") or "").lower())

        me = self.client.get("/api/user/me", headers=self.headers)
        self.assertEqual(me.status_code, 200, me.text)
        signed_qs = me.json()["avatar_file_qs"]
        self.assertIn("p=avatar", signed_qs)
        by_query = self.client.get(f"/api/user/avatar?{signed_qs}")
        self.assertEqual(by_query.status_code, 200, by_query.text)
        self.assertEqual(by_query.content, PNG_BYTES)

        artifact_qs = make_signed_file_qs(self.user_id, purpose="artifact")
        wrong_purpose = self.client.get(f"/api/user/avatar?{artifact_qs}")
        self.assertEqual(wrong_purpose.status_code, 401, wrong_purpose.text)
        self.assertEqual(wrong_purpose.json()["detail"], "签名用途无效")

        jwt = self.headers["Authorization"].removeprefix("Bearer ")
        jwt_in_query = self.client.get(f"/api/user/avatar?token={jwt}")
        self.assertEqual(jwt_in_query.status_code, 401, jwt_in_query.text)

        missing_auth = self.client.get("/api/user/avatar")
        self.assertEqual(missing_auth.status_code, 401, missing_auth.text)

        bad_signature = self.client.get(
            f"/api/user/avatar?uid={self.user_id}&exp=9999999999&sig=bad&p=avatar"
        )
        self.assertEqual(bad_signature.status_code, 401, bad_signature.text)

    def test_get_avatar_404_when_missing_or_text_type(self):
        missing = self.client.get("/api/user/avatar", headers=self.headers)
        self.assertEqual(missing.status_code, 404, missing.text)
        self.assertEqual(missing.json()["detail"], "头像不存在")

        uploaded = self.client.post(
            "/api/user/avatar",
            headers=self.headers,
            files={"file": ("face.png", io.BytesIO(PNG_BYTES), "image/png")},
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.text)

        switched = self.client.patch(
            "/api/user/profile",
            headers=self.headers,
            json={"avatar_type": "text", "avatar_text": "测"},
        )
        self.assertEqual(switched.status_code, 200, switched.text)
        self.assertIsNone(switched.json()["avatar_url"])
        self.assertEqual(switched.json()["avatar_type"], "text")

        after_text = self.client.get("/api/user/avatar", headers=self.headers)
        self.assertEqual(after_text.status_code, 404, after_text.text)
        self.assertEqual(after_text.json()["detail"], "头像不存在")

        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET avatar_type = 'image', avatar_url = ? WHERE id = ?",
                ("/root/workspace/secret/avatar.png", self.user_id),
            )
        me = self.client.get("/api/user/me", headers=self.headers)
        self.assertEqual(me.status_code, 200, me.text)
        self.assertEqual(me.json()["avatar_url"], "/api/user/avatar")
        self.assertNotIn("/root/workspace", me.text)

        for ext in ("png", "jpg", "jpeg", "gif", "webp"):
            leftover = Path(config.UPLOAD_DIR) / str(self.user_id) / f"avatar.{ext}"
            if leftover.is_file():
                leftover.unlink()
        stale = self.client.get("/api/user/avatar", headers=self.headers)
        self.assertEqual(stale.status_code, 404, stale.text)

    def test_points_summary(self):
        adjust_points(self.user_id, 250, "充值")
        adjust_points(self.user_id, -20, "扣回")
        consume_points(self.user_id, "test-model", 1000, 1000, "profile-summary")

        response = self.client.get("/api/user/points", headers=self.headers)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(),
            {
                "balance": 10227,
                "total_granted": 10250,
                "total_consumed": 3,
                "recharge_total": 10250,
                "reserved": 0,
                "available": 10227,
            },
        )

    def test_transactions_filter_date_range_and_pagination(self):
        with get_conn() as conn:
            conn.executemany(
                "INSERT INTO user_point_transaction "
                "(user_id, delta, type, points, ref_id, note, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (self.user_id, 100, "grant", 100, "grant-old", "旧充值", "2026-08-01 10:00:00"),
                    (self.user_id, -40, "consume", 40, "consume-a", "消耗 A", "2026-08-02 10:00:00"),
                    (self.user_id, 20, "admin_adjust", 20, "adjust-a", "管理员充值", "2026-08-03 10:00:00"),
                    (self.user_id, -10, "consume", 10, "consume-b", "消耗 B", "2026-08-04 10:00:00"),
                ],
            )

        filtered = self.client.get(
            "/api/user/points/transactions",
            headers=self.headers,
            params={"type": "consume", "date_from": "2026-08-02", "date_to": "2026-08-03"},
        )
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertEqual(filtered.json()["total"], 1)
        self.assertEqual(filtered.json()["items"][0]["ref_id"], "consume-a")

        paged = self.client.get(
            "/api/user/points/transactions",
            headers=self.headers,
            params={"min_points": 10, "max_points": 100, "page": 2, "page_size": 2},
        )
        self.assertEqual(paged.status_code, 200, paged.text)
        self.assertEqual(paged.json()["page"], 2)
        self.assertEqual(paged.json()["page_size"], 2)
        self.assertEqual(paged.json()["total"], 4)
        self.assertEqual(len(paged.json()["items"]), 2)
        self.assertEqual(
            {item["ref_id"] for item in paged.json()["items"]},
            {"consume-a", "grant-old"},
        )

    def test_transactions_only_return_current_users_rows(self):
        other = self.client.post(
            "/api/auth/register",
            json={"username": "profile_other_user", "password": "oldpass123"},
        )
        self.assertEqual(other.status_code, 201, other.text)
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user_point_transaction "
                "(user_id, delta, type, ref_id) VALUES (?, ?, 'grant', ?)",
                (other.json()["id"], 999, "other-user"),
            )

        response = self.client.get(
            "/api/user/points/transactions", headers=self.headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(
            "other-user", {item["ref_id"] for item in response.json()["items"]}
        )


class UserMigrationTests(unittest.TestCase):
    def test_legacy_user_columns_are_added_idempotently_without_backfill(self):
        legacy = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        legacy.close()
        previous_path = config.DB_PATH
        previous_engine = config.DB_ENGINE
        try:
            with sqlite3.connect(legacy.name) as conn:
                conn.execute(
                    "CREATE TABLE user ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, "
                    "email TEXT, google_sub TEXT UNIQUE, "
                    "created_at TEXT NOT NULL DEFAULT (datetime('now'))"
                    ")"
                )
                conn.execute(
                    "INSERT INTO user (username, password_hash, email) VALUES (?, ?, ?)",
                    ("legacy_profile", hash_password("oldpass123"), "legacy@example.com"),
                )

            config.DB_ENGINE = "sqlite"
            os.environ["DB_ENGINE"] = "sqlite"
            config.DB_PATH = legacy.name
            init_db()
            init_db()
            with get_conn() as conn:
                columns = {
                    row[1] for row in conn.execute("PRAGMA table_info(user)").fetchall()
                }
                row = conn.execute(
                    "SELECT display_name, avatar_type, avatar_text, avatar_color, "
                    "avatar_url, preferences FROM user WHERE username = ?",
                    ("legacy_profile",),
                ).fetchone()
            self.assertTrue(
                {
                    "display_name",
                    "avatar_type",
                    "avatar_text",
                    "avatar_color",
                    "avatar_url",
                    "preferences",
                }.issubset(columns)
            )
            self.assertEqual(tuple(row), (None, "text", None, None, None, "{}"))
        finally:
            config.DB_ENGINE = previous_engine
            os.environ["DB_ENGINE"] = previous_engine
            config.DB_PATH = previous_path
            os.unlink(legacy.name)


if __name__ == "__main__":
    unittest.main()
