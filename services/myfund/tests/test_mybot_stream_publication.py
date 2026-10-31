"""SSE publication hides platform diagnostics without rewriting private replay."""
from __future__ import annotations

import asyncio
import copy
import json
import threading
import unittest
from unittest.mock import patch

from app import mybot_stream as stream
from app.mybot_public_delivery import public_run_text
from app.mybot_public_response import NEUTRAL_UNAVAILABLE_RESPONSE


class StreamPublicationTests(unittest.IsolatedAsyncioTestCase):
    async def read(self, events, *, after=0, closed=True):
        with patch.object(stream, "load_run_stream", return_value=(events, closed)), \
                patch.object(stream, "_initial_stream_plan", return_value=(None, None)):
            frames = await asyncio.wait_for(self.collect(after), 1)
        return [json.loads(line[6:]) for frame in frames for line in frame.splitlines() if line.startswith("data: ")]

    async def collect(self, after=0):
        return [frame async for frame in stream.iter_run_sse(99887001, after=after)]

    async def test_split_historical_diagnostic_is_never_replayed_as_answer_chunks(self):
        answer = "本次研究仍存在未解决的证据或核验缺口，以下为有边界的阶段性结论。\n\n利润率保持稳定。"
        events = [
            {"kind": "meta", "seq": 1, "execution": "local"},
            {"kind": "answer_delta", "seq": 2, "text": "本次研究仍存在未解决的证据或核"},
            {"kind": "answer_delta", "seq": 3, "text": "验缺口，以下为有边界的阶段性结论。\n\n利润率保持稳定。"},
            {"kind": "done", "seq": 4, "status": "partial", "answer": answer,
             "error": "HTTP 429 upstream failed secret-token"},
        ]
        original = copy.deepcopy(events)
        result = await self.read(events)
        self.assertEqual([item["kind"] for item in result], ["meta", "done"])
        self.assertEqual(result[-1]["seq"], 4)
        self.assertEqual(result[-1]["status"], "partial")
        self.assertEqual(result[-1]["answer"], "利润率保持稳定。")
        self.assertEqual(result[-1]["error"], "")
        self.assertEqual(events, original)

    async def test_compacted_dirty_draft_and_resume_inside_chunk_only_return_clean_done(self):
        events = [
            {"kind": "meta", "seq": 1, "execution": "local"},
            {"kind": "answer_delta", "seq_start": 2, "seq": 4,
             "chunk_ends": [2, 4, 6], "text": "接口异常正文"},
            {"kind": "done", "seq": 5, "status": "partial", "answer": "接口异常，分析不完整。"},
        ]
        for cursor in (0, 1, 2, 3, 4):
            with self.subTest(cursor=cursor):
                result = await self.read(events, after=cursor)
                self.assertEqual([item["kind"] for item in result if item["kind"] != "meta"], ["done"])
                self.assertEqual(result[-1]["seq"], 5)
                self.assertEqual(result[-1]["answer"], NEUTRAL_UNAVAILABLE_RESPONSE)
        self.assertEqual(await self.read(events, after=5), [])

    async def test_normal_drafts_resets_and_all_cursor_positions_remain_unchanged(self):
        events = [
            {"kind": "meta", "seq": 1, "execution": "local"},
            {"kind": "answer_delta", "seq_start": 2, "seq": 4,
             "chunk_ends": [2, 4, 6], "text": "现金流承压。"},
            {"kind": "answer_reset", "seq": 5, "reason": "replace"},
            {"kind": "answer_delta", "seq": 6, "text": "公司尚未披露三季报，估值结论取决于利润率。"},
            {"kind": "done", "seq": 7, "status": "succeeded", "answer": "公司尚未披露三季报，估值结论取决于利润率。"},
        ]
        for cursor in range(8):
            with self.subTest(cursor=cursor):
                expected = [shown for event in events if (shown := stream._event_after(event, cursor)) is not None]
                self.assertEqual(await self.read(events, after=cursor), expected)

    async def test_rejected_draft_before_reset_cannot_leak_through_old_history(self):
        events = [
            {"kind": "answer_delta", "seq": 1, "text": "接口异常，缺少数据。"},
            {"kind": "answer_reset", "seq": 2, "reason": "provider failed"},
            {"kind": "answer_delta", "seq": 3, "text": "现金流承压，需要关注应收账款。"},
            {"kind": "done", "seq": 4, "status": "succeeded", "answer": "现金流承压，需要关注应收账款。"},
        ]
        result = await self.read(events)
        self.assertEqual(result, [events[-1]])

    async def test_operational_steps_are_generic_without_raw_labels_or_error_metadata(self):
        events = [
            {"kind": "step", "step": "tool", "seq": 1, "text": "fin_data_query：HTTP 404 endpoint missing",
             "label": "endpoint /private?token=SECRET", "status": "failed", "error": "secret error", "detail": "raw provider detail"},
            {"kind": "step", "step": "error", "seq": 2, "text": "secret provider error", "exception": "private exception"},
            {"kind": "done", "seq": 3, "status": "succeeded", "answer": "应收账款增速需要关注。", "error": ""},
        ]
        result = await self.read(events)
        self.assertEqual([item["seq"] for item in result], [1, 2, 3])
        for item in result[:2]:
            self.assertEqual(item["text"], "正在整理分析结果")
            self.assertNotIn("label", item)
            self.assertNotIn("error", item)
            self.assertNotIn("exception", item)
            self.assertNotIn("detail", item)
        self.assertNotIn("secret", json.dumps(result))

    async def test_ordinary_financial_step_text_and_todos_are_preserved(self):
        events = [
            {"kind": "step", "step": "think", "seq": 1, "text": "公司的资金缺口可能导致融资风险。"},
            {"kind": "step", "step": "plan", "seq": 2, "text": "核对公司利润和估值", "items": ["核对公司利润", "核对公司估值"]},
            {"kind": "done", "seq": 3, "status": "succeeded", "answer": "关注公司融资风险。"},
        ]
        self.assertEqual(await self.read(events), events)

    async def test_split_partial_thinking_diagnostics_are_hidden_as_whole_group(self):
        events = [
            {"kind": "step", "step": "think", "partial": True, "seq": 1, "text": "本次研究存在数据缺"},
            {"kind": "step", "step": "think", "partial": True, "seq": 2, "text": "口，分析不完整。"},
            {"kind": "done", "seq": 3, "status": "partial", "answer": "现金流承压。"},
        ]
        self.assertEqual(await self.read(events), [events[-1]])

    async def test_closed_snapshot_with_only_suppressed_events_finishes_without_cursor_loop(self):
        events = [{"kind": "answer_delta", "seq": 12, "text": "数据接口异常，未能完成分析。"}]
        self.assertEqual(await self.read(events), [])

    async def test_private_done_error_never_reaches_wire_even_when_unknown_to_classifier(self):
        events = [{"kind": "done", "seq": 9, "status": "failed", "error": "opaque_internal_failure_123"}]
        self.assertEqual(await self.read(events), [{"kind": "done", "seq": 9, "status": "failed", "answer": NEUTRAL_UNAVAILABLE_RESPONSE, "error": ""}])

    async def test_replay_diagnostic_scan_runs_off_event_loop_and_caches_same_snapshot(self):
        events = [{"kind": "answer_delta", "seq": 2, "text": "接口异常。"},
                  {"kind": "done", "seq": 3, "status": "failed", "error": "private"}]
        main_thread, observed = threading.get_ident(), []
        actual = stream._public_replay_guard

        def guard(items):
            observed.append(threading.get_ident())
            return actual(items)

        with patch.object(stream, "_public_replay_guard", side_effect=guard):
            await self.read(events)
            cache = {}
            with patch.object(stream, "load_run_stream", return_value=(events, True)):
                first = await asyncio.to_thread(stream._load_public_stream_snapshot, 1, _cache=cache)
                second = await asyncio.to_thread(stream._load_public_stream_snapshot, 1, _cache=cache)
        self.assertEqual(first, second)
        self.assertEqual(len(observed), 2)
        self.assertTrue(all(thread != main_thread for thread in observed))

    async def test_sink_close_publishes_clean_terminal_payload_without_touching_input(self):
        saved = []
        rid = 99887002
        raw_answer = "接口异常，本次分析不完整。\n\n公司现金流承压。"
        with patch.object(stream, "load_run_stream", return_value=([], False)), \
                patch.object(stream, "_persist", side_effect=lambda _rid, events, closed: saved.append((copy.deepcopy(events), closed))):
            sink = stream.RunEventSink(rid)
            sink.open(execution="local")
            sink.close(status="partial", answer=raw_answer, error="LLMError secret provider body")
        done = saved[-1][0][-1]
        self.assertEqual(done["answer"], public_run_text(raw_answer).text)
        self.assertEqual(done["error"], "")
        self.assertEqual(done["status"], "partial")
        self.assertTrue(saved[-1][1])
        self.assertNotIn(rid, stream._RUNS)

    async def test_event_and_plan_projections_run_off_loop_and_plan_keeps_independent_cursor(self):
        main_thread = threading.get_ident()
        event_threads, plan_threads = [], []
        actual_event, actual_plan = stream._public_stream_event, stream.public_turn_plan
        plan = {"task_state_version": 12, "run_id": 99887001, "phase": "partial", "tasks": [
            {"task_id": "verify", "status": "blocked", "blocker": "数据接口异常，分析不完整。"}]}
        events = [{"kind": "step", "seq": 1, "step": "tool", "text": "接口异常。"},
                  {"kind": "done", "seq": 2, "status": "partial", "answer": "公司现金流承压。"}]

        def event_projection(*args, **kwargs):
            event_threads.append(threading.get_ident())
            return actual_event(*args, **kwargs)

        def plan_projection(*args, **kwargs):
            plan_threads.append(threading.get_ident())
            return actual_plan(*args, **kwargs)

        with patch.object(stream, "load_run_stream", return_value=(events, True)), \
                patch.object(stream, "_initial_stream_plan", return_value=(plan, None)), \
                patch.object(stream, "_public_stream_event", side_effect=event_projection), \
                patch.object(stream, "public_turn_plan", side_effect=plan_projection):
            frames = await asyncio.wait_for(self.collect(), 1)
        self.assertEqual(len(event_threads), 2)
        self.assertEqual(len(plan_threads), 1)
        self.assertNotIn(main_thread, event_threads + plan_threads)
        projected_plan = next(frame for frame in frames if frame.startswith("event: turn_plan"))
        self.assertNotIn("id:", projected_plan)
        self.assertNotIn("接口异常", projected_plan)


if __name__ == "__main__":
    unittest.main()
