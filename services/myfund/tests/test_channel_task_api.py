"""Channel task projection: real local MariaDB and JWT, no lifespan/upstream calls."""

from __future__ import annotations

import hashlib
import json
import os
import unittest
import uuid
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

BASE = "/api/automations/channel"
EMPTY = {"items": [], "meta": {"unclaimed_installs": 0, "claimed_installs": 0}}
TOP_FIELDS = {
    "id",
    "source",
    "readonly",
    "name",
    "description",
    "symbols",
    "schedule_type",
    "schedule_value",
    "timezone",
    "enabled",
    "status",
    "notify_channel",
    "notify_configured",
    "prompt",
    "executing",
    "channel",
}
CHANNEL_FIELDS = {
    "watch_id",
    "market",
    "condition_kind",
    "condition_text",
    "interval_sec",
    "notify_type",
    "last_checked_at",
    "last_hit_at",
    "hit_count",
    "notify_count_today",
    "install",
    "quota",
    "created_at",
}


class ChannelTaskApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if (
            os.environ.get("DB_ENGINE") != "mysql"
            or os.environ.get("MYFUND_DB_NAME") != "myfund_test_local"
            or os.environ.get("MYFUND_DB_HOST") not in ("localhost", "127.0.0.1", "::1")
        ):
            raise RuntimeError("Use run_tests.sh against local myfund_test_local only")
        from app import automation, channel_task_visibility, config
        from app.db import get_conn
        from app.main import app

        if (
            config.MYFUND_DB_NAME != "myfund_test_local"
            or config.MYFUND_DB_HOST not in ("localhost", "127.0.0.1", "::1")
        ):
            raise RuntimeError("Resolved DB configuration is not local test DB")
        cls.app, cls.api, cls.automation = app, channel_task_visibility, automation
        cls.get_conn = staticmethod(get_conn)
        with get_conn() as conn:
            if conn.execute("SELECT DATABASE()").fetchone()[0] != "myfund_test_local":
                raise RuntimeError("Unexpected connected DB")
            from app.ext_install import migrate_legacy_install_columns

            migrate_legacy_install_columns(conn)

    def setUp(self):
        self.enterContext(
            patch.dict(
                os.environ,
                MYFUND_CHANNEL_IDENTITY="on",
                MYFUND_CHANNEL_TASK_VISIBILITY="on",
            )
        )
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.installs, self.users = [], []
        self.addCleanup(self.clean)
        self.owner = self.new_owner()
        self.other = self.new_owner()
        self.install = self.new_install(self.owner)
        self.watch = self.new_watch(self.install)

    def clean(self):
        with self.get_conn() as conn:
            for install in self.installs:
                for table in (
                    "ext_watch_event",
                    "ext_channel_identity",
                    "ext_install_claim",
                    "ext_watch",
                    "ext_watch_install",
                    "ext_install",
                ):
                    conn.execute(
                        f"DELETE FROM {table} WHERE install_id = ?", (install,)
                    )
            for owner in self.users:
                conn.execute("DELETE FROM `user` WHERE id = ?", (owner,))

    def new_owner(self, kind="local"):
        with self.get_conn() as conn:
            owner = conn.execute(
                "INSERT INTO `user` (username, password_hash, account_kind) VALUES (?, ?, ?)",
                ("channel-task-test-" + uuid.uuid4().hex, "!no-password!", kind),
            ).lastrowid
        self.users.append(owner)
        return owner

    def new_install(self, owner=None, status="active"):
        install = "ins_" + uuid.uuid4().hex
        self.installs.append(install)
        with self.get_conn() as conn:
            conn.execute(
                "INSERT INTO ext_install "
                "(install_id, secret_hash, display_name, status, created_at) "
                "VALUES (?, ?, '测试设备', ?, '2026-09-24 12:00:00')",
                (install, "a" * 64, status),
            )
            conn.execute(
                "INSERT INTO ext_watch_install "
                "(install_id, quota_watch, qq_secret_enc, fs_secret_enc, "
                "qq_user_openid, fs_user_openid, qq_bind_key) "
                "VALUES (?, 10, ?, ?, ?, ?, ?)",
                (install, *(["private-fixture"] * 5)),
            )
            if owner is not None:
                conn.execute(
                    "INSERT INTO ext_install_claim (install_id, owner_user_id, claimed_at) "
                    "VALUES (?, ?, '2026-09-24 12:00:00')",
                    (install, owner),
                )
        return install

    def new_watch(
        self,
        install,
        *,
        status="enabled",
        notify="dingtalk",
        created="2026-09-24T13:42:11+08:00",
        notify_date=None,
    ):
        watch = "w_" + uuid.uuid4().hex[:24]
        with self.get_conn() as conn:
            conn.execute(
                "INSERT INTO ext_watch (watch_id, install_id, client_ref, symbol, market, "
                "condition_json, condition_text, notify_json, status, interval_sec, "
                "last_checked_at, last_hit_at, hit_count, notify_count_today, notify_date, "
                "created_at, updated_at) VALUES (?, ?, ?, '03330', 'HK', ?, '价格低于 20', "
                "?, ?, 60, '2026-09-24T16:52:53+08:00', NULL, 7, 3, ?, ?, ?)",
                (
                    watch,
                    install,
                    "private-client-" + watch,
                    json.dumps({"type": "price_below", "value": 20}),
                    json.dumps(
                        {
                            "type": notify,
                            "webhook": "https://fixture.invalid/private",
                            "secret": "private-fixture",
                            "user_id": 123,
                            "channel_id": 456,
                        }
                    ),
                    status,
                    notify_date
                    or datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
                    created,
                    created,
                ),
            )
        return watch

    def auth(self, owner=None):
        from app.auth import create_token

        return {
            "Authorization": "Bearer "
            + create_token(owner or self.owner, "channel-task-test", token_version=0)
        }

    def get(self, suffix="", owner=None, **kwargs):
        return self.client.get(BASE + suffix, headers=self.auth(owner), **kwargs)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.json()["detail"]["code"], code)

    @contextmanager
    def readonly_queries(self):
        statements = []

        @contextmanager
        def connect():
            with self.get_conn() as conn:
                execute = conn.execute

                def read(sql, params=None):
                    self.assertTrue(sql.lstrip().upper().startswith("SELECT"), sql)
                    statements.append((sql, params))
                    return execute(sql, params)

                with patch.object(conn, "execute", side_effect=read):
                    yield conn

        with patch.object(self.api, "get_conn", side_effect=connect):
            yield statements

    def test_owner_resolution_complete_mapping_and_readonly_queries(self):
        # A channel identity points elsewhere; only the install claim grants access.
        with self.get_conn() as conn:
            conn.execute(
                "INSERT INTO ext_channel_identity "
                "(install_id, client_ref, user_id, created_at, last_seen_at) "
                "VALUES (?, '', ?, '2026-09-24', '2026-09-24')",
                (self.install, self.other),
            )
        with self.readonly_queries() as queries:
            response = self.get()
            detail = self.get("/" + self.watch)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(set(response.json()), {"items", "meta"})
        self.assertEqual(
            set(response.json()["meta"]), {"unclaimed_installs", "claimed_installs"}
        )
        self.assertEqual(response.json()["meta"]["claimed_installs"], 1)
        item = response.json()["items"][0]
        self.assertEqual(detail.json(), item)
        self.assertEqual(
            item,
            {
                "id": "ext:" + self.watch,
                "source": "channel",
                "readonly": True,
                "name": "03330 价格低于 20",
                "description": "由盯盘宝创建",
                "symbols": ["03330"],
                "schedule_type": "interval",
                "schedule_value": "60s",
                "timezone": "Asia/Shanghai",
                "enabled": True,
                "status": "active",
                "notify_channel": "dingtalk",
                "notify_configured": True,
                "prompt": "",
                "executing": False,
                "channel": {
                    "watch_id": self.watch,
                    "market": "HK",
                    "condition_kind": "price_below",
                    "condition_text": "价格低于 20",
                    "interval_sec": 60,
                    "notify_type": "dingtalk",
                    "last_checked_at": "2026-09-24 16:52:53",
                    "last_hit_at": None,
                    "hit_count": 7,
                    "notify_count_today": 3,
                    "install": {
                        "install_masked": "ins#"
                        + hashlib.sha256(self.install.encode()).hexdigest()[:6]
                        + "…",
                        "display_name": "测试设备",
                        "status": "active",
                    },
                    "quota": {"used": 1, "limit": 10},
                    "created_at": "2026-09-24 13:42:11",
                },
            },
        )
        claim_query = next(
            i for i, (q, _) in enumerate(queries) if "WHERE owner_user_id" in q
        )
        watch_query = next(
            i for i, (q, _) in enumerate(queries) if "FROM ext_watch" in q
        )
        self.assertLess(claim_query, watch_query)
        self.assertEqual(queries[claim_query][1], (self.owner,))
        self.assertEqual(list(queries[watch_query][1]), [self.install])
        self.assertTrue(
            all(
                " JOIN " not in q.upper()
                for q, _ in queries
                if "ext_install_claim" in q
            )
        )
        print(
            "LIST_EXAMPLE GET "
            + BASE
            + " -> 200 "
            + json.dumps(response.json(), ensure_ascii=False)
        )
        print(
            "DETAIL_EXAMPLE GET "
            + BASE
            + "/"
            + self.watch
            + " -> 200 "
            + json.dumps(detail.json(), ensure_ascii=False)
        )

    def test_unclaimed_and_foreign_are_invisible_and_indistinguishable(self):
        unclaimed = self.new_watch(self.new_install())
        foreign = self.new_watch(self.new_install(self.other))
        self.assertEqual(
            [i["id"] for i in self.get().json()["items"]], ["ext:" + self.watch]
        )
        responses = [self.get("/" + w) for w in (unclaimed, foreign, "w_missing")]
        responses.append(self.get("/" + self.watch, owner=self.other))
        for response in responses:
            self.assert_error(response, 404, "CHANNEL_WATCH_NOT_FOUND")
            self.assertEqual(response.json(), responses[0].json())

    def test_meta_counts_global_unclaimed_installs_including_empty_disabled(self):
        baseline = self.get().json()["meta"]["unclaimed_installs"]
        self.new_install()
        self.new_install(status="disabled")
        self.new_install(self.other)
        self.assertEqual(self.get().json()["meta"]["unclaimed_installs"], baseline + 2)
        self.assertEqual(
            self.get(owner=self.other).json()["meta"]["unclaimed_installs"],
            baseline + 2,
        )

    def test_meta_counts_owner_claims_including_empty_disabled_installs(self):
        response = self.get(owner=self.other)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["items"], [])
        self.assertEqual(response.json()["meta"]["claimed_installs"], 0)
        self.new_install(self.other)
        self.new_install(self.other, status="disabled")
        self.new_install()
        for params in ({}, {"install": "ins#missing…"}):
            with self.subTest(params=params):
                response = self.get(owner=self.other, params=params)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["items"], [])
                self.assertEqual(response.json()["meta"]["claimed_installs"], 2)
                self.assertIsInstance(response.json()["meta"]["claimed_installs"], int)
        self.assertEqual(self.get().json()["meta"]["claimed_installs"], 1)

    def test_claimed_install_without_watch_is_not_a_watch_task(self):
        owner = self.new_owner()
        self.new_install(owner)
        response = self.get(owner=owner)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["items"], [])
        self.assertEqual(response.json()["meta"]["claimed_installs"], 1)
        self.assertNotIn("由盯盘宝创建", response.text)

    def test_multiple_installs_masks_filters_states_and_quota(self):
        second = self.new_install(self.owner)
        paused = self.new_watch(second, status="paused", notify="feishu")
        deleted = self.new_watch(second, status="deleted")
        disabled = self.new_watch(self.new_install(self.owner, status="disabled"))
        items = self.get().json()["items"]
        self.assertEqual(
            {i["id"] for i in items}, {"ext:" + self.watch, "ext:" + paused}
        )
        item = next(i for i in items if i["id"] == "ext:" + paused)
        self.assertFalse(item["enabled"])
        self.assertEqual(item["status"], "paused")
        self.assertEqual(item["notify_channel"], "feishu")
        self.assertEqual(item["channel"]["quota"], {"used": 1, "limit": 10})
        self.assertEqual(
            len({i["channel"]["install"]["install_masked"] for i in items}), 2
        )
        self.assertEqual(
            self.get(
                params={"install": item["channel"]["install"]["install_masked"]}
            ).json()["items"],
            [item],
        )
        self.assertEqual(self.get(params={"install": second}).json()["items"], [])
        for watch in (deleted, disabled):
            self.assert_error(self.get("/" + watch), 404, "CHANNEL_WATCH_NOT_FOUND")

    def test_quota_counts_nine_live_and_one_deleted_in_detail(self):
        for _ in range(8):
            self.new_watch(self.install, status="paused")
        self.new_watch(self.install, status="deleted")
        self.assertEqual(
            self.get("/" + self.watch).json()["channel"]["quota"],
            {"used": 9, "limit": 10},
        )

    def test_legacy_watch_install_case_uses_canonical_owner_and_quota(self):
        legacy = self.new_watch(self.install.upper())
        detail = self.get("/" + legacy)
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["channel"]["quota"], {"used": 2, "limit": 10})
        self.assertEqual(len(self.get().json()["items"]), 2)
        self.assert_error(
            self.get("/" + legacy, owner=self.other), 404, "CHANNEL_WATCH_NOT_FOUND"
        )

    def test_default_and_off_are_zero_channel_queries(self):
        for value in (None, "off"):
            with self.subTest(value=value), patch.dict(os.environ):
                if value is None:
                    os.environ.pop("MYFUND_CHANNEL_TASK_VISIBILITY", None)
                else:
                    os.environ["MYFUND_CHANNEL_TASK_VISIBILITY"] = value
                with patch.object(
                    self.api,
                    "get_conn",
                    side_effect=AssertionError("channel DB accessed while off"),
                ) as connect:
                    response = self.get()
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json(), EMPTY)
                    self.assert_error(
                        self.get("/" + self.watch), 404, "CHANNEL_WATCH_NOT_FOUND"
                    )
                    connect.assert_not_called()

    def test_identity_off_and_visibility_off_precedence(self):
        with (
            patch.dict(os.environ, MYFUND_CHANNEL_IDENTITY="off"),
            patch.object(
                self.api,
                "get_conn",
                side_effect=AssertionError("DB accessed without identity"),
            ),
        ):
            self.assert_error(self.get(), 503, "CHANNEL_IDENTITY_DISABLED")
            self.assert_error(
                self.get("/" + self.watch), 503, "CHANNEL_IDENTITY_DISABLED"
            )
            with patch.dict(os.environ, MYFUND_CHANNEL_TASK_VISIBILITY="off"):
                self.assertEqual(self.get().json(), EMPTY)
                self.assert_error(
                    self.get("/" + self.watch), 404, "CHANNEL_WATCH_NOT_FOUND"
                )

    def test_nonlocal_owner_unavailable_and_disabled_after_auth(self):
        channel_user = self.new_owner("ch_client")
        self.new_watch(self.new_install(channel_user))
        self.assertEqual(self.get(owner=channel_user).json(), EMPTY)
        self.assert_error(
            self.get("/" + self.watch, owner=channel_user), 403, "OWNER_UNAVAILABLE"
        )
        from app.auth import get_current_user

        # The shared JWT dependency already rejects disabled accounts (403).
        # Exercise the read path's defensive check for disablement after authentication.
        with self.get_conn() as conn:
            conn.execute("UPDATE `user` SET enabled = 0 WHERE id = ?", (self.owner,))
        self.assertEqual(self.get().status_code, 403)
        with patch.dict(
            self.app.dependency_overrides,
            {get_current_user: lambda: {"id": self.owner}},
        ):
            self.assertEqual(self.get().json(), EMPTY)
            self.assert_error(self.get("/" + self.watch), 403, "OWNER_UNAVAILABLE")

    def test_response_field_whitelist_and_sensitive_values(self):
        self.new_watch(self.install, notify="qq")
        with self.get_conn() as conn:
            conn.execute(
                "INSERT INTO ext_watch_event (watch_id, install_id, checked_at, result, "
                "payload_json, created_at) VALUES (?, ?, '2026-09-24', 'hit', ?, '2026-09-24')",
                (
                    self.watch,
                    self.install,
                    json.dumps({"private-event": "private-fixture"}),
                ),
            )
        bodies = [self.get().json(), self.get("/" + self.watch).json()]
        items = bodies[0]["items"] + [bodies[1]]
        for item in items:
            self.assertEqual(set(item), TOP_FIELDS)
            self.assertEqual(set(item["channel"]), CHANNEL_FIELDS)
            self.assertEqual(
                set(item["channel"]["install"]),
                {"install_masked", "display_name", "status"},
            )
            self.assertEqual(set(item["channel"]["quota"]), {"used", "limit"})

        def keys(value):
            if isinstance(value, dict):
                return set(value).union(*(keys(v) for v in value.values()))
            if isinstance(value, list):
                return set().union(*(keys(v) for v in value))
            return set()

        forbidden = {
            "secret",
            "webhook",
            "secret_hash",
            "install_id",
            "client_ref",
            "payload",
            "payload_json",
            "user_id",
            "channel_id",
            "notify_json",
            "qq_secret_enc",
            "fs_secret_enc",
            "qq_user_openid",
            "fs_user_openid",
            "qq_bind_key",
        }
        self.assertFalse(keys(bodies) & forbidden)
        text = json.dumps(bodies)
        for private in (
            self.install,
            "private-fixture",
            "private-client-",
            "private-event",
            "fixture.invalid",
        ):
            self.assertNotIn(private, text)

    def test_all_task_write_routes_reject_prefix_before_validation_without_db(self):
        routes = [
            r
            for r in (
                *self.automation.router.routes,
                *self.automation.cancel_v1_router.routes,
            )
            if "{task_id}" in r.path and r.methods & {"POST", "PUT", "PATCH", "DELETE"}
        ]
        self.assertGreaterEqual(len(routes), 12)
        with (
            patch.object(
                self.automation,
                "get_conn",
                side_effect=AssertionError("write handler entered"),
            ),
            patch.object(
                self.api, "get_conn", side_effect=AssertionError("channel DB accessed")
            ),
        ):
            for route in routes:
                for method in route.methods & {"POST", "PUT", "PATCH", "DELETE"}:
                    with self.subTest(path=route.path, method=method):
                        response = self.client.request(
                            method,
                            route.path.replace("{task_id}", "ext:" + self.watch),
                            headers=self.auth(),
                            json={},
                        )
                        self.assert_error(response, 400, "CHANNEL_TASK_READONLY")
                        self.assertIn("原对话", response.json()["detail"]["message"])
        with patch.dict(os.environ, MYFUND_CHANNEL_TASK_VISIBILITY="off"):
            self.assert_error(
                self.client.delete(
                    "/api/automations/ext:" + self.watch, headers=self.auth()
                ),
                400,
                "CHANNEL_TASK_READONLY",
            )

    def test_existing_task_id_validation_and_not_found_unchanged(self):
        self.assertEqual(
            self.client.post(
                "/api/automations/not-an-integer/run", headers=self.auth()
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.delete(
                "/api/automations/999999999999", headers=self.auth()
            ).status_code,
            404,
        )

    def test_time_normalization_sorting_and_notification_day(self):
        newer = self.new_watch(
            self.install, created="2026-09-24 14:00:00", notify_date="2000-01-01"
        )
        with self.get_conn() as conn:
            conn.execute(
                "UPDATE ext_watch SET last_hit_at = '2026-09-24T08:00:00Z', "
                "last_checked_at = '2026-09-24 16:01:02' WHERE watch_id = ?",
                (newer,),
            )
        items = self.get().json()["items"]
        self.assertEqual(
            [i["id"] for i in items], ["ext:" + newer, "ext:" + self.watch]
        )
        channel = items[0]["channel"]
        self.assertEqual(channel["created_at"], "2026-09-24 14:00:00")
        self.assertEqual(channel["last_checked_at"], "2026-09-24 16:01:02")
        self.assertEqual(channel["last_hit_at"], "2026-09-24 16:00:00")
        self.assertEqual(channel["notify_count_today"], 0)
        self.assertEqual(items[1]["channel"]["notify_count_today"], 3)

    def test_jwt_required_and_no_claim_owner(self):
        self.assertEqual(self.client.get(BASE).status_code, 401)
        self.assertEqual(self.client.get(BASE + "/" + self.watch).status_code, 401)
        self.assertEqual(self.get(owner=self.other).json()["items"], [])
        self.assertEqual(
            self.client.post("/api/automations/ext:" + self.watch + "/run").status_code,
            401,
        )


if __name__ == "__main__":
    unittest.main()
