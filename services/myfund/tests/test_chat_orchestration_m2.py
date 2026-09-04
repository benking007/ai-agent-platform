"""M2 explicit chat orchestration routing, lifecycle, and fallback tests."""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.agent_orchestrator import run_orchestrated_chat
from app.agent_runtime import AgentEvent, AgentResult
from app.chat import ChatIn, _extract_payload_from_log, _run_chat_agent_job
from app.jobs import JobHandle
from app.session_store import SessionStore


def _usage(input_tokens: int, output_tokens: int) -> dict[str, int]:
    return {
        "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }


def _chat_response(content: str) -> dict:
    return {"content": content, "usage": _usage(6, 3)}


def _plan(*tasks: dict) -> str:
    return json.dumps(
        {"schema_version": 1, "tasks": list(tasks), "planning_notes": "互补核验"},
        ensure_ascii=False,
    )


def _task(label: str, objective: str, dimension: str, tools: list[str]) -> dict:
    return {
        "public_label": label,
        "objective": objective,
        "required_dimensions": [dimension],
        "suggested_tools": tools,
    }


def _handle(name: str) -> JobHandle:
    root = Path(tempfile.mkdtemp(prefix="chat-orchestration-m2-"))
    log = root / f"{name}.log"
    log.write_text("", encoding="utf-8")
    return JobHandle(job_id=name, log_path=log, status_path=root / "status.json")


class OrchestratedLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_chain_parallel_budget_cards_and_public_events(self):
        active = 0
        max_active = 0
        child_allowlists: list[list[str]] = []
        harness_inputs: list[str] = []

        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    _task(
                        "资金变化",
                        "核验 510300 与 159915 近一月资金流",
                        "资金流",
                        ["moneyflow"],
                    ),
                    _task(
                        "规模变化",
                        "核验两只 ETF 近一月份额与规模",
                        "份额规模",
                        ["fund_basic", "fund_nav"],
                    ),
                )
            )

        async def fake_agent(_backend, prompt, **kwargs):
            nonlocal active, max_active
            if kwargs.get("system_extra"):
                harness_inputs.append(kwargs["system_extra"])
                return AgentResult(
                    answer="# 对比结论\n510300 资金净流入 12 亿元；159915 规模增加 3%。",
                    usage=_usage(10, 5),
                    tool_calls=["quote_a_realtime"],
                    finish_reason="stop",
                )
            child_allowlists.append(list(kwargs.get("tools_allowlist") or []))
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.02)
            active -= 1
            callback = kwargs.get("on_event")
            if callback:
                callback(
                    AgentEvent(
                        kind="tool",
                        label="child_02 moneyflow",
                        text="[证据已落盘] path=/tmp/workspace/child_02/evidence.json\n已取数",
                    )
                )
            answer = (
                "截至 2026-09-03，510300 近一月资金净流入 12 亿元。"
                if "资金变化" in prompt
                else "截至 2026-09-03，159915 份额增加 3%，规模为 88 亿元。"
            )
            answer += "\n[证据已落盘] /tmp/workspace/child_02/evidence_path/result.json"
            return AgentResult(
                answer=answer,
                usage=_usage(7, 4),
                tool_calls=["moneyflow" if "资金变化" in prompt else "fund_basic"],
                finish_reason="stop",
            )

        context = {"_hard_deadline_monotonic": time.monotonic() + 10}
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
            patch(
                "app.agent_orchestrator.evaluate_report_quality_safely",
                return_value={"quality_score": 91, "advisory_only": True},
            ),
        ):
            result = await run_orchestrated_chat(
                "pro",
                "对比 510300 与 159915 近一月资金流与规模变化",
                symbols=["510300", "159915"],
                context=context,
            )

        self.assertGreaterEqual(max_active, 2)
        self.assertEqual(len(child_allowlists), 2)
        for allowlist in child_allowlists:
            self.assertTrue(
                {"data_index_search", "fin_data_catalog", "fin_data_query"}.issubset(
                    allowlist
                )
            )
            self.assertLessEqual(len(allowlist), 10)
        self.assertEqual(len(harness_inputs), 1)
        self.assertIn("12 亿元", harness_inputs[0])
        self.assertIn("88 亿元", harness_inputs[0])

        payloads = [event.as_dict() for event in result.events]
        todos = [item for item in payloads if item["kind"] == "todo"]
        self.assertEqual(len(todos), 1)
        self.assertEqual(todos[0]["items"], ["规划", "并行研究", "核验", "成稿"])
        self.assertEqual(
            [item["index"] for item in payloads if item["kind"] == "todo_step"],
            [1, 2, 3, 4, 5],
        )
        cards = [item for item in payloads if item["kind"] == "child_complete"]
        self.assertEqual(len(cards), 2)
        self.assertTrue(all(item["card_type"] == "research_child_result" for item in cards))
        self.assertTrue(all(item["status"] == "success" for item in cards))
        self.assertTrue(all(1 <= len(item["key_findings"]) <= 5 for item in cards))
        serialized = json.dumps(payloads, ensure_ascii=False).lower()
        for forbidden in ("child_02", "workspace", "evidence_path", "derived/"):
            self.assertNotIn(forbidden, serialized)

        summary = context["_orchestration_summary"]
        self.assertEqual(summary["effective_mode"], "orchestrated")
        self.assertEqual(summary["child_total"], 2)
        self.assertEqual(summary["child_terminal_counts"]["success"], 2)
        self.assertFalse(summary["partial"])
        self.assertTrue(summary["gate"]["pass"])
        self.assertEqual(summary["finalization_method"], "harness")
        self.assertEqual(summary["usage"]["input_tokens"], 30)
        self.assertEqual(summary["usage"]["output_tokens"], 16)
        self.assertEqual(summary["usage"]["calls"], 4)
        self.assertEqual(summary["budget"]["reserved"]["input_tokens"], 0)
        self.assertEqual(summary["budget"]["reserved"]["output_tokens"], 0)
        self.assertIn("对比结论", result.answer)

    async def test_planner_failure_falls_back_to_single_when_wall_clock_allows(self):
        calls: list[str] = []

        async def planner_down(*_args, **_kwargs):
            raise RuntimeError("planner unavailable")

        async def fake_agent(_backend, _prompt, **kwargs):
            calls.append(kwargs.get("role"))
            return AgentResult(
                answer="单代理可读答案",
                usage=_usage(5, 2),
                tool_calls=["quote_a_realtime"],
                finish_reason="stop",
            )

        context = {"_hard_deadline_monotonic": time.monotonic() + 100}
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=planner_down),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
        ):
            result = await run_orchestrated_chat("flash", "查 510300", context=context)

        self.assertEqual(result.answer, "单代理可读答案")
        self.assertEqual(calls, ["invest"])
        summary = context["_orchestration_summary"]
        self.assertEqual(summary["effective_mode"], "single")
        self.assertEqual(summary["planner"]["status"], "fallback_single")
        self.assertEqual(summary["child_total"], 0)
        self.assertFalse(summary["partial"])
        self.assertTrue(any(event.kind == "todo_clear" for event in result.events))
        self.assertFalse(any(event.kind == "child_complete" for event in result.events))

    async def test_one_child_hard_timeout_still_produces_partial_report(self):
        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(
                    _task("快速核验", "快速取得资金数据", "资金流", ["moneyflow"]),
                    _task("慢速核验", "慢速取得规模数据", "份额规模", ["fund_basic"]),
                )
            )

        async def fake_agent(_backend, prompt, **kwargs):
            if kwargs.get("system_extra"):
                return AgentResult(
                    answer="# 部分结论\n已确认资金流；规模数据超时，暂不下结论。",
                    usage=_usage(8, 3),
                    finish_reason="stop",
                )
            if "慢速核验" in prompt:
                await asyncio.sleep(0.2)
            return AgentResult(
                answer="截至 2026-09-03，资金净流入 2 亿元。",
                usage=_usage(4, 2),
                tool_calls=["moneyflow"],
                finish_reason="stop",
            )

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 2,
            "_orchestration_child_soft_timeout_sec": 0.01,
            "_orchestration_child_hard_timeout_sec": 0.03,
        }
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
            patch(
                "app.agent_orchestrator.evaluate_report_quality_safely",
                return_value={"quality_score": 70, "advisory_only": True},
            ),
        ):
            result = await run_orchestrated_chat("pro", "对比两只 ETF", context=context)

        summary = context["_orchestration_summary"]
        self.assertEqual(summary["child_terminal_counts"]["success"], 1)
        self.assertEqual(summary["child_terminal_counts"]["timeout"], 1)
        self.assertTrue(summary["partial"])
        self.assertEqual(summary["finalization_method"], "harness")
        self.assertIn("部分结论", result.answer)
        cards = [event.as_dict() for event in result.events if event.kind == "child_complete"]
        self.assertEqual({card["status"] for card in cards}, {"success", "timeout"})

    async def test_harness_failure_uses_deterministic_summary(self):
        async def fake_chat(*_args, **_kwargs):
            return _chat_response(
                _plan(_task("资金核验", "核验资金变化", "资金流", ["moneyflow"]))
            )

        async def fake_agent(_backend, _prompt, **kwargs):
            if kwargs.get("system_extra"):
                raise RuntimeError("harness failed")
            return AgentResult(
                answer="截至 2026-09-03，净流入 2 亿元。",
                usage=_usage(4, 2),
                tool_calls=["moneyflow"],
                finish_reason="stop",
            )

        context = {"_hard_deadline_monotonic": time.monotonic() + 10}
        with (
            patch("app.agent_orchestrator.chat_completion", side_effect=fake_chat),
            patch("app.agent_orchestrator.run_agent", side_effect=fake_agent),
            patch(
                "app.agent_orchestrator.evaluate_report_quality_safely",
                return_value={"quality_score": 60, "advisory_only": True},
            ),
        ):
            result = await run_orchestrated_chat("pro", "核验资金变化", context=context)

        self.assertIn("研究结果（部分完成）", result.answer)
        self.assertIn("净流入 2 亿元", result.answer)
        self.assertNotIn("child_", result.answer.lower())
        self.assertEqual(
            context["_orchestration_summary"]["finalization_method"],
            "deterministic",
        )
        self.assertTrue(context["_orchestration_summary"]["partial"])


class ExplicitRoutingTests(unittest.IsolatedAsyncioTestCase):
    def test_request_field_defaults_to_auto_and_rejects_unknown(self):
        self.assertEqual(ChatIn(message="查询行情").research_mode, "auto")
        self.assertEqual(
            ChatIn(message="查询行情", research_mode="orchestrated").research_mode,
            "orchestrated",
        )
        with self.assertRaises(ValueError):
            ChatIn(message="查询行情", research_mode="automatic")

    def test_terminal_log_and_session_jsonl_keep_orchestration_audit(self):
        orchestration = {
            "effective_mode": "orchestrated",
            "child_total": 2,
            "child_terminal_counts": {"success": 1, "timeout": 1},
            "partial": True,
            "usage": {"input_tokens": 10, "output_tokens": 4},
        }
        log = json.dumps(
            {
                "ok": True,
                "answer": "partial answer",
                "events": [],
                "orchestration": orchestration,
            }
        )
        self.assertEqual(_extract_payload_from_log(log)["orchestration"], orchestration)

        root = Path(tempfile.mkdtemp(prefix="m2-jsonl-"))
        store = SessionStore(root)
        record = store.append_message(
            "session-m2",
            "assistant",
            "partial answer",
            orchestration=orchestration,
        )
        self.assertEqual(record["orchestration"], orchestration)
        persisted = store.read_messages("session-m2", include_events=True)
        self.assertEqual(persisted[-1]["orchestration"], orchestration)

    async def test_explicit_orchestrated_bypasses_keywords_auto_stays_single(self):
        routed: list[str] = []

        async def fake_orchestrated(*_args, **kwargs):
            routed.append("orchestrated")
            kwargs["context"]["_orchestration_summary"] = {
                "effective_mode": "orchestrated",
                "child_total": 2,
                "child_terminal_counts": {"success": 2},
                "partial": False,
                "usage": {},
            }
            return AgentResult(answer="orchestrated-ok", usage=_usage(1, 1))

        async def fake_single(*_args, **_kwargs):
            routed.append("single")
            return AgentResult(answer="single-ok", usage=_usage(1, 1))

        with (
            patch(
                "app.agent_orchestrator.run_orchestrated_chat",
                side_effect=fake_orchestrated,
            ),
            patch("app.agent_runtime.run_agent", side_effect=fake_single),
        ):
            explicit = await _run_chat_agent_job(
                _handle("myfund-m2-explicit"),
                message="查询 510300 最新行情",
                symbols=None,
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
                mode="single",
                research_mode="orchestrated",
            )
            automatic = await _run_chat_agent_job(
                _handle("myfund-m2-auto"),
                message="查询 510300 最新行情",
                symbols=None,
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
                mode="single",
                research_mode="auto",
            )

        self.assertEqual(routed, ["orchestrated", "single"])
        self.assertEqual(explicit.payload["answer"], "orchestrated-ok")
        self.assertEqual(
            explicit.payload["orchestration"]["effective_mode"], "orchestrated"
        )
        self.assertEqual(automatic.payload["answer"], "single-ok")
        self.assertNotIn("orchestration", automatic.payload)
        self.assertFalse(
            any(
                event.get("kind") == "child_complete"
                for event in automatic.payload["events"]
            )
        )


if __name__ == "__main__":
    unittest.main()
