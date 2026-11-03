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
from app.mybot_task_dedupe import (
    price_condition_from_spec,
    price_condition_from_task,
    schedule_condition,
    schedule_condition_from_task,
)
from app.price_alert_compile import (
    _created_message,
    _price_payload,
    compile_price_alert_definition,
    create_bot_price_alert,
    fulfill_price_alert_turn,
    humanize_stored_price_alert_card,
    interpret_price_alert,
    preview_price_alert,
    price_alert_preempts_expert,
)
from app.workflow.lowering import lower_graph
from app.workflow.plan import compile_workflow

GOLDEN = "盯伦敦金低于4000高于4200提醒我"


class _DummyResult:
    def fetchall(self):
        return []

    def fetchone(self):
        return None


class _DummyConn:
    def execute(self, *_args, **_kwargs):
        return _DummyResult()


@contextmanager
def _noop_conn():
    yield _DummyConn()


def _approved_grant(user_id, bot_id, kind, fingerprint):
    """形状测试只验证「已有用户确认」时的编译结果。"""

    return {
        "id": 1,
        "user_id": user_id,
        "bot_id": bot_id,
        "kind": kind,
        "fingerprint": fingerprint,
        "actor": "user_http",
        "status": "approved",
        "reuse_task_id": None,
    }


def _confirm_create(create, user_id, bot_id, **kwargs):
    """真实库用例走提案再确认。模型直接 create 不能落库。"""

    from app.mybot_task_gate import USER_TURN, ApprovalRequired, confirm_task_approval

    try:
        create(
            user_id,
            bot_id,
            turn=USER_TURN,
            stage=True,
            commit=False,
            **kwargs,
        )
    except ApprovalRequired as exc:
        return confirm_task_approval(
            user_id, bot_id, int(exc.card["approval_id"])
        )
    raise AssertionError("写入没有经过用户确认")


def _confirmed_price(user_id, bot_id, **kwargs):
    return _confirm_create(create_bot_price_alert, user_id, bot_id, **kwargs)


def _confirmed_schedule(user_id, bot_id, **kwargs):
    return _confirm_create(create_bot_schedule, user_id, bot_id, **kwargs)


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
        self.assertEqual(spec.action, "notify_only")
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
        self.assertEqual(spec.action, "notify_only")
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
            [
                "product",
                "indicator",
                "trigger",
                "product",
                "indicator",
                "trigger",
                "prompt",
                "output",
                "notify",
            ],
        )
        indicators = [node["data"] for node in graph["nodes"] if node["type"] == "indicator"]
        self.assertEqual(
            indicators,
            [
                {"field": "xau_usd", "op": "lt", "value": 4000},
                {"field": "xau_usd", "op": "gt", "value": 4200},
            ],
        )
        triggers = [node["data"] for node in graph["nodes"] if node["type"] == "trigger"]
        self.assertTrue(all(item["offHours"] is True for item in triggers))
        self.assertTrue(all(item["action"] == "notify_only" for item in triggers))
        self.assertGreaterEqual(triggers[0]["intervalSec"], 60)
        notify = next(node for node in graph["nodes"] if node["type"] == "notify")
        self.assertEqual(notify["data"]["channel"], "mybot")
        prompt = next(node for node in graph["nodes"] if node["type"] == "prompt")
        self.assertIn("不要写研报", prompt["data"]["text"])
        self.assertIn("不要调用模型", prompt["data"]["text"])
        self.assertIn("4000", prompt["data"]["text"])
        self.assertIn("4200", prompt["data"]["text"])

        before = json.loads(json.dumps(graph))
        lowered = lower_graph(graph)
        self.assertEqual(graph, before)
        by_id = {node["id"]: node for node in lowered["nodes"]}
        self.assertEqual(by_id["product_lt"]["type"], "data_script")
        self.assertEqual(by_id["product_lt"]["data"]["scriptKey"], "metals_snapshot")
        self.assertEqual(by_id["product_lt"]["data"]["params"]["symbol"], "XAUUSD")
        self.assertEqual(by_id["product_gt"]["data"]["scriptKey"], "metals_snapshot")
        low = by_id["trigger_lt"]["data"]
        high = by_id["trigger_gt"]["data"]
        self.assertEqual(by_id["trigger_lt"]["type"], "watch")
        self.assertEqual(low["scriptKey"], "metals_snapshot")
        self.assertEqual(low["action"], "notify_only")
        self.assertEqual(low["op"], "lt")
        self.assertEqual(low["value"], 4000)
        self.assertEqual(high["action"], "notify_only")
        self.assertEqual(high["op"], "gt")
        self.assertEqual(high["value"], 4200)
        self.assertEqual(low["offHours"], True)
        self.assertNotIn("indicator_lt", by_id)
        self.assertNotIn("indicator_gt", by_id)
        plan = compile_workflow({"params": {"workflow": lowered}})
        self.assertEqual(
            [node.type for node in plan.nodes].count("watch"),
            2,
        )
        self.assertEqual(plan.specs("notify")[0]["channel"], "mybot")
        from app.watch_messages import comparison_detail, format_watch_message

        for spec, current, word in (
            (low, 3900, "小于"),
            (high, 4300, "大于"),
        ):
            detail = comparison_detail(
                {"xau_usd": current, "name": "伦敦金"},
                spec,
                "metals_snapshot",
                spec["params"],
            )
            message = format_watch_message("伦敦金到价提醒", spec, detail)
            self.assertIn(word, message)
            self.assertNotIn("研报", message)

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
        self.assertEqual(by_id["trigger"]["data"]["action"], "notify_only")
        compile_workflow({"params": {"workflow": lowered}})

    def test_harness_keeps_single_not_between_chain(self):
        spec = interpret_price_alert("盯伦敦金低于4000高于4200，写两句原因提醒我").spec
        self.assertEqual(spec.action, "trigger_run")
        self.assertEqual(spec.op, "not_between")
        graph = compile_price_alert_definition(spec)["params"]["workflow"]
        self.assertEqual(
            [node["type"] for node in graph["nodes"]],
            ["product", "indicator", "trigger", "prompt", "output", "notify"],
        )
        self.assertEqual(graph["nodes"][1]["data"]["op"], "not_between")
        self.assertEqual(graph["nodes"][2]["data"]["action"], "trigger_run")
        prompt = graph["nodes"][3]["data"]["text"]
        self.assertIn("两三句", prompt)
        lowered = lower_graph(graph)
        watch = next(node for node in lowered["nodes"] if node["type"] == "watch")
        self.assertEqual(watch["data"]["action"], "trigger_run")
        self.assertEqual(watch["data"]["op"], "not_between")
        compile_workflow({"params": {"workflow": lowered}})


class CreateRouteTests(unittest.TestCase):
    def _patches(self, insert):
        return (
            patch("app.db.get_conn", _noop_conn),
            patch("app.mybot_schedules._require_schedule_bot"),
            patch("app.automation.insert_automation", side_effect=insert),
            patch("app.mybot_schedules.insert_automation", side_effect=insert),
            patch("app.mybot_task_gate.lookup_approved", side_effect=_approved_grant),
            patch("app.mybot_task_gate.consume_approval"),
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
        self.assertIn("伦敦金 现价跌破 4000 美元/盎司或涨过 4200 美元/盎司时提醒你", item["message"])
        self.assertIn("全天、约每 5 分钟看一次", item["message"])
        self.assertIn("触发后 30 分钟内不再响", item["message"])
        self.assertNotIn("到价工作流", item["message"])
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
        indicators = [node["data"]["op"] for node in nodes if node["type"] == "indicator"]
        self.assertEqual(indicators, ["lt", "gt"])
        self.assertIn("watch-test", item["watch_test_path"])
        self.assertNotIn("不调用模型", item["message"])
        self.assertNotIn("当前 bot", item["message"])
        self.assertNotIn("秒检查", item["message"])

    def test_stock_alert_card_is_one_human_sentence(self):
        decision = interpret_price_alert(
            "600988跌破27.7提醒我",
            interval_sec=300,
            cooldown_sec=14400,
        )
        self.assertEqual(decision.kind, "ready")
        text = _created_message(decision.spec, "600988跌破27.7提醒我", built=False)
        self.assertEqual(
            text,
            "600988 现价跌破 27.7 元时提醒你，只在交易时段、约每 5 分钟看一次，触发后 4 小时内不再响。",
        )
        self.assertNotIn("600988.SH", text)
        self.assertNotIn("mybot", text)

    def test_stored_price_alert_card_uses_the_same_human_sentence(self):
        decision = interpret_price_alert(
            "600988跌破27.7提醒我",
            interval_sec=300,
            cooldown_sec=14400,
        )
        payload = _price_payload("600988跌破27.7提醒我", decision.spec)
        legacy = (
            "请确认后才会创建任务。确认前不会写入。将建成到价工作流，不是定时提示词："
            "600988.SH（600988.SH）现价低于 27.7 元。每 300 秒检查，冷却 14400 秒。"
            "未命中不写提醒。命中后直接发提醒到当前 bot（mybot），不调用模型。只在交易时段检查。"
        )
        human = (
            "600988 现价跌破 27.7 元时提醒你，只在交易时段、约每 5 分钟看一次，触发后 4 小时内不再响。"
        )
        for status in ("consumed", "approved"):
            shown = humanize_stored_price_alert_card(legacy, payload, status=status)
            self.assertEqual(shown, human)
            for banned in ("确认", "当前 bot", "秒检查", "冷却", "mybot", "600988.SH"):
                self.assertNotIn(banned, shown)
        self.assertEqual(humanize_stored_price_alert_card(legacy, status="consumed"), human)
        self.assertEqual(
            humanize_stored_price_alert_card(legacy, json.dumps(payload), status="consumed"),
            human,
        )
        self.assertEqual(humanize_stored_price_alert_card(human, payload, status="consumed"), human)

        paused = (
            "这条提醒已经有了，只是停着。确认后会重新启用："
            "600988.SH（600988.SH）现价低于 27.7 元。每 300 秒检查，冷却 14400 秒。"
            "当前 bot（mybot）。"
        )
        again = humanize_stored_price_alert_card(paused, payload, status="pending")
        self.assertIn("确认后会重新启用", again)
        self.assertIn(human, again)
        self.assertNotIn("当前 bot", again)
        self.assertNotIn("秒检查", again)
        self.assertNotIn("冷却", again.split("：", 1)[-1])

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
        self.assertIn("notify_only", price.description)
        self.assertIn("suggest_price_alert_migration", TOOL_REGISTRY)
        self.assertIn("migrate_prompt_price_watch", TOOL_REGISTRY)


class PreemptTests(unittest.TestCase):
    def test_price_sentences_preempt_and_analysis_does_not(self):
        self.assertIsNotNone(price_alert_preempts_expert(GOLDEN))
        self.assertIsNotNone(price_alert_preempts_expert("茅台跌破1300提醒我"))
        self.assertIsNotNone(
            price_alert_preempts_expert("帮我盯着贵州茅台，跌破1300提醒我")
        )
        self.assertIsNone(price_alert_preempts_expert("深度分析伦敦金走势"))
        self.assertIsNone(price_alert_preempts_expert("提醒我喝水"))

    def test_preview_splits_band_without_saving(self):
        preview = preview_price_alert(GOLDEN)
        self.assertFalse(preview["created"])
        self.assertEqual(preview["action"], "notify_only")
        self.assertEqual([item["op"] for item in preview["watches"]], ["lt", "gt"])
        self.assertTrue(all(item["action"] == "notify_only" for item in preview["watches"]))

    def test_missing_threshold_answers_without_insert_or_expert(self):
        def insert(*_args, **_kwargs):
            raise AssertionError("should not insert")

        with (
            patch("app.db.get_conn", _noop_conn),
            patch("app.mybot_schedules._require_schedule_bot"),
            patch("app.automation.insert_automation", side_effect=insert),
            patch("app.mybot_schedules.insert_automation", side_effect=insert),
        ):
            result = fulfill_price_alert_turn(7, 3, "盯伦敦金提醒我")
        self.assertIn("阈值", result["answer"])
        self.assertNotIn("error", result)


class ConditionKeyTests(unittest.TestCase):
    def test_display_graph_round_trips_not_between(self):
        spec = interpret_price_alert(GOLDEN).spec
        definition = compile_price_alert_definition(spec)
        extracted = price_condition_from_task(
            {
                "source": "mybot_workflow",
                "task_type": "workflow",
                "definition": definition,
            }
        )
        self.assertEqual(extracted, price_condition_from_spec(spec))

    def test_linear_watch_round_trips_threshold(self):
        spec = interpret_price_alert("茅台跌破1300提醒我").spec
        definition = compile_price_alert_definition(spec)
        extracted = price_condition_from_task(
            {
                "source": "mybot_workflow",
                "task_type": "workflow",
                "definition": definition,
            }
        )
        self.assertEqual(extracted, price_condition_from_spec(spec))
        other = interpret_price_alert("茅台跌破1400提醒我").spec
        self.assertNotEqual(extracted, price_condition_from_spec(other))

    def test_schedule_condition_includes_prompt(self):
        left = schedule_condition(
            {
                "schedule_type": "cron",
                "schedule_value": "0 9 * * *",
                "plan_type": "repeat",
                "prompt": "每天早上 9 点看自选",
            }
        )
        same = schedule_condition_from_task(
            {
                "source": "mybot_schedule",
                "task_type": "W6_SCHEDULED_REPORT",
                "schedule_type": "cron",
                "schedule_value": "0 9 * * *",
                "plan_type": "repeat",
                "prompt": "每天早上 9 点看自选",
            }
        )
        other = schedule_condition(
            {
                "schedule_type": "cron",
                "schedule_value": "0 9 * * *",
                "plan_type": "repeat",
                "prompt": "每天早上 9 点看持仓",
            }
        )
        self.assertEqual(left, same)
        self.assertNotEqual(left, other)


class DedupeCreateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.db import init_db

        init_db()

    def _user_bot(self):
        from uuid import uuid4

        from app.db import get_conn

        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                (f"dedupe_{uuid4().hex[:10]}", "unused"),
            )
            user_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled) "
                "VALUES (?, ?, ?, 1)",
                (user_id, "去重", "盯价格"),
            )
            bot_id = int(cur.lastrowid)
        return user_id, bot_id

    def _count(self, user_id: int, bot_id: int) -> int:
        from app.db import get_conn

        with get_conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM automation_task "
                "WHERE user_id = ? AND bot_id = ?",
                (user_id, bot_id),
            ).fetchone()
        return int(row["n"])

    def _set_status(self, task_id: int, status: str, enabled: int):
        from app.db import get_conn

        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_task SET status = ?, enabled = ? WHERE id = ?",
                (status, enabled, task_id),
            )

    def test_same_price_alert_reuses_row(self):
        user_id, bot_id = self._user_bot()
        first = _confirmed_price(user_id, bot_id, text=GOLDEN)
        second = _confirmed_price(user_id, bot_id, text=GOLDEN)
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["reused"])
        self.assertFalse(second["updated"])
        self.assertIn("没有新建", second["message"])
        self.assertEqual(self._count(user_id, bot_id), 1)

    def test_schedule_tool_reuses_existing_price_workflow(self):
        user_id, bot_id = self._user_bot()
        first = _confirmed_price(user_id, bot_id, text=GOLDEN)
        second = _confirmed_schedule(user_id, bot_id, text=GOLDEN)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["kind"], "workflow")
        self.assertTrue(second["reused"])
        self.assertEqual(self._count(user_id, bot_id), 1)

    def test_different_threshold_inserts_new_row(self):
        user_id, bot_id = self._user_bot()
        first = _confirmed_price(user_id, bot_id, text="茅台跌破1300提醒我")
        second = _confirmed_price(user_id, bot_id, text="茅台跌破1400提醒我")
        self.assertNotEqual(first["id"], second["id"])
        self.assertFalse(second.get("reused"))
        self.assertEqual(self._count(user_id, bot_id), 2)

    def test_paused_same_condition_is_reenabled(self):
        user_id, bot_id = self._user_bot()
        first = _confirmed_price(user_id, bot_id, text=GOLDEN)
        self._set_status(first["id"], "paused", 0)
        second = _confirmed_price(user_id, bot_id, text=GOLDEN)
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["reused"])
        self.assertTrue(second["updated"])
        self.assertTrue(second["enabled"])
        self.assertEqual(second["status"], "active")
        self.assertIn("重新启用", second["message"])

    def test_completed_or_building_same_condition_inserts_new_row(self):
        user_id, bot_id = self._user_bot()
        first = _confirmed_price(user_id, bot_id, text=GOLDEN)
        self._set_status(first["id"], "completed", 0)
        second = _confirmed_price(user_id, bot_id, text=GOLDEN)
        self.assertNotEqual(first["id"], second["id"])
        self.assertFalse(second.get("reused"))
        self._set_status(second["id"], "building", 0)
        third = _confirmed_price(user_id, bot_id, text=GOLDEN)
        self.assertNotEqual(second["id"], third["id"])
        self.assertFalse(third.get("reused"))
        self.assertEqual(self._count(user_id, bot_id), 3)

    def test_cadence_and_action_update_same_price_row(self):
        user_id, bot_id = self._user_bot()
        first = _confirmed_price(user_id, bot_id, text="盯伦敦金低于4000提醒我")
        second = _confirmed_price(
            user_id,
            bot_id,
            text="盯伦敦金低于4000，每60秒检查，写两句原因提醒我",
        )
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["reused"])
        self.assertTrue(second["updated"])
        self.assertEqual(second["action"], "trigger_run")
        from app.db import get_conn

        with get_conn() as conn:
            row = conn.execute(
                "SELECT definition FROM automation_task WHERE id = ?",
                (first["id"],),
            ).fetchone()
        definition = row["definition"]
        if isinstance(definition, str):
            definition = json.loads(definition)
        triggers = [
            node["data"]
            for node in definition["params"]["workflow"]["nodes"]
            if node["type"] == "trigger"
        ]
        self.assertEqual(triggers[0]["intervalSec"], 60)
        self.assertEqual(triggers[0]["action"], "trigger_run")

    def test_same_schedule_reuses_row(self):
        user_id, bot_id = self._user_bot()
        first = _confirmed_schedule(user_id, bot_id, text="每天早上9点看自选")
        second = _confirmed_schedule(user_id, bot_id, text="每天早上9点看自选")
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["reused"])
        self.assertIn("没有新建", second["message"])
        self.assertEqual(self._count(user_id, bot_id), 1)

    def test_same_cron_different_prompt_inserts_new_row(self):
        user_id, bot_id = self._user_bot()
        first = _confirmed_schedule(user_id, bot_id, text="每天早上9点看自选")
        second = _confirmed_schedule(user_id, bot_id, text="每天早上9点看持仓")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(first["schedule_value"], second["schedule_value"])
        self.assertEqual(self._count(user_id, bot_id), 2)

    def test_degrade_twice_reuses_schedule(self):
        user_id, bot_id = self._user_bot()
        first = _confirmed_price(user_id, bot_id, text="每30分钟写一篇伦敦金分析")
        second = _confirmed_price(user_id, bot_id, text="每30分钟写一篇伦敦金分析")
        self.assertTrue(first["degraded"])
        self.assertEqual(first["kind"], "schedule")
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["reused"])
        self.assertTrue(second["degraded"])
        self.assertIn("已降级为提示词调度", second["message"])
        self.assertIn("没有新建", second["message"])
        self.assertEqual(self._count(user_id, bot_id), 1)

    def test_degrade_reuses_matching_schedule_and_skips_price_row(self):
        user_id, bot_id = self._user_bot()
        schedule = _confirmed_schedule(
            user_id,
            bot_id,
            text="每30分钟写一篇伦敦金分析",
        )
        price = _confirmed_price(user_id, bot_id, text=GOLDEN)
        again = _confirmed_price(user_id, bot_id, text="每30分钟写一篇伦敦金分析")
        self.assertTrue(schedule.get("degraded") or again["degraded"])
        self.assertEqual(schedule["id"], again["id"])
        self.assertNotEqual(price["id"], again["id"])
        self.assertTrue(again["reused"])
        self.assertTrue(again["degraded"])
        self.assertEqual(self._count(user_id, bot_id), 2)

    def test_paused_degrade_is_reenabled(self):
        user_id, bot_id = self._user_bot()
        first = _confirmed_price(user_id, bot_id, text="每30分钟写一篇伦敦金分析")
        self._set_status(first["id"], "paused", 0)
        second = _confirmed_price(user_id, bot_id, text="每30分钟写一篇伦敦金分析")
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["reused"])
        self.assertTrue(second["updated"])
        self.assertTrue(second["enabled"])
        self.assertIn("重新启用", second["message"])


class MigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.db import init_db

        init_db()

    def _user_bot(self):
        from app.db import get_conn

        from uuid import uuid4

        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                (f"alert_{uuid4().hex[:10]}", "unused"),
            )
            user_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled) "
                "VALUES (?, ?, ?, 1)",
                (user_id, "牛马", "盯价格"),
            )
            bot_id = int(cur.lastrowid)
        return user_id, bot_id

    def test_half_hour_prompt_watch_suggests_then_migrates_on_confirm(self):
        from app.automation import insert_automation
        from app.db import get_conn
        from app.price_alert_migrate import (
            list_price_alert_migrations,
            migrate_prompt_price_watch,
        )

        user_id, bot_id = self._user_bot()
        created = insert_automation(
            user_id,
            name="盯伦敦金",
            description="半小时看看价格",
            task_type="W6_SCHEDULED_REPORT",
            schedule_type="cron",
            schedule_value="0,30 * * * *",
            prompt="盯伦敦金低于4000高于4200提醒我",
            source="mybot_schedule",
            bot_id=bot_id,
            enabled=True,
            status="active",
            plan_type="repeat",
        )
        listed = list_price_alert_migrations(user_id, bot_id)
        self.assertEqual(len(listed["items"]), 1)
        self.assertEqual(listed["items"][0]["reason"], "half_hour_prompt_watch")
        self.assertTrue(listed["items"][0]["applicable"])
        preview = migrate_prompt_price_watch(
            user_id, bot_id, int(created["id"]), confirm=False
        )
        self.assertFalse(preview["applied"])
        with get_conn() as conn:
            still = conn.execute(
                "SELECT status, enabled, task_type FROM automation_task WHERE id = ?",
                (created["id"],),
            ).fetchone()
        self.assertEqual(still["task_type"], "W6_SCHEDULED_REPORT")
        self.assertEqual(int(still["enabled"]), 1)
        from app.mybot_task_gate import ApprovalRequired, confirm_task_approval

        with self.assertRaises(ApprovalRequired):
            migrate_prompt_price_watch(
                user_id, bot_id, int(created["id"]), confirm=True
            )
        with get_conn() as conn:
            untouched = conn.execute(
                "SELECT status, enabled FROM automation_task WHERE id = ?",
                (created["id"],),
            ).fetchone()
        self.assertEqual(int(untouched["enabled"]), 1)
        staged = migrate_prompt_price_watch(
            user_id,
            bot_id,
            int(created["id"]),
            confirm=True,
            stage=True,
        )
        self.assertFalse(staged["applied"])
        self.assertTrue(staged["approval_required"])
        applied = confirm_task_approval(
            user_id, bot_id, int(staged["approval_id"])
        )
        self.assertTrue(applied["applied"])
        with get_conn() as conn:
            old = conn.execute(
                "SELECT status, enabled, description FROM automation_task WHERE id = ?",
                (created["id"],),
            ).fetchone()
            new = conn.execute(
                "SELECT task_type, status, enabled, definition FROM automation_task WHERE id = ?",
                (applied["new_task_id"],),
            ).fetchone()
        self.assertEqual(old["status"], "paused")
        self.assertEqual(int(old["enabled"]), 0)
        self.assertIn("已换成到价工作流", old["description"])
        self.assertEqual(new["task_type"], "workflow")
        self.assertEqual(new["status"], "active")
        definition = new["definition"]
        if isinstance(definition, str):
            definition = json.loads(definition)
        nodes = definition["params"]["workflow"]["nodes"]
        self.assertIn("product", {node["type"] for node in nodes})
        self.assertTrue(
            any(
                node["type"] == "trigger" and node["data"].get("action") == "notify_only"
                for node in nodes
            )
        )
        again = list_price_alert_migrations(user_id, bot_id)
        self.assertEqual(again["items"], [])

    def test_w3_price_proposal_becomes_workflow(self):
        from app.chat_proposal import persist_proposal_from_answer

        user_id, bot_id = self._user_bot()
        answer = (
            '{"proposal":{"name":"贵州茅台跌破1300提醒","task_type":"W3_CONDITION",'
            '"schedule_type":"daily","schedule_value":"15:10",'
            '"description":"跌破1300提醒","symbols":["600519"],'
            '"timezone":"Asia/Shanghai"}}'
        )
        created = persist_proposal_from_answer(user_id, answer, bot_id=bot_id)
        self.assertIsNotNone(created)
        self.assertEqual(created["task_type"], "W3_CONDITION")
        self.assertEqual(created.get("status"), "pending_approval")


class IndicatorCatalogTests(unittest.TestCase):
    """监控三步：字段目录跟脚本 outputs 走，不另维护白名单。"""

    def test_watchable_paths_are_snapshot_outputs(self):
        from pathlib import Path

        from app.price_alert_fields import dropped_aliases, watchable_fields

        root = Path(__file__).resolve().parents[1] / "templates" / "task_scripts"
        self.assertEqual(dropped_aliases(), ())
        for kind, filename in (
            ("stock", "tech_snapshot.json"),
            ("metal", "metals_snapshot.json"),
        ):
            outputs = json.loads((root / filename).read_text(encoding="utf-8"))["outputs"]
            expected = [
                item["path"]
                for item in outputs
                if isinstance(item, dict) and item.get("role") != "meta"
            ]
            self.assertEqual(list(watchable_fields(kind)), expected)

    def test_natural_language_ma_vol_macd_and_state(self):
        cases = (
            ("茅台放量提醒", "600519.SH", "vol_state", "eq", "heavy", None),
            ("茅台均线多头", "600519.SH", "ma_align", "eq", "golden", None),
            ("茅台MACD金叉提醒", "600519.SH", "macd_cross", "eq", "golden", None),
            ("茅台KDJ死叉提醒", "600519.SH", "kdj_cross", "eq", "dead", None),
            ("茅台五日均线高于1300提醒", "600519.SH", "ma5", "gt", 1300, None),
            ("茅台MACD柱大于0提醒", "600519.SH", "macd_hist", "gt", 0, None),
            ("茅台RSI在30到70提醒我", "600519.SH", "rsi14", "between", 30, 70),
            ("茅台跌破20日均线提醒", "600519.SH", "price_vs_ma20", "eq", "below", None),
            ("茅台不是放量提醒", "600519.SH", "vol_state", "ne", "heavy", None),
            ("茅台换手率低于1提醒", "600519.SH", "turnover_rate", "lt", 1, None),
        )
        for text, symbol, field, op, value, value2 in cases:
            decision = interpret_price_alert(text)
            self.assertEqual(decision.kind, "ready", text)
            spec = decision.spec
            self.assertEqual(
                (spec.symbol, spec.field, spec.op, spec.value, spec.value2),
                (symbol, field, op, value, value2),
                text,
            )
            self.assertNotEqual(spec.field, "last", text)

    def test_metal_factor_states_and_ratio(self):
        cases = (
            ("金价聪明钱承接强", "gold_smart_money_state", "eq", "承接强", None),
            ("黄金ETF进场提醒", "gold_etf_entry_state", "eq", "进场", None),
            ("伦敦金极端拥挤提醒", "gold_crowding_state", "eq", "极端拥挤", None),
            ("利率模式提醒我", "gold_anchoring_state", "eq", "利率模式", None),
            ("溢价率偏高", "gold_sge_premium_state", "eq", "偏高", None),
            ("金银比偏低", "gold_gsr_state", "eq", "偏低", None),
            ("金银比高于80提醒我", "gsr", "gt", 80, None),
        )
        for text, field, op, value, value2 in cases:
            decision = interpret_price_alert(text)
            self.assertEqual(decision.kind, "ready", text)
            spec = decision.spec
            self.assertEqual(spec.symbol, "XAUUSD", text)
            self.assertEqual(spec.field, field, text)
            self.assertEqual(spec.op, op, text)
            self.assertEqual(spec.value, value, text)
            self.assertEqual(spec.value2, value2, text)
            self.assertTrue(spec.off_hours, text)
            self.assertNotEqual(spec.field, "xau_usd", text)

    def test_explicit_field_covers_every_output_and_lowers(self):
        from app.price_alert_fields import watchable_fields

        for kind, symbol, script in (
            ("stock", "600519.SH", "tech_snapshot"),
            ("metal", "XAUUSD", "metals_snapshot"),
        ):
            for field in watchable_fields(kind).values():
                if field.state:
                    op, value, value2 = "eq", field.options[0].value, None
                else:
                    op, value, value2 = "gt", 1, None
                decision = interpret_price_alert(
                    "",
                    symbol=symbol,
                    field=field.path,
                    op=op,
                    value=value,
                    value2=value2,
                )
                self.assertEqual(decision.kind, "ready", field.path)
                graph = compile_price_alert_definition(decision.spec)["params"]["workflow"]
                self.assertEqual(graph["nodes"][1]["data"]["field"], field.path)
                lowered = lower_graph(graph)
                watch = next(node for node in lowered["nodes"] if node["type"] == "watch")
                self.assertEqual(watch["data"]["scriptKey"], script, field.path)
                self.assertEqual(watch["data"]["field"], field.path)
                self.assertEqual(watch["data"]["op"], op)
                self.assertEqual(watch["data"]["value"], value)

    def test_unknown_meta_and_wrong_op_do_not_fall_back_to_last(self):
        unknown = interpret_price_alert(
            "", symbol="600519.SH", field="not_a_field", op="gt", value=1
        )
        self.assertEqual(unknown.kind, "clarify")
        self.assertIn("未知指标", unknown.message)
        self.assertNotIn("last", unknown.message)

        obv = interpret_price_alert("茅台OBV高于10提醒")
        self.assertEqual(obv.kind, "clarify")
        self.assertIn("obv", obv.message)
        self.assertIn("不会按现价", obv.message)

        meta = interpret_price_alert(
            "", symbol="600519.SH", field="name", op="eq", value="贵州茅台"
        )
        self.assertEqual(meta.kind, "clarify")
        self.assertIn("不能作为监控指标", meta.message)

        state_op = interpret_price_alert(
            "", symbol="600519.SH", field="vol_state", op="gt", value=1
        )
        self.assertEqual(state_op.kind, "clarify")
        self.assertIn("等于或不等于", state_op.message)

        bad_option = interpret_price_alert(
            "", symbol="600519.SH", field="vol_state", op="eq", value="nope"
        )
        self.assertEqual(bad_option.kind, "clarify")
        self.assertIn("放量", bad_option.message)

        label = interpret_price_alert(
            "", symbol="600519.SH", field="macd_cross", op="eq", value="金叉"
        )
        self.assertEqual(label.kind, "ready")
        self.assertEqual(label.spec.value, "golden")

        cross = interpret_price_alert(
            "", symbol="600519.SH", field="xau_usd", op="gt", value=1
        )
        self.assertEqual(cross.kind, "clarify")
        self.assertIn("伦敦金", cross.message)

        override = interpret_price_alert(
            "茅台OBV高于10",
            field="vol_state",
            op="eq",
            value="heavy",
        )
        self.assertEqual(override.kind, "ready")
        self.assertEqual(override.spec.field, "vol_state")
        self.assertEqual(override.spec.value, "heavy")

        conflict = interpret_price_alert(
            "茅台放量提醒", field="macd_cross", op="eq", value="golden"
        )
        self.assertEqual(conflict.kind, "clarify")
        self.assertIn("不一致", conflict.message)

    def test_volume_state_lowers_to_tech_snapshot(self):
        spec = interpret_price_alert("茅台放量提醒").spec
        graph = compile_price_alert_definition(spec)["params"]["workflow"]
        self.assertEqual(graph["nodes"][1]["data"], {"field": "vol_state", "op": "eq", "value": "heavy"})
        self.assertGreaterEqual(graph["nodes"][2]["data"]["intervalSec"], 60)
        lowered = lower_graph(graph)
        by_id = {node["id"]: node for node in lowered["nodes"]}
        self.assertEqual(by_id["product"]["data"]["scriptKey"], "tech_snapshot")
        self.assertEqual(by_id["trigger"]["data"]["field"], "vol_state")
        self.assertEqual(by_id["trigger"]["data"]["value"], "heavy")
        self.assertEqual(by_id["trigger"]["data"]["offHours"], False)
        compile_workflow({"params": {"workflow": lowered}})
        self.assertIn("放量", spec.prompt)
        self.assertNotIn("现价", spec.prompt)

    def test_smart_money_lowers_to_metals_snapshot(self):
        spec = interpret_price_alert("金价聪明钱承接强").spec
        lowered = lower_graph(compile_price_alert_definition(spec)["params"]["workflow"])
        watch = next(node for node in lowered["nodes"] if node["type"] == "watch")
        self.assertEqual(watch["data"]["scriptKey"], "metals_snapshot")
        self.assertEqual(watch["data"]["params"]["symbol"], "XAUUSD")
        self.assertEqual(watch["data"]["field"], "gold_smart_money_state")
        self.assertEqual(watch["data"]["op"], "eq")
        self.assertEqual(watch["data"]["value"], "承接强")
        self.assertEqual(watch["data"]["offHours"], True)

    def test_state_round_trip_keeps_distinct_dedupe_keys(self):
        heavy = interpret_price_alert("茅台放量提醒").spec
        light = interpret_price_alert("茅台缩量提醒").spec
        heavy_key = price_condition_from_spec(heavy)
        light_key = price_condition_from_spec(light)
        self.assertEqual(heavy_key[4], "heavy")
        self.assertNotEqual(heavy_key, light_key)
        definition = compile_price_alert_definition(heavy)
        extracted = price_condition_from_task(
            {
                "source": "mybot_workflow",
                "task_type": "workflow",
                "definition": definition,
            }
        )
        self.assertEqual(extracted, heavy_key)

    def test_tool_schema_accepts_state_values(self):
        price = TOOL_REGISTRY["create_bot_price_alert"]
        field = price.schema["parameters"]["properties"]["field"]["description"]
        value = price.schema["parameters"]["properties"]["value"]
        self.assertIn("vol_state", field)
        self.assertIn("gold_smart_money_state", field)
        self.assertIn("macd_cross", field)
        self.assertIn("string", json.dumps(value))
        self.assertIn("eq", price.description)
        self.assertIn("notify_only", price.description)
        symbol = price.schema["parameters"]["properties"]["symbol"]["description"]
        self.assertIn("00700.HK", symbol)
        self.assertIn("AAPL", symbol)
        self.assertIn("BRK.B", symbol)
        self.assertIn("港元", price.description)
        self.assertIn("美元", price.description)


class IndicatorDedupeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.db import init_db

        init_db()

    def test_same_state_reuses_and_other_state_inserts(self):
        from uuid import uuid4

        from app.db import get_conn

        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                (f"state_{uuid4().hex[:10]}", "unused"),
            )
            user_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled) VALUES (?, ?, ?, 1)",
                (user_id, "指标", "盯量能"),
            )
            bot_id = int(cur.lastrowid)
        first = _confirmed_price(user_id, bot_id, text="茅台放量提醒")
        second = _confirmed_price(user_id, bot_id, text="茅台放量提醒")
        third = _confirmed_price(user_id, bot_id, text="茅台缩量提醒")
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["reused"])
        self.assertNotEqual(first["id"], third["id"])
        self.assertEqual(first["field"], "vol_state")
        self.assertEqual(first["value"], "heavy")
        self.assertEqual(third["value"], "light")
        self.assertIn("600519 量能状态为 放量时提醒你", first["message"])
        self.assertNotIn("监控工作流", first["message"])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM automation_task WHERE user_id = ? AND bot_id = ?",
                (user_id, bot_id),
            ).fetchone()
        self.assertEqual(int(row["n"]), 2)


class EquityMarketTests(unittest.TestCase):
    """港股、美股走同一套 tech_snapshot 指标，代码只经 normalize_security。"""

    def test_hk_and_us_forms_compile_price_and_indicator(self):
        cases = (
            ("00700.HK跌破300提醒", "00700.HK", "last", "lt", 300, None, "港元"),
            ("0700.HK放量提醒", "00700.HK", "vol_state", "eq", "heavy", None, ""),
            ("700.HK均线多头", "00700.HK", "ma_align", "eq", "golden", None, ""),
            ("HK00700跌破300提醒我", "00700.HK", "last", "lt", 300, None, "港元"),
            ("00700放量提醒", "00700.HK", "vol_state", "eq", "heavy", None, ""),
            ("AAPL跌破200提醒", "AAPL", "last", "lt", 200, None, "美元"),
            ("AAPL.US放量提醒", "AAPL", "vol_state", "eq", "heavy", None, ""),
            ("AAPL五日均线高于200提醒", "AAPL", "ma5", "gt", 200, None, "美元"),
            ("BRK.B均线多头", "BRK.B", "ma_align", "eq", "golden", None, ""),
            ("brk.b.us跌破400提醒", "BRK.B", "last", "lt", 400, None, "美元"),
        )
        for text, symbol, field, op, value, value2, unit in cases:
            decision = interpret_price_alert(text)
            self.assertEqual(decision.kind, "ready", text)
            spec = decision.spec
            self.assertEqual(spec.symbol, symbol, text)
            self.assertEqual(spec.field, field, text)
            self.assertEqual(spec.op, op, text)
            self.assertEqual(spec.value, value, text)
            self.assertEqual(spec.value2, value2, text)
            self.assertEqual(spec.unit, unit, text)
            self.assertFalse(spec.off_hours, text)
            if unit:
                self.assertIn(unit, spec.prompt, text)
                self.assertNotIn("元/盎司", spec.prompt)

    def test_explicit_symbol_normalizes_and_lowers_without_market_param(self):
        from app.watch_hours import infer_market
        from templates.task_scripts._common import normalize_security

        cases = (
            ("跌破200提醒", "aapl.us", "AAPL", "last", "lt", 200, "美元", "US"),
            ("放量提醒", "700.HK", "00700.HK", "vol_state", "eq", "heavy", "", "HK"),
            ("均线多头", "hk00700", "00700.HK", "ma_align", "eq", "golden", "", "HK"),
            ("跌破10提醒", "0700", "00700.HK", "last", "lt", 10, "港元", "HK"),
            ("跌破400提醒", "BRK.B", "BRK.B", "last", "lt", 400, "美元", "US"),
            ("跌破10提醒", "sh600519", "600519.SH", "last", "lt", 10, "元", "A"),
        )
        for text, raw, symbol, field, op, value, unit, market in cases:
            decision = interpret_price_alert(text, symbol=raw)
            self.assertEqual(decision.kind, "ready", raw)
            spec = decision.spec
            self.assertEqual(spec.symbol, symbol, raw)
            self.assertEqual(spec.field, field, raw)
            self.assertEqual(spec.op, op, raw)
            self.assertEqual(spec.value, value, raw)
            self.assertEqual(spec.unit, unit, raw)
            self.assertFalse(spec.off_hours, raw)
            graph = compile_price_alert_definition(spec)["params"]["workflow"]
            lowered = lower_graph(graph)
            product = next(node for node in lowered["nodes"] if node["id"] == "product")
            watch = next(node for node in lowered["nodes"] if node["type"] == "watch")
            self.assertEqual(product["data"]["scriptKey"], "tech_snapshot", raw)
            self.assertEqual(product["data"]["params"], {"symbol": symbol}, raw)
            self.assertEqual(watch["data"]["params"]["symbol"], symbol, raw)
            self.assertNotIn("market", watch["data"]["params"])
            self.assertEqual(watch["data"]["field"], field, raw)
            self.assertFalse(watch["data"]["offHours"], raw)
            self.assertEqual(normalize_security(symbol), (symbol, market), raw)
            self.assertEqual(infer_market(watch["data"]["params"]), market, raw)
            compile_workflow({"params": {"workflow": lowered}})

    def test_a_share_and_metals_units_stay(self):
        moutai = interpret_price_alert("茅台跌破1300提醒我").spec
        self.assertEqual(moutai.symbol, "600519.SH")
        self.assertEqual(moutai.unit, "元")
        self.assertFalse(moutai.off_hours)
        gold = interpret_price_alert("盯伦敦金低于4000提醒我").spec
        self.assertEqual(gold.symbol, "XAUUSD")
        self.assertEqual(gold.unit, "美元/盎司")
        self.assertTrue(gold.off_hours)

    def test_prices_are_not_parsed_as_hk_codes(self):
        missing = interpret_price_alert("跌破1300提醒我")
        self.assertEqual(missing.kind, "clarify")
        self.assertIn("要盯哪个标的", missing.message)
        decimal = interpret_price_alert("跌破1272.75提醒")
        self.assertEqual(decimal.kind, "clarify")
        self.assertIn("要盯哪个标的", decimal.message)
        gold = interpret_price_alert("盯伦敦金低于4000提醒我").spec
        self.assertEqual(gold.symbol, "XAUUSD")

    def test_glued_unknown_indicator_is_not_a_second_ticker(self):
        obv = interpret_price_alert("茅台OBV高于10提醒")
        self.assertEqual(obv.kind, "clarify")
        self.assertIn("obv", obv.message)
        aapl = interpret_price_alert("AAPL的OBV高于10提醒")
        self.assertEqual(aapl.kind, "clarify")
        self.assertIn("obv", aapl.message)
        self.assertNotIn("多个标的", aapl.message)

    def test_two_equities_degrade_and_explicit_symbol_must_match(self):
        both = interpret_price_alert("AAPL和00700.HK跌破10提醒")
        self.assertEqual(both.kind, "degrade")
        self.assertIn("多个标的", both.message)
        conflict = interpret_price_alert("茅台跌破1300提醒", symbol="AAPL")
        self.assertEqual(conflict.kind, "clarify")
        self.assertIn("不一致", conflict.message)
        unknown = interpret_price_alert("跌破10提醒", symbol="不是代码")
        self.assertEqual(unknown.kind, "clarify")
        self.assertIn("认不出标的", unknown.message)

    def test_ambiguous_gold_still_asks(self):
        decision = interpret_price_alert("黄金跌破400提醒我")
        self.assertEqual(decision.kind, "clarify")
        self.assertIn("伦敦金", decision.message)


if __name__ == "__main__":
    unittest.main()
