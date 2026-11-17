"""Dual-trigger acceptance tests; all persistence is isolated in a temporary DB."""

import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.auth import get_current_user
from app.automation import router
from app.automation_runner import (
    collect_due_tasks,
    run_automation_task,
    run_automation_task_async,
)
from app.db import get_conn, init_db
from app.scheduler import _plan_type, next_run_for
from app.watch_messages import format_direct_watch_message
from app.workflow.activation import has_data_branch, workflow_activation
from app.workflow.nodes import data_api as data_api_node
from app.workflow_sentinels import evaluate_sentinels
from app.workflow_notifications import append_notification_footer
from app.workflow_signals import _notify_watch, _poll_task, _watch_tasks, poll_watches


def api_material(writer):
    """kernel 以 (表头, 正文, 系统补充) 列表喂 writer；取数据接口那一段正文。"""
    materials = writer.call_args.kwargs["materials"]
    return {prefix: text for prefix, text, _ in materials}[
        data_api_node.MATERIAL_PREFIX
    ]


def definition(*, mixed=True, second_watch=False):
    nodes = [
        {
            "id": "w",
            "type": "watch",
            "data": {
                "scriptKey": "market_quote",
                "params": {},
                "intervalSec": 60,
                "field": "count",
                "op": "gt",
                "value": 0,
                "action": "trigger_run",
                "offHours": True,
            },
        },
        {"id": "p", "type": "prompt", "data": {"text": "根据材料输出报告"}},
        {"id": "o", "type": "output", "data": {"format": "markdown"}},
    ]
    edges = [("w", "p"), ("p", "o")]
    if mixed:
        nodes += [
            {
                "id": "d",
                "type": "data_script",
                "data": {"scriptKey": "market_quote", "params": {}},
            },
            {
                "id": "g",
                "type": "gate",
                "data": {"field": "count", "op": "gt", "value": 0, "onMiss": "silent"},
            },
            {"id": "a", "type": "data_api", "data": {"endpoint": "/api/v1/test"}},
            {"id": "f", "type": "data_factor", "data": {"factorKey": "pegh5"}},
        ]
        edges += [("d", "g"), ("g", "p"), ("a", "p"), ("f", "p")]
    if second_watch:
        nodes.append({**nodes[0], "id": "w2"})
        edges.append(("w2", "p"))
    return {
        "params": {
            "workflow": {
                "version": 1,
                "mode": "workflow",
                "nodes": nodes,
                "edges": [
                    {"id": f"e{i}", "source": source, "target": target}
                    for i, (source, target) in enumerate(edges)
                ],
            }
        }
    }


class ActivationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("app.workflow_sentinels.cache_fields"))

    def evaluate(self, graph, eligible, counts):
        def execute(node, *args):
            return {"ok": True, "data": {"count": counts[node["id"]]}}

        with patch("app.workflow_sentinels.execute_script", side_effect=execute) as run:
            result = evaluate_sentinels(graph, 1, user_id=1, eligible=eligible)
        return result, [call.args[0]["id"] for call in run.call_args_list]

    def test_mixed_schedule_and_manual_skip_watch_without_no_hit(self):
        for trigger in ("schedule", "manual"):
            with self.subTest(trigger=trigger):
                graph = definition()
                eligible, summary = workflow_activation(graph, trigger)
                self.assertEqual(eligible, {"d", "g"})
                result, calls = self.evaluate(graph, eligible, {"d": 1})
                self.assertTrue(result["hit"])
                self.assertEqual(calls, ["d"])
                self.assertEqual(set(result["scriptFields"]), {"d"})
                skipped = next(r for r in result["results"] if r["nodeId"] == "w")
                self.assertTrue(skipped["ok"])
                self.assertTrue(skipped["skipped"])
                self.assertEqual(skipped["reason"], "未激活（触发源不匹配）")
                self.assertEqual(summary["materialEligible"], ["a", "f"])

    def test_watch_activates_only_selected_source(self):
        graph = definition(second_watch=True)
        eligible, summary = workflow_activation(graph, "watch", "w2")
        self.assertEqual(eligible, {"w2"})
        result, calls = self.evaluate(graph, eligible, {"w2": 1})
        self.assertTrue(result["hit"])
        self.assertEqual(calls, ["w2"])
        self.assertEqual(set(result["scriptFields"]), {"w2"})
        self.assertEqual(result["materials"], 'w2：{"count": 1}')
        self.assertEqual(summary["materialEligible"], [])
        self.assertEqual(set(summary["skipped"]), {"w", "d", "g", "a", "f"})

    def test_inactive_nodes_after_miss_keep_activation_skip_reason(self):
        graph = definition()
        result, calls = self.evaluate(graph, {"w"}, {"w": 0})
        self.assertFalse(result["hit"])
        self.assertEqual(calls, ["w"])
        self.assertTrue(
            all(r["skipped"] for r in result["results"] if r["nodeId"] != "w")
        )

    def test_empty_eligible_has_no_side_effects(self):
        result, calls = self.evaluate(definition(), set(), {})
        self.assertTrue(result["hit"])
        self.assertEqual(calls, [])
        self.assertIsNone(result["materials"])
        self.assertEqual(result["scriptFields"], {})

    def test_pure_watch_schedule_preserves_hit_and_miss(self):
        for count in (0, 1):
            with self.subTest(count=count):
                graph = definition(mixed=False)
                eligible, _ = workflow_activation(graph, "schedule")
                self.assertIsNone(eligible)
                result, calls = self.evaluate(graph, eligible, {"w": count})
                self.assertEqual(result["hit"], bool(count))
                self.assertEqual(calls, ["w"])

    def test_none_preserves_linear_gate_behavior(self):
        result, calls = self.evaluate(definition(), None, {"w": 0})
        self.assertFalse(result["hit"])
        self.assertEqual(calls, ["w"])
        self.assertIn("上游未命中", result["results"][1]["reason"])

    def test_watch_id_must_name_a_watch(self):
        for key in (None, "missing", "d", "p"):
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(ValueError, "watch_node_id"),
            ):
                workflow_activation(definition(), "watch", key)

    def test_data_branch_detection_includes_independent_prompt(self):
        graph = definition(mixed=False)["params"]["workflow"]
        self.assertFalse(has_data_branch(graph))
        graph["nodes"].append(
            {"id": "p2", "type": "prompt", "data": {"text": "定期分析"}}
        )
        graph["edges"].append({"id": "e2", "source": "p2", "target": "o"})
        self.assertTrue(has_data_branch(graph))
        for kind in ("data_script", "data_api", "data_factor"):
            with self.subTest(kind=kind):
                graph = definition(mixed=False)["params"]["workflow"]
                graph["nodes"].append({"id": "source", "type": kind, "data": {}})
                self.assertTrue(has_data_branch(graph))


class DualTriggerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        # run_tests.sh explicitly selects/reset a test DB; bare pytest stays isolated.
        use_mysql = (
            config.DB_ENGINE == "mysql"
            and config.MYFUND_DB_NAME in {"myfund_test_local", "myfund_test"}
            and os.environ.get("MYFUND_TEST_RESET") == "1"
        )
        for key, value in (
            ("DB_ENGINE", "mysql" if use_mysql else "sqlite"),
            ("DB_PATH", str(Path(cls.tmp.name) / "test.db")),
            ("ARTIFACTS_ROOT", Path(cls.tmp.name) / "artifacts"),
            ("OBSERVABILITY_DIR", Path(cls.tmp.name) / "obs"),
        ):
            cls.enterClassContext(patch.object(config, key, value))
        cls.enterClassContext(
            patch.dict(os.environ, {"MYFUND_TASKS_ROOT": cls.tmp.name})
        )
        init_db()
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user (id, username, password_hash) VALUES (1, 'dual_trigger', 'unused')"
            )
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_user] = lambda: {"id": 1}
        cls.client = TestClient(app)
        cls.addClassCleanup(cls.client.close)

    def setUp(self):
        with get_conn() as conn:
            conn.execute("UPDATE automation_task SET enabled = 0")
        self.enterContext(patch("app.points.get_balance", return_value=1000))
        self.enterContext(patch("app.points.ensure_points_for_run"))

    def create(self, *, mixed=True, **overrides):
        body = {
            "name": "双触发测试",
            "task_type": "workflow",
            "source": "workflow",
            "schedule_type": "daily",
            "schedule_value": "08:30",
            "params": definition(mixed=mixed)["params"],
            **overrides,
        }
        response = self.client.post("/api/automations", json=body)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def run_task(self, task, trigger, *, count=1, watch_node_id=None):
        def execute(node, *args):
            # A nonselected source must never execute, even if it would fail.
            expected = (
                "w"
                if trigger == "watch"
                or not has_data_branch(task["definition"]["params"]["workflow"])
                else "d"
            )
            self.assertEqual(node["id"], expected)
            return {
                "ok": True,
                "data": {
                    "count": count,
                    "source": node["id"],
                    "actions": [{"name": "事件材料"}],
                },
            }

        with (
            patch("app.workflow_sentinels.execute_script", side_effect=execute),
            patch(
                "app.workflow.nodes.data_factor.collect_outcomes", return_value=[]
            ) as factors,
            patch(
                "app.workflow.nodes.data_api.collect_outcomes", return_value=[]
            ) as apis,
            patch(
                "app.workflow.harness.render_workflow_report",
                return_value=("# 报告\n这是根据本次材料生成的报告。", None, {}, [], []),
            ) as writer,
            patch(
                "app.automation_runner.resolve_automation_backend", return_value="flash"
            ),
            patch("app.automation_runner.charge_automation_run"),
            patch("app.automation_runner._notify_run_result"),
        ):
            result = asyncio.run(
                run_automation_task_async(
                    task["id"], trigger, watch_node_id=watch_node_id
                )
            )
        with get_conn() as conn:
            row = conn.execute(
                "SELECT sentinel_results FROM automation_run WHERE id = ?",
                (result["run_id"],),
            ).fetchone()
        return result, json.loads(row["sentinel_results"]), factors, apis, writer

    def test_schedule_run_reaches_writer_and_persists_activation(self):
        task = self.create()
        result, stored, factors, apis, writer = self.run_task(task, "schedule")
        self.assertEqual(result["status"], "partial", result)
        summary = stored[0]["activation"]
        self.assertEqual(summary["trigger"], "schedule")
        self.assertEqual(set(summary["eligible"]), {"d", "g"})
        self.assertEqual(summary["skipped"], ["w"])
        self.assertEqual(len(factors.call_args.args[0]), 1)
        self.assertEqual(len(apis.call_args.args[0]), 1)
        self.assertIn('"source": "d"', api_material(writer))
        self.assertNotIn("监控命中", api_material(writer))
        # 每个节点每次 run 至少一条结构化结果；材料节点被打桩成空结果 → failed。
        by_node = {item["node_id"]: item for item in result["node_results"]}
        self.assertEqual(set(by_node), {"w", "p", "o", "d", "g", "f", "a"})
        self.assertEqual(by_node["w"]["status"], "skipped")
        self.assertEqual(by_node["d"]["stage"], "sentinel")
        self.assertEqual(by_node["g"]["status"], "ok")
        self.assertEqual(by_node["f"]["status"], "failed")
        self.assertEqual(by_node["p"]["stage"], "harness")
        self.assertEqual(by_node["o"]["status"], "ok")
        manifest = json.loads(Path(result["manifest_path"]).read_text())
        self.assertEqual(manifest["node_results"], result["node_results"])
        trace_files = list((Path(self.tmp.name) / "artifacts").rglob("*.jsonl"))
        events = [
            json.loads(line)
            for path in trace_files
            for line in path.read_text().splitlines()
        ]
        self.assertTrue(
            any(
                e.get("kind") == "workflow_activation"
                and e.get("eligible") == ["d", "g"]
                for e in events
            )
        )

    def test_watch_run_has_only_event_material_and_empty_collectors(self):
        task = self.create()
        result, stored, factors, apis, writer = self.run_task(
            task, "watch", watch_node_id="w"
        )
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(stored[0]["activation"]["eligible"], ["w"])
        # watch 触发：材料节点整类未激活，收集器根本不被调用。
        factors.assert_not_called()
        apis.assert_not_called()
        material = api_material(writer)
        self.assertIn('"source": "w"', material)
        self.assertIn("监控命中", material)
        self.assertNotIn('"source": "d"', material)
        by_node = {item["node_id"]: item for item in result["node_results"]}
        for node_id in ("a", "f"):
            self.assertEqual(by_node[node_id]["status"], "skipped")
            self.assertEqual(by_node[node_id]["stage"], "material")
            self.assertEqual(by_node[node_id]["reason"], "未激活（触发源不匹配）")
        self.assertEqual(by_node["d"]["status"], "skipped")
        self.assertEqual(by_node["w"]["status"], "ok")
        self.assertTrue(by_node["w"]["hit"])

    def test_watch_recheck_miss_does_not_render_or_collect(self):
        result, stored, factors, apis, writer = self.run_task(
            self.create(), "watch", count=0, watch_node_id="w"
        )
        self.assertEqual(result["status"], "no_hit", result)
        self.assertEqual(stored[0]["activation"]["eligible"], ["w"])
        for mock in (factors, apis, writer):
            mock.assert_not_called()
        # 未命中：后续阶段的节点补 skipped，说明 run 停在哨兵阶段。
        by_node = {item["node_id"]: item for item in result["node_results"]}
        self.assertEqual(set(by_node), {"w", "p", "o", "d", "g", "f", "a"})
        self.assertFalse(by_node["w"]["hit"])
        for node_id in ("p", "o", "f", "a"):
            self.assertEqual(by_node[node_id]["status"], "skipped")
            self.assertEqual(by_node[node_id]["stage"], "unreached")
            self.assertIn("no_hit", by_node[node_id]["reason"])

    def test_pure_watch_schedule_run_still_no_hit(self):
        result, stored, _, _, writer = self.run_task(
            self.create(mixed=False), "schedule", count=0
        )
        self.assertEqual(result["status"], "no_hit", result)
        self.assertFalse(stored[0].get("skipped", False))
        writer.assert_not_called()

    def test_manual_none_create_due_filter_and_watch_poll(self):
        task = self.create(plan_type="manual", schedule_type="none", schedule_value="")
        self.assertEqual(task["plan_type"], "manual")
        self.assertEqual(task["schedule_type"], "none")
        self.assertEqual(task["schedule_value"], "")
        with get_conn() as conn:
            stored = dict(
                conn.execute(
                    "SELECT * FROM automation_task WHERE id = ?", (task["id"],)
                ).fetchone()
            )
        self.assertEqual(stored["schedule_type"], "interval")
        self.assertIsNone(next_run_for(stored, None))
        self.assertIsNone(next_run_for(task, None))
        self.assertNotIn(task["id"], [r["id"] for r in collect_due_tasks()])
        self.assertIn(task["id"], [r["id"] for r in _watch_tasks()])
        with (
            patch(
                "app.workflow_sentinels.execute_script",
                return_value={"ok": True, "data": {"count": 1}},
            ) as execute,
            patch(
                "app.automation_runner.run_automation_task_async",
                new_callable=AsyncMock,
                return_value={"status": "completed"},
            ) as run,
        ):
            asyncio.run(poll_watches())
        self.assertEqual([c.args[0]["id"] for c in execute.call_args_list], ["w"])
        run.assert_awaited_once_with(task["id"], "watch", watch_node_id="w")

    def test_manual_none_can_run_manually(self):
        task = self.create(plan_type="manual", schedule_type="none", schedule_value="")
        result, _, _, _, writer = self.run_task(task, "manual")
        self.assertEqual(result["status"], "partial", result)
        writer.assert_called_once()

    def test_mixed_graph_is_due_but_pure_watch_is_poll_only(self):
        mixed = self.create()
        pure = self.create(mixed=False)
        due = {
            r["id"]
            for r in collect_due_tasks(datetime(2026, 9, 17, 12, tzinfo=timezone.utc))
        }
        self.assertIn(mixed["id"], due)
        self.assertNotIn(pure["id"], due)

    def test_create_rejects_inconsistent_plan_schedule_and_empty_repeat(self):
        for plan, kind, value in (
            ("manual", "daily", "08:30"),
            ("repeat", "none", ""),
            ("once", "none", ""),
            ("repeat", "daily", ""),
        ):
            with self.subTest(plan=plan, kind=kind):
                response = self.client.post(
                    "/api/automations",
                    json={
                        "name": "invalid",
                        "task_type": "workflow",
                        "plan_type": plan,
                        "schedule_type": kind,
                        "schedule_value": value,
                    },
                )
                self.assertEqual(response.status_code, 422, response.text)

    def test_patch_validates_merged_pair_and_allows_round_trip(self):
        task = self.create()
        url = f"/api/automations/{task['id']}"
        for payload in (
            {"plan_type": "manual"},
            {"schedule_type": "none", "schedule_value": ""},
            {"schedule_value": ""},
        ):
            self.assertEqual(self.client.patch(url, json=payload).status_code, 422)
        response = self.client.patch(
            url,
            json={"plan_type": "manual", "schedule_type": "none", "schedule_value": ""},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["plan_type"], "manual")
        response = self.client.patch(url, json={"name": "仍然只监听"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["plan_type"], "manual")
        self.assertEqual(
            self.client.patch(url, json={"plan_type": "repeat"}).status_code, 422
        )
        response = self.client.patch(
            url,
            json={
                "plan_type": "repeat",
                "schedule_type": "daily",
                "schedule_value": "09:00",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["plan_type"], "repeat")

    def test_poll_uses_full_graph_with_single_node_eligible(self):
        task = self.create()
        with (
            patch(
                "app.workflow_signals.evaluate_sentinels", wraps=evaluate_sentinels
            ) as evaluate,
            patch(
                "app.workflow_sentinels.execute_script",
                return_value={"ok": True, "data": {"count": 1}},
            ),
        ):
            fired = _poll_task(task)
        self.assertEqual(len(fired), 1)
        self.assertEqual(evaluate.call_args.kwargs["eligible"], {"w"})
        self.assertEqual(
            len(evaluate.call_args.args[0]["params"]["workflow"]["nodes"]), 7
        )

    def test_poll_notify_only_renders_full_script_data(self):
        graph = definition()
        graph["params"]["workflow"]["nodes"][0]["data"]["action"] = "notify_only"
        task = self.create(
            params=graph["params"],
            plan_type="manual",
            schedule_type="none",
            schedule_value="",
        )
        with (
            patch(
                "app.workflow_sentinels.execute_script",
                return_value={
                    "ok": True,
                    "data": {"count": 1, "actions": [{"name": "甲", "rule": "止损"}]},
                },
            ),
            patch(
                "app.watch_messages.script_metadata",
                return_value={
                    "notify": {
                        "modes": ["direct"],
                        "template": "{count}只\n{actions}",
                        "actionLine": "{name}：{rule}",
                    }
                },
            ),
            patch("app.notify.send_notification", return_value={"ok": True}) as send,
            patch(
                "app.automation_runner.run_automation_task_async",
                new_callable=AsyncMock,
            ) as run,
        ):
            asyncio.run(poll_watches())
        self.assertEqual(
            send.call_args.args[2]["body"],
            append_notification_footer("1只\n甲：止损"),
        )
        run.assert_not_called()
        self.assertIn(task["id"], [r["id"] for r in _watch_tasks()])

    def test_pure_watch_schedule_preserves_off_hours_no_hit(self):
        graph = definition(mixed=False)
        graph["params"]["workflow"]["nodes"][0]["data"]["offHours"] = False
        task = self.create(params=graph["params"])
        with (
            patch(
                "app.workflow_sentinels.watch_session",
                return_value=(False, "非交易时段"),
            ),
            patch("app.workflow_sentinels.execute_script") as script,
            patch("app.workflow.harness.render_workflow_report") as writer,
            patch("app.notify.send_notification") as send,
        ):
            result = run_automation_task(task["id"], "schedule")
        self.assertEqual(result["status"], "no_hit", result)
        for mock in (script, writer, send):
            mock.assert_not_called()

    def test_manual_create_accepts_omitted_schedule_value(self):
        response = self.client.post(
            "/api/automations",
            json={
                "name": "manual",
                "task_type": "workflow",
                "plan_type": "manual",
                "schedule_type": "none",
                "params": definition()["params"],
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["schedule_type"], "none")
        self.assertEqual(response.json()["schedule_value"], "")


class ScheduleCompatibilityTests(unittest.TestCase):
    def test_manual_or_none_independently_disable_scheduling(self):
        for row in (
            {
                "plan_type": "manual",
                "schedule_type": "daily",
                "schedule_value": "08:30",
            },
            {
                "definition": json.dumps({"plan_type": "manual"}),
                "schedule_type": "interval",
                "schedule_value": "60s",
            },
            {"schedule_type": "none", "schedule_value": ""},
        ):
            with self.subTest(row=row):
                self.assertIsNone(next_run_for(row, "2026-09-16 00:00:00"))

    def test_repeat_default_invalid_legacy_and_once_behavior(self):
        now = datetime(2026, 9, 17, 12, tzinfo=timezone.utc)
        for plan in (None, "repeat", "invalid"):
            row = {
                "definition": {"plan_type": plan},
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "timezone": "Asia/Shanghai",
            }
            self.assertEqual(_plan_type(row), "repeat")
            self.assertIsNotNone(next_run_for(row, "2026-09-16 00:30:00", now))
        row["definition"]["plan_type"] = "once"
        self.assertIsNone(
            next_run_for(row, "2026-09-16 00:30:00", now, last_run_status="success")
        )

    def test_sync_wrapper_forwards_watch_node_id(self):
        with patch(
            "app.automation_runner._run_automation_task_unified", return_value={}
        ) as run:
            run_automation_task(1, "watch", watch_node_id="w")
        self.assertEqual(run.call_args.args[-1], "w")


class DirectTemplateTests(unittest.TestCase):
    def metadata(self, **notify):
        return patch(
            "app.watch_messages.script_metadata",
            return_value={"notify": {"modes": ["direct", "harness"], **notify}},
        )

    def test_paths_indices_and_action_lines(self):
        with self.metadata(
            template="{count}只/{coverage.verified}/{items[0].name}/{items.1.name}\n{actions}",
            actionLine="- {name}({code}) {rule}: {returnPct}%",
        ):
            result = format_direct_watch_message(
                "test",
                {
                    "count": 2,
                    "coverage": {"verified": 8},
                    "items": [{"name": "甲"}, {"name": "乙"}],
                    "actions": [
                        {"name": "甲", "code": "A", "rule": "止损", "returnPct": -6},
                        {"name": "乙", "code": "B", "rule": "止盈", "returnPct": 15},
                    ],
                },
            )
        self.assertEqual(result, "2只/8/甲/乙\n- 甲(A) 止损: -6%\n- 乙(B) 止盈: 15%")

    def test_custom_list_field_and_missing_values_warn(self):
        with (
            self.metadata(
                template="{missing}/{items[8].name}\n{actions}",
                listField="payload.rows",
                actionLine="{name}:{absent}",
            ),
            self.assertLogs("app.watch_messages", level="WARNING") as logs,
        ):
            result = format_direct_watch_message(
                "test", {"items": [], "payload": {"rows": [{"name": "甲"}]}}
            )
        self.assertEqual(result, "数据缺失/数据缺失\n甲:数据缺失")
        self.assertTrue(any("missing" in entry for entry in logs.output))
        self.assertTrue(any("items[8].name" in entry for entry in logs.output))
        self.assertTrue(any("absent" in entry for entry in logs.output))

    def test_empty_actions_and_literal_data_do_not_expand_expressions(self):
        with self.metadata(template="{name}:{actions}", actionLine="{name}"):
            self.assertEqual(
                format_direct_watch_message(
                    "test", {"name": "{evil.__class__}", "actions": []}
                ),
                "{evil.__class__}:",
            )

    def test_notify_direct_and_fallback_keep_delivery_contract(self):
        task = {
            "id": 1,
            "user_id": 1,
            "name": "任务",
            "definition": definition(),
            "notify_channel": "dingtalk",
        }
        node = task["definition"]["params"]["workflow"]["nodes"][0]
        verdict = {"reason": "命中", "detail": {}, "data": {"count": 2}}
        for metadata, expected in (
            ({"modes": ["direct"], "template": "{count}只触发"}, "2只触发"),
            ({"modes": ["direct"]}, "fallback"),
            ({"template": "{count}只触发"}, "fallback"),
            ({"modes": ["harness"], "template": "{count}只触发"}, "fallback"),
        ):
            with (
                self.subTest(metadata=metadata),
                patch(
                    "app.watch_messages.script_metadata",
                    return_value={"notify": metadata},
                ),
                patch(
                    "app.workflow_signals.format_watch_message", return_value="fallback"
                ) as fallback,
                patch(
                    "app.notify.send_notification", return_value={"ok": True}
                ) as send,
            ):
                _notify_watch(task, node, 9, verdict)
                self.assertEqual(
                    send.call_args.args[2]["body"],
                    append_notification_footer(expected),
                )
                self.assertEqual(
                    send.call_args.kwargs["idempotency_key"], "watch-9-dingtalk"
                )
                self.assertEqual(fallback.call_count, int(expected == "fallback"))

    def test_metadata_is_loaded_from_both_library_layouts(self):
        with tempfile.TemporaryDirectory() as directory:
            for main in ("main.py", "test.py"):
                with self.subTest(main=main):
                    script = Path(directory) / main
                    path = (
                        script.with_name("metadata.json")
                        if main == "main.py"
                        else script.with_suffix(".json")
                    )
                    path.write_text(
                        json.dumps(
                            {"notify": {"modes": ["direct"], "template": "数量{count}"}}
                        )
                    )
                    with patch(
                        "app.workflow_sentinels.resolve_library_script",
                        return_value=script,
                    ):
                        self.assertEqual(
                            format_direct_watch_message("test", {"count": 3}), "数量3"
                        )
