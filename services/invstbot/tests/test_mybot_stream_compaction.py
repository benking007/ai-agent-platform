"""Compaction preserves SSE cursors and replays only unacknowledged text."""
from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import patch

from app import mybot_stream as stream
from app.agent_types import AgentEvent


class StreamCompactionTests(unittest.TestCase):
    def setUp(self):
        self.run_id = 92001001
        self.persisted = ([], False)

        def persist(_run_id, events, closed):
            # Exercise the same JSON round-trip as another worker / reconnect.
            self.persisted = (json.loads(json.dumps(events)), closed)

        self.persistence = patch.object(stream, "_persist", side_effect=persist)
        self.persistence.start()
        self.addCleanup(self.persistence.stop)
        self.addCleanup(self.clear_memory)

    def clear_memory(self):
        with stream._LOCK:
            stream._RUNS.pop(self.run_id, None)
            stream._WAITERS.pop(self.run_id, None)

    def publish(self, kind, **payload):
        return stream.publish_run_event(
            self.run_id, {"kind": kind, **payload}, closed=kind == "done",
        )

    def read_after(self, after):
        async def consume():
            with patch.object(stream, "load_run_stream", return_value=self.persisted):
                return [chunk async for chunk in stream.iter_run_sse(self.run_id, after)]

        wire = asyncio.run(consume())
        return [json.loads(line[6:]) for chunk in wire for line in chunk.splitlines() if line.startswith("data: ")]

    def test_threshold_never_rewinds_sequence_or_loses_done(self):
        self.publish("meta", execution="local")
        for _ in range(1499):
            self.publish("answer_delta", text="旧🙂")
        latest = self.publish("answer_delta", text="新汉字🙂")
        done = self.publish("done", status="succeeded", answer="完整答案")
        self.assertEqual(latest["seq"], 1501)
        self.assertEqual(done["seq"], 1502)
        replay = self.read_after(1500)
        self.assertEqual([item["kind"] for item in replay], ["answer_delta", "done"])
        self.assertEqual(replay[0]["text"], "新汉字🙂")
        self.assertEqual(replay[-1]["answer"], "完整答案")
        self.assertNotIn("chunk_ends", replay[0])
        self.assertNotIn("seq_start", replay[0])

    def test_every_resume_position_matches_original_uncompacted_events(self):
        originals = [self.publish("meta", execution="local")]
        with patch.object(stream, "_MAX_EVENTS", 4):
            for text in ["一", "", "🙂", "abc", "中", "文"]:
                originals.append(self.publish("answer_delta", text=text))
            originals.append(self.publish("step", step="tool", text="已核对"))
            for text in ["第二段", "x", "🙂", "末尾"]:
                originals.append(self.publish("answer_delta", text=text))
            originals.append(self.publish("answer_reset", reason="replace"))
            originals.append(self.publish("answer_delta", text="新的回答"))
            originals.append(self.publish("done", status="succeeded", answer="新的回答"))

        self.assertEqual([item["seq"] for item in originals], list(range(1, len(originals) + 1)))
        for after in range(len(originals) + 1):
            with self.subTest(after=after):
                expected = [item for item in originals if item["seq"] > after]
                replay = self.read_after(after)
                self.assertEqual(
                    "".join(item["text"] for item in replay if item["kind"] == "answer_delta"),
                    "".join(item["text"] for item in expected if item["kind"] == "answer_delta"),
                )
                self.assertEqual(
                    [item for item in replay if item["kind"] != "answer_delta"],
                    [item for item in expected if item["kind"] != "answer_delta"],
                )
                self.assertTrue(all(item["seq"] > after for item in replay))
                self.assertEqual([item["seq"] for item in replay], sorted({item["seq"] for item in replay}))

    def test_legacy_uncompacted_events_keep_the_wire_contract(self):
        self.publish("meta", execution="local")
        self.publish("answer_delta", text="正文")
        self.publish("done", status="succeeded", answer="正文")
        replay = self.read_after(0)
        self.assertEqual([item["seq"] for item in replay], [1, 2, 3])
        self.assertEqual(replay[1], {"kind": "answer_delta", "text": "正文", "seq": 2})

    def test_compaction_does_not_mutate_the_original_event_ids(self):
        events = [{"kind": "meta", "seq": 1}] + [
            {"kind": "answer_delta", "text": str(seq), "seq": seq}
            for seq in range(2, 7)
        ]
        original = json.loads(json.dumps(events))
        with patch.object(stream, "_MAX_EVENTS", 4):
            compacted = stream._compact(events)
        self.assertEqual(events, original)
        self.assertEqual([item["seq"] for item in compacted], [1, 6])

    def test_orphan_invalidation_does_not_overwrite_persisted_sequence(self):
        self.publish("meta", execution="local")
        self.publish("answer_delta", text="已接收的部分")
        persisted = self.persisted
        with patch.object(stream, "_kick") as wake:
            stream.invalidate_run_stream(self.run_id)
        self.assertNotIn(self.run_id, stream._RUNS)
        self.assertEqual(self.persisted, persisted)
        wake.assert_called_once_with(self.run_id)
        # Recovery marks the DB row failed; the loader can append the next done
        # to the preserved prefix rather than starting at seq=1 again.
        self.persisted = ([*persisted[0], {
            "kind": "done", "seq": 3, "status": "failed", "error": "worker_restarted",
        }], True)
        self.assertEqual(self.read_after(2), [{
            "kind": "done", "seq": 3, "status": "failed", "error": "",
            "answer": "这次暂时无法回复，请稍后再试。",
        }])
        self.assertEqual(self.persisted[0][-1]["error"], "worker_restarted")

    def test_recovered_sink_cannot_recreate_stream_on_late_delta_or_close(self):
        sink = stream.RunEventSink(self.run_id)
        sink.open(execution="local")
        sink.handle(AgentEvent(kind="answer_delta", text="旧内容"))
        persisted = self.persisted
        stream.invalidate_run_stream(self.run_id)
        sink.handle(AgentEvent(kind="answer_delta", text="迟到内容"))
        sink.close(status="failed", error="recovered")
        self.assertNotIn(self.run_id, stream._RUNS)
        self.assertEqual(self.persisted, persisted)

    def test_closed_sink_ignores_late_runtime_callbacks(self):
        sink = stream.RunEventSink(self.run_id)
        sink.open(execution="local")
        sink.close(status="succeeded", answer="正文")
        persisted = self.persisted
        sink.handle(AgentEvent(kind="answer_delta", text="迟到内容"))
        self.assertNotIn(self.run_id, stream._RUNS)
        self.assertEqual(self.persisted, persisted)


if __name__ == "__main__":
    unittest.main()
