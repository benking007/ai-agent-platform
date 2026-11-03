"""Real MyBot local/runtime/context pipeline with only offline provider doubles."""
from contextlib import ExitStack
from copy import deepcopy
from datetime import timedelta
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app import agent_runtime, config
from app import mybot_transcript_compaction as compaction
from app.agent_runtime import run_agent
from app.agent_runtime_context import MYBOT_HISTORY_EVIDENCE_PREFIX, mybot_history_evidence
from app.db import get_conn
from app.mybot_local import _execute_light_chat
from app.mybot_request_context import FINAL_EVIDENCE_PREFIX
from app.mybot_run_lifecycle import bind_legacy_execution, reset_legacy_execution
from app.mybot_session import ensure_mybot_session_schema
from app.mybot_tool_clearing import CLEARED_TOOL_RESULT_PREFIX, resolve_context_budget_settings
from app.mybot_transcript_store import append_run_compaction, ensure_mybot_transcript_compaction_schema
from app.mybot_turn_budget import ensure_turn_budget
from app.mybot_turn_context import bind_turn_controller, reset_turn_controller
from app.mybot_turn_controller import TurnController
from app.mybot_turn_schema import turn_schema
from app.mybot_turn_store import claim_turn, ensure_turn
from app.time_semantics import format_utc_storage, utc_now
from test_mybot_runtime_budget import _answer, _context, _runtime


QUESTION = "核对已收集的资料，禁止下单。"


def schema():
    return {"type": "function", "function": {
        "name": "agim_now", "description": "离线只读核验工具",
        "parameters": {"type": "object", "properties": {"seq": {"type": "integer"}},
                       "required": ["seq"], "additionalProperties": False}}}


def tool_response(number, *, reasoning=None):
    return {"content": "核验当前资料", "finish_reason": "tool_calls",
            "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            "reasoning_content": reasoning or f"完整原始私有推理-{number}",
            "tool_calls": [{"id": f"pipeline-call-{number}", "type": "function", "function": {
                "name": "agim_now", "arguments": json.dumps({"seq": number})}}]}


def protocol_pair(number, text, **kwargs):
    response = tool_response(number, **kwargs)
    return [{"role": "assistant", **{key: response[key] for key in ("content", "reasoning_content", "tool_calls")}},
            {"role": "tool", "tool_call_id": f"pipeline-call-{number}", "content": text}]


def assert_complete_protocol(test, messages):
    index = 0
    while index < len(messages):
        row = messages[index]
        if row.get("role") == "assistant" and row.get("tool_calls"):
            calls = row["tool_calls"]
            expected = {call["id"] for call in calls}
            index += 1
            results = []
            while index < len(messages) and messages[index].get("role") == "tool":
                results.append(messages[index]["tool_call_id"])
                index += 1
            test.assertEqual(len(results), len(expected))
            test.assertEqual(set(results), expected)
            continue
        test.assertNotEqual(row.get("role"), "tool", "orphan tool result in provider/checkpoint view")
        index += 1


class MybotContextPipelineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mybot-context-pipeline-")
        self.addCleanup(self.temp.cleanup)
        settings = patch.multiple(config, DB_ENGINE="sqlite",
            DB_PATH=str(Path(self.temp.name) / "pipeline.db"))
        settings.start(); self.addCleanup(settings.stop)
        flags = patch.dict(os.environ, {"MYBOT_SESSION_TRANSCRIPT": "1", "MYBOT_HISTORY_SUMMARY_LLM": "0"})
        flags.start(); self.addCleanup(flags.stop)
        # This fixture is private and disposable; no production schema/model is opened.
        with get_conn() as conn:
            conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,user_message TEXT,answer TEXT,error TEXT,execution_owner TEXT,execution_lease_until TEXT,created_at TEXT,finished_at TEXT);
INSERT INTO mybot(id,user_id) VALUES(10,1);
INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,answer,created_at) VALUES
 (100,1,10,'running','核对已收集的资料，禁止下单。','公开历史原文不应改写','2026-11-01 00:00:00');
""")
            conn.execute("UPDATE mybot_run SET execution_owner=?,execution_lease_until=? WHERE id=100",
                         ("offline-worker", format_utc_storage(utc_now() + timedelta(minutes=5))))
        ensure_mybot_session_schema()
        self.assertTrue(ensure_mybot_transcript_compaction_schema())
        for target in ("app.mybot_session._hydrate_session_entries", "app.mybot_transcript_store._hydrate_session_entries"):
            hydration = patch(target, side_effect=lambda _session, entries, **_kwargs: list(entries))
            hydration.start(); self.addCleanup(hydration.stop)
        self.owner_context = {"user_id": 1, "bot_id": 10, "run_id": 100}

    def bind_legacy(self):
        token = bind_legacy_execution(100, "offline-worker")
        self.addCleanup(reset_legacy_execution, token)

    def raw_history(self):
        with get_conn() as conn:
            return ([dict(row) for row in conn.execute("SELECT * FROM mybot_session_entry ORDER BY id")],
                    dict(conn.execute("SELECT * FROM mybot_run WHERE id=100").fetchone()))

    def checkpoints(self):
        with get_conn() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM mybot_transcript_compaction ORDER BY id")]

    def make_v2(self):
        with get_conn() as conn:
            conn.executescript(turn_schema())
        ensure_turn(1, 10, 100, text=QUESTION)
        lease = claim_turn(1, 10, 100, owner="offline-worker")
        self.assertIsNotNone(lease)
        controller = TurnController.from_lease(1, 10, 100, lease)
        token = bind_turn_controller(controller, user_id=1, bot_id=10, run_id=100)
        self.addCleanup(reset_turn_controller, token)
        return controller

    async def test_preturn_append_is_used_by_first_real_main_request_and_usage_is_charged(self):
        self.bind_legacy()
        with get_conn() as conn:
            conn.execute("INSERT INTO mybot_session(id,user_id,bot_id,compact_summary) VALUES(1,1,10,'先前约束：禁止下单。')")
            for eid, rid, role, text in [
                (1, 90, "user", "核对600570，保留2026-10-30的价格口径。"),
                (2, 90, "assistant", "旧正文禁止静默截断，数值731.25元。" + "原始历史资料" * 1_800),
                (3, 91, "user", "最近一问需要保持原样。"),
                (4, 91, "assistant", "最新回答仍要保留原样。"),
            ]:
                conn.execute("INSERT INTO mybot_session_entry(id,session_id,run_id,role,content) VALUES(?,1,?,?,?)",
                             (eid, rid, role, text))
        original = self.raw_history()
        summary = "600570，2026-10-30口径731.25元；禁止下单。已完成价格核验，下一步核对风险。"
        summary_requests, main_requests = [], []

        async def summarize(model, messages, **kwargs):
            summary_requests.append(deepcopy(messages))
            serialized = json.dumps(messages, ensure_ascii=False)
            self.assertIn("731.25", serialized)
            self.assertIn("禁止下单", serialized)
            self.assertNotIn("最新回答仍要保留原样", serialized)
            self.assertIsNone(kwargs["tools"])
            return {"content": summary, "finish_reason": "stop",
                    "usage": {"prompt_tokens": 60, "completion_tokens": 7}}

        async def main(model, messages, **kwargs):
            main_requests.append(deepcopy(messages))
            # The first real main request must already observe a durable summary.
            self.assertEqual(len(self.checkpoints()), 1)
            self.assertIn(summary, json.dumps(messages, ensure_ascii=False))
            self.assertNotIn("旧正文禁止静默截断", json.dumps(messages, ensure_ascii=False))
            self.assertIn("最新回答仍要保留原样", json.dumps(messages, ensure_ascii=False))
            response = _answer("已核对历史资料中的口径与约束。")
            response["usage"] = {"prompt_tokens": 100, "completion_tokens": 20}
            return response

        with ExitStack() as stack:
            stack.enter_context(_runtime(main))
            for target in ("app.mybot_local._mybot_local_system_base", "app.mybot_messaging.messaging_runtime_hint",
                           "app.mybot_mentions.load_turn_mention_hint", "app.mybot_memo.memo_injection_text",
                           "app.skill_service.runtime_hint", "app.mybot_work_agreement.runtime_agreement"):
                stack.enter_context(patch(target, return_value=""))
            stack.enter_context(patch("app.mybot_local.bot_chat_tool_allowlist", return_value=[]))
            stack.enter_context(patch("app.mybot_models.resolve_mybot_model",
                                      return_value=SimpleNamespace(key="mybot_flash", thinking_level="high")))
            stack.enter_context(patch("app.mybot_model_policy.input_tokens_for_effort", return_value=16_000))
            stack.enter_context(patch("app.mybot_research.classify_research_intent",
                                      return_value=SimpleNamespace(requires_research=False)))
            stack.enter_context(patch("app.mybot_tool_results.bind_mybot_workspace", return_value=None))
            stack.enter_context(patch("app.mybot_billing.gate_local_turn"))
            charge = stack.enter_context(patch("app.mybot_billing.charge_local_turn"))
            stack.enter_context(patch("app.mybot_local._humanize_local_final", side_effect=lambda text, **_: text))
            stack.enter_context(patch("app.mybot_transcript_compaction.chat_completion", side_effect=summarize))
            stack.enter_context(patch.multiple(config, MYBOT_CTX_COMPACT=True,
                MYBOT_CTX_COMPACT_AT_TOKENS=6_000, MYBOT_CTX_COMPACT_KEEP_RECENT_TOKENS=1_000,
                MYBOT_CTX_COMPACT_RESERVE_TOKENS=2_000, MYBOT_CTX_LOOKAHEAD_TOKENS=0, create=True))
            result = await _execute_light_chat(user_id=1, bot_id=10, run_id=100,
                text=QUESTION, persona="", bot_name="离线机器人", symbols=[])
        self.assertIn("已核对", str(result))
        self.assertEqual(len(main_requests), 1)
        self.assertGreaterEqual(len(summary_requests), 1)
        self.assertEqual(self.raw_history(), original)
        charged_result = charge.call_args.args[2]
        self.assertEqual(charged_result.usage["input_tokens"], 100 + len(summary_requests) * 60)
        self.assertEqual(charged_result.usage["output_tokens"], 20 + len(summary_requests) * 7)
        summary_row = next(row for row in main_requests[0] if summary in str(row.get("content")))
        self.assertEqual(summary_row["role"], "user")
        self.assertTrue(summary_row["content"].startswith(MYBOT_HISTORY_EVIDENCE_PREFIX))

    async def test_l1_clears_only_provider_copy_real_v2_checkpoint_keeps_original_pairs(self):
        controller = self.make_v2()
        context = _context(100_000, **self.owner_context, _mybot_work_turn=controller)
        responses = [tool_response(i) for i in range(1, 4)] + [_answer("已核对完三条原始证据。")]
        outputs = {i: f"ORIGINAL_{i}_value=731.25;" + "证据" * 1_000 for i in range(1, 4)}
        provider_requests = []

        async def main(model, messages, **kwargs):
            provider_requests.append(deepcopy(messages))
            assert_complete_protocol(self, messages)
            return responses.pop(0)

        async def handle(name, arguments, *_args, **_kwargs):
            return outputs[arguments["seq"]], None

        with _runtime(main, tools=[schema()]), \
                patch("app.agent_runtime._run_handler", side_effect=handle), \
                patch.multiple(config, MYBOT_CTX_CLEAR=True, MYBOT_CTX_CLEAR_TRIGGER_TOKENS=0,
                    MYBOT_CTX_CLEAR_KEEP_TOOL_USES=1, MYBOT_CTX_CLEAR_AT_LEAST_CHARS=0,
                    MYBOT_CTX_COMPACT=False, MYBOT_TOOL_RESULT_MAX_CHARS=100_000,
                    MYBOT_TOOL_RESULT_FILE_THRESHOLD_CHARS=100_000, create=True):
            result = await run_agent("mybot_flash", QUESTION, context=context,
                thinking={"type": "enabled"}, tools_allowlist=["agim_now"], max_iter=5)
        self.assertIsNone(result.error)
        self.assertEqual(len(provider_requests), 4)
        last_provider_tools = [row for row in provider_requests[-1] if row.get("role") == "tool"]
        self.assertTrue(last_provider_tools[0]["content"].startswith(CLEARED_TOOL_RESULT_PREFIX))
        self.assertEqual(last_provider_tools[-1]["content"], outputs[3])
        checkpoint = controller.restore_checkpoint()
        self.assertIsNotNone(checkpoint)
        authoritative = checkpoint["messages"]
        assert_complete_protocol(self, authoritative)
        original_tools = [row for row in authoritative if row.get("role") == "tool"]
        self.assertEqual([row["content"] for row in original_tools], [outputs[i] for i in range(1, 4)])
        self.assertFalse(any(row["content"].startswith(CLEARED_TOOL_RESULT_PREFIX) for row in original_tools))
        assistant_rows = [row for row in authoritative if row.get("tool_calls")]
        for number, row in enumerate(assistant_rows, 1):
            self.assertEqual(row["reasoning_content"], f"完整原始私有推理-{number}")
            self.assertEqual(row["tool_calls"], tool_response(number)["tool_calls"])
        self.assertEqual(self.checkpoints(), [])

    async def test_finalization_keeps_l2_summary_without_reexpanding_its_original_archive(self):
        self.bind_legacy()
        context = _context(32_000, **self.owner_context)
        current_question = QUESTION + "\n需原样保留的当前输入：" + "约束" * 13_000
        old = "OLD_L2_ARCHIVE_PRIVATE_ONLY; value=731.25;" + "x" * 3_000
        recent = "RECENT_COMPLETE_RESULT; value=732.50"
        responses = [tool_response(1), tool_response(2, reasoning="RECENT_PRIVATE_COT" + "复核" * 2_000),
                     {**_answer("已基于既有证据完成核验，并保留禁止下单约束。"),
                      "usage": {"prompt_tokens": 200, "completion_tokens": 40}}]
        summary = "历史来源已核对731.25元，禁止下单；继续核验最近一条结果的时点。"
        provider_requests = []

        async def main(model, messages, **kwargs):
            provider_requests.append((deepcopy(messages), deepcopy(kwargs)))
            assert_complete_protocol(self, messages)
            return responses.pop(0)

        async def handle(name, arguments, *_args, **_kwargs):
            return old if arguments["seq"] == 1 else recent, None

        with _runtime(main, tools=[schema()]), \
                patch("app.agent_runtime._run_handler", side_effect=handle), \
                patch("app.mybot_transcript_compaction.chat_completion", new_callable=AsyncMock,
                      return_value={"content": summary, "finish_reason": "stop",
                                    "usage": {"prompt_tokens": 50, "completion_tokens": 5}}) as summarizer, \
                patch.multiple(config, MYBOT_CTX_CLEAR=False, MYBOT_CTX_COMPACT=True,
                    MYBOT_CTX_COMPACT_AT_TOKENS=0, MYBOT_CTX_COMPACT_KEEP_RECENT_TOKENS=6_400,
                    MYBOT_CTX_COMPACT_RESERVE_TOKENS=0, MYBOT_CTX_LOOKAHEAD_TOKENS=0,
                    MYBOT_TOOL_RESULT_MAX_CHARS=100_000,
                    MYBOT_TOOL_RESULT_FILE_THRESHOLD_CHARS=100_000, create=True):
            result = await run_agent("mybot_flash", current_question, context=context,
                thinking={"type": "enabled"}, tools_allowlist=["agim_now"], max_iter=2)
        self.assertIsNone(result.error)
        self.assertEqual(len(provider_requests), 3)
        summarizer.assert_awaited_once()
        self.assertEqual(len(self.checkpoints()), 1)
        self.assertIn(old, self.checkpoints()[0]["source_json"])
        final_messages, final_kwargs = provider_requests[-1]
        self.assertIsNone(final_kwargs["tools"])
        serialized = json.dumps(final_messages, ensure_ascii=False)
        self.assertIn(summary, serialized)
        self.assertIn(recent, serialized)
        self.assertNotIn("OLD_L2_ARCHIVE_PRIVATE_ONLY", serialized)
        self.assertNotIn("RECENT_PRIVATE_COT", serialized)
        self.assertIn(FINAL_EVIDENCE_PREFIX, serialized)
        self.assertIn({"role": "user", "content": current_question}, final_messages)
        self.assertEqual(result.usage["input_tokens"], 450)
        self.assertEqual(result.usage["output_tokens"], 65)

    async def test_v2_crash_after_compaction_append_recovers_on_fresh_lease_without_new_summary(self):
        controller = self.make_v2()
        context = _context(20_000, **self.owner_context, _mybot_work_turn=controller)
        old = "CRASH_ARCHIVE_ONLY; price=731.25;" + "私有原文" * 3_000
        recent = "RECENT_RAW_KEEP; price=732.50"
        original_messages = [{"role": "system", "content": "系统安全约束"},
                             {"role": "user", "content": QUESTION},
                             *protocol_pair(1, old), *protocol_pair(2, recent)]
        original_protocol = deepcopy(original_messages)
        controller.checkpoint({"messages": original_messages, "history_positions": [],
                               "tool_names": ["agim_now", "agim_now"],
                               "protocol_archive": [], "observations": {}})
        settings = resolve_context_budget_settings(20_000, {
            "MYBOT_CTX_COMPACT": True, "MYBOT_CTX_COMPACT_KEEP_RECENT_TOKENS": 1_800})
        prepared = compaction.prepare_run_compaction(original_messages, settings)
        self.assertIsNotNone(prepared)
        summary = "崩溃前已核对600570的731.25元口径；禁止下单，继续核验最新时点。"
        reference = append_run_compaction(context, {"summary": summary,
            "source": prepared.source, "source_digest": prepared.source_digest,
            "folded_indexes": list(prepared.folded_indexes), "retained_messages": prepared.retained,
            "tokens_before": 18_000, "reason": "mid_turn"})
        self.assertTrue(reference)
        # Simulate process death here: the older WorkTurn checkpoint is still raw.
        self.assertEqual(controller.restore_checkpoint()["messages"], original_protocol)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_turn_state SET lease_until=? WHERE run_id=100",
                         (format_utc_storage(utc_now() - timedelta(seconds=5)),))
            conn.execute("UPDATE mybot_run SET execution_owner=NULL,execution_lease_until=NULL WHERE id=100")
        fresh = claim_turn(1, 10, 100, owner="resumed-worker")
        self.assertIsNotNone(fresh)
        resumed_controller = TurnController.from_lease(1, 10, 100, fresh)
        self.assertGreater(resumed_controller.fencing_token, controller.fencing_token)
        token = bind_turn_controller(resumed_controller, user_id=1, bot_id=10, run_id=100)
        self.addCleanup(reset_turn_controller, token)
        resumed = _context(20_000, **self.owner_context, _mybot_work_turn=resumed_controller)
        provider_requests = []

        async def main(model, messages, **kwargs):
            provider_requests.append(deepcopy(messages))
            rendered = json.dumps(messages, ensure_ascii=False)
            self.assertIn(summary, rendered)
            self.assertIn(recent, rendered)
            self.assertNotIn("CRASH_ARCHIVE_ONLY", rendered)
            self.assertIn("已恢复同一工作回合", rendered)
            self.assertTrue(resumed[compaction.STATE_KEY]["mid_attempted"])
            assert_complete_protocol(self, messages)
            return _answer("已恢复既有核验结果，并继续完成当前回答。")

        with _runtime(main, tools=[schema()]), \
                patch("app.mybot_transcript_compaction.summarize_transcript", new_callable=AsyncMock) as summary_model, \
                patch.multiple(config, MYBOT_CTX_CLEAR=False, MYBOT_CTX_COMPACT=True,
                    MYBOT_CTX_COMPACT_AT_TOKENS=6_000, MYBOT_CTX_LOOKAHEAD_TOKENS=0, create=True):
            result = await run_agent("mybot_flash", QUESTION, context=resumed,
                thinking={"type": "enabled"}, tools_allowlist=["agim_now"], max_iter=2)
        self.assertIsNone(result.error)
        summary_model.assert_not_awaited()
        self.assertEqual(len(provider_requests), 1)
        self.assertEqual(len(self.checkpoints()), 1)
        self.assertEqual(resumed[compaction.STATE_KEY]["records"][0]["reason"], "mid_turn_recovered")
        self.assertEqual(original_messages, original_protocol)

    async def test_hard_fitting_does_not_mutate_prepared_or_caller_history(self):
        history = [mybot_history_evidence("Page id=71\n" + "原始完整资料" * 8_000 + "\n尾部数值731.25和硬约束禁止下单。")]
        original_history = deepcopy(history)
        prepared = []
        provider_requests = []
        real_prepare = agent_runtime._prepare_history

        def capture_prepared(*args, **kwargs):
            rows = real_prepare(*args, **kwargs)
            prepared.append((rows, deepcopy(rows)))
            return rows

        async def main(model, messages, **kwargs):
            provider_requests.append(deepcopy(messages))
            return _answer("已依据保留的原始引用核对关键约束。")

        with _runtime(main), patch("app.agent_runtime._prepare_history", side_effect=capture_prepared), \
                patch.multiple(config, MYBOT_CTX_CLEAR=False, MYBOT_CTX_COMPACT=False, create=True):
            result = await run_agent("mybot_flash", QUESTION, context=_context(6_000),
                                    history=history, max_iter=1)
        self.assertIsNone(result.error)
        self.assertEqual(history, original_history)
        self.assertTrue(prepared)
        for source, snapshot in prepared:
            self.assertEqual(source, snapshot)
        outbound = next(row for row in provider_requests[0]
                        if str(row.get("content", "")).startswith(MYBOT_HISTORY_EVIDENCE_PREFIX))
        self.assertIn("library_preview", outbound["content"])
        self.assertIn("Page id=71", outbound["content"])
        self.assertIn("731.25", outbound["content"])
        self.assertNotIn("library_preview", prepared[0][0][0]["content"])
        self.assertGreater(len(prepared[0][0][0]["content"]), len(outbound["content"]))

    async def test_first_l2_during_finalization_uses_real_final_budget_reservation(self):
        controller = self.make_v2()
        context = _context(32_000, **self.owner_context, _mybot_work_turn=controller)
        ledger = ensure_turn_budget(context)
        ledger.start_finalizing()
        controller.set_phase("finalizing")
        rows = [{"role": "system", "content": "系统安全约束"},
                {"role": "user", "content": QUESTION},
                *protocol_pair(1, "历史原文731.25元，禁止下单。" + "原始证据" * 2_000),
                *protocol_pair(2, "最新资料732.50元")]
        settings = resolve_context_budget_settings(32_000, {
            "MYBOT_CTX_COMPACT": True, "MYBOT_CTX_COMPACT_KEEP_RECENT_TOKENS": 1_800,
            "MYBOT_CTX_COMPACT_AT_TOKENS": 6_000, "MYBOT_CTX_LOOKAHEAD_TOKENS": 0})
        usage = []
        with patch("app.mybot_transcript_compaction.chat_completion", new_callable=AsyncMock,
                   return_value={"content": "已核对731.25元和禁止下单约束，继续保留最新资料。",
                                 "finish_reason": "stop", "usage": {"prompt_tokens": 50, "completion_tokens": 5}}) as model:
            changed = await compaction.compact_during_turn(rows, after_l1_tokens=20_000,
                budget=settings, model="synthetic-offline", context=context,
                on_usage=usage.append, final=True)
        self.assertTrue(changed)
        model.assert_awaited_once()
        metrics = ledger.snapshot()
        self.assertTrue(metrics["finalizing"])
        self.assertEqual(metrics["stages"]["context_compaction"]["api_attempts"], 1)
        self.assertEqual((metrics["input_token_exposure"], metrics["output_token_exposure"]), (50, 5))
        self.assertEqual(usage, [{"prompt_tokens": 50, "completion_tokens": 5}])
        with get_conn() as conn:
            state = json.loads(conn.execute("SELECT budget_json FROM mybot_turn_state WHERE run_id=100").fetchone()[0])
        self.assertTrue(all(item["final"] for item in state["attempts"].values()))
        self.assertEqual(len(self.checkpoints()), 1)


    async def test_117k_historical_user_source_is_bounded_before_first_provider_request_and_readable(self):
        import re
        from app.agent_runtime_context import estimate_mybot_request_tokens, is_mybot_history_evidence
        from app.mybot_context_metrics import AUDIT_KEY
        self.bind_legacy()
        facts = "2026-11-03，合成候选603233买点19.8—20.2；601083买点13.6—13.9；301520买点55—57；禁止下单。"
        history = [mybot_history_evidence(f"历史{i}：{facts}" + "完整历史材料。" * 7_000) for i in range(3)]
        original = deepcopy(history)
        context = _context(131_072, **self.owner_context)
        provider_requests = []
        async def main(model, messages, **kwargs):
            provider_requests.append(deepcopy(messages))
            self.assertIn({"role": "user", "content": QUESTION}, messages)
            assert_complete_protocol(self, messages)
            if len(provider_requests) == 1:
                live_history = [row for row in messages if is_mybot_history_evidence(row)]
                # No-provider compression failure still has a fully recoverable
                # fallback instead of injecting the entire 117k history rail.
                self.assertLess(estimate_mybot_request_tokens(live_history), 13_500)
                reference = re.findall(r"history-[0-9a-f]{32}", json.dumps(messages, ensure_ascii=False))[0]
                response = tool_response(1)
                response["tool_calls"][0]["function"] = {"name": "mybot_read_observation", "arguments": json.dumps({"observation_id": reference, "limit": 6000})}
                return response
            observed = next(row["content"] for row in messages if row.get("role") == "tool")
            for fact in ("603233", "601083", "301520", "19.8", "13.6", "55", "2026-11-03"):
                self.assertIn(fact, observed)
            return {**_answer("已读回原始三只候选与买点，保留禁止下单约束。"), "usage": {"prompt_tokens": 500, "completion_tokens": 20}}
        with _runtime(main, tools=[schema()]), patch.multiple(config,
                MYBOT_CTX_HISTORY_TOKENS=12_000, MYBOT_CTX_COMPACT=False, create=True):
            result = await run_agent("mybot_flash", QUESTION, context=context, history=history,
                                    thinking={"type": "enabled"}, tools_allowlist=["agim_now"], max_iter=3)
        self.assertIsNone(result.error)
        self.assertEqual(len(provider_requests), 2)
        self.assertEqual(history, original)
        audit = context[AUDIT_KEY]
        first = audit.recent[0]["projection"]
        self.assertGreater(first["stages"]["raw"]["components"]["history"], 117_000)
        self.assertLess(first["stages"]["outbound"]["components"]["history"], 12_000)
        self.assertTrue(first["history_projection"]["applied"])
        self.assertEqual(audit.totals["attempts"], 2)


if __name__ == "__main__":
    unittest.main()
