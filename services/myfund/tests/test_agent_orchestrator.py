# -*- coding: utf-8 -*-
"""H2 deep_research：拆解 / 并行 / 汇总 / 校验（不打真实上游）。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.agent_orchestrator import (  # noqa: E402
    DEFAULT_SUBTASKS,
    _emit_child_complete_card,
    _forward_public_event,
    parse_judge_json,
    parse_subtasks_json,
    run_deep_research,
    should_deep_research,
)
from app.agent_runtime import AgentEvent, AgentResult  # noqa: E402


def _usage(prompt: int = 10, completion: int = 4) -> dict:
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "input_tokens": prompt,
        "output_tokens": completion,
    }


def _chat_resp(content: str, prompt: int = 6, completion: int = 3) -> dict:
    return {
        "content": content,
        "usage": _usage(prompt, completion),
        "finish_reason": "stop",
        "tool_calls": None,
        "model": "fake",
        "key": "flash",
    }


def _agent_result(answer: str, *, label: str = "quote_hk_realtime", tokens: int = 8) -> AgentResult:
    return AgentResult(
        answer=answer,
        events=[
            AgentEvent(kind="thinking", text="先查数据"),
            AgentEvent(kind="tool", text=answer[:80], icon="📈", label=label),
            AgentEvent(kind="answer", text=answer),
        ],
        usage=_usage(tokens, 4),
        tool_calls=[label],
        finish_reason="stop",
    )


class TestShouldDeepResearch(unittest.TestCase):
    def test_deep_with_market_word(self):
        self.assertTrue(should_deep_research("全面分析港股 00700 腾讯控股"))
        self.assertTrue(should_deep_research("请做一份完整分析报告，标的是美股 AAPL"))
        self.assertTrue(should_deep_research("深度分析这只基金 510300"))
        self.assertTrue(should_deep_research("详细分析股票 600519"))

    def test_simple_quote_not_deep(self):
        self.assertFalse(should_deep_research("帮我查一下腾讯控股最新价格"))
        self.assertFalse(should_deep_research("00700 现在多少钱"))
        self.assertFalse(should_deep_research("全面分析一下"))  # 无标的词
        self.assertFalse(should_deep_research(""))


class TestParseHelpers(unittest.TestCase):
    def test_unparsed_tool_xml_is_removed_from_thinking_and_child_card(self):
        thinking_text = (
            "<｜｜DSML｜｜tool_calls>\n"
            '<｜｜DSML｜｜invoke name="fin_data_query">\n'
            '<｜｜DSML｜｜parameter name="path" string="true">'
            "/api/v1/composite/gold-news-sentiment"
            "</｜｜DSML｜｜parameter>\n"
            "</｜｜DSML｜｜invoke>\n"
            "</｜｜DSML｜｜tool_calls>"
        )
        public_events: list[AgentEvent] = []
        _forward_public_event(
            AgentEvent(kind="thinking", text=thinking_text),
            public_label="黄金资金核验",
            events=public_events,
            on_event=None,
        )

        card_events: list[AgentEvent] = []
        _emit_child_complete_card(
            topic="黄金资金核验",
            result=AgentResult(
                answer=thinking_text,
                tool_calls=["fin_data_query"],
                finish_reason="stop",
            ),
            elapsed_ms=10,
            events=card_events,
            on_event=None,
        )

        self.assertEqual(public_events[0].text, "黄金资金核验进行中")
        card = card_events[0].as_dict()
        self.assertEqual(card["items"], [])
        self.assertEqual(card["key_findings"], [])
        serialized = json.dumps(
            [public_events[0].text, card["items"], card["key_findings"]],
            ensure_ascii=False,
        ).lower()
        for marker in ("tool_calls", "invoke", "parameter", "dsml"):
            self.assertNotIn(marker, serialized)

    def test_parse_subtasks_json_ok(self):
        raw = json.dumps(
            [
                {"topic": "公告", "tools_hint": "announcements"},
                {"topic": "研报", "tools_hint": "research"},
            ],
            ensure_ascii=False,
        )
        items = parse_subtasks_json(raw)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["topic"], "公告")
        self.assertEqual(items[1]["tools_hint"], "research")

    def test_parse_subtasks_json_fence_and_invalid(self):
        fenced = "```json\n[{\"topic\":\"资金\",\"tools_hint\":\"moneyflow\"},{\"topic\":\"公告\"}]\n```"
        items = parse_subtasks_json(fenced)
        self.assertEqual(len(items), 2)
        self.assertEqual(parse_subtasks_json("not json"), [])
        self.assertEqual(parse_subtasks_json("[{\"topic\":\"only-one\"}]"), [])

    def test_parse_judge_json(self):
        self.assertEqual(
            parse_judge_json('{"hit": false, "reason": "股价矛盾"}'),
            {"hit": False, "reason": "股价矛盾"},
        )
        self.assertEqual(parse_judge_json("nonsense")["hit"], True)


class TestChatGateDefaults(unittest.TestCase):
    def test_simplified_invest_gate_defaults(self):
        from app import config

        self.assertEqual(config.CHAT_MAX_CONCURRENT_JOBS, 10)
        self.assertEqual(config.CHAT_MAX_ITER, 100)
        self.assertEqual(config.CHAT_AGENT_TIMEOUT_SEC, 600)
        self.assertEqual(config.CHAT_TOOL_TIMEOUT_SEC, 120)
        self.assertEqual(config.CHAT_FINALIZATION_TIMEOUT_SEC, 300)
        self.assertEqual(config.CHAT_RETRY_MAX, 5)
        self.assertFalse(hasattr(config, "CHAT_FINAL_RESERVE_SEC"))
        self.assertFalse(hasattr(config, "CHAT_BREAKER_THRESHOLD"))

    def test_per_user_running_cap_allows_ten(self):
        from app import chat

        user_id = 987654321
        chat._user_chat_slots.pop(user_id, None)
        try:
            self.assertTrue(
                all(chat._try_acquire_user_chat_slot(user_id) for _ in range(10))
            )
            self.assertFalse(chat._try_acquire_user_chat_slot(user_id))
        finally:
            chat._user_chat_slots.pop(user_id, None)


class TestRunDeepResearch(unittest.IsolatedAsyncioTestCase):
    async def test_decompose_parallel_summarize_judge(self):
        chat_calls: list[dict] = []
        agent_calls: list[dict] = []
        live_labels: list[str] = []
        active = 0
        max_active = 0

        async def fake_chat(backend_key, messages, **kwargs):
            chat_calls.append(
                {
                    "backend": backend_key,
                    "system": messages[0]["content"] if messages else "",
                    "stream": kwargs.get("stream"),
                    "tools": kwargs.get("tools"),
                }
            )
            system = str(messages[0].get("content") or "")
            if "并行研究子任务" in system or "拆成" in system:
                return _chat_resp(
                    json.dumps(
                        [
                            {"topic": "公告事件", "tools_hint": "announcements"},
                            {"topic": "研报观点", "tools_hint": "research"},
                            {"topic": "资金动向", "tools_hint": "moneyflow"},
                        ],
                        ensure_ascii=False,
                    )
                )
            return _chat_resp('{"hit": true, "reason": "数字自洽"}')

        async def fake_run_agent(backend_key, user_prompt, **kwargs):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.04)
            active -= 1
            agent_calls.append(
                {
                    "backend": backend_key,
                    "prompt": user_prompt,
                    "role": kwargs.get("role"),
                    "max_iter": kwargs.get("max_iter"),
                    "history": kwargs.get("history"),
                    "system_extra": kwargs.get("system_extra"),
                    "symbols": kwargs.get("symbols"),
                }
            )
            on_event = kwargs.get("on_event")
            extra = kwargs.get("system_extra") or ""
            if extra:
                result = _agent_result(
                    "综合结论：公告有回购、研报偏多、资金净流入。",
                    label="web_quote",
                    tokens=20,
                )
            else:
                topic = "分项"
                if "公告" in user_prompt:
                    topic = "公告分项：近一周无重大违规。"
                elif "研报" in user_prompt:
                    topic = "研报分项：目标价上调。"
                elif "资金" in user_prompt:
                    topic = "资金分项：南向净买入。"
                result = _agent_result(topic, tokens=7)
            if on_event:
                for ev in result.events:
                    on_event(ev)
            return result

        def on_event(ev: AgentEvent) -> None:
            if ev.label:
                live_labels.append(ev.label)

        history = [{"role": "user", "content": "之前问过腾讯"}]
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_run_agent),
        ):
            result = await run_deep_research(
                "flash",
                "全面分析港股 00700 腾讯控股",
                history=history,
                context={"user_id": 9, "_child_complete_events_enabled": True},
                role="invest",
                persona="稳健",
                symbols=["00700"],
                on_event=on_event,
            )

        self.assertIsNone(result.error)
        self.assertIn("综合结论", result.answer)
        self.assertNotIn("数据校验提示", result.answer)

        research = [c for c in agent_calls if not c["system_extra"]]
        summary = [c for c in agent_calls if c["system_extra"]]
        self.assertEqual(len(research), 3)
        self.assertEqual(len(summary), 1)
        self.assertGreaterEqual(max_active, 2, "子研究必须 asyncio.gather 并行")
        for call in research:
            self.assertEqual(call["backend"], "flash")
            self.assertEqual(call["role"], "executor")
            self.assertEqual(call["max_iter"], 6)
            self.assertIsNone(call["history"])
        self.assertEqual(summary[0]["backend"], "pro")
        self.assertEqual(summary[0]["role"], "invest")
        self.assertEqual(summary[0]["history"], history)
        self.assertIn("子研究结果", summary[0]["system_extra"])
        self.assertIn("公告分项", summary[0]["system_extra"])
        self.assertLessEqual(len(summary[0]["system_extra"]), 20000 + 80)

        self.assertEqual(len(chat_calls), 2)
        self.assertTrue(all(c["stream"] is False for c in chat_calls))
        self.assertTrue(all(c["tools"] is None for c in chat_calls))

        sub_labels = [lb for lb in live_labels if "子研究" in lb]
        self.assertGreaterEqual(len(sub_labels), 2)
        self.assertTrue(any("拆解" in lb for lb in live_labels))
        self.assertTrue(any("汇总" in lb for lb in live_labels))
        self.assertTrue(any("校验" in lb for lb in live_labels))
        started_cards = [
            ev.as_dict() for ev in result.events if ev.kind == "child_started"
        ]
        cards = [ev.as_dict() for ev in result.events if ev.kind == "child_complete"]
        self.assertEqual(len(started_cards), 3)
        self.assertEqual(len(cards), 3)
        started_by_key = {card["card_key"]: card for card in started_cards}
        self.assertTrue(all(card["status"] == "running" for card in started_cards))
        self.assertTrue(
            all(card["card_key"] in started_by_key for card in cards)
        )
        self.assertTrue(
            all(
                card["child_label"] == started_by_key[card["card_key"]]["child_label"]
                for card in cards
            )
        )
        self.assertTrue(all(card["card_type"] == "research_child_result" for card in cards))
        self.assertTrue(all("child_" not in card["child_label"] for card in cards))
        self.assertTrue(all(card["status"] == "success" for card in cards))

        self.assertEqual(result.usage["prompt_tokens"], 6 + 6 + 7 + 7 + 7 + 20)
        self.assertEqual(result.usage["completion_tokens"], 3 + 3 + 4 + 4 + 4 + 4)

    async def test_decompose_failure_falls_back_to_defaults(self):
        agent_prompts: list[str] = []

        async def boom_chat(*_a, **_k):
            raise RuntimeError("flash down")

        async def fake_run_agent(backend_key, user_prompt, **kwargs):
            agent_prompts.append(user_prompt)
            extra = kwargs.get("system_extra") or ""
            on_event = kwargs.get("on_event")
            result = _agent_result("默认路径产出" if extra else "子项")
            if on_event:
                for ev in result.events:
                    on_event(ev)
            return result

        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=boom_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_run_agent),
        ):
            result = await run_deep_research(
                "pro",
                "深度分析股票 600519",
                history=None,
                context=None,
            )

        research_prompts = agent_prompts[:-1]
        self.assertEqual(len(research_prompts), len(DEFAULT_SUBTASKS))
        for task in DEFAULT_SUBTASKS:
            self.assertTrue(any(task["topic"] in p for p in research_prompts))
        self.assertIn("默认路径产出", result.answer)

    async def test_illegal_decompose_uses_defaults(self):
        agent_prompts: list[str] = []

        async def bad_json(*_a, **_k):
            return _chat_resp("我不能用 JSON")

        async def fake_run_agent(_b, user_prompt, **kwargs):
            agent_prompts.append(user_prompt)
            extra = kwargs.get("system_extra") or ""
            return _agent_result("汇总" if extra else "子项")

        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=bad_json),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_run_agent),
        ):
            await run_deep_research("flash", "全面分析基金 000001", history=None, context=None)

        research_prompts = agent_prompts[:-1]
        self.assertEqual(len(research_prompts), 3)
        for task in DEFAULT_SUBTASKS:
            self.assertTrue(any(task["topic"] in p for p in research_prompts))

    async def test_judge_miss_appends_hint(self):
        async def fake_chat(backend_key, messages, **kwargs):
            system = str(messages[0].get("content") or "")
            if "拆成" in system or "并行研究子任务" in system:
                return _chat_resp("[]")
            return _chat_resp('{"hit": false, "reason": "收入与净利数量级冲突"}')

        async def fake_run_agent(_b, _p, **kwargs):
            extra = kwargs.get("system_extra") or ""
            result = _agent_result("终稿数字：收入 1 亿，净利 80 亿。" if extra else "子项数字 12.3")
            on_event = kwargs.get("on_event")
            if on_event:
                for ev in result.events:
                    on_event(ev)
            return result

        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_run_agent),
        ):
            result = await run_deep_research(
                "flash",
                "全面分析港股 00700",
                history=[],
                context=None,
            )

        self.assertIn("数据校验提示：收入与净利数量级冲突", result.answer)
        self.assertTrue(result.answer.startswith("终稿数字"))

    async def test_judge_timeout_keeps_completed_main_answer(self):
        async def fake_run_agent(_backend, _prompt, **kwargs):
            if kwargs.get("system_extra"):
                return _agent_result("已完成的主报告")
            return _agent_result("子研究结果")

        async def slow_judge(*_args, **_kwargs):
            await asyncio.sleep(1)
            return _chat_resp('{"hit": true, "reason": "too late"}')

        started = time.monotonic()
        with (
            patch(
                "app.agent_orchestrator._decompose_subtasks",
                return_value=DEFAULT_SUBTASKS[:2],
            ),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_run_agent),
            patch("app.agent_orchestrator.chat_completion", side_effect=slow_judge),
        ):
            result = await run_deep_research(
                "pro",
                "深度分析股票 600519",
                context={"_hard_deadline_monotonic": started + 0.03},
            )

        self.assertEqual(result.answer, "已完成的主报告")
        self.assertIsNone(result.error)
        self.assertLess(time.monotonic() - started, 0.2)


class TestChatDispatch(unittest.IsolatedAsyncioTestCase):
    def test_shadow_audit_roundtrip_is_not_a_visible_trace(self):
        from app.chat import _extract_payload_from_log

        shadow = {
            "recommended_mode": "orchestrated",
            "score": 4,
            "reasons": ["depth_intent:+2", "cross_source_verification:+2"],
            "effective_mode": "single",
        }
        log = "\n".join(
            [
                "[event] "
                + json.dumps(
                    {"kind": "research_shadow", "research_shadow": shadow},
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "ok": True,
                        "answer": "done",
                        "events": [],
                        "research_shadow": shadow,
                    },
                    ensure_ascii=False,
                ),
            ]
        )
        parsed = _extract_payload_from_log(log)
        self.assertEqual(parsed["research_shadow"], shadow)
        self.assertEqual(parsed["events"], [])

    async def test_chat_job_adaptively_routes_asset_research_and_quick_lookup(self):
        from app.chat import _run_chat_agent_job
        from app.jobs import JobHandle

        tmp = Path(tempfile.mkdtemp(prefix="h2-dispatch-"))
        routed: list[str] = []

        async def fake_orchestrated(*_a, **kwargs):
            routed.append("orchestrated")
            kwargs["context"]["_orchestration_summary"] = {
                "effective_mode": "orchestrated",
                "partial": False,
            }
            return AgentResult(
                answer="research-ok", usage=_usage(), finish_reason="orchestrated_stop"
            )

        async def fake_agent(*_a, **_k):
            routed.append("single")
            return AgentResult(answer="single-ok", usage=_usage(), finish_reason="stop")

        def _handle(name: str) -> JobHandle:
            log = tmp / f"{name}.log"
            log.write_text("", encoding="utf-8")
            status = tmp / f"{name}.json"
            return JobHandle(job_id=name, log_path=log, status_path=status)

        with (
            patch(
                "app.agent_orchestrator.run_orchestrated_chat",
                side_effect=fake_orchestrated,
            ),
            patch("app.agent_runtime.run_agent", side_effect=fake_agent),
        ):
            code1 = await _run_chat_agent_job(
                _handle("myfund-dx-h2deep"),
                message="全面分析港股 00700 腾讯控股",
                symbols=None,
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
                history=None,
            )
            code2 = await _run_chat_agent_job(
                _handle("myfund-dx-h2simple"),
                message="帮我查一下腾讯控股最新价格",
                symbols=None,
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
                history=None,
            )

        self.assertEqual(code1.exit_code, 0)
        self.assertEqual(code2.exit_code, 0)
        self.assertEqual(code1.payload["answer"], "research-ok")
        self.assertEqual(code2.payload["answer"], "single-ok")
        self.assertEqual(routed, ["orchestrated", "single"])
        self.assertEqual(code1.payload["research_shadow"]["effective_mode"], "orchestrated")
        self.assertEqual(code1.payload["research_shadow"]["recommended_mode"], "orchestrated")
        self.assertEqual(code2.payload["research_shadow"]["effective_mode"], "single")
        self.assertEqual(code2.payload["research_shadow"]["recommended_mode"], "single")
        self.assertFalse(
            any(event.get("kind") == "research_shadow" for event in code1.payload["events"])
        )

    async def test_chat_job_retries_transient_provider_error_only(self):
        from app.chat import _run_chat_agent_job
        from app.jobs import JobHandle

        tmp = Path(tempfile.mkdtemp(prefix="h2-provider-retry-"))
        handle = JobHandle(
            job_id="myfund-dx-provider-retry",
            log_path=tmp / "job.log",
            status_path=tmp / "status.json",
        )
        attempts = []
        contexts = []

        async def fake_agent(*_args, **kwargs):
            attempts.append(len(attempts) + 1)
            contexts.append(kwargs["context"])
            if len(attempts) == 1:
                return AgentResult(
                    answer="",
                    error="LLMError 502: 上游不可达: connection reset",
                    finish_reason="error",
                )
            return AgentResult(answer="retry-ok", usage=_usage(), finish_reason="stop")

        async def no_wait(_seconds):
            return None

        with (
            patch("app.agent_runtime.run_agent", side_effect=fake_agent),
            patch("app.chat.asyncio.sleep", side_effect=no_wait),
            patch("app.chat.config.CHAT_RETRY_MAX", 2),
        ):
            outcome = await _run_chat_agent_job(
                handle,
                message="查行情",
                symbols=None,
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
                history=None,
                mode="single",
            )

        self.assertEqual(attempts, [1, 2])
        self.assertEqual(
            contexts[0]["_hard_deadline_monotonic"],
            contexts[1]["_hard_deadline_monotonic"],
        )
        self.assertEqual(
            contexts[0]["_final_deadline_monotonic"],
            contexts[1]["_final_deadline_monotonic"],
        )
        self.assertEqual(contexts[0]["_tool_timeout_sec"], 120)
        self.assertEqual(contexts[0]["_finalization_timeout_sec"], 300)
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.payload["answer"], "retry-ok")

    async def test_chat_job_retries_protocol_400_five_attempts_then_summarizes(self):
        from app.chat import _run_chat_agent_job
        from app.jobs import JobHandle

        tmp = Path(tempfile.mkdtemp(prefix="h2-provider-no-retry-"))
        handle = JobHandle(
            job_id="myfund-dx-provider-no-retry",
            log_path=tmp / "job.log",
            status_path=tmp / "status.json",
        )
        attempts = []

        async def fake_agent(*_args, **_kwargs):
            attempts.append(len(attempts) + 1)
            return AgentResult(
                answer="",
                error="LLMError 400: invalid protocol",
                finish_reason="error",
            )

        with (
            patch("app.agent_runtime.run_agent", side_effect=fake_agent),
            patch("app.chat.asyncio.sleep", return_value=None),
            patch("app.chat.config.CHAT_RETRY_MAX", 5),
        ):
            outcome = await _run_chat_agent_job(
                handle,
                message="查行情",
                symbols=None,
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
                history=None,
                mode="single",
            )

        self.assertEqual(attempts, [1, 2, 3, 4, 5])
        self.assertEqual(outcome.exit_code, 0)
        self.assertTrue(outcome.payload["partial"])
        self.assertNotIn("error", outcome.payload)
        self.assertEqual(outcome.payload["finish_reason"], "attempts_exhausted_partial")
        self.assertIn("Agent 尝试：5 次", outcome.payload["answer"])
        self.assertIn("未取得数据", outcome.payload["answer"])
        self.assertTrue(outcome.payload["answer"].strip())

    async def test_degraded_chat_summary_uses_material_already_emitted(self):
        from app.chat import _run_chat_agent_job
        from app.jobs import JobHandle

        tmp = Path(tempfile.mkdtemp(prefix="h2-material-summary-"))
        handle = JobHandle(
            job_id="myfund-dx-material-summary",
            log_path=tmp / "job.log",
            status_path=tmp / "status.json",
        )

        async def fake_agent(*_args, **kwargs):
            kwargs["on_event"](
                AgentEvent(
                    kind="tool",
                    label="quote_a_realtime",
                    text="600519 latest=1400.00",
                )
            )
            return AgentResult(
                answer="",
                error="LLMError 400: reasoning_content missing",
                finish_reason="error",
                tool_calls=["quote_a_realtime"],
            )

        with (
            patch("app.agent_runtime.run_agent", side_effect=fake_agent),
            patch("app.chat.config.CHAT_RETRY_MAX", 1),
        ):
            outcome = await _run_chat_agent_job(
                handle,
                message="查行情",
                symbols=None,
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
                history=None,
                mode="single",
            )

        self.assertEqual(outcome.exit_code, 0)
        self.assertTrue(outcome.payload["partial"])
        self.assertNotIn("error", outcome.payload)
        self.assertIn("600519 latest=1400.00", outcome.payload["answer"])
        self.assertIn("上游调用失败", outcome.payload["answer"])
        self.assertIn("reasoning_content missing", outcome.payload["degraded_reason"])


if __name__ == "__main__":
    unittest.main()
