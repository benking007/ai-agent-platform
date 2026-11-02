"""Isolated API and real runtime coverage for role defaults and framework binding."""

import json
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from app import config, skill_service as svc
from app.auth import create_token
from app.db import get_conn, init_db, ensure_mybot_p2_schema, table_columns
from app.mybot import router
from app.mybot_work_agreement import WorkAgreement, runtime_agreement, decode_agreement


from app.mybot_work_agreement import is_analysis_request


def package(
    name, body="First compare cash flow; then write Conclusion, Evidence and Risks."
):
    return {
        "SKILL.md": f"---\nname: {name}\ndescription: Company research method\n---\n{body}\n"
    }


class WorkAgreements(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.settings = patch.multiple(
            config,
            DB_ENGINE="sqlite",
            DB_PATH=str(Path(cls.tmp.name) / "test.db"),
            JWT_SECRET="work-agreement-tests-only-secret-20261102",
        )
        cls.settings.start()
        cls.addClassCleanup(cls.settings.stop)
        init_db()
        app = FastAPI()
        app.include_router(router)
        cls.client = TestClient(app)

    def setUp(self):
        tag = uuid.uuid4().hex
        with get_conn() as conn:
            self.uid = int(
                conn.execute(
                    "INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                    (tag,),
                ).lastrowid
            )
            self.other = int(
                conn.execute(
                    "INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                    (tag + "other",),
                ).lastrowid
            )
        self.headers = {"Authorization": "Bearer " + create_token(self.uid, tag)}
        self.foreign = {
            "Authorization": "Bearer " + create_token(self.other, tag + "other")
        }
        r = self.client.post(
            "/api/mybots",
            headers=self.headers,
            json={"name": "Research", "persona": "Legacy persona"},
        )
        self.assertEqual(r.status_code, 201, r.text)
        self.bid = r.json()["id"]
        self.base = f"/api/mybots/{self.bid}"

    def published(
        self, name="cashflow-method", *, bid=None, shared=False, body=None, tools=None
    ):
        p = svc.save_draft(
            package(name) if body is None else package(name, body),
            tools or [],
            self.uid if not shared else 0,
            bid or self.bid if not shared else 0,
            scope="shared" if shared else "private",
        )
        vid = p["versions"][0]["id"]
        with get_conn() as conn:
            conn.execute("UPDATE skill_version SET status='passed' WHERE id=?", (vid,))
        svc.activate(p["id"], vid, self.uid, bid or self.bid, admin=shared)
        return p["id"]

    def save(self, agreement):
        return self.client.patch(
            self.base, headers=self.headers, json={"work_agreement": agreement}
        )

    def test_analysis_intent_handles_both_languages_and_quick_queries(self):
        for text in (
            "深度分析公司",
            "写一份研究报告",
            "Analyze NVDA",
            "Research this company",
            "Valuation report",
        ):
            self.assertTrue(is_analysis_request(text), text)
        for text in (
            "你好",
            "600519 现在多少钱",
            "What is the current price?",
            "Hello researcher",
        ):
            self.assertFalse(is_analysis_request(text), text)
        self.assertTrue(is_analysis_request("继续", requires_research=True))

    def test_roundtrip_optional_fields_legacy_persona_and_patch_clear(self):
        self.assertEqual(
            self.client.get(self.base, headers=self.headers).json()["work_agreement"],
            WorkAgreement().model_dump(),
        )
        r = self.save(
            {
                "role": "  Tech analyst  ",
                "research_scope": "AI, cloud",
                "expression_style": "Conclusion first",
            }
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["work_agreement"]["role"], "Tech analyst")
        self.assertEqual(r.json()["persona"], "Legacy persona")
        self.client.patch(self.base, headers=self.headers, json={"name": "Renamed"})
        bot = self.client.get(self.base, headers=self.headers).json()
        self.assertEqual(bot["work_agreement"]["research_scope"], "AI, cloud")
        listed = self.client.get("/api/mybots", headers=self.headers).json()["bots"]
        self.assertEqual(
            next(b for b in listed if b["id"] == self.bid)["work_agreement"],
            bot["work_agreement"],
        )
        patched = self.save({"role": "Updated analyst"}).json()["work_agreement"]
        self.assertEqual(patched["research_scope"], "AI, cloud")
        self.assertEqual(
            self.save(None).json()["work_agreement"], WorkAgreement().model_dump()
        )

    def test_validation_and_account_boundary(self):
        for payload in (
            {"role": "x" * 501},
            {"research_scope": "x" * 1501},
            {"expression_style": "x" * 1001},
            {"admin": True},
            {"default_skill_id": "fake"},
        ):
            self.assertEqual(self.save(payload).status_code, 422)
        for method, suffix, body in (
            ("get", "/frameworks", None),
            ("patch", "", {"work_agreement": {"role": "stolen"}}),
        ):
            kwargs = {"headers": self.foreign}
            if body:
                kwargs["json"] = body
            self.assertEqual(
                getattr(self.client, method)(self.base + suffix, **kwargs).status_code,
                404,
            )
        self.assertEqual(
            self.save({"default_skill_id": svc.CREATOR["id"]}).status_code, 422
        )

    def test_only_currently_usable_frameworks_can_be_bound(self):
        key = self.published()
        second = self.client.post(
            "/api/mybots", headers=self.headers, json={"name": "Other"}
        ).json()["id"]
        other_key = self.published("other-method", bid=second)
        draft = svc.save_draft(package("unreviewed"), [], self.uid, self.bid)
        choices = self.client.get(
            self.base + "/frameworks", headers=self.headers
        ).json()["items"]
        ids = {item["id"] for item in choices}
        self.assertIn(key, ids)
        self.assertNotIn(other_key, ids)
        self.assertNotIn(draft["id"], ids)
        self.assertTrue(all("files" not in item for item in choices))
        self.assertEqual(self.save({"default_skill_id": other_key}).status_code, 422)
        self.assertEqual(self.save({"default_skill_id": key}).status_code, 200)
        svc.disable(key, self.uid, self.bid)
        self.assertFalse(
            self.client.get(self.base + "/frameworks", headers=self.headers).json()[
                "selected_available"
            ]
        )
        self.assertIn(
            "当前不可用", runtime_agreement(self.uid, self.bid, analysis=True)
        )
        self.assertNotIn(
            "First compare", runtime_agreement(self.uid, self.bid, analysis=True)
        )
        self.assertEqual(
            self.save({"default_skill_id": key, "role": "Changed role"}).status_code,
            200,
        )

    def test_load_for_analysis_only_and_recheck_version_hash(
        self,
    ):
        key = self.published()
        self.save({"role": "Analyst", "default_skill_id": key})
        self.assertIn("Analyst", runtime_agreement(self.uid, self.bid, analysis=False))
        self.assertNotIn(
            "First compare", runtime_agreement(self.uid, self.bid, analysis=False)
        )
        text = runtime_agreement(self.uid, self.bid, analysis=True)
        self.assertIn("First compare", text)
        self.assertIn("当前用户明确要求优先", text)
        self.assertIn("系统的证据、反证、缺口", text)
        with get_conn() as conn:
            old = conn.execute(
                "SELECT active_version FROM skill_package WHERE id=?", (key,)
            ).fetchone()["active_version"]
        changed = svc.save_draft(
            package("cashflow-method", "Use the new report template."),
            [],
            self.uid,
            self.bid,
            sid=key,
            base_version=old,
        )
        vid = changed["versions"][0]["id"]
        with get_conn() as conn:
            conn.execute("UPDATE skill_version SET status='passed' WHERE id=?", (vid,))
        svc.activate(key, vid, self.uid, self.bid)
        self.assertIn(
            "Use the new report template",
            runtime_agreement(self.uid, self.bid, analysis=True),
        )
        with get_conn() as conn:
            conn.execute("UPDATE skill_version SET files_json='{}' WHERE id=?", (vid,))
        self.assertNotIn(
            "Use the new report template",
            runtime_agreement(self.uid, self.bid, analysis=True),
        )

    def test_shared_and_official_skills_remain_tools_but_cannot_be_default_frameworks(
        self,
    ):
        private = self.published()
        shared = self.published("shared-method", shared=True)
        for assignment in (
            {"mode": "all", "bot_ids": []},
            {"mode": "exclude", "bot_ids": []},
            {"mode": "include", "bot_ids": [self.bid]},
        ):
            svc.set_assignment(shared, assignment)
            self.assertIn(
                shared, {row["id"] for row in svc.runtime_catalog(self.uid, self.bid)}
            )
            response = self.client.get(
                self.base + "/frameworks", headers=self.headers
            ).json()
            self.assertEqual({row["id"] for row in response["items"]}, {private})
            self.assertTrue(all(row["scope"] == "private" for row in response["items"]))
            for key in (shared, "factor-reading"):
                self.assertEqual(self.save({"default_skill_id": key}).status_code, 422)
        self.assertIn(
            "factor-reading",
            {row["id"] for row in svc.runtime_catalog(self.uid, self.bid)},
        )

    def test_legacy_public_bindings_are_unavailable_and_cannot_be_saved_unchanged(self):
        shared = self.published("legacy-shared-method", shared=True)
        for key in (shared, "factor-reading"):
            with get_conn() as conn:
                conn.execute(
                    "UPDATE mybot SET work_agreement_json=? WHERE id=?",
                    (
                        json.dumps({"role": "Analyst", "default_skill_id": key}),
                        self.bid,
                    ),
                )
            response = self.client.get(
                self.base + "/frameworks", headers=self.headers
            ).json()
            self.assertFalse(response["selected_available"])
            runtime = runtime_agreement(self.uid, self.bid, analysis=True)
            self.assertIn("Analyst", runtime)
            self.assertIn("当前不可用", runtime)
            self.assertNotIn("本轮默认分析框架已由服务端加载", runtime)
            self.assertEqual(self.save({"role": "Updated"}).status_code, 422)
            self.assertEqual(self.save({"default_skill_id": ""}).status_code, 200)

    def test_tool_permission_revocation_withholds_bound_framework(self):
        key = self.published("market-method", tools=["quote_precious_metals"])
        self.assertEqual(self.save({"default_skill_id": key}).status_code, 200)
        self.assertIn(
            "First compare", runtime_agreement(self.uid, self.bid, analysis=True)
        )
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO skill_bot_policy(bot_id,user_id,tools_json,updated_at) VALUES(?,?,'[]',?)",
                (self.bid, self.uid, svc.now()),
            )
        self.assertIn(
            "当前不可用", runtime_agreement(self.uid, self.bid, analysis=True)
        )
        self.assertNotIn(
            "First compare", runtime_agreement(self.uid, self.bid, analysis=True)
        )

    def test_disabled_bot_can_be_configured_without_runtime_permission(self):
        key = self.published()
        self.client.patch(self.base, headers=self.headers, json={"enabled": False})
        self.assertIn(
            key,
            {
                row["id"]
                for row in self.client.get(
                    self.base + "/frameworks", headers=self.headers
                ).json()["items"]
            },
        )
        self.assertEqual(self.save({"default_skill_id": key}).status_code, 200)
        with self.assertRaises(HTTPException):
            svc.runtime_catalog(self.uid, self.bid)
        self.assertEqual(
            self.client.post(
                "/api/mybots",
                headers=self.headers,
                json={
                    "name": "New disabled",
                    "enabled": False,
                    "work_agreement": {"default_skill_id": key},
                },
            ).status_code,
            422,
        )

    def test_oversized_private_default_is_rejected(self):
        key = self.published("large-method", body="x" * 48000)
        self.assertEqual(self.save({"default_skill_id": key}).status_code, 422)

    def test_failed_create_rolls_back_and_migration_is_idempotent(self):
        with get_conn() as conn:
            before = conn.execute(
                "SELECT COUNT(*) AS n FROM mybot WHERE user_id=?", (self.uid,)
            ).fetchone()["n"]
        r = self.client.post(
            "/api/mybots",
            headers=self.headers,
            json={"name": "Invalid", "work_agreement": {"default_skill_id": "missing"}},
        )
        self.assertEqual(r.status_code, 422)
        with get_conn() as conn:
            self.assertEqual(
                before,
                conn.execute(
                    "SELECT COUNT(*) AS n FROM mybot WHERE user_id=?", (self.uid,)
                ).fetchone()["n"],
            )
            ensure_mybot_p2_schema(conn)
            ensure_mybot_p2_schema(conn)
            self.assertIn("work_agreement_json", table_columns(conn, "mybot"))
        self.assertEqual(decode_agreement("{bad"), WorkAgreement().model_dump())
        import sqlite3

        with sqlite3.connect(":memory:") as legacy:
            legacy.row_factory = sqlite3.Row
            legacy.execute(
                "CREATE TABLE mybot(id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, persona TEXT)"
            )
            legacy.execute("INSERT INTO mybot VALUES(1,1,'Legacy','Keep me')")
            ensure_mybot_p2_schema(legacy)
            self.assertIn("work_agreement_json", table_columns(legacy, "mybot"))
            self.assertEqual(
                legacy.execute("SELECT persona FROM mybot").fetchone()["persona"],
                "Keep me",
            )

    async def test_real_turn_passes_defaults_to_chat_and_research_before_planning(self):
        from app.mybot_local import execute_local_turn
        from app.mybot_route import classify_mybot_intent
        from app.agent_types import AgentResult

        key = self.published()
        self.save({"role": "Technology analyst", "default_skill_id": key})
        response = AgentResult(answer="Public answer", usage={})
        for text, expects_framework in (
            ("你好", False),
            ("600519 现在多少钱", False),
            ("深度分析 600519 并写研究报告", True),
        ):
            chat = AsyncMock(return_value=response)
            research = AsyncMock(return_value=response)
            with (
                patch("app.agent_runtime.run_agent", chat),
                patch(
                    "app.mybot_local.resolve_named_symbols",
                    AsyncMock(return_value=([], None)),
                ),
                patch("app.mybot_research.run_mybot_research", research),
                patch(
                    "app.mybot_models.resolve_mybot_model",
                    return_value=SimpleNamespace(
                        key="mybot_flash", thinking_level="high"
                    ),
                ),
            ):
                await execute_local_turn(
                    classify_mybot_intent(text),
                    user_id=self.uid,
                    bot_id=self.bid,
                    text=text,
                )
            called = research if research.await_count else chat
            self.assertEqual(called.await_count, 1)
            extra = called.await_args.kwargs["system_extra"]
            self.assertIn("Technology analyst", extra)
            self.assertEqual("First compare" in extra, expects_framework)
