"""Channel identity Step A; real MariaDB tests restricted to myfund_test_local."""

from __future__ import annotations

import hashlib
import os
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import Mock, patch


class ChannelIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if (
            os.environ.get("DB_ENGINE") != "mysql"
            or os.environ.get("MYFUND_DB_NAME") != "myfund_test_local"
            or os.environ.get("MYFUND_DB_HOST") not in ("localhost", "127.0.0.1", "::1")
        ):
            raise RuntimeError("Use run_tests.sh against local myfund_test_local only")
        from app import channel_identity, config, ext_watch_store
        from app.db import get_conn

        if (
            config.MYFUND_DB_NAME != "myfund_test_local"
            or config.MYFUND_DB_HOST not in ("localhost", "127.0.0.1", "::1")
        ):
            raise RuntimeError("Resolved DB configuration is not local test DB")
        cls.channel, cls.store = channel_identity, ext_watch_store
        cls.get_conn = staticmethod(get_conn)
        with get_conn() as conn:
            if conn.execute("SELECT DATABASE()").fetchone()[0] != "myfund_test_local":
                raise RuntimeError("Unexpected connected DB")
            from app.ext_install import migrate_legacy_install_columns

            migrate_legacy_install_columns(conn)

    def setUp(self):
        self.enterContext(patch.dict(os.environ, MYFUND_CHANNEL_IDENTITY="on"))
        self.install = "ins_" + uuid.uuid4().hex
        self.registration = {
            "install_id": self.install,
            "secret": "fixture-secret",
            "display_name": "安装昵称",
        }
        self.extra_user_ids = []
        self.addCleanup(self.clean)

    def clean(self):
        with self.get_conn() as conn:
            ids = [
                row[0]
                for row in conn.execute(
                    "SELECT user_id FROM ext_channel_identity WHERE install_id = ?",
                    (self.install,),
                ).fetchall()
            ]
            for table in (
                "ext_channel_identity",
                "ext_watch_event",
                "ext_watch",
                "ext_watch_install",
                "ext_install",
            ):
                conn.execute(
                    f"DELETE FROM {table} WHERE install_id = ?", (self.install,)
                )
            for user_id in ids + self.extra_user_ids:
                conn.execute("DELETE FROM `user` WHERE id = ?", (user_id,))

    def ensure(self, ref=None, nickname="安装昵称"):
        with self.get_conn() as conn:
            return self.channel.ensure_channel_identity(
                conn, self.install, ref, nickname
            )

    def mappings(self):
        with self.get_conn() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM ext_channel_identity WHERE install_id = ? "
                    "ORDER BY client_ref",
                    (self.install,),
                ).fetchall()
            ]

    def user(self, user_id):
        with self.get_conn() as conn:
            return dict(
                conn.execute("SELECT * FROM `user` WHERE id = ?", (user_id,)).fetchone()
            )

    def counts(self):
        with self.get_conn() as conn:
            return tuple(
                conn.execute(f"SELECT COUNT(*) FROM `{table}`").fetchone()[0]
                for table in ("user", "ext_channel_identity")
            )

    def watch_data(self, **overrides):
        return {
            "symbol": "600570",
            "condition": {"type": "price_below", "value": 20},
            "condition_text": "跌破20",
            "notify": {
                "type": "dingtalk",
                "webhook": "https://oapi.dingtalk.com/robot/send?access_token=fixture",
            },
            **overrides,
        }

    def test_identity_exact_utf8_and_fallback(self):
        for ref in (None, ""):
            self.assertEqual(
                self.channel.identity_for(self.install, ref), f"install:{self.install}"
            )
        for ref in ("Agent-01", "用户甲", "client "):
            self.assertEqual(
                self.channel.identity_for(self.install, ref),
                f"client:{self.install}:{ref}",
            )

    def test_user_fields_masking_and_no_password_login(self):
        from app.auth import _NO_PASSWORD_MARK, verify_password

        for ref in (None, "client-private-full-reference", "Z", "用户甲" * 21):
            with self.subTest(ref=ref):
                user_id = self.ensure(ref)
                row = self.user(user_id)
                identity = (
                    f"client:{self.install}:{ref}" if ref else f"install:{self.install}"
                )
                digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
                self.assertEqual(row["username"], "ch-" + digest[:20])
                self.assertEqual(row["account_kind"], "ch_client")
                self.assertEqual(row["external_id_hash"], digest)
                self.assertEqual(row["display_name"], "安装昵称")
                self.assertEqual(row["password_hash"], _NO_PASSWORD_MARK)
                self.assertFalse(
                    verify_password("fixture-secret", row["password_hash"])
                )
                self.assertFalse(
                    verify_password(_NO_PASSWORD_MARK, row["password_hash"])
                )
                self.assertNotIn(self.install, row["external_id_masked"])
                if ref:
                    self.assertNotIn(ref, row["external_id_masked"])
                self.assertLessEqual(len(row["external_id_masked"]), 24)

    def test_repeated_upsert_and_empty_ref_share_one_user(self):
        user_id = self.ensure()
        for ref in (None, "", None, ""):
            self.assertEqual(self.ensure(ref), user_id)
        mappings = self.mappings()
        self.assertEqual(len(mappings), 1)
        self.assertEqual(mappings[0]["client_ref"], "")
        with self.get_conn() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM `user` WHERE external_id_hash = ?",
                    (self.user(user_id)["external_id_hash"],),
                ).fetchone()[0],
                1,
            )

    def test_duplicate_updates_last_seen_but_preserves_creation(self):
        user_id = self.ensure("stable")
        created = self.mappings()[0]["created_at"]
        with self.get_conn() as conn:
            conn.execute(
                "UPDATE ext_channel_identity SET last_seen_at = '2000-01-01' WHERE user_id = ?",
                (user_id,),
            )
            conn.execute(
                "UPDATE `user` SET last_seen_at = '2000-01-01' WHERE id = ?", (user_id,)
            )
        self.assertEqual(self.ensure("stable"), user_id)
        self.assertEqual(self.mappings()[0]["created_at"], created)
        self.assertNotEqual(self.mappings()[0]["last_seen_at"], "2000-01-01")
        self.assertNotEqual(self.user(user_id)["last_seen_at"], "2000-01-01")

    def test_mapping_keys_preserve_case_and_trailing_space(self):
        refs = ["Client", "client", "client ", "客户" * 32]
        ids = [self.ensure(ref) for ref in refs]
        self.assertEqual(len(set(ids)), len(refs))
        self.assertEqual({row["client_ref"] for row in self.mappings()}, set(refs))

    def test_concurrent_upsert_returns_one_user_and_mapping(self):
        barrier = threading.Barrier(8)

        def run(_):
            with self.get_conn() as conn:
                # Establish a transaction before racing, including repeatable-read snapshots.
                conn.execute("SELECT COUNT(*) FROM `user`").fetchone()
                barrier.wait(timeout=10)
                return self.channel.ensure_channel_identity(
                    conn, self.install, "same-client"
                )

        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(run, range(8)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(len(self.mappings()), 1)
        self.assertEqual(self.mappings()[0]["user_id"], ids[0])

    def test_concurrent_register_and_watch_retries(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(
                pool.map(lambda _: self.store.register(self.registration), range(8))
            )
        self.assertTrue(all(row == results[0] for row in results))
        with ThreadPoolExecutor(max_workers=8) as pool:
            watches = list(
                pool.map(
                    lambda _: self.store.create_watch(
                        self.install, self.watch_data(client_ref="stable")
                    ),
                    range(8),
                )
            )
        self.assertEqual(len({row["watch_id"] for row in watches}), 1)
        self.assertEqual(len(self.mappings()), 2)

    def test_register_fallback_then_client_mapping(self):
        result = self.store.register(self.registration)
        self.assertEqual(result, {"install_id": self.install, "quota_watch": 10})
        fallback = self.mappings()[0]["user_id"]
        self.store.create_watch(self.install, self.watch_data(client_ref="stable"))
        self.store.create_watch(self.install, self.watch_data())
        rows = self.mappings()
        self.assertEqual({row["client_ref"] for row in rows}, {"", "stable"})
        self.assertEqual(rows[0]["user_id"], fallback)
        self.assertNotEqual(rows[1]["user_id"], fallback)

    def test_register_nullable_nickname(self):
        self.store.register({**self.registration, "display_name": None})
        self.assertIsNone(self.user(self.mappings()[0]["user_id"])["display_name"])

    def test_disabled_helper_returns_before_hash_or_sql(self):
        for value in (None, "off", "0", "false", "", "unknown"):
            with self.subTest(value=value), patch.dict(os.environ):
                if value is None:
                    os.environ.pop("MYFUND_CHANNEL_IDENTITY", None)
                else:
                    os.environ["MYFUND_CHANNEL_IDENTITY"] = value
                conn = Mock()
                with patch.object(
                    self.channel,
                    "identity_for",
                    side_effect=AssertionError("must skip"),
                ):
                    self.assertIsNone(
                        self.channel.ensure_channel_identity(
                            conn, self.install, "client"
                        )
                    )
                conn.assert_not_called()
                self.assertEqual(conn.mock_calls, [])

    def test_disabled_store_skips_helper_and_adds_no_sql(self):
        before = self.counts()
        queries = []

        @contextmanager
        def traced_conn():
            with self.get_conn() as conn:
                proxy = Mock(wraps=conn)
                yield proxy
                queries.extend(call.args[0] for call in proxy.execute.call_args_list)

        for value in (None, "off", "0", "false"):
            with self.subTest(value=value), patch.dict(os.environ):
                if value is None:
                    os.environ.pop("MYFUND_CHANNEL_IDENTITY", None)
                else:
                    os.environ["MYFUND_CHANNEL_IDENTITY"] = value
                with (
                    patch.object(
                        self.channel,
                        "ensure_channel_identity",
                        side_effect=AssertionError("must skip"),
                    ) as helper,
                    patch.object(self.store, "get_conn", traced_conn),
                ):
                    queries.clear()
                    self.store.register(self.registration)
                    self.assertEqual(
                        len(queries), 4
                    )  # install INSERT, credential SELECT, profile INSERT, quota SELECT.
                    queries.clear()
                    self.store.create_watch(
                        self.install, self.watch_data(client_ref=str(value))
                    )
                    self.assertEqual(
                        len(queries), 6
                    )  # lock, ref lookup, profile lock, count, INSERT, read.
                    queries.clear()
                    self.store.create_watch(self.install, {"client_ref": str(value)})
                    self.assertEqual(
                        len(queries), 2
                    )  # Original lock + idempotency lookup.
                    helper.assert_not_called()
        self.assertEqual(self.counts(), before)

    def skillpay_user(self) -> int:
        ext_id_hash = hashlib.sha256(uuid.uuid4().hex.encode("utf-8")).hexdigest()
        with self.get_conn() as conn:
            conn.execute(
                "INSERT INTO `user` (username, password_hash, role, account_kind, "
                "external_id_hash, external_id_masked, display_name) "
                "VALUES (?, '!', 'user', 'skillpay', ?, 'abc***', 'SkillPay 用户 abc***')",
                ("skillpay-" + ext_id_hash[:20], ext_id_hash),
            )
            return int(
                conn.execute(
                    "SELECT id FROM `user` WHERE external_id_hash = ?", (ext_id_hash,)
                ).fetchone()[0]
            )

    def test_legacy_skillpay_and_install_are_unchanged(self):
        legacy_id = self.skillpay_user()
        self.extra_user_ids.append(legacy_id)
        legacy = self.user(legacy_id)
        self.assertTrue(legacy["username"].startswith("skillpay-"))
        self.assertEqual(legacy["account_kind"], "skillpay")
        with patch.dict(os.environ, MYFUND_CHANNEL_IDENTITY="off"):
            self.store.register(self.registration)
            old_watch = self.store.create_watch(
                self.install, self.watch_data(client_ref="OldClient")
            )
        with self.get_conn() as conn:
            original = dict(
                conn.execute(
                    "SELECT * FROM ext_install WHERE install_id = ?", (self.install,)
                ).fetchone()
            )
        self.assertEqual(self.mappings(), [])
        self.store.register({**self.registration, "display_name": "重试不得覆盖"})
        replay = self.store.create_watch(self.install, {"client_ref": "oldclient"})
        self.assertEqual(replay, {**old_watch, "idempotent": True})
        self.assertEqual(
            {row["client_ref"] for row in self.mappings()}, {"", "OldClient"}
        )
        for row in self.mappings():
            self.assertEqual(self.user(row["user_id"])["display_name"], "安装昵称")
        self.assertEqual(self.user(legacy_id), legacy)
        with self.get_conn() as conn:
            self.assertEqual(
                dict(
                    conn.execute(
                        "SELECT * FROM ext_install WHERE install_id = ?",
                        (self.install,),
                    ).fetchone()
                ),
                original,
            )

    def test_invalid_requests_do_not_create_identities(self):
        self.store.register(self.registration)
        before = self.counts()
        with patch.object(
            self.channel,
            "ensure_channel_identity",
            side_effect=AssertionError("must skip"),
        ) as helper:
            with self.assertRaises(self.store.WatchError):
                self.store.register({**self.registration, "secret": "wrong"})
            for data in ({"client_ref": "invalid"}, self.watch_data(client_ref="")):
                with self.assertRaises(self.store.WatchError):
                    self.store.create_watch(self.install, data)
            with self.get_conn() as conn:
                conn.execute(
                    "UPDATE ext_watch_install SET quota_watch = 0 WHERE install_id = ?",
                    (self.install,),
                )
            with self.assertRaises(self.store.WatchError):
                self.store.create_watch(
                    self.install, self.watch_data(client_ref="over-quota")
                )
            helper.assert_not_called()
        self.assertEqual(self.counts(), before)

    def test_registration_and_identity_roll_back_together(self):
        before = self.counts()
        original = self.channel.ensure_channel_identity

        def fail(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("rollback test")

        with (
            patch.object(self.channel, "ensure_channel_identity", side_effect=fail),
            self.assertRaisesRegex(RuntimeError, "rollback test"),
        ):
            self.store.register(self.registration)
        self.assertEqual(self.counts(), before)
        with self.get_conn() as conn:
            self.assertIsNone(
                conn.execute(
                    "SELECT * FROM ext_install WHERE install_id = ?", (self.install,)
                ).fetchone()
            )

    def test_schema_is_additive_and_repeatable(self):
        from app.schema_mysql import (
            EXT_CHANNEL_IDENTITY_MYSQL_DDL,
            MYSQL_SCHEMA,
            MYSQL_TABLES,
        )

        self.store.register(self.registration)
        before = self.mappings()
        user = self.user(before[0]["user_id"])
        self.assertIn(EXT_CHANNEL_IDENTITY_MYSQL_DDL, MYSQL_SCHEMA)
        self.assertIn("ext_channel_identity", MYSQL_TABLES)
        with self.get_conn() as conn:
            for _ in range(2):
                conn.executescript_native(EXT_CHANNEL_IDENTITY_MYSQL_DDL)
        self.assertEqual(self.mappings(), before)
        self.assertEqual(self.user(user["id"]), user)


if __name__ == "__main__":
    unittest.main()
