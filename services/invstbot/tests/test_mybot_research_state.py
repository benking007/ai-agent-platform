"""Private research revisions and trusted finalizer boundaries; offline SQLite."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from app import config
from app.agent_tool_registry import TOOL_REGISTRY, bind_tool_context_args
from app.agent_types import AgentResult
from app.db import get_conn
from app.mybot_research_schema import research_schema
from app.mybot_research_state import read_research_state, research_topic, save_research_result
from app.tests import patch_mybot_local_billing


def findings():
    return {
        "schema_version": 1, "as_of": "2026-10-31", "sources": [], "evidence": [],
        "assumptions": [], "theses": [{"id": "demand", "statement": "合成待验证判断", "status": "unverified", "evidence_ids": [], "assumption_ids": [],
            "what_must_be_true": ["需求稳定"], "invalidation_conditions": ["订单下降"], "rationale": "数据不足，不能宣称已证实。"}],
        "catalysts": [], "open_questions": [], "model_refs": [],
    }


class ResearchStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings = patch.multiple(config, DB_ENGINE="sqlite", DB_PATH=str(Path(self.temp.name) / "state.db"))
        settings.start()
        self.addCleanup(settings.stop)
        with get_conn() as conn:
            conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT);
INSERT INTO mybot VALUES(10,1),(11,1),(20,2);
INSERT INTO mybot_run VALUES(100,1,10,'running'),(101,1,10,'running'),(110,1,11,'running'),(200,2,20,'running');
""" + research_schema())

    def state(self, report="原始报告"):
        return {"schema_version": 1, "findings": findings(), "report": report, "models": []}

    def save(self, rid=100, state=None):
        return save_research_result(1, 10, rid, topic_key="symbols:600519", state=state or self.state())

    def test_immutable_per_run_and_sequential_per_topic(self):
        first = self.save()
        self.assertEqual(first["version"], 1)
        again = self.save()
        self.assertEqual(first["id"], again["id"])
        with self.assertRaises(ValueError):
            self.save(state=self.state("不能覆盖旧研究"))
        second = self.save(101)
        self.assertEqual(second["version"], 2)
        old = read_research_state(1, 10, topic_key=first["topic_key"], version=1)
        self.assertEqual(json.loads(old["text"])["report"], "原始报告")

    def test_diff_is_saved_without_discarding_prior_record(self):
        self.save()
        state = self.state()
        state["findings"]["theses"][0]["statement"] = "新证据后的合成判断"
        self.save(101, state)
        current = json.loads(read_research_state(1, 10, topic_key="symbols:600519")["text"])
        self.assertEqual(current["previous_version"], 1)
        self.assertIn("demand", current["changes"]["conclusion_changed_ids"])

    def test_user_bot_and_run_ownership_are_all_checked(self):
        self.save()
        for uid, bid, rid in ((2, 10, 100), (1, 11, 100), (1, 10, 200)):
            with self.subTest(uid=uid, bid=bid, rid=rid), self.assertRaises(ValueError):
                save_research_result(uid, bid, rid, topic_key="symbols:600519", state=self.state())
        self.assertFalse(read_research_state(1, 11, topic_key="symbols:600519")["ok"])
        self.assertFalse(read_research_state(2, 20, topic_key="symbols:600519")["ok"])
        with self.assertRaises(ValueError):
            read_research_state(2, 10)

    def test_cancelled_or_failed_run_cannot_write_a_late_revision(self):
        for status in ("cancelled", "failed", "timeout"):
            with self.subTest(status=status):
                with get_conn() as conn:
                    conn.execute("UPDATE mybot_run SET status = ? WHERE id = 100", (status,))
                with self.assertRaises(ValueError):
                    self.save()
        self.assertEqual(read_research_state(1, 10)["items"], [])

    def test_pagination_is_pinned_to_immutable_version(self):
        self.save(state=self.state("旧证据" * 200))
        first = read_research_state(1, 10, topic_key="symbols:600519", limit=100)
        self.save(101, self.state("新版本"))
        with self.assertRaises(ValueError):
            read_research_state(1, 10, topic_key="symbols:600519", offset=100)
        tail = read_research_state(1, 10, topic_key="symbols:600519", version=first["version"], offset=100)
        restored = json.loads(first["text"] + tail["text"])
        self.assertEqual(restored["report"], "旧证据" * 200)
        self.assertEqual(tail["version"], 1)

    def test_list_returns_metadata_not_another_topics_body(self):
        self.save(state=self.state("private research body"))
        listing = read_research_state(1, 10)
        self.assertEqual(len(listing["items"]), 1)
        self.assertNotIn("private research body", json.dumps(listing))
        self.assertNotIn("state_json", listing["items"][0])
        self.assertIn("最近存档不代表当前会话的续问对象", listing["notice"])

    def test_no_silent_truncation_or_non_finite_json(self):
        for bad in ({"schema_version": True}, {"schema_version": 1, "x": float("nan")}, self.state("x" * 1_000_001)):
            with self.subTest(kind=list(bad)), self.assertRaises(ValueError):
                self.save(state=bad)
        self.assertEqual(read_research_state(1, 10)["items"], [])

    def test_page_bounds_are_strict(self):
        for options in ({"offset": True}, {"limit": 0}, {"limit": 12001}, {"version": True}, {"version": -1}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                read_research_state(1, 10, topic_key="symbols:600519", **options)

    def test_sqlite_and_mysql_share_owner_and_revision_constraints(self):
        for mysql in (False, True):
            ddl = research_schema(mysql)
            self.assertIn("UNIQUE (user_id, bot_id, run_id)", ddl)
            self.assertIn("UNIQUE (user_id, bot_id, topic_key, version)", ddl)
        self.assertIn("ENGINE=InnoDB", research_schema(True))

    def test_topic_uses_normalized_market_and_security_identity(self):
        self.assertEqual(research_topic(["600519"], "分析"), research_topic(["600519.SH"], "换个问法"))
        self.assertEqual(research_topic(["700.HK"], "分析"), research_topic(["00700.HK"], "更新"))
        self.assertNotEqual(research_topic(["600519"], "分析"), research_topic(["00700.HK"], "分析"))


class ResearchFinalizerTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        from app import agent_tools  # register the actual handlers before tests

    def context(self):
        context = {"user_id": 1, "bot_id": 10, "run_id": 100, "surface": "mybot_local", "_mybot_research": True,
                "_mybot_research_finalizer": True, "_mybot_research_spec": {"as_of": "2026-10-31T20:00:00+08:00"},
                "_mybot_research_findings_state": {}, "_research_models": [], "_mybot_research_tools": ["web_fetch"]}
        from app.research_evidence import init_research_evidence
        init_research_evidence(context)
        return context

    async def record(self, payload, context, **extra):
        from app import agent_tools  # registration

        args = bind_tool_context_args("research_record_findings", {"findings": payload, **extra}, context)
        return json.loads(await TOOL_REGISTRY["research_record_findings"].handler(args))

    async def test_only_finalizer_reads_count_as_explicit_continuation_candidates(self):
        from app.mybot_research_state import _h_state_read

        ctx = self.context()
        ctx["_mybot_research_prior_state"] = {}
        child = dict(ctx, _mybot_research_finalizer=False)
        revision = {"topic_key": "symbols:cn:600519", "version": 2}
        with patch("app.mybot_research_state.read_research_state", return_value={"ok": True, **revision, "text": "owned previous research"}):
            for context in (child, ctx):
                args = bind_tool_context_args("research_state_read", {"topic_key": revision["topic_key"]}, context)
                self.assertTrue(json.loads(await _h_state_read(args))["ok"])
                if context is child:
                    self.assertNotIn("finalizer_revisions", ctx["_mybot_research_prior_state"])
        self.assertEqual(ctx["_mybot_research_prior_state"]["finalizer_revisions"], [revision])

    async def test_base_revision_must_match_actual_finalizer_read_and_invalid_attempt_clears_it(self):
        ctx = self.context()
        revision = {"topic_key": "symbols:cn:600519", "version": 2}
        self.assertEqual((await self.record(findings(), ctx, base_revision=revision))["code"], "unread_base_revision")
        ctx["_mybot_research_prior_state"] = {"finalizer_revisions": [revision]}
        self.assertTrue((await self.record(findings(), ctx, base_revision=revision))["ok"])
        self.assertEqual(ctx["_mybot_research_findings_state"]["base_revision"], revision)
        for invalid in ({**revision, "version": 3}, {**revision, "version": True}, {**revision, "user_id": 2}):
            self.assertEqual((await self.record(findings(), ctx, base_revision=invalid))["code"], "unread_base_revision")
            self.assertNotIn("base_revision", ctx["_mybot_research_findings_state"])
            self.assertNotIn("record", ctx["_mybot_research_findings_state"])

    async def test_internal_record_has_no_storage_or_task_side_effects(self):
        ctx = self.context()
        with patch("socket.socket.connect", side_effect=AssertionError("network forbidden")), patch("app.mybot_research_state.get_conn", side_effect=AssertionError("DB forbidden")):
            receipt = await self.record(findings(), ctx)
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(ctx["_mybot_research_findings_state"]["record"], findings())

    async def test_child_cannot_forge_finalizer_context(self):
        ctx = self.context()
        ctx["_mybot_research_finalizer"] = False
        forged = bind_tool_context_args("research_record_findings", {"findings": findings(), "_research_findings_context": self.context()}, ctx)
        result = json.loads(await TOOL_REGISTRY["research_record_findings"].handler(forged))
        self.assertFalse(result["ok"])
        self.assertEqual(ctx["_mybot_research_findings_state"], {})

    async def test_forged_model_reference_and_future_research_are_rejected(self):
        payload = findings()
        payload["model_refs"] = [{"model_id": "made-up", "version": 1, "inputs_hash": "a" * 64, "status": "ok", "summary": "cannot invent a computed model"}]
        result = await self.record(payload, self.context())
        self.assertEqual(result["code"], "unverified_model_reference")
        payload = findings()
        payload["as_of"] = "2027-01-01"
        self.assertEqual((await self.record(payload, self.context()))["code"], "future_research_date")

    async def test_only_an_actual_current_run_snapshot_can_be_referenced(self):
        ctx = self.context()
        ctx["_research_models"] = [{"spec": {"model_id": "computed", "version": 2}, "inputs_hash": "b" * 64, "status": "ok"}]
        payload = findings()
        payload["model_refs"] = [{"model_id": "computed", "version": 2, "inputs_hash": "b" * 64, "status": "ok", "summary": "实际受控计算引用"}]
        self.assertTrue((await self.record(payload, ctx))["ok"])
        payload["model_refs"][0]["status"] = "partial"
        self.assertFalse((await self.record(payload, ctx))["ok"])
        self.assertNotIn("record", ctx["_mybot_research_findings_state"])

    async def test_verified_fact_requires_actual_tool_read_not_a_fabricated_url(self):
        from app.research_evidence import record_observation

        ctx = self.context()
        payload = findings()
        payload["sources"] = [{"id": "filing", "type": "url", "title": "合成财报", "locator": "https://example.test/report", "as_of": "2026-10-20", "period": "2026Q3", "unit": "CNY million"}]
        payload["evidence"] = [{"id": "revenue", "kind": "fact", "claim": "合成收入100", "verification": "verified", "source_ids": ["filing"], "derived_from_evidence_ids": [], "as_of": "2026-10-20", "period": "2026Q3", "unit": "CNY million"}]
        payload["theses"][0]["status"] = "supported"
        payload["theses"][0]["evidence_ids"] = ["revenue"]
        rejected = await self.record(payload, ctx)
        self.assertEqual(rejected["code"], "unverified_evidence_provenance")
        record_observation(ctx, "web_fetch", {"url": "https://example.test/report"}, '{"text":"合成收入100"}')
        self.assertTrue((await self.record(payload, ctx))["ok"])

    async def test_private_runtime_references_are_dropped_without_a_context(self):
        names = ("research_record_findings", "research_calculate_model", "research_state_read", "research_evidence_read")
        keys = ("_research_findings_context", "_research_model_context", "_research_state_context", "_research_evidence_context")
        for name, key in zip(names, keys):
            self.assertNotIn(key, bind_tool_context_args(name, {key: self.context()}, None))

    def model_fixture(self):
        try:
            from test_research_model import fixture
        except ImportError:
            from .test_research_model import fixture
        return fixture()

    async def calculate(self, spec, context):
        args = bind_tool_context_args("research_calculate_model", {"spec": spec}, context)
        return json.loads(await TOOL_REGISTRY["research_calculate_model"].handler(args))

    async def test_actual_calculation_snapshots_are_idempotent_and_versioned(self):
        ctx = self.context()
        original = self.model_fixture()
        first = await self.calculate(original, ctx)
        self.assertTrue(first["ok"])
        self.assertTrue(first["recorded_for_run"])
        self.assertNotIn("state_snapshot", first)
        self.assertEqual(first["snapshot_ref"]["inputs_hash"], first["inputs_hash"])
        self.assertEqual(ctx["_research_models"][0]["spec"], original)
        self.assertEqual(ctx["_research_models"][0]["results"], first["results"])
        self.assertTrue((await self.calculate(original, ctx))["recorded_for_run"])
        self.assertEqual(len(ctx["_research_models"]), 1)
        changed = copy.deepcopy(original)
        changed["scenarios"][0]["valuation"]["multiple"]["value"] = 20
        collision = await self.calculate(changed, ctx)
        self.assertEqual(collision["issues"][0]["code"], "model_version_conflict")
        changed["version"] = 2
        second = await self.calculate(changed, ctx)
        self.assertTrue(second["recorded_for_run"])
        self.assertEqual(len(ctx["_research_models"]), 2)
        self.assertNotEqual(first["inputs_hash"], second["inputs_hash"])

    async def test_calculation_and_model_reference_obey_historical_cutoff(self):
        ctx = self.context()
        ctx["_mybot_research_spec"]["as_of"] = "2025-12-31T23:59:59+08:00"
        rejected = await self.calculate(self.model_fixture(), ctx)
        self.assertEqual(rejected["issues"][0]["code"], "model_after_research_cutoff")
        self.assertEqual(ctx["_research_models"], [])
        ctx = self.context()
        ctx["_research_models"] = [{"spec": {"model_id": "future", "version": 1, "as_of": "2027-01-01"}, "inputs_hash": "c" * 64, "status": "ok"}]
        payload = findings()
        payload["model_refs"] = [{"model_id": "future", "version": 1, "inputs_hash": "c" * 64, "status": "ok", "summary": "不能穿越"}]
        self.assertEqual((await self.record(payload, ctx))["code"], "model_after_research_cutoff")

    async def test_model_snapshot_capacity_does_not_silently_claim_saved(self):
        ctx = self.context()
        ctx["_research_models"] = [{"spec": {"model_id": f"prior-{i}", "version": 1}, "inputs_hash": str(i), "status": "ok"} for i in range(10)]
        result = await self.calculate(self.model_fixture(), ctx)
        self.assertTrue(result["ok"])
        self.assertFalse(result["recorded_for_run"])
        self.assertIn("state_recording_issue", result)
        self.assertEqual(len(ctx["_research_models"]), 10)


class ResearchLocalIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def test_no_symbol_followup_requires_explicit_read_base_not_unique_child_topic(self):
        from app.mybot_local import _persist_research_result

        revision = {"topic_key": "symbols:cn:600519", "version": 2}
        ctx = {"user_id": 1, "bot_id": 10, "run_id": 100,
               "_mybot_research_spec": {"intent": "followup", "symbols": []},
               "_mybot_research_findings_state": {"record": findings()},
               "_mybot_research_prior_state": {"topics": {revision["topic_key"]: 2}}}
        result = AgentResult(answer="合成续研", finish_reason="stop")
        with patch("app.mybot_research_state.save_research_result", return_value={"version": 1}) as save:
            self.assertTrue(_persist_research_result(ctx, "毛利率降低两个百分点呢", result.answer, result))
            self.assertTrue(save.call_args.kwargs["topic_key"].startswith("question:"))
            self.assertTrue(ctx["_mybot_research_continuity_unlinked"])
            ctx.pop("_mybot_research_continuity_unlinked")
            ctx["_mybot_research_prior_state"]["finalizer_revisions"] = [revision]
            ctx["_mybot_research_findings_state"]["base_revision"] = revision
            self.assertTrue(_persist_research_result(ctx, "毛利率降低两个百分点呢", result.answer, result))
            self.assertEqual(save.call_args.kwargs["topic_key"], revision["topic_key"])
            self.assertEqual(save.call_args.kwargs["state"]["based_on_revision"], revision)
            self.assertFalse(ctx.get("_mybot_research_continuity_unlinked"))

    def test_rollout_flag_and_bot_allowlist_fail_closed(self):
        from app.mybot_local import research_enabled_for_bot

        with patch.multiple(config, MYBOT_RESEARCH_ENABLED=True, MYBOT_RESEARCH_BOT_IDS="10,11"):
            self.assertTrue(research_enabled_for_bot(10))
            self.assertFalse(research_enabled_for_bot(20))
        with patch.multiple(config, MYBOT_RESEARCH_ENABLED=True, MYBOT_RESEARCH_BOT_IDS="invalid"):
            self.assertFalse(research_enabled_for_bot(10))
        with patch.multiple(config, MYBOT_RESEARCH_ENABLED=False, MYBOT_RESEARCH_BOT_IDS=""):
            self.assertFalse(research_enabled_for_bot(10))

    async def test_local_routes_deep_and_preserves_identity_history_and_selected_model(self):
        from types import SimpleNamespace
        from contextlib import ExitStack
        from app.mybot_local import _execute_light_chat

        async def research_result(*_args, **kwargs):
            kwargs["context"]["_mybot_research"] = True
            return AgentResult(answer="有证据与反证的合成研究", finish_reason="mybot_research_stop")

        research = AsyncMock(side_effect=research_result)
        normal = AsyncMock(return_value=AgentResult(answer="现价合成数据"))
        with ExitStack() as stack:
            stack.enter_context(patch("app.mybot_local._mybot_local_system_base", return_value="base"))
            stack.enter_context(patch("app.mybot_work_agreement.runtime_agreement", return_value=""))
            stack.enter_context(patch.multiple(config, MYBOT_RESEARCH_ENABLED=True, MYBOT_RESEARCH_BOT_IDS=""))
            stack.enter_context(patch("app.mybot_local.bot_chat_tool_allowlist", return_value=["agim_now", "load_analysis_guide"]))
            persist = stack.enter_context(patch("app.mybot_local._persist_research_result", return_value=True))
            stack.enter_context(patch("app.mybot_messaging.messaging_runtime_hint", return_value=""))
            stack.enter_context(patch("app.mybot_mentions.load_turn_mention_hint", return_value=""))
            stack.enter_context(patch("app.mybot_memo.memo_injection_text", return_value=""))
            stack.enter_context(patch("app.skill_service.runtime_hint", return_value=""))
            stack.enter_context(patch("app.skill_service.filter_tools", side_effect=lambda _u, _b, names: names))
            stack.enter_context(patch("app.mybot_models.resolve_mybot_model", return_value=SimpleNamespace(key="mybot_pro", thinking_level="max")))
            stack.enter_context(patch("app.mybot_session.render_transcript_messages_for_prompt", return_value=[{"role": "user", "content": "历史股票研究证据"}]))
            stack.enter_context(patch("app.mybot_research.run_mybot_research", new=research))
            stack.enter_context(patch("app.agent_runtime.run_agent", new=normal))
            stack.enter_context(patch_mybot_local_billing())
            result = await _execute_light_chat(user_id=1, bot_id=10, text="深度分析股票600519", symbols=["600519"], run_id=100, bot_name="my bot", persona="careful")
            self.assertIn("合成研究", result)
            self.assertEqual(research.await_args.args[0], "mybot_pro")
            self.assertEqual(research.await_args.kwargs["context"]["user_id"], 1)
            self.assertEqual(research.await_args.kwargs["context"]["bot_id"], 10)
            self.assertFalse(research.await_args.kwargs["context"]["_accept_short_final"])
            self.assertEqual(research.await_args.kwargs["persona"], "careful")
            normal.assert_not_awaited()
            persist.return_value = False
            unsaved = await _execute_light_chat(user_id=1, bot_id=10, text="深度分析股票600519", symbols=["600519"], run_id=100, bot_name="", persona="")
            self.assertEqual(unsaved, "有证据与反证的合成研究")
            self.assertIn({"kind": "internal_diagnostics", "message": "research_revision_persistence_failed", "tool": ""}, unsaved.diagnostics)
            self.assertEqual(unsaved.status, result.status)
            await _execute_light_chat(user_id=1, bot_id=10, text="600519现价", symbols=["600519"], run_id=100, persona="", bot_name="")
            normal.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
