"""History elision for micro-research tool arguments and tool results.

The character budget serializes the whole generation transcript. Repeated
writes otherwise keep every previous HTML body inside tool-call arguments.
"""
import json
import unittest

from app.micro_research_generation import elide_stale_tool_payloads


def _call(call_id, name, arguments):
    text = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": text}}


def _round(call_id, name, arguments, result, reasoning="trace"):
    body = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    return [
        {"role": "assistant", "content": "", "reasoning_content": reasoning,
         "tool_calls": [_call(call_id, name, arguments)]},
        {"role": "tool", "tool_call_id": call_id, "content": body},
    ]


def _history():
    old_html = "<html>" + ("H" * 4_000) + "OLD-BODY</html>"
    new_html = "<html>" + ("N" * 4_000) + "NEW-BODY</html>"
    page = json.dumps({"ok": True, "stdout": "P" * 3_000, "truncated": True}, ensure_ascii=False)
    quote_args = json.dumps({"symbol": "600570", "market": "CN"}, ensure_ascii=False)
    quote_result = json.dumps({"ok": True, "price": 12.5}, ensure_ascii=False)
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "研究土豆财报"},
        *_round("w1", "invstbot_write_file", {"path": "index.html", "content": old_html},
                {"ok": True, "path": "index.html", "bytes": len(old_html)}, reasoning="first write"),
        *_round("b1", "invstbot_bash", {"command": "cat index.html"}, page),
        *_round("q1", "invstbot_quote", quote_args, quote_result),
        {"role": "user", "content": "服务器自测未通过，请修复后重新提交：断言失败"},
        *_round("w2", "invstbot_write_file", {"path": "index.html", "content": new_html},
                {"ok": True, "path": "index.html", "bytes": len(new_html)}, reasoning="latest write"),
    ]
    return messages, old_html, new_html, page, quote_args, quote_result


class StaleToolPayloadElisionTests(unittest.TestCase):
    def test_large_historical_arguments_and_tool_results_are_elided(self):
        messages, old_html, _new_html, page, quote_args, quote_result = _history()
        elided = elide_stale_tool_payloads(messages)

        historical = json.loads(elided[2]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(historical["path"], "index.html")
        self.assertNotIn("OLD-BODY", historical["content"])
        self.assertNotIn("H" * 50, historical["content"])
        self.assertEqual(
            historical["content"],
            f"[elided tool_arguments: invstbot_write_file content; chars={len(old_html)}]",
        )
        self.assertEqual(elided[2]["reasoning_content"], "first write")

        catalog = json.loads(elided[5]["content"])
        self.assertTrue(catalog["ok"])
        self.assertTrue(catalog["truncated"])
        self.assertNotIn("stdout", catalog)
        self.assertNotIn("P" * 50, elided[5]["content"])
        self.assertEqual(
            catalog["elided"],
            f"[elided tool_result: invstbot_bash; chars={len(page)}]",
        )
        # Short calls in older rounds stay available for the next edit.
        self.assertIs(elided[6], messages[6])
        self.assertIs(elided[7], messages[7])
        self.assertEqual(elided[6]["tool_calls"][0]["function"]["arguments"], quote_args)
        self.assertEqual(elided[7]["content"], quote_result)
        self.assertEqual(elided[8]["content"], messages[8]["content"])

    def test_latest_round_is_preserved(self):
        messages, _old_html, new_html, _page, _quote_args, _quote_result = _history()
        elided = elide_stale_tool_payloads(messages)

        self.assertIs(elided[-2], messages[-2])
        self.assertIs(elided[-1], messages[-1])
        latest = json.loads(elided[-2]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(latest["path"], "index.html")
        self.assertEqual(latest["content"], new_html)
        self.assertIn("NEW-BODY", latest["content"])
        receipt = json.loads(elided[-1]["content"])
        self.assertEqual(receipt["path"], "index.html")
        self.assertEqual(receipt["bytes"], len(new_html))
        self.assertEqual(elided[-2]["reasoning_content"], "latest write")
        single = messages[:4]
        self.assertIs(elide_stale_tool_payloads(single), single)

    def test_elision_is_idempotent_and_does_not_nest_markers(self):
        messages, old_html, _new_html, _page, _quote_args, _quote_result = _history()
        once = elide_stale_tool_payloads(messages)
        twice = elide_stale_tool_payloads(once)
        self.assertIs(twice, once)
        historical = json.loads(once[2]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(historical["content"].count("[elided"), 1)
        self.assertIn(f"chars={len(old_html)}", historical["content"])
        self.assertNotIn(f"chars={len(historical['content'])}", historical["content"])

        fake = "[elided tool_arguments: invstbot_write_file content; chars=4]" + ("Z" * 5_000)
        poisoned = [
            *_round("w1", "invstbot_write_file", {"path": "index.html", "content": fake},
                    {"ok": True, "path": "index.html", "bytes": 1}),
            *_round("w2", "invstbot_write_file", {"path": "index.html", "content": "ok"},
                    {"ok": True, "path": "index.html", "bytes": 2}),
        ]
        cleaned = elide_stale_tool_payloads(poisoned)
        again = elide_stale_tool_payloads(cleaned)
        self.assertIs(again, cleaned)
        body = json.loads(cleaned[0]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(body["path"], "index.html")
        self.assertNotIn("Z" * 20, body["content"])
        self.assertEqual(body["content"].count("[elided"), 1)
        self.assertIn(f"chars={len(fake)}", body["content"])
        self.assertNotIn("chars=4]", body["content"])

        # A later round must not recount an already elided body.
        extended = [*cleaned, *_round("w3", "invstbot_write_file",
                                       {"path": "index.html", "content": "Q" * 3_000},
                                       {"ok": True, "path": "index.html", "bytes": 3})]
        follow = elide_stale_tool_payloads(extended)
        kept = json.loads(follow[0]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(kept["content"], body["content"])
        self.assertIs(elide_stale_tool_payloads(follow), follow)


if __name__ == "__main__":
    unittest.main()
