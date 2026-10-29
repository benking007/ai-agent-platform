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
from app.agent_tools import _schedule_tool_payload
from app.price_alert_compile import (
    _identity_from_definition,
    _identity_from_spec,
    compile_price_alert_definition,
    create_bot_price_alert,
    fulfill_price_alert_turn,
    interpret_price_alert,
    preview_price_alert,
    price_alert_preempts_expert,
)
from app.workflow.lowering import lower_graph
from app.workflow.plan import compile_workflow

GOLDEN = "盯伦敦金低于4000高于4200提醒我"


class _EmptyResult:
    def fetchall(self):
        return []

    def fetchone(self):
        return None


class _EmptyConn:
    def execute(self, *_args, **_kwargs):
        return _EmptyResult()


@contextmanager
def _noop_conn():
    yield _EmptyConn()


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

    def test_band_identity_ignores_title_and_matches_split_chain(self):
        spec = interpret_price_alert(GOLDEN).spec
        renamed = interpret_price_alert("伦敦金现货低于4000高于4200双向到价提醒").spec
        definition = compile_price_alert_definition(spec)
        self.assertEqual(_identity_from_spec(spec), _identity_from_spec(renamed))
        self.assertEqual(
            _identity_from_spec(spec), _identity_from_definition(definition)
        )
        lowered = {
            "params": {"workflow": lower_graph(definition["params"]["workflow"])}
        }
        self.assertEqual(
            _identity_from_spec(spec), _identity_from_definition(lowered)
        )
        single = interpret_price_alert("盯伦敦金低于4000提醒我").spec
        self.assertNotEqual(_identity_from_spec(spec), _identity_from_spec(single))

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
        indicators = [node["data"]["op"] for node in nodes if node["type"] == "indicator"]
        self.assertEqual(indicators, ["lt", "gt"])
        self.assertIn("watch-test", item["watch_test_path"])
        self.assertIn("不调用模型", item["message"])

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
        self.assertIn("reused", price.description)
        self.assertIn("沿用", price.description)
        self.assertIn("cron", schedule.description)
        payload = _schedule_tool_payload(
            {"id": 153, "reused": True, "message": "沿用任务 153"}
        )
        self.assertTrue(payload["reused"])
        self.assertFalse(payload["created"])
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
        applied = migrate_prompt_price_watch(
            user_id, bot_id, int(created["id"]), confirm=True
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
        self.assertEqual(created["task_type"], "workflow")
        self.assertNotEqual(created.get("status"), "pending_approval")


class SameThresholdGuardTests(unittest.TestCase):
    """同一 bot、同一标的、同一阈值不能再堆出新的到价任务。"""

    @classmethod
    def setUpClass(cls):
        from app.db import init_db

        init_db()

    def _user_bots(self):
        from uuid import uuid4

        from app.db import get_conn

        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                (f"dup_{uuid4().hex[:10]}", "unused"),
            )
            user_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled) "
                "VALUES (?, ?, ?, 1)",
                (user_id, "牛马", "盯价格"),
            )
            bot_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled) "
                "VALUES (?, ?, ?, 1)",
                (user_id, "另一只", "别的"),
            )
            other_bot_id = int(cur.lastrowid)
        return user_id, bot_id, other_bot_id

    def _count(self, user_id: int, bot_id: int, task_type: str | None = None) -> int:
        from app.db import get_conn

        sql = "SELECT COUNT(*) AS n FROM automation_task WHERE user_id = ? AND bot_id = ?"
        args: list = [user_id, bot_id]
        if task_type is not None:
            sql += " AND task_type = ?"
            args.append(task_type)
        with get_conn() as conn:
            row = conn.execute(sql, tuple(args)).fetchone()
        return int(row["n"])

    def test_renamed_band_reuses_one_workflow(self):
        from app.automation import insert_automation
        from app.db import get_conn

        user_id, bot_id, other_bot_id = self._user_bots()
        shell = insert_automation(
            user_id,
            name="盯伦敦金",
            description="半小时看看价格",
            task_type="W6_SCHEDULED_REPORT",
            schedule_type="cron",
            schedule_value="0,30 * * * *",
            prompt=GOLDEN,
            source="mybot_schedule",
            bot_id=bot_id,
            enabled=True,
            status="active",
            plan_type="repeat",
        )
        titles = (
            "伦敦金现货双向到价提醒 (4000)/4200",
            "伦敦金现货 4000/4200 双向到价",
            "伦敦金 4000/4200 双向到价",
            "伦敦金现货 4000/4200 到价提醒",
        )
        first = create_bot_price_alert(user_id, bot_id, text=GOLDEN, name=titles[0])
        self.assertEqual(first["task_type"], "workflow")
        self.assertFalse(first.get("reused"))
        self.assertNotEqual(first["id"], shell["id"])
        for title in titles[1:]:
            again = create_bot_price_alert(user_id, bot_id, text=GOLDEN, name=title)
            self.assertEqual(again["id"], first["id"])
            self.assertTrue(again["reused"])
            self.assertIn("沿用", again["message"])
            self.assertNotIn("已建成", again["message"])
        explicit = create_bot_price_alert(
            user_id,
            bot_id,
            text="伦敦金 4000/4200 双向到价",
            symbol="XAUUSD",
            op="not_between",
            value=4000,
            value2=4200,
            name=titles[2],
        )
        self.assertEqual(explicit["id"], first["id"])
        self.assertTrue(explicit["reused"])
        self.assertEqual(self._count(user_id, bot_id, "workflow"), 1)
        with get_conn() as conn:
            shell_row = conn.execute(
                "SELECT enabled, status, task_type FROM automation_task WHERE id = ?",
                (shell["id"],),
            ).fetchone()
        self.assertEqual(shell_row["task_type"], "W6_SCHEDULED_REPORT")
        self.assertEqual(int(shell_row["enabled"]), 1)

        other_band = create_bot_price_alert(
            user_id,
            bot_id,
            text="盯伦敦金低于3900高于4300提醒我",
            name="另一档",
        )
        self.assertNotEqual(other_band["id"], first["id"])
        self.assertFalse(other_band.get("reused"))
        stock = create_bot_price_alert(user_id, bot_id, text="茅台跌破1300提醒我")
        self.assertNotEqual(stock["id"], first["id"])
        other_bot = create_bot_price_alert(user_id, other_bot_id, text=GOLDEN)
        self.assertNotEqual(other_bot["id"], first["id"])
        self.assertEqual(self._count(user_id, bot_id, "workflow"), 3)

    def test_cron_price_sentence_does_not_add_a_waking_shell(self):
        user_id, bot_id, _other = self._user_bots()
        created = create_bot_schedule(
            user_id,
            bot_id,
            text=GOLDEN,
            cron="*/30 * * * *",
            name="伦敦金现货 4000/4200 双向到价",
        )
        self.assertEqual(created["task_type"], "workflow")
        self.assertEqual(created["schedule_type"], "none")
        self.assertFalse(created.get("reused"))
        again = create_bot_schedule(
            user_id,
            bot_id,
            text="伦敦金现货低于4000高于4200双向到价",
            cron="0,30 * * * *",
            prompt=GOLDEN,
            name="伦敦金 4000/4200 双向到价",
        )
        self.assertEqual(again["id"], created["id"])
        self.assertTrue(again["reused"])
        self.assertEqual(self._count(user_id, bot_id), 1)
        self.assertEqual(self._count(user_id, bot_id, "W6_SCHEDULED_REPORT"), 0)

    def test_paused_watch_is_reused_and_closed_watch_allows_a_new_one(self):
        from app.db import get_conn

        user_id, bot_id, _other = self._user_bots()
        first = create_bot_price_alert(user_id, bot_id, text=GOLDEN, name="第一档")
        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_task SET enabled = 0, status = 'paused' WHERE id = ?",
                (first["id"],),
            )
        paused = create_bot_price_alert(user_id, bot_id, text=GOLDEN, name="换个标题")
        self.assertEqual(paused["id"], first["id"])
        self.assertTrue(paused["reused"])
        self.assertIn("暂停", paused["message"])
        self.assertEqual(self._count(user_id, bot_id), 1)
        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_task SET enabled = 0, status = 'completed' WHERE id = ?",
                (first["id"],),
            )
        fresh = create_bot_price_alert(user_id, bot_id, text=GOLDEN, name="重新盯")
        self.assertNotEqual(fresh["id"], first["id"])
        self.assertFalse(fresh.get("reused"))
        self.assertEqual(fresh["status"], "active")
        self.assertEqual(self._count(user_id, bot_id), 2)


if __name__ == "__main__":
    unittest.main()
