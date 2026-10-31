"""MyBot's migrated account dialog retains real password capability metadata."""
from __future__ import annotations

import unittest
import uuid

from app import auth
from app.db import get_conn, init_db


class MyBotAccountProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.username = "mybot_account_" + uuid.uuid4().hex
        with get_conn() as conn:
            self.uid = int(conn.execute(
                "INSERT INTO user(username,password_hash,email,google_sub) VALUES(?,?,?,?)",
                (self.username, auth._NO_PASSWORD_MARK, self.username + "@example.invalid", "synthetic-google-sub"),
            ).lastrowid)
        self.addCleanup(self.remove_rows)

    def remove_rows(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM user WHERE id=?", (self.uid,))

    def user(self):
        with get_conn() as conn:
            return dict(conn.execute("SELECT * FROM user WHERE id=?", (self.uid,)).fetchone())

    def patch(self, **values):
        return auth.user_profile(auth.UserProfilePatch(**values), self.user())

    def assert_private_fields_absent(self, response):
        for key in ("password_hash", "password", "token_version"):
            self.assertNotIn(key, response)

    def test_google_only_profile_update_keeps_no_password_metadata(self):
        result = self.patch(display_name="Google User", avatar_text="GU", avatar_color="#123456")
        self.assertIs(result["has_password"], False)
        self.assertEqual(result["display_name"], "Google User")
        self.assertEqual(result["google_sub"], "synthetic-google-sub")
        self.assert_private_fields_absent(result)
        self.assertEqual(self.user()["password_hash"], auth._NO_PASSWORD_MARK)

    def test_google_only_timezone_patch_does_not_require_or_create_password(self):
        result = self.patch(preferences={"timezone": "America/New_York"})
        self.assertIs(result["has_password"], False)
        self.assertEqual(result["preferences"]["timezone"], "America/New_York")
        self.assert_private_fields_absent(result)

    def test_local_password_profile_update_keeps_password_metadata_true(self):
        stored_hash = auth.hash_password("SyntheticPass123")
        with get_conn() as conn:
            conn.execute("UPDATE user SET password_hash=?, google_sub=NULL WHERE id=?", (stored_hash, self.uid))
        result = self.patch(display_name="Local User")
        self.assertIs(result["has_password"], True)
        self.assert_private_fields_absent(result)
        self.assertEqual(self.user()["password_hash"], stored_hash)

    def test_google_only_can_set_password_after_profile_patch_then_metadata_is_true(self):
        self.assertIs(self.patch(display_name="Google User")["has_password"], False)
        auth.user_password(auth.PasswordUpdateIn(new_password="SyntheticPass123"), self.user())
        self.assertIs(self.patch(display_name="Named User")["has_password"], True)
        self.assertTrue(auth.verify_password("SyntheticPass123", self.user()["password_hash"]))
