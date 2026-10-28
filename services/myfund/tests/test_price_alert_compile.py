# -*- coding: utf-8 -*-
"""到价提醒：原话编译成展示图，并能被现有 lower_graph 接受。"""

from __future__ import annotations

import ast
import inspect
import json
import unittest
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

from fastapi import HTTPException

import app.agent_tools  # noqa: F401  注册工具
from app.agent_tool_registry import TOOL_REGISTRY
from app.mybot_schedules import create_bot_schedule
from app.price_alert_compile import (
    compile_price_alert_definition,
    create_bot_price_alert,
    interpret_price_alert,
)
from app.workflow.lowering import lower_graph
from app.workflow.plan import compile_workflow

GOLDEN = "盯伦敦金低于4000高于4200提醒我"


@contextmanager
def _noop_conn():
    yield object()


def _row_from_insert(**kwargs):
    definition = kwargs.get("definition")
    if not isinstance(definition, dict):
        definition = {}
    return {
        "id": 91,
        "bot_id": kwargs["bot_id"],
        "name": kwargs["name"],
        "description": kwargs.get("description") or "",
        "prompt": kwargs.get("prompt") or "",
        "enabled": 1,
        "status": "active",
        "schedule_type": "none",
        "schedule_value": "",
        "timezone": "Asia/Shanghai",
        "notify_channel": kwargs.get("notify_channel"),
        "task_type": kwargs["task_type"],
        "plan_type": kwargs.get("plan_type") or "manual",
        "definition": definition,
        "source": kwargs.get("source"),
    }


class InterpretTests(unittest.TestCase):
    def test_london_gold_band_is_not_between(self):
        decision = interpret_price_alert(GOLDEN)
        self.assertEqual(decision.kind, "ready")
        spec = decision.spec
        self.assertEqual(spec.symbol, "XAUUSD")
        self.assertEqual(spec.field, "xau_usd")
        self.assertEqual(spec.op, "not_between")
        self.assertEqual(spec.value, 4000)
        self.assertEqual(spec.value2, 4200)
        self.assertTrue(spec.off_hours)
        self.assertEqual(spec.channel, "mybot")
        self.assertGreaterEqual(spec.interval_sec, 60)
        self.assertEqual(spec.cooldown_sec, 1800)

    def test_reversed_word_order_keeps_lower_then_upper(self):
        decision = interpret_price_alert("盯伦敦金高于4200低于4000提醒我")
        self.assertEqual(decision.kind, "ready")
        self.assertEqual(decision.spec.op, "not_between")
        self.assertEqual((decision.spec.value, decision.spec.value2), (4000, 4200))

    def test_maotai_break_uses_last_price(self):
        decision = interpret_price_alert("茅台跌破1300提醒我")
        self.assertEqual(decision.kind, "ready")
        spec = decision.spec
        self.assertEqual(spec.symbol, "600519.SH")
        self.assertEqual(spec.field, "last")
        self.assertEqual(spec.op, "lt")
        self.assertEqual(spec.value, 1300)
        self.assertFalse(spec.off_hours)

    def test_missing_threshold_clarifies_without_schedule(self):
        decision = interpret_price_alert("盯伦敦金提醒我")
        self.assertEqual(decision.kind, "clarify")
        self.assertIn("阈值", decision.message)

    def test_calendar_reminder_is_not_a_price_alert(self):
        decision = interpret_price_alert("每个工作日早上9点总结持仓")
        self.assertEqual(decision.kind, "ignore")

    def test_analysis_does_not_become_a_watch(self):
        decision = interpret_price_alert("深度分析伦敦金走势")
        self.assertEqual(decision.kind, "clarify")
        self.assertIn("请专家", decision.message)

    def test_two_symbols_degrade(self):
        decision = interpret_price_alert("盯伦敦金和茅台，低于4000、跌破1300提醒我")
        self.assertEqual(decision.kind, "degrade")
        self.assertIn("多个标的", decision.message)

    def test_periodic_essay_degrades(self):
        decision = interpret_price_alert("每30分钟写一篇伦敦金分析")
        self.assertEqual(decision.kind, "degrade")
        self.assertIn("定时写分析", decision.message)


class CompileLowerTests(unittest.TestCase):
    def test_golden_display_graph_lowers_to_metals_watch(self):
        spec = interpret_price_alert(GOLDEN).spec
        definition = compile_price_alert_definition(spec)
        self.assertNotIn("required_dimensions", definition)
        graph = definition["params"]["workflow"]
        self.assertEqual(
            [node["type"] for node in graph["nodes"]],
            ["product", "indicator", "trigger", "prompt", "output", "notify"],
        )
        indicator = graph["nodes"][1]["data"]
        self.assertEqual(
            indicator,
            {"field": "xau_usd", "op": "not_between", "value": 4000, "value2": 4200},
        )
        trigger = graph["nodes"][2]["data"]
        self.assertEqual(trigger["offHours"], True)
        self.assertGreaterEqual(trigger["intervalSec"], 60)
        self.assertEqual(graph["nodes"][5]["data"]["channel"], "mybot")
        prompt = graph["nodes"][3]["data"]["text"]
        self.assertIn("两三句", prompt)
        self.assertIn("不要写研报", prompt)
        self.assertIn("4000", prompt)
        self.assertIn("4200", prompt)

        before = json.loads(json.dumps(graph))
        lowered = lower_graph(graph)
        self.assertEqual(graph, before)
        by_id = {node["id"]: node for node in lowered["nodes"]}
        self.assertEqual(by_id["product"]["type"], "data_script")
        self.assertEqual(by_id["product"]["data"]["scriptKey"], "metals_snapshot")
        self.assertEqual(by_id["product"]["data"]["params"]["symbol"], "XAUUSD")
        self.assertEqual(by_id["product"]["data"]["params"]["field"], "xau_usd")
        watch = by_id["trigger"]["data"]
        self.assertEqual(by_id["trigger"]["type"], "watch")
        self.assertEqual(watch["scriptKey"], "metals_snapshot")
        self.assertEqual(watch["action"], "trigger_run")
        self.assertEqual(watch["op"], "not_between")
        self.assertEqual(watch["value"], 4000)
        self.assertEqual(watch["value2"], 4200)
        self.assertEqual(watch["offHours"], True)
        self.assertNotIn("indicator", by_id)
        plan = compile_workflow({"params": {"workflow": lowered}})
        self.assertIn("watch", {node.type for node in plan.nodes})
        self.assertEqual(plan.specs("notify")[0]["channel"], "mybot")

    def test_maotai_lowers_to_tech_snapshot(self):
        spec = interpret_price_alert("茅台跌破1300提醒我").spec
        graph = compile_price_alert_definition(spec)["params"]["workflow"]
        lowered = lower_graph(graph)
        by_id = {node["id"]: node for node in lowered["nodes"]}
        self.assertEqual(by_id["product"]["data"]["scriptKey"], "tech_snapshot")
        self.assertEqual(by_id["product"]["data"]["params"], {"symbol": "600519.SH"})
        self.assertEqual(by_id["trigger"]["data"]["field"], "last")
        self.assertEqual(by_id["trigger"]["data"]["op"], "lt")
        self.assertEqual(by_id["trigger"]["data"]["value"], 1300)
        self.assertEqual(by_id["trigger"]["data"]["offHours"], False)
        compile_workflow({"params": {"workflow": lowered}})


class CreateRouteTests(unittest.TestCase):
    def _patches(self, insert):
        return (
            patch("app.db.get_conn", _noop_conn),
            patch("app.mybot_schedules._require_schedule_bot"),
            patch("app.automation.insert_automation", side_effect=insert),
            patch("app.mybot_schedules.insert_automation", side_effect=insert),
        )

    def _patched(self, insert):
        stack = ExitStack()
        for item in self._patches(insert):
            stack.enter_context(item)
        return stack

    def test_create_inserts_workflow_not_prompt_schedule(self):
        captured = {}

        def insert(user_id, **kwargs):
            captured["user_id"] = user_id
            captured.update(kwargs)
            return _row_from_insert(**kwargs)

        with self._patched(insert):
            item = create_bot_price_alert(7, 3, text=GOLDEN)
        self.assertEqual(item["kind"], "workflow")
        self.assertEqual(item["bot_id"], 3)
        self.assertFalse(item["degraded"])
        self.assertIn("到价工作流", item["message"])
        self.assertNotIn("定时提示词任务", item["message"])
        self.assertEqual(item["plan_type"], "manual")
        self.assertEqual(item["schedule_type"], "none")
        self.assertEqual(captured["task_type"], "workflow")
        self.assertEqual(captured["source"], "mybot_workflow")
        self.assertEqual(captured["bot_id"], 3)
        self.assertEqual(captured["plan_type"], "manual")
        self.assertEqual(captured["schedule_type"], "none")
        self.assertEqual(captured["notify_channel"], "mybot")
        self.assertNotIn("required_dimensions", captured["definition"])
        nodes = captured["definition"]["params"]["workflow"]["nodes"]
        self.assertEqual(nodes[0]["data"]["symbol"], "XAUUSD")
        self.assertEqual(nodes[1]["data"]["op"], "not_between")

    def test_schedule_tool_routes_golden_text_to_workflow(self):
        captured = {}

        def insert(user_id, **kwargs):
            captured["user_id"] = user_id
            captured.update(kwargs)
            return _row_from_insert(**kwargs)

        with self._patched(insert):
            item = create_bot_schedule(7, 3, text=GOLDEN)
        self.assertEqual(captured["task_type"], "workflow")
        self.assertEqual(item["kind"], "workflow")
        self.assertNotEqual(captured["task_type"], "W6_SCHEDULED_REPORT")

    def test_incomplete_price_alert_does_not_insert(self):
        def insert(user_id, **kwargs):
            raise AssertionError("should not insert")

        with self._patched(insert):
            with self.assertRaises(HTTPException) as ctx:
                create_bot_schedule(7, 3, text="盯伦敦金提醒我")
        self.assertIn("阈值", str(ctx.exception.detail))

    def test_unconfigured_feishu_blocks(self):
        def insert(user_id, **kwargs):
            raise AssertionError("should not insert")

        with (
            patch(
                "app.price_alert_compile._external_channel_enabled",
                return_value=False,
            ),
            self._patched(insert),
        ):
            with self.assertRaises(HTTPException) as ctx:
                create_bot_price_alert(7, 3, text="盯伦敦金低于4000提醒我，发飞书")
        self.assertIn("飞书", str(ctx.exception.detail))
        self.assertIn("没有创建", str(ctx.exception.detail))

    def test_periodic_essay_degrades_with_reason(self):
        captured = {}

        def insert(user_id, **kwargs):
            captured["user_id"] = user_id
            captured.update(kwargs)
            row = _row_from_insert(**kwargs)
            row["plan_type"] = kwargs.get("plan_type") or "repeat"
            row["schedule_type"] = kwargs.get("schedule_type")
            row["schedule_value"] = kwargs.get("schedule_value")
            return row

        with self._patched(insert):
            item = create_bot_price_alert(7, 3, text="每30分钟写一篇伦敦金分析")
        self.assertTrue(item["degraded"])
        self.assertIn("已降级为提示词调度", item["message"])
        self.assertIn("定时写分析", item["message"])
        self.assertEqual(captured["task_type"], "W6_SCHEDULED_REPORT")
        self.assertEqual(captured["source"], "mybot_schedule")

    def test_manual_plan_is_not_scheduled_when_stored_as_interval(self):
        from app.scheduler import next_run_for

        row = {
            "schedule_type": "interval",
            "schedule_value": "",
            "timezone": "Asia/Shanghai",
            "definition": json.dumps(
                {"plan_type": "manual", "params": {"workflow": {}}},
                ensure_ascii=False,
            ),
        }
        self.assertIsNone(next_run_for(row, None))


class NotifyMybotTests(unittest.TestCase):
    def test_delivery_module_does_not_call_expert(self):
        import app.mybot_workflow_notify as notify

        tree = ast.parse(inspect.getsource(notify))
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name):
                    names.add(func.id)
                elif isinstance(func, ast.Attribute):
                    names.add(func.attr)
        self.assertFalse(
            names & {"ExpertCall", "execute_mybot_run", "create_expert_call"}
        )

    def test_hit_summary_goes_to_bot_not_im(self):
        from app.workflow.nodes.notify import send_outcomes

        with (
            patch("app.notify.send_notification") as send,
            patch(
                "app.mybot_workflow_notify.deliver_mybot_workflow_summary",
                return_value={"ok": True, "run_id": 4},
            ) as deliver,
        ):
            outcomes = send_outcomes(
                [{"id": "n", "channel": "mybot", "input_types": ["prompt"]}],
                user_id=7,
                task={"id": 91, "bot_id": 3, "name": "伦敦金到价提醒"},
                content="材料",
                run_id=9,
                analysis_content="现价 4300，高于 4200。",
            )
        send.assert_not_called()
        deliver.assert_called_once()
        self.assertEqual(deliver.call_args.kwargs["bot_id"], 3)
        self.assertIn("4300", deliver.call_args.kwargs["body"])
        self.assertEqual(outcomes[0].status, "ok")
        self.assertEqual(outcomes[0].channel, "mybot")

    def test_mybot_without_bot_fails_closed(self):
        from app.workflow.nodes.notify import send_outcomes

        with patch("app.notify.send_notification") as send:
            outcomes = send_outcomes(
                [{"id": "n", "channel": "mybot", "input_types": ["prompt"]}],
                user_id=7,
                task={"id": 91, "name": "伦敦金到价提醒"},
                content="材料",
                run_id=9,
                analysis_content="现价 4300。",
            )
        send.assert_not_called()
        self.assertEqual(outcomes[0].status, "failed")
        self.assertIn("bot", outcomes[0].reason)


class ToolContractTests(unittest.TestCase):
    def test_schedule_tool_points_price_alerts_away(self):
        schedule = TOOL_REGISTRY["create_bot_schedule"]
        price = TOOL_REGISTRY["create_bot_price_alert"]
        self.assertIn("create_bot_price_alert", schedule.description)
        self.assertIn("不要用于盯盘", schedule.description)
        self.assertEqual(price.access, "write")
        self.assertNotIn("bot_id", price.schema["parameters"]["properties"])
        self.assertIn("not_between", price.description)


if __name__ == "__main__":
    unittest.main()
