"""MyBot DeepSeek request policy, without credentials or upstream calls."""
from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from app import llm


def _model(**overrides):
    row = {
        "key": "mybot_flash", "catalog": "mybot", "name": "MyBot Flash",
        "backend": "deepseek-flash", "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1", "api_key": "fixture-only",
        "timeout_sec": 60, "max_tokens": 65_536, "thinking_level": "high",
        "temperature": 0.2, "top_p": 0.9, "seed": 42, "extra_config": "{}",
        "step_reflect": 0, "enabled": 1, "is_default": 0,
    }
    row.update(overrides)
    return row


def _body(row=None, **overrides):
    kwargs = dict(stream=False, tools=None, temperature=None, max_tokens=None, role="invest")
    kwargs.update(overrides)
    return llm._build_body(
        _model() if row is None else row,
        [{"role": "user", "content": "核验历史材料，现价必须调用工具。"}],
        **kwargs,
    )


class MybotDeepSeekSamplingTests(unittest.TestCase):
    def test_invest_uses_high_and_64k_without_legacy_sampling(self):
        body = _body()
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertEqual(body["thinking"], {"type": "enabled"})
        self.assertEqual(body["reasoning_effort"], "high")
        self.assertEqual(body["max_tokens"], 65_536)
        for field in ("temperature", "top_p", "seed"):
            self.assertNotIn(field, body)

    def test_pro_and_arbitrary_mybot_keys_apply_same_thinking_policy(self):
        body = _body(_model(key="research-custom", backend="deepseek-v4-pro", thinking_level="max", max_tokens=131_072))
        self.assertEqual(body["reasoning_effort"], "max")
        self.assertEqual(body["max_tokens"], 131_072)
        self.assertNotIn("temperature", body)
        self.assertNotIn("top_p", body)
        self.assertNotIn("seed", body)

    def test_explicit_output_limit_is_preserved_but_ineffective_sampling_is_removed(self):
        body = _body(
            _model(extra_config=json.dumps({"temperature": 0.7, "top_p": 0.98, "presence_penalty": 0.5, "frequency_penalty": 0.2})),
            max_tokens=4096, temperature=0.1,
        )
        self.assertEqual(body["max_tokens"], 4096)
        for field in ("temperature", "top_p", "seed", "presence_penalty", "frequency_penalty"):
            self.assertNotIn(field, body)

    def test_disabled_thinking_preserves_effective_sampling_overrides(self):
        body = _body(thinking={"type": "disabled"}, temperature=0.1, max_tokens=512)
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual(body["temperature"], 0.1)
        self.assertEqual(body["top_p"], 0.9)
        self.assertEqual(body["max_tokens"], 512)
        self.assertNotIn("seed", body)

    def test_extra_thinking_override_is_respected(self):
        body = _body(_model(extra_config='{"thinking":{"type":"disabled"}}'))
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual(body["temperature"], 0.2)
        self.assertNotIn("seed", body)

    def test_reasoning_effort_without_thinking_toggle_uses_provider_mode_semantics(self):
        for level, enabled in (("none", False), ("low", True), ("high", True), ("max", True)):
            with self.subTest(level=level):
                body = _body(_model(extra_config=json.dumps({"reasoning_effort": level})))
                self.assertEqual("temperature" not in body, enabled)
                self.assertNotIn("seed", body)

    def test_myfund_model_is_not_changed(self):
        body = _body(_model(key="flash", catalog="myfund"))
        self.assertEqual(body["temperature"], 0.2)
        self.assertEqual(body["top_p"], 0.9)
        self.assertEqual(body["seed"], 42)

    def test_explicit_myfund_catalog_wins_even_for_legacy_mybot_key(self):
        self.assertEqual(_body(_model(catalog="myfund"))["seed"], 42)

    def test_other_mybot_provider_is_not_changed(self):
        body = _body(_model(provider="other", backend="other-reasoner"))
        self.assertEqual(body["temperature"], 0.2)
        self.assertEqual(body["top_p"], 0.9)
        self.assertEqual(body["seed"], 42)

    def test_tools_and_reasoning_history_are_not_rewritten(self):
        messages = [
            {"role": "assistant", "content": "核对数据", "reasoning_content": "fixture-reasoning", "tool_calls": [{"id": "call_1"}]},
            {"role": "tool", "tool_call_id": "call_1", "content": "fixture-data"},
        ]
        tools = [{"type": "function", "function": {"name": "quote"}}]
        body = llm._build_body(_model(), messages, stream=True, tools=tools, temperature=None, max_tokens=None, role="invest")
        self.assertEqual(body["messages"], messages)
        self.assertEqual(body["tools"], tools)
        self.assertEqual(body["messages"][0]["reasoning_content"], "fixture-reasoning")


class ModelCatalogLoadingTests(unittest.TestCase):
    def _load_fixture(self, *, with_catalog):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        row = _model(key="custom-research")
        if not with_catalog:
            row.pop("catalog")
        columns = ["id INTEGER PRIMARY KEY"] + [f'"{key}"' for key in row]
        conn.execute(f'CREATE TABLE model ({", ".join(columns)})')
        column_sql = ", ".join(f'"{key}"' for key in row)
        conn.execute(f'INSERT INTO model ({column_sql}) VALUES ({", ".join("?" for _ in row)})', list(row.values()))

        @contextmanager
        def fixture_conn():
            yield conn

        with patch.object(llm, "get_conn", fixture_conn):
            return llm._load_model("custom-research")

    def test_reads_mybot_catalog_for_custom_model_key(self):
        self.assertEqual(self._load_fixture(with_catalog=True)["catalog"], "mybot")

    def test_missing_catalog_does_not_write_or_require_migration(self):
        self.assertEqual(self._load_fixture(with_catalog=False)["catalog"], "myfund")


if __name__ == "__main__":
    unittest.main()
