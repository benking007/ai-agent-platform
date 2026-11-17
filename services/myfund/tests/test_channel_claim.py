"""Step B: real local MariaDB, real JWT/HMAC and offline skill CLI transport."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

SERVICE = Path(__file__).resolve().parents[2] / "invstbot"
SKILL = Path(
    os.getenv("MYFUND_WATCH_SKILL_DIR", str(SERVICE / "skills" / "myfund-watch"))
)


class ChannelClaimTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if (
            os.environ.get("DB_ENGINE") != "mysql"
            or os.environ.get("MYFUND_DB_NAME") != "myfund_test_local"
            or os.environ.get("MYFUND_DB_HOST") not in ("localhost", "127.0.0.1", "::1")
        ):
            raise RuntimeError("Use run_tests.sh against local myfund_test_local only")
        from app import channel_claim, config, ext_watch_store
        from app.db import get_conn
        from myfund_legacy.main import app

        if (
            config.MYFUND_DB_NAME != "myfund_test_local"
            or config.MYFUND_DB_HOST not in ("localhost", "127.0.0.1", "::1")
        ):
            raise RuntimeError("Resolved DB configuration is not local test DB")
        cls.claims, cls.store, cls.app = channel_claim, ext_watch_store, app
        cls.get_conn = staticmethod(get_conn)
        with get_conn() as conn:
            if conn.execute("SELECT DATABASE()").fetchone()[0] != "myfund_test_local":
                raise RuntimeError("Unexpected connected DB")
            from app.ext_install import migrate_legacy_install_columns

            migrate_legacy_install_columns(conn)

    def setUp(self):
        self.enterContext(patch.dict(os.environ, MYFUND_CHANNEL_IDENTITY="on"))
        self.client = TestClient(self.app)
        # No lifespan: never start schedulers or make upstream calls.
        self.addCleanup(self.client.close)
        self.installs, self.owners = [], []
        self.addCleanup(self.clean)
        with self.get_conn() as conn:
            conn.execute("DELETE FROM ext_claim_rate")
        self.owner = self.new_owner()
        self.install = self.register()

    def clean(self):
        with self.get_conn() as conn:
            for install in self.installs:
                ids = [
                    r[0]
                    for r in conn.execute(
                        "SELECT user_id FROM ext_channel_identity WHERE install_id = ?",
                        (install,),
                    ).fetchall()
                ]
                for table in (
                    "ext_install_claim",
                    "ext_channel_identity",
                    "ext_watch_event",
                    "ext_watch",
                    "ext_watch_install",
                    "ext_install",
                ):
                    conn.execute(
                        f"DELETE FROM {table} WHERE install_id = ?", (install,)
                    )
                for user_id in ids:
                    conn.execute("DELETE FROM `user` WHERE id = ?", (user_id,))
            for user_id in self.owners:
                conn.execute(
                    "DELETE FROM ext_claim_code WHERE owner_user_id = ?", (user_id,)
                )
                conn.execute("DELETE FROM `user` WHERE id = ?", (user_id,))
            conn.execute("DELETE FROM ext_claim_rate")

    def new_owner(self, kind="local"):
        with self.get_conn() as conn:
            user_id = conn.execute(
                "INSERT INTO `user` (username, password_hash, account_kind) VALUES (?, ?, ?)",
                ("claim-test-" + uuid.uuid4().hex, "!no-password!", kind),
            ).lastrowid
        self.owners.append(user_id)
        return user_id

    def register(self):
        install = "ins_" + uuid.uuid4().hex
        self.installs.append(install)
        response = self.client.post(
            "/ext/v1/install/register",
            json={
                "install_id": install,
                "secret": "fixture-secret",
                "display_name": "认领测试",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        return install

    def auth(self, owner=None):
        from app.auth import create_token

        owner = owner or self.owner
        return {
            "Authorization": "Bearer "
            + create_token(owner, "claim-test", token_version=0)
        }

    def generate(self, owner=None, client=None):
        return (client or self.client).post(
            "/api/user/channel-claim-code", headers=self.auth(owner)
        )

    def code(self, owner=None):
        response = self.generate(owner)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        data = response.json()["data"]
        self.assertRegex(data["code"], r"^[0-9]{6}$")
        self.assertEqual(data["expires_in"], 600)
        return data["code"]

    def signed(self, path, data, install=None, *, client=None, bad_sign=False):
        raw = json.dumps(data, ensure_ascii=False).encode()
        ts = str(int(time.time()))
        headers = {
            "content-type": "application/json",
            "x-install-id": install or self.install,
            "x-install-ts": ts,
            "x-install-sign": self.store.signature(
                hashlib.sha256(b"fixture-secret").hexdigest(), ts, "POST", path, raw
            ),
        }
        if bad_sign:
            headers["x-install-sign"] = "invalid"
        return (client or self.client).post(path, content=raw, headers=headers)

    def claim(self, code, install=None, **kwargs):
        return self.signed("/ext/v1/install/claim", {"code": code}, install, **kwargs)

    def watch(self, ref, install=None):
        response = self.signed(
            "/ext/v1/watch",
            {
                "symbol": "600570",
                "condition": {"type": "price_below", "value": 20},
                "condition_text": "跌破20",
                "client_ref": ref,
                "notify": {
                    "type": "dingtalk",
                    "webhook": "https://oapi.dingtalk.com/robot/send?access_token=fixture",
                },
            },
            install,
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["data"]

    def mappings(self, install=None):
        with self.get_conn() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT i.client_ref, i.user_id, c.owner_user_id, c.claimed_at "
                    "FROM ext_channel_identity i LEFT JOIN ext_install_claim c "
                    "ON c.install_id = i.install_id WHERE i.install_id = ? ORDER BY i.client_ref",
                    (install or self.install,),
                ).fetchall()
            ]

    def code_row(self, code):
        with self.get_conn() as conn:
            return dict(
                conn.execute(
                    "SELECT * FROM ext_claim_code WHERE code_hash = ?",
                    (self.claims.code_hash(code),),
                ).fetchone()
            )

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.json()["code"], code)
        self.assertRegex(response.json()["detail"], r"[\u4e00-\u9fff]")

    def test_end_to_end(self):
        self.watch("client-before-claim")
        code = self.code()
        row = self.code_row(code)
        self.assertEqual(
            datetime.fromisoformat(row["expires_at"])
            - datetime.fromisoformat(row["created_at"]),
            timedelta(minutes=10),
        )
        self.assertNotIn(code, row.values())
        response = self.claim(code)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["data"]["idempotent"])
        self.watch("client-after-claim")
        rows = self.mappings()
        self.assertEqual(
            {r["client_ref"] for r in rows},
            {"", "client-before-claim", "client-after-claim"},
        )
        self.assertTrue(
            all(r["owner_user_id"] == self.owner and r["claimed_at"] for r in rows)
        )
        self.assertEqual(len({r["claimed_at"] for r in rows}), 1)
        self.assertEqual(
            response.json()["data"]["claimed_at"],
            rows[0]["claimed_at"].replace(" ", "T") + "Z",
        )
        self.assertEqual(self.code_row(code)["used_install_id"], self.install)
        self.assertIsNotNone(self.code_row(code)["used_at"])
        print(
            "E2E: register=200 -> watch(client_ref)=200 -> generate=200 (6 digits, TTL=600s, no-store) -> HMAC claim=200 -> new child=200"
        )
        print("E2E owner query: " + json.dumps(rows, ensure_ascii=False))

    def test_expired_used_invalid_and_ascii_only(self):
        code = self.code()
        with self.get_conn() as conn:
            conn.execute(
                "UPDATE ext_claim_code SET expires_at = '2000-01-01' WHERE code_hash = ?",
                (self.claims.code_hash(code),),
            )
        self.assert_error(self.claim(code), 400, "CODE_EXPIRED")
        with self.get_conn() as conn:
            conn.execute(
                "UPDATE ext_claim_code SET expires_at = '2099-01-01' WHERE code_hash = ?",
                (self.claims.code_hash(code),),
            )
        self.assertEqual(self.claim(code).status_code, 200)
        self.assert_error(self.claim(code, self.register()), 409, "CODE_USED")
        wrong = "246801"
        with self.get_conn() as conn:
            conn.execute(
                "DELETE FROM ext_claim_code WHERE code_hash = ?",
                (self.claims.code_hash(wrong),),
            )
        for value in (wrong, "12345", "１２３４５６", 123456, None):
            with self.subTest(value=value):
                self.assert_error(self.claim(value), 400, "INVALID_CODE")

    def test_regenerate_revokes_old_and_preserves_leading_zero(self):
        with patch.object(self.claims.secrets, "randbelow", return_value=43):
            first = self.code()
        with patch.object(self.claims.secrets, "randbelow", return_value=42):
            second = self.code()
        self.assertEqual(second, "000042")
        self.assert_error(self.claim(first), 400, "INVALID_CODE")
        self.assertIsNotNone(self.code_row(first)["revoked_at"])
        self.assertEqual(self.claim(second).status_code, 200)

    def test_same_owner_idempotency_and_multiple_installs(self):
        first = self.code()
        initial = self.claim(first).json()["data"]
        retry = self.claim(first).json()["data"]
        self.assertTrue(retry["idempotent"])
        self.assertEqual(initial["claimed_at"], retry["claimed_at"])
        second = self.code()
        self.assertTrue(self.claim(second).json()["data"]["idempotent"])
        self.assertIsNotNone(self.code_row(second)["used_at"])
        other = self.register()
        self.assertEqual(self.claim(self.code(), other).status_code, 200)
        self.assertEqual(self.mappings(other)[0]["owner_user_id"], self.owner)

    def test_second_owner_conflict_does_not_consume_code(self):
        self.assertEqual(self.claim(self.code()).status_code, 200)
        other_owner = self.new_owner()
        code = self.code(other_owner)
        self.assert_error(self.claim(code), 409, "ALREADY_CLAIMED")
        self.assertIsNone(self.code_row(code)["used_at"])
        other_install = self.register()
        self.assertEqual(self.claim(code, other_install).status_code, 200)
        self.assertEqual(self.mappings()[0]["owner_user_id"], self.owner)
        self.assertEqual(self.mappings(other_install)[0]["owner_user_id"], other_owner)

    def test_auth_and_owner_eligibility(self):
        self.assert_error(
            self.client.post("/api/user/channel-claim-code"), 401, "AUTH_REQUIRED"
        )
        self.assert_error(
            self.generate(self.new_owner("ch_client")), 403, "OWNER_UNAVAILABLE"
        )
        code = self.code()
        self.assert_error(self.claim(code, bad_sign=True), 401, "INVALID_SIGN")
        self.assertIsNone(self.code_row(code)["used_at"])
        with self.get_conn() as conn:
            conn.execute("UPDATE `user` SET enabled = 0 WHERE id = ?", (self.owner,))
        self.assert_error(self.claim(code), 403, "OWNER_UNAVAILABLE")
        self.assertIsNone(self.code_row(code)["used_at"])

    def test_issue_user_rate_and_window_recovery(self):
        for _ in range(3):
            self.code()
        self.assert_error(self.generate(), 429, "RATE_LIMITED")
        with patch.object(self.claims.time, "time", return_value=time.time() + 601):
            self.assertEqual(self.generate().status_code, 200)

    def test_issue_ip_rate_across_users_and_untrusted_forwarded_header(self):
        with self.get_conn() as conn:
            conn.execute(
                "INSERT INTO ext_claim_rate VALUES (?, ?, 20)",
                (hashlib.sha256(b"issue-ip:testclient").hexdigest(), int(time.time())),
            )
        headers = {**self.auth(self.new_owner()), "x-forwarded-for": "203.0.113.8"}
        self.assert_error(
            self.client.post("/api/user/channel-claim-code", headers=headers),
            429,
            "RATE_LIMITED",
        )

    def test_failed_claims_consume_budget_and_survive_new_client(self):
        for _ in range(10):
            self.assert_error(self.claim("bad"), 400, "INVALID_CODE")
        client = TestClient(self.app)
        self.addCleanup(client.close)
        self.assert_error(self.claim(self.code(), client=client), 429, "RATE_LIMITED")

    def test_claim_ip_and_global_budgets(self):
        for scope, key, limit in (
            ("claim-ip", "testclient", 30),
            ("claim-global", "all", 300),
        ):
            with self.subTest(scope=scope):
                with self.get_conn() as conn:
                    conn.execute("DELETE FROM ext_claim_rate")
                    conn.execute(
                        "INSERT INTO ext_claim_rate VALUES (?, ?, ?)",
                        (
                            hashlib.sha256(f"{scope}:{key}".encode()).hexdigest(),
                            int(time.time()),
                            limit,
                        ),
                    )
                self.assert_error(self.claim("bad"), 429, "RATE_LIMITED")

    def test_off_has_zero_writes_and_skips_auth(self):
        code = self.code()
        tables = (
            "user",
            "ext_install",
            "ext_watch",
            "ext_channel_identity",
            "ext_install_claim",
            "ext_claim_code",
            "ext_claim_rate",
        )

        def snapshot():
            with self.get_conn() as conn:
                return {
                    table: sorted(
                        json.dumps(dict(r), sort_keys=True)
                        for r in conn.execute(f"SELECT * FROM `{table}`").fetchall()
                    )
                    for table in tables
                }

        before = snapshot()
        with (
            patch.dict(os.environ, MYFUND_CHANNEL_IDENTITY="off"),
            patch.object(
                self.claims,
                "get_conn",
                side_effect=AssertionError("DB accessed while off"),
            ),
            patch.object(
                self.store,
                "authenticate",
                side_effect=AssertionError("auth accessed while off"),
            ),
        ):
            self.assert_error(self.generate(), 503, "CHANNEL_IDENTITY_DISABLED")
            self.assert_error(self.claim(code), 503, "CHANNEL_IDENTITY_DISABLED")
            self.assert_error(
                self.client.post("/ext/v1/install/claim", content=b"not-json"),
                503,
                "CHANNEL_IDENTITY_DISABLED",
            )
            for call in (
                lambda: self.claims.generate_code(self.owner, "local"),
                lambda: self.claims.claim(self.install, {"code": code}, "local"),
            ):
                with self.assertRaises(self.store.WatchError) as error:
                    call()
                self.assertEqual(error.exception.status, 503)
        self.assertEqual(before, snapshot())
        print(
            "OFF: site=503, claim=503, unauthenticated claim=503; DB/auth calls blocked; 7 table snapshots identical (including last_seen_at and rate budgets)"
        )

    def test_claim_backfills_install_registered_while_off(self):
        with patch.dict(os.environ, MYFUND_CHANNEL_IDENTITY="off"):
            install = self.register()
        self.assertEqual(self.mappings(install), [])
        self.assertEqual(self.claim(self.code(), install).status_code, 200)
        self.assertEqual(self.mappings(install)[0]["owner_user_id"], self.owner)

    def test_concurrent_two_owners_one_install(self):
        codes = (self.code(), self.code(self.new_owner()))
        barrier = threading.Barrier(2)

        def run(code):
            barrier.wait(timeout=10)
            try:
                return self.claims.claim(self.install, {"code": code}, "race")[
                    "owner_user_id"
                ]
            except self.store.WatchError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, codes))
        self.assertEqual(results.count("ALREADY_CLAIMED"), 1)
        self.assertIn(self.mappings()[0]["owner_user_id"], results)
        self.assertEqual(
            sum(self.code_row(code)["used_at"] is not None for code in codes), 1
        )

    def test_concurrent_one_code_two_installs(self):
        code = self.code()
        installs = (self.install, self.register())
        barrier = threading.Barrier(2)

        def run(install):
            barrier.wait(timeout=10)
            try:
                self.claims.claim(install, {"code": code}, install)
                return "ok"
            except self.store.WatchError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(run, installs)), ["ok", "CODE_USED"])

    def test_concurrent_generation_leaves_one_active_code(self):
        barrier = threading.Barrier(3)

        def run(_):
            barrier.wait(timeout=10)
            return self.claims.generate_code(self.owner, "race")["code"]

        with ThreadPoolExecutor(max_workers=3) as pool:
            codes = list(pool.map(run, range(3)))
        self.assertEqual(len(set(codes)), 3)
        self.assertEqual(
            sum(self.code_row(code)["revoked_at"] is None for code in codes), 1
        )

    def test_rollback_consumption_and_binding_together(self):
        code = self.code()

        @contextmanager
        def fail_connection():
            with self.get_conn() as conn:
                execute = conn.execute

                def fail_after_consumption(sql, params=None):
                    result = execute(sql, params)
                    if sql.startswith("UPDATE ext_claim_code SET used_at"):
                        raise RuntimeError("simulated failure after both writes")
                    return result

                with patch.object(conn, "execute", side_effect=fail_after_consumption):
                    yield conn

        with patch.object(self.claims, "get_conn", side_effect=fail_connection):
            self.assert_error(self.claim(code), 500, "INTERNAL_ERROR")
        self.assertIsNone(self.code_row(code)["used_at"])
        self.assertTrue(all(r["owner_user_id"] is None for r in self.mappings()))
        self.assertEqual(self.claim(code).status_code, 200)

    def test_concurrent_rate_budget_cannot_be_overdrawn(self):
        barrier = threading.Barrier(6)

        def attempt(_):
            barrier.wait(timeout=10)
            try:
                self.claims.rate_limit([("race", "shared", 3)])
                return "ok"
            except self.store.WatchError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(attempt, range(6)))
        self.assertCountEqual(results, ["ok"] * 3 + ["RATE_LIMITED"] * 3)

    def test_install_case_cannot_bypass_claim_budget(self):
        for _ in range(10):
            self.assert_error(self.claim("bad"), 400, "INVALID_CODE")
        self.assert_error(
            self.claim(self.code(), self.install.upper()), 429, "RATE_LIMITED"
        )

    def test_code_collision_and_safe_reuse(self):
        with patch.object(self.claims.secrets, "randbelow", return_value=123456):
            first = self.code()
        with patch.object(
            self.claims.secrets, "randbelow", side_effect=[123456, 123457]
        ):
            second = self.code(self.new_owner())
        self.assertNotEqual(first, second)
        with self.get_conn() as conn:
            conn.execute(
                "UPDATE ext_claim_code SET expires_at = '2000-01-01', used_at = '2000-01-01', used_install_id = ? WHERE code_hash = ?",
                (self.install, self.claims.code_hash(first)),
            )
        with patch.object(self.claims.secrets, "randbelow", return_value=123456):
            recycled = self.code()
        self.assertEqual(first, recycled)
        self.assertIsNone(self.code_row(recycled)["used_at"])
        self.assertIsNone(self.code_row(recycled)["used_install_id"])

    def test_migration_is_repeatable_and_matches_schema(self):
        from app.schema_mysql import EXT_CHANNEL_CLAIM_MYSQL_DDL

        ddl = (SERVICE / "migrations/20260926_channel_claim.sql").read_text()
        self.assertEqual(ddl.strip(), EXT_CHANNEL_CLAIM_MYSQL_DDL.strip())
        code = self.code()
        self.claim(code)
        before = self.mappings()
        with self.get_conn() as conn:
            conn.executescript_native(ddl)
            conn.executescript_native(ddl)
        self.assertEqual(before, self.mappings())


class ClaimCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "claim_skill_cli", SKILL / "scripts/myfund_watch.py"
        )
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def test_proxy_request_is_signed_and_preserves_leading_zero(self):
        cli = self.cli
        credentials = {
            "install_id": "ins_fixture",
            "secret": "fixture-secret",
            "server_base": "https://fixture.invalid",
        }
        result = {
            "install_id": "ins_fixture",
            "owner_user_id": 1,
            "claimed_at": "2026-09-24T00:00:00Z",
            "idempotent": False,
        }
        response = SimpleNamespace(
            returncode=0, stdout=json.dumps({"code": "ok", "data": result}), stderr=""
        )
        with (
            patch.object(cli, "load", return_value=credentials),
            patch.object(cli, "http_wrapper", return_value="alipay-bot curl-proxy --"),
            patch.object(cli.subprocess, "run", return_value=response) as run,
            patch.object(
                cli, "save", side_effect=AssertionError("claim must not save code")
            ),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(cli.main(["claim", "--code", "000042"]), 0)
            self.assertIn("认领成功", output.getvalue())
            self.assertNotIn("000042", output.getvalue())
            args = run.call_args.args[0]
            self.assertEqual(args[:3], ["alipay-bot", "curl-proxy", "--"])
            self.assertEqual(
                args[-1], credentials["server_base"] + "/ext/v1/install/claim"
            )
            raw = args[args.index("--data-binary") + 1].encode()
            self.assertEqual(json.loads(raw), {"code": "000042"})
            headers = dict(
                args[i + 1].split(": ", 1)
                for i, value in enumerate(args)
                if value == "-H"
            )
            from app.ext_watch_store import signature

            self.assertEqual(
                headers["X-Install-Sign"],
                signature(
                    hashlib.sha256(b"fixture-secret").hexdigest(),
                    headers["X-Install-Ts"],
                    "POST",
                    "/ext/v1/install/claim",
                    raw,
                ),
            )

    def test_proxy_claim_error_and_skill_text_no_urls(self):
        cli = self.cli
        response = SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {"code": "ALREADY_CLAIMED", "detail": "never echo 000042"}
            ),
            stderr="",
        )
        credentials = {
            "install_id": "ins_fixture",
            "secret": "fixture-secret",
            "server_base": "https://fixture.invalid",
        }
        with (
            patch.object(cli, "http_wrapper", return_value="alipay-bot curl-proxy --"),
            patch.object(cli.subprocess, "run", return_value=response),
        ):
            with self.assertRaisesRegex(cli.CLIError, "ALREADY_CLAIMED") as error:
                cli.request(
                    credentials, "POST", "/ext/v1/install/claim", {"code": "000042"}
                )
            self.assertNotIn("000042", str(error.exception))
        self.assertNotRegex(
            (SKILL / "SKILL.md").read_text(), r"(?i)https?://|http\(s\)://"
        )


if __name__ == "__main__":
    unittest.main()
