"""Sentinel contracts, real library subprocess, DB cooldown and API integration."""

import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.auth import get_current_user
from app.automation import router
from app.automation_runner import collect_due_tasks, run_automation_task
from app.db import get_conn, init_db
from app.tasksdk import FinDataClient, factor_catalog, factor_readings, screen_execute
from app.watch_hours import SHANGHAI
from app.workflow_runner import parse_workflow
from app.workflow_sentinels import (
    coerce_number_like,
    compare,
    evaluate_sentinels,
    script_library,
)
from app.workflow_signals import (
    claim_poll,
    claim_signal,
    list_signals,
    poll_watches,
    release_signal_claim,
    restore_poll_claim,
)


def graph(watch=True, gate=True):
    nodes = [
        {
            "id": "d",
            "type": "data_script",
            "data": {"scriptKey": "market_quote", "params": {"symbol": "600519.SH"}},
        },
        {"id": "p", "type": "prompt", "data": {"text": "分析行情并给出中文报告"}},
        {"id": "o", "type": "output", "data": {"format": "markdown"}},
    ]
    edges = [("p", "o")]
    if gate:
        nodes.insert(
            1,
            {
                "id": "g",
                "type": "gate",
                "data": {"field": "last", "op": "gt", "value": 100, "onMiss": "silent"},
            },
        )
        edges += [("d", "g"), ("g", "p")]
    else:
        edges += [("d", "p")]
    if watch:
        nodes.insert(
            0,
            {
                "id": "w",
                "type": "watch",
                "data": {
                    "scriptKey": "market_quote",
                    "params": {"symbol": "600519.SH"},
                    "intervalSec": 60,
                    "field": "last",
                    "op": "gt",
                    "value": 100,
                    "action": "trigger_run",
                    "offHours": True,  # Existing comparison tests run at any wall time.
                },
            },
        )
        edges += [("w", "d")]
    return {
        "version": 1,
        "mode": "workflow",
        "nodes": nodes,
        "edges": [
            {"id": f"e{i}", "source": src, "target": dst}
            for i, (src, dst) in enumerate(edges)
        ],
    }


def definition(**kwargs):
    return {"params": {"workflow": graph(**kwargs)}}


class SentinelTests(unittest.TestCase):
    def test_valid_graph_and_existing_return_contract(self):
        self.assertEqual(len(parse_workflow(definition())), 5)

    def test_shipped_watch_example(self):
        example = json.loads(
            (config.SERVICE_DIR / "docs/examples/watch-workflow.json").read_text()
        )
        parse_workflow(example)
        self.assertEqual(
            {node["type"] for node in example["params"]["workflow"]["nodes"]},
            {"watch", "data_script", "gate", "prompt", "output", "notify"},
        )

    def test_bad_config(self):
        for kind, data in [
            ("data_script", {"scriptKey": "../secret"}),
            ("data_script", {"code": "print(1)"}),
            ("data_script", {"params": []}),
            ("gate", {"onMiss": "notify"}),
            ("gate", {"op": "between"}),
            ("watch", {"intervalSec": 59}),
            ("watch", {"cooldownSec": -1}),
            ("watch", {"action": "exec"}),
            ("gate", {"field": "a..b"}),
        ]:
            with self.subTest(kind=kind, data=data):
                d = definition()
                next(n for n in d["params"]["workflow"]["nodes"] if n["type"] == kind)[
                    "data"
                ].update(data)
                with self.assertRaises(ValueError):
                    parse_workflow(d)

    def test_daily_limit_validation(self):
        for value in (0, 1, 100):
            with self.subTest(value=value):
                d = definition()
                d["params"]["workflow"]["nodes"][0]["data"]["dailyLimit"] = value
                parse_workflow(d)
        for value in (101, -1, "x", "1", 1.0, True, False, None, 10**400):
            with self.subTest(value=value):
                d = definition()
                d["params"]["workflow"]["nodes"][0]["data"]["dailyLimit"] = value
                with self.assertRaisesRegex(ValueError, "dailyLimit"):
                    parse_workflow(d)

    def test_cycle_and_bad_edges(self):
        d = definition()
        d["params"]["workflow"]["edges"].append(
            {"id": "bad", "source": "p", "target": "d"}
        )
        with self.assertRaisesRegex(ValueError, "工作流连线无效"):
            parse_workflow(d)
        d = definition()
        d["params"]["workflow"]["edges"].append(
            {"id": "bad", "source": "g", "target": "d"}
        )
        with self.assertRaisesRegex(ValueError, "工作流连线无效"):
            parse_workflow(d)

    def test_nearest_script_is_graph_ancestor(self):
        d = definition(watch=False)
        g = d["params"]["workflow"]
        g["nodes"].insert(
            1,
            {
                "id": "unrelated",
                "type": "data_script",
                "data": {"scriptKey": "other", "params": {}},
            },
        )
        g["edges"].append({"id": "other", "source": "unrelated", "target": "p"})
        with patch(
            "app.workflow_sentinels.execute_script",
            side_effect=lambda n, *a: {
                "ok": True,
                "data": {"last": 200 if n["id"] == "d" else 0},
            },
        ):
            self.assertTrue(evaluate_sentinels(d, 1)["hit"])

    def test_comparison_operators_and_missing(self):
        for op, value in [
            ("eq", 2),
            ("ne", 3),
            ("gt", 1),
            ("gte", 2),
            ("lt", 3),
            ("lte", 2),
            ("truthy", None),
        ]:
            self.assertEqual(
                compare({"a": {"b": 2}}, {"field": "a.b", "op": op, "value": value})[
                    :2
                ],
                (True, True),
            )
        self.assertTrue(
            compare({"x": ["a"]}, {"field": "x", "op": "contains", "value": "a"})[1]
        )
        self.assertEqual(
            compare({}, {"field": "missing", "op": "ne", "value": 1})[:2],
            (False, False),
        )

    def test_number_like_constants_and_normalized_reason(self):
        for value, normalized in [
            ("1%", "1"),
            ("1", "1"),
            (1, "1"),
            ("0.5", "0.5"),
            (" 1.5 ", "1.5"),
            ("1,234", "1234"),
            ("1％", "1"),
            (" +1,234.50％ ", "1234.5"),
            ("-.25%", "-0.25"),
            ("1e2", "100"),
        ]:
            for reading, hit in [(-0.41, True), (2000, False)]:
                with self.subTest(value=value, reading=reading):
                    spec = {"field": "change_percent", "op": "lt", "value": value}
                    self.assertEqual(
                        compare({"change_percent": reading}, spec),
                        (
                            True,
                            hit,
                            (
                                f"change_percent lt {normalized}："
                                f"{'命中' if hit else '未命中'}（读数 {reading}）"
                            ),
                        ),
                    )
                    self.assertEqual(spec["value"], value)

    def test_number_like_all_six_operators_hit_and_miss(self):
        for op, hit_value, miss_value in [
            ("gt", "-0.5%", "0%"),
            ("gte", "-0.41％", "0%"),
            ("lt", "1%", "-0.5%"),
            ("lte", "-0.41%", "-0.5%"),
            ("eq", "-0.41%", "1%"),
            ("ne", "1%", "-0.41%"),
        ]:
            for value, hit in [(hit_value, True), (miss_value, False)]:
                with self.subTest(op=op, value=value):
                    self.assertEqual(
                        compare({"x": -0.41}, {"field": "x", "op": op, "value": value})[
                            :2
                        ],
                        (True, hit),
                    )

    def test_invalid_numeric_constants_fail_for_all_six_operators(self):
        for value in [
            "abc",
            "%",
            "",
            " ",
            "％",
            "1%%",
            "NaN",
            "Infinity",
            "1e999",
            True,
            False,
            None,
            [],
            {},
            float("nan"),
            float("inf"),
        ]:
            for op in ["gt", "gte", "lt", "lte", "eq", "ne"]:
                with self.subTest(value=value, op=op):
                    self.assertEqual(
                        compare({"x": 1}, {"field": "x", "op": op, "value": value}),
                        (
                            False,
                            False,
                            f"字段 x 的期望值 {value!r} 不是有效数字，无法判定",
                        ),
                    )

    def test_number_like_preserves_integer_precision_and_percent_scale(self):
        for value in [9007199254740993, 10**400]:
            with self.subTest(value=value):
                self.assertEqual(coerce_number_like(value), value)
                self.assertEqual(coerce_number_like(str(value)), value)
                self.assertEqual(
                    compare(
                        {"x": value}, {"field": "x", "op": "eq", "value": str(value)}
                    )[:2],
                    (True, True),
                )
        self.assertEqual(coerce_number_like("1%"), 1)
        self.assertEqual(coerce_number_like(0.5), 0.5)
        self.assertEqual(coerce_number_like(" -0％ "), 0)

    def test_non_numeric_readings_and_non_numeric_operators_unchanged(self):
        for reading, op, value, expected in [
            ("涨幅 1%", "contains", "1%", (True, True)),
            ("涨幅 1%", "contains", "2%", (True, False)),
            ("1%", "eq", "1%", (True, True)),
            ("1%", "eq", "1", (True, False)),
            ("1%", "ne", "1%", (True, False)),
            ("1%", "ne", "1", (True, True)),
            ("1", "eq", 1, (True, False)),
            ("1", "ne", 1, (True, True)),
            ("1", "lt", 1, (False, False)),
            ("1", "contains", 1, (False, False)),
            ("10", "lt", "2", (True, True)),
            (True, "eq", "1%", (True, False)),
            (True, "eq", 1, (True, True)),
            (False, "ne", "0%", (True, True)),
            (1, "truthy", "abc", (True, True)),
            (0, "truthy", "abc", (True, False)),
            (1, "contains", "1%", (False, False)),
        ]:
            with self.subTest(reading=reading, op=op, value=value):
                result = compare(
                    {"x": reading}, {"field": "x", "op": op, "value": value}
                )
                self.assertEqual(result[:2], expected)
                if expected[0]:
                    self.assertTrue(result[2].startswith(f"x {op} {value!r}："))
                else:
                    self.assertEqual(result[2], "字段 x 类型不匹配，无法判定")

    def test_compare_field_does_not_accept_constant_number_like_formats(self):
        spec = {"field": "x", "op": "ne", "compareField": "y", "value": "abc"}
        for field in ["x", "y"]:
            for value in ["1%", "1％", "1,234", True]:
                with self.subTest(field=field, value=value):
                    result = compare({"x": 1, "y": 2, field: value}, spec)
                    self.assertEqual(result[:2], (False, False))
                    self.assertIn(f"{field} 不可转为有限数值", result[2])
        self.assertEqual(
            compare({"x": "1", "y": " 1.5 "}, spec),
            (True, True, "x ne y：命中（1 != 1.5）；compareField 优先，已忽略 value"),
        )

    def test_watch_and_gate_accept_percentage_constants(self):
        d = definition()
        for node in d["params"]["workflow"]["nodes"]:
            if node["type"] in {"watch", "gate"}:
                node["data"].update(field="change_percent", op="lt", value="1%")
        parse_workflow(d)
        with patch(
            "app.workflow_sentinels.execute_script",
            return_value={"ok": True, "data": {"change_percent": -0.41}},
        ):
            out = evaluate_sentinels(d, 1)
        self.assertTrue(out["hit"])
        for result in out["results"]:
            if result["nodeId"] in {"w", "g"}:
                self.assertTrue(result["ok"])
                self.assertTrue(result["hit"])
                self.assertEqual(
                    result["reason"], "change_percent lt 1：命中（读数 -0.41）"
                )

    def test_script_failure_degrades_without_gate(self):
        with patch(
            "app.workflow_sentinels.execute_script",
            return_value={"ok": False, "error": "timeout"},
        ):
            out = evaluate_sentinels(definition(watch=False, gate=False), 1)
        self.assertTrue(out["hit"])
        self.assertIn("脚本材料失败", out["materials"])
        self.assertFalse(out["results"][0]["ok"])

    def test_failed_script_cannot_satisfy_gate(self):
        with patch(
            "app.workflow_sentinels.execute_script",
            return_value={"ok": False, "error": "missing"},
        ):
            out = evaluate_sentinels(definition(watch=False), 1)
        self.assertFalse(out["hit"])
        self.assertFalse(out["results"][1]["ok"])

    def test_real_subprocess_sdk_env_and_params(self):
        from app.scripts_runner import run_script

        with tempfile.TemporaryDirectory(dir=config.SERVICE_DIR) as folder:
            path = Path(folder) / "main.py"
            path.write_text(
                'import argparse,json,os,tasksdk\np=argparse.ArgumentParser()\np.add_argument("--task-id")\np.add_argument("--params")\na=p.parse_args()\nprint(json.dumps({"ok":True,"data":{"params":json.loads(a.params),"id":a.task_id,"base":tasksdk.FinDataClient().base_url,"secret":os.getenv("JWT_SECRET"),"dotenv":os.getenv("MYFUND_DISABLE_DOTENV")}}))\n'
            )
            with patch.dict(
                os.environ,
                {
                    "MYFUND_FIN_DATA_BASE": "http://127.0.0.1:8000",
                    "JWT_SECRET": "must-not-inherit",
                },
            ):
                out = run_script(
                    path,
                    {
                        "task_id": 123,
                        "_workflow_params": {"x": "quoted '中文'"},
                        "_cancel_event": threading.Event(),
                        "retry": 0,
                    },
                )
            self.assertTrue(out["ok"], out)
            self.assertEqual(
                out["data"],
                {
                    "params": {"x": "quoted '中文'"},
                    "id": "123",
                    "base": "http://127.0.0.1:8000",
                    "secret": None,
                    "dotenv": "1",
                },
            )

    def test_timeout_missing_and_strict_stdout(self):
        from app.scripts_runner import run_script

        with tempfile.TemporaryDirectory(dir=config.SERVICE_DIR) as folder:
            path = Path(folder) / "main.py"
            path.write_text("import time\ntime.sleep(10)\n")
            args = {
                "task_id": 1,
                "_workflow_params": {},
                "_runtime_timeout_sec": 1,
                "_cancel_event": threading.Event(),
                "retry": 0,
            }
            before = time.monotonic()
            self.assertFalse(run_script(path, args)["ok"])
            self.assertLess(time.monotonic() - before, 4)
            path.write_text('print("log")\nprint(\'{"ok":true,"data":{}}\')\n')
            self.assertFalse(run_script(path, args)["ok"])
        d = definition(watch=False, gate=False)
        d["params"]["workflow"]["nodes"][0]["data"]["scriptKey"] = "not_present_123"
        self.assertIn("脚本缺失", evaluate_sentinels(d, 1)["materials"])

    def test_library_has_schema(self):
        row = next(
            row for row in script_library() if row["scriptKey"] == "market_quote"
        )
        self.assertIn("symbol", row["paramsSchema"]["required"])


class SignalIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user (id, username, password_hash) VALUES (1, ?, ?)",
                ("sentinel_test", "unused"),
            )
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_user] = lambda: {"id": 1}
        cls.client = TestClient(app)

    def setUp(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM signal_history")
            conn.execute("DELETE FROM signal_state")
            conn.execute("UPDATE automation_task SET enabled = 0")
        self.tmp = tempfile.TemporaryDirectory(dir=config.SERVICE_DIR)
        self.addCleanup(self.tmp.cleanup)
        for name, value in [
            ("ARTIFACTS_ROOT", Path(self.tmp.name)),
            ("OBSERVABILITY_DIR", Path(self.tmp.name) / "obs"),
        ]:
            p = patch.object(config, name, value)
            p.start()
            self.addCleanup(p.stop)
        balance = patch("app.points.get_balance", return_value=1000)
        balance.start()
        self.addCleanup(balance.stop)
        from app.tests import set_points_balance

        set_points_balance(1, 1_000_000)

    def create(self, **kwargs):
        response = self.client.post(
            "/api/automations",
            json={
                "name": "盯盘",
                "task_type": "workflow",
                "source": "workflow",
                "schedule_type": "interval",
                "schedule_value": "60s",
                "params": definition(**kwargs)["params"],
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_no_hit_persisted_and_no_writer_artifact_notification(self):
        task = self.create(watch=False)
        with (
            patch(
                "app.workflow_sentinels.execute_script",
                return_value={"ok": True, "data": {"last": 1}},
            ),
            patch("app.workflow.harness.render_workflow_report") as writer,
            patch("app.workflow_runner.write_artifact") as artifact,
            patch("app.automation_runner._notify_run_result") as notify,
            patch("app.notify.send_notification") as send,
        ):
            result = run_automation_task(task["id"], "manual")
        self.assertEqual(result["status"], "no_hit", result)
        for mock in [writer, artifact, notify, send]:
            mock.assert_not_called()
        run = self.client.get(
            "/api/automations/runs/lookup", params={"run_id": result["run_id"]}
        ).json()["run"]
        self.assertEqual(run["status"], "no_hit")
        self.assertIsNone(run["outcome_status"])
        with get_conn() as conn:
            stored = conn.execute(
                "SELECT status, outcome_status FROM automation_run WHERE id = ?",
                (result["run_id"],),
            ).fetchone()
        self.assertEqual(stored["status"], "no_hit")
        self.assertIsNone(stored["outcome_status"])
        self.assertFalse(run["publishable"])
        self.assertIsNone(run["output_path"])
        self.assertEqual(len(run["sentinel_results"]), 2)
        self.assertIn("durationMs", run["sentinel_results"][1])

    def test_hit_and_failure_material_reach_writer(self):
        for ok in [True, False]:
            task = self.create(watch=False, gate=False)
            with (
                patch(
                    "app.workflow_sentinels.execute_script",
                    return_value={"ok": ok, "data": {"last": 200}, "error": "超时"},
                ),
                patch(
                    "app.workflow.harness.render_workflow_report",
                    return_value=("# 行情\n数据需要继续观察。", None, {}, [], []),
                ) as writer,
                patch(
                    "app.automation_runner.resolve_automation_backend",
                    return_value="flash",
                ),
                patch("app.automation_runner.charge_automation_run"),
                patch("app.automation_runner._notify_run_result"),
            ):
                result = run_automation_task(task["id"], "manual")
            self.assertEqual(result["status"], "completed" if ok else "partial", result)
            if not ok:
                self.assertIn("材料缺失", result.get("warning") or "")
            # 脚本材料追加在最后一类材料（数据接口）正文之后送达 writer。
            materials = writer.call_args.kwargs["materials"]
            material = materials[-1][1]
            self.assertIn("脚本优先采纳材料：", material)
            self.assertIn("200" if ok else "脚本材料失败", material)

    def test_cooldown_interval_and_history(self):
        task = self.create()
        node = graph()["nodes"][0]
        self.assertTrue(claim_poll(task["id"], node, 1000))
        self.assertFalse(claim_poll(task["id"], node, 1030))
        self.assertTrue(claim_poll(task["id"], node, 1060))
        self.assertIsNotNone(claim_signal(task["id"], node, "hit", 1000))
        self.assertIsNone(claim_signal(task["id"], node, "duplicate", 1100))
        self.assertIsNotNone(claim_signal(task["id"], node, "hit again", 2800))
        response = self.client.get(
            f"/api/automations/{task['id']}/signals", params={"limit": 1, "offset": 1}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 2)
        self.assertEqual(response.json()["signals"][0]["reason"], "hit")
        self.assertEqual(response.json()["states"][0]["fire_count"], 2)

    def test_restore_poll_claim_allows_immediate_retry(self):
        task = self.create()
        node = graph()["nodes"][0]
        self.assertTrue(claim_poll(task["id"], node, 1000))
        self.assertFalse(claim_poll(task["id"], node, 1030))
        restore_poll_claim(task["id"], node, 1000)
        self.assertTrue(claim_poll(task["id"], node, 1030))

    def test_release_signal_claim_restores_previous_fire(self):
        task = self.create()
        node = graph()["nodes"][0]
        node["data"]["cooldownSec"] = 1800
        first = claim_signal(task["id"], node, "hit", 1000)
        second = claim_signal(task["id"], node, "hit again", 2800)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        release_signal_claim(task["id"], node, second)
        listed = list_signals(task["id"], 50, 0)
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["states"][0]["fire_count"], 1)
        self.assertEqual(listed["states"][0]["last_fired_at"], 1000)
        self.assertIsNone(claim_signal(task["id"], node, "too soon", 1100))
        self.assertIsNotNone(claim_signal(task["id"], node, "retry", 2800))

    def test_daily_limit_blocks_without_history_or_state_update(self):
        task = self.create()
        node = graph()["nodes"][0]
        node["data"].update(dailyLimit=2, cooldownSec=0)
        now = datetime(2026, 9, 17, 12, tzinfo=SHANGHAI).timestamp()
        for i in range(2):
            self.assertIsNotNone(claim_signal(task["id"], node, "hit", now + i))
        before = list_signals(task["id"], 50, 0)
        with self.assertLogs("app.workflow_signals", level="INFO") as logs:
            self.assertIsNone(claim_signal(task["id"], node, "limited", now + 2))
        self.assertEqual(list_signals(task["id"], 50, 0), before)
        self.assertEqual(before["total"], 2)
        self.assertIn(f"task_id={task['id']} node_id=w daily_count=2", logs.output[0])

    def test_daily_limit_resets_at_shanghai_midnight(self):
        task = self.create()
        node = graph()["nodes"][0]
        node["data"].update(dailyLimit=1, cooldownSec=0)
        midnight = datetime(2026, 9, 18, tzinfo=SHANGHAI).timestamp()
        self.assertIsNotNone(claim_signal(task["id"], node, "today", midnight - 2))
        self.assertIsNone(claim_signal(task["id"], node, "limited", midnight - 1))
        self.assertIsNotNone(claim_signal(task["id"], node, "tomorrow", midnight))
        self.assertIsNone(claim_signal(task["id"], node, "limited again", midnight + 1))
        self.assertEqual(list_signals(task["id"], 50, 0)["total"], 2)

    def test_daily_limit_counts_across_conditions_but_isolates_tasks_and_nodes(self):
        task, other_task = self.create(), self.create()
        node = graph()["nodes"][0]
        node["data"].update(dailyLimit=1, cooldownSec=0)
        now = datetime(2026, 9, 17, 12, tzinfo=SHANGHAI).timestamp()
        self.assertIsNotNone(claim_signal(task["id"], node, "hit", now))
        node["data"]["value"] = 200
        self.assertIsNone(claim_signal(task["id"], node, "edited condition", now + 1))
        self.assertIsNotNone(
            claim_signal(other_task["id"], node, "other task", now + 1)
        )
        node["id"] = "another-watch"
        self.assertIsNotNone(claim_signal(task["id"], node, "other watch", now + 1))
        self.assertEqual(list_signals(task["id"], 50, 0)["total"], 2)

    def test_missing_or_zero_daily_limit_is_unlimited_and_preserves_cooldown(self):
        for limit in (None, 0):
            with self.subTest(limit=limit):
                task = self.create()
                node = graph()["nodes"][0]
                node["data"]["cooldownSec"] = 60
                if limit is not None:
                    node["data"]["dailyLimit"] = limit
                now = datetime(2026, 9, 17, 12, tzinfo=SHANGHAI).timestamp()
                for i in range(101):
                    self.assertIsNotNone(
                        claim_signal(task["id"], node, "hit", now + i * 60)
                    )
                self.assertIsNone(
                    claim_signal(task["id"], node, "cooldown", now + 6001)
                )
                self.assertEqual(list_signals(task["id"], 1, 0)["total"], 101)

    def test_daily_limit_api_validation(self):
        task = self.create()
        for value in (0, 100, 101, -1, "x", True, 1.0, None):
            with self.subTest(value=value):
                d = definition()
                d["params"]["workflow"]["nodes"][0]["data"]["dailyLimit"] = value
                response = self.client.patch(f"/api/automations/{task['id']}", json=d)
                self.assertEqual(
                    response.status_code,
                    200 if type(value) is int and 0 <= value <= 100 else 422,
                    response.text,
                )

    def test_daily_limit_concurrent_claims(self):
        from concurrent.futures import ThreadPoolExecutor

        task = self.create()
        node = graph()["nodes"][0]
        node["data"].update(dailyLimit=2, cooldownSec=0)
        now = datetime(2026, 9, 17, 12, tzinfo=SHANGHAI).timestamp()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(lambda _: claim_signal(task["id"], node, "hit", now), range(4))
            )
        self.assertEqual(sum(x is not None for x in results), 2)
        self.assertEqual(list_signals(task["id"], 50, 0)["total"], 2)

    def test_daily_limit_poll_is_silent(self):
        task = self.create()
        d = definition()
        node = d["params"]["workflow"]["nodes"][0]
        node["data"].update(dailyLimit=1, cooldownSec=0, action="notify_only")
        response = self.client.patch(f"/api/automations/{task['id']}", json=d)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNotNone(claim_signal(task["id"], node, "already fired"))
        with (
            patch(
                "app.workflow_sentinels.execute_script",
                return_value={"ok": True, "data": {"last": 200}},
            ),
            patch("app.notify.send_notification") as notify,
            patch(
                "app.automation_runner.run_automation_task_async",
                new_callable=AsyncMock,
            ) as run,
        ):
            asyncio.run(poll_watches())
        notify.assert_not_called()
        run.assert_not_called()
        self.assertEqual(list_signals(task["id"], 50, 0)["total"], 1)

    def test_script_params_user_id_is_forced_to_task_owner(self):
        """节点 params 里手填的 user_id 不能越权：服务端一律覆盖为任务归属人。"""
        from app.workflow_sentinels import scoped_script_params

        self.assertEqual(
            scoped_script_params({"user_id": 7, "x": 1}, 1), {"user_id": 1, "x": 1}
        )
        self.assertEqual(scoped_script_params({"user_id": 7}, None), {})
        self.assertEqual(scoped_script_params("bad", 3), {"user_id": 3})

        task = self.create(watch=False, gate=False)
        seen = []

        def fake_run_script(path, args):
            seen.append(args["_workflow_params"])
            return {"ok": True, "data": {"last": 200}}

        d = definition(watch=False, gate=False)
        d["params"]["workflow"]["nodes"][0]["data"]["params"] = {
            "symbol": "600519.SH",
            "user_id": 7,
        }
        with patch("app.scripts_runner.run_script", side_effect=fake_run_script):
            # 显式归属（运行/测试接口都会传）
            evaluate_sentinels(d, task["id"], user_id=1)
            # 未显式传归属时按 task_id 查库
            evaluate_sentinels(d, task["id"])
            # 任务不存在：不给 user_id，脚本拿不到任何人的自选
            evaluate_sentinels(d, 9999999)
        self.assertEqual(
            seen,
            [
                {"symbol": "600519.SH", "user_id": 1},
                {"symbol": "600519.SH", "user_id": 1},
                {"symbol": "600519.SH"},
            ],
        )

    def test_watch_test_endpoint_cannot_smuggle_user_id(self):
        task = self.create(watch=False, gate=False)
        with get_conn() as conn:
            raw = conn.execute(
                "SELECT definition FROM automation_task WHERE id = ?", (task["id"],)
            ).fetchone()["definition"]
            stored = json.loads(raw)
            stored["params"]["workflow"]["nodes"][0]["data"]["params"]["user_id"] = 7
            conn.execute(
                "UPDATE automation_task SET definition = ? WHERE id = ?",
                (json.dumps(stored), task["id"]),
            )
        seen = []

        def fake_run_script(path, args):
            seen.append(args["_workflow_params"])
            return {"ok": True, "data": {"last": 200}}

        with patch("app.scripts_runner.run_script", side_effect=fake_run_script):
            resp = self.client.post(f"/api/automations/{task['id']}/watch/test")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(seen, [{"symbol": "600519.SH", "user_id": 1}])

    def test_concurrent_claim_has_one_winner(self):
        from concurrent.futures import ThreadPoolExecutor

        task = self.create()
        node = graph()["nodes"][0]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    lambda _: claim_signal(task["id"], node, "hit", 1000), range(4)
                )
            )
        self.assertEqual(sum(x is not None for x in results), 1)

    def test_test_endpoint_is_read_only_and_owner_scoped(self):
        task = self.create()
        with (
            patch(
                "app.workflow_sentinels.execute_script",
                return_value={"ok": True, "data": {"last": 200}},
            ),
            patch("app.workflow.harness.render_workflow_report") as writer,
        ):
            resp = self.client.post(f"/api/automations/{task['id']}/watch/test")
        self.assertTrue(resp.json()["hit"], resp.text)
        self.assertEqual(len(resp.json()["results"]), 3)
        writer.assert_not_called()
        self.assertEqual(list_signals(task["id"], 50, 0)["states"], [])
        self.assertEqual(
            self.client.get(
                "/api/automations/runs", params={"task_id": task["id"]}
            ).json()["total"],
            0,
        )
        self.assertEqual(
            self.client.get("/api/automations/9999999/signals").status_code, 404
        )
        self.assertEqual(
            self.client.post("/api/automations/9999999/watch/test").status_code, 404
        )
        self.assertEqual(
            self.client.get("/api/automations/script-library").status_code, 200
        )

    def test_save_and_enable_validate(self):
        task = self.create()
        d = definition()
        d["params"]["workflow"]["nodes"][0]["data"]["intervalSec"] = 30
        self.assertEqual(
            self.client.patch(f"/api/automations/{task['id']}", json=d).status_code, 422
        )
        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_task SET definition = ? WHERE id = ?",
                (json.dumps(d), task["id"]),
            )
        self.assertEqual(
            self.client.patch(
                f"/api/automations/{task['id']}", json={"enabled": True}
            ).status_code,
            422,
        )

    def test_watch_scheduler_trigger_and_dedup(self):
        task = self.create()
        self.assertNotIn(task["id"], [r["id"] for r in collect_due_tasks()])
        with (
            patch(
                "app.workflow_sentinels.execute_script",
                return_value={"ok": True, "data": {"last": 200}},
            ),
            patch(
                "app.automation_runner.run_automation_task_async",
                new_callable=AsyncMock,
                return_value={"status": "completed"},
            ) as run,
        ):
            asyncio.run(poll_watches())
            with get_conn() as conn:
                conn.execute(
                    "UPDATE signal_state SET last_checked_at = NULL WHERE task_id = ?",
                    (task["id"],),
                )
            asyncio.run(poll_watches())
        run.assert_awaited_once_with(task["id"], "watch", watch_node_id="w")
        self.assertEqual(list_signals(task["id"], 50, 0)["total"], 1)

    def test_watch_miss_is_silent_without_history(self):
        task = self.create()
        with (
            patch(
                "app.workflow_sentinels.execute_script",
                return_value={"ok": True, "data": {"last": 1}},
            ),
            patch("app.notify.send_notification") as notify,
            patch(
                "app.automation_runner.run_automation_task_async",
                new_callable=AsyncMock,
            ) as run,
        ):
            asyncio.run(poll_watches())
        notify.assert_not_called()
        run.assert_not_called()
        self.assertEqual(list_signals(task["id"], 50, 0)["total"], 0)

    def test_scheduler_tick_preserves_schedule_and_watch_triggers(self):
        from app.scheduler import _tick, join_scheduler_dispatches

        task = self.create()
        with (
            patch(
                "app.workflow_sentinels.execute_script",
                return_value={"ok": True, "data": {"last": 200}},
            ),
            patch(
                "app.automation_runner.collect_due_tasks",
                return_value=[{"id": 9999, "user_id": 1}],
            ),
            patch("app.build_service.expire_stale_builds"),
            patch("app.scheduler.breaker_is_open", return_value=False),
            patch(
                "app.automation_runner.run_automation_task_async",
                new_callable=AsyncMock,
                return_value={"status": "success"},
            ) as run,
        ):
            async def _run() -> None:
                await _tick()
                await join_scheduler_dispatches()

            asyncio.run(_run())
        self.assertEqual(
            {tuple(call.args) for call in run.await_args_list},
            {(9999, "schedule"), (task["id"], "watch")},
        )

    def test_watch_notify_only(self):
        task = self.create()
        d = definition()
        d["params"]["workflow"]["nodes"][0]["data"]["action"] = "notify_only"
        self.assertEqual(
            self.client.patch(
                f"/api/automations/{task['id']}", json={"params": d["params"]}
            ).status_code,
            200,
        )
        with (
            patch(
                "app.workflow_sentinels.execute_script",
                return_value={"ok": True, "data": {"last": 200}},
            ),
            patch("app.notify.send_notification", return_value={"ok": True}) as notify,
            patch(
                "app.automation_runner.run_automation_task_async",
                new_callable=AsyncMock,
            ) as run,
        ):
            asyncio.run(poll_watches())
        notify.assert_called_once()
        self.assertIn("命中", notify.call_args.args[2]["body"])
        run.assert_not_called()


class FactorSDKTests(unittest.TestCase):
    def test_catalog_shared_and_readings_same_builder(self):
        self.assertTrue(factor_catalog("PEG5Y"))
        fake = FinDataClient("http://127.0.0.1:8000")
        result = {
            "insights": [
                {"factor_key": "pegh5", "current": 0.5, "pct_rank_market": 0.8}
            ]
        }
        with patch(
            "app.factor_insight.build_factor_insight",
            new_callable=AsyncMock,
            return_value=result,
        ) as build:
            self.assertEqual(
                factor_readings("600519.SH", ["pegh5"], client=fake), result
            )
        self.assertEqual(build.call_args.args, ("600519.SH", ["pegh5"]))
        with patch.object(fake, "get", return_value={"items": []}) as get:
            asyncio.run(
                build.call_args.kwargs["fetcher"](
                    "/api/v1/factors/test", {"ts_code": "600519.SH"}
                )
            )
        get.assert_called_once()

    def test_real_builder_preserves_peg5y_and_roe_percentiles(self):
        fake = FinDataClient("http://127.0.0.1:8000")

        def get(path, params, **kwargs):
            self.assertEqual(path, "/api/v1/findata/factor/value")
            return {
                "source": "TS",
                "as_of": "20260904",
                "count": 5000,
                "items": [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "20260904",
                        "factor_name": params["factor_name"],
                        "factor_value": 0.5,
                        "pct_rank": 0.8,
                    }
                ],
            }

        with patch.object(fake, "get", side_effect=get):
            result = factor_readings(
                "600519.SH", ["pegh5", "roe"], trade_date="20260904", client=fake
            )
        self.assertEqual(
            [x["factor_key"] for x in result["insights"]], ["pegh5", "roe_ttm"]
        )
        self.assertEqual([x["pct_rank_market"] for x in result["insights"]], [0.8, 0.8])
        self.assertEqual(result["gaps"], [])

    def test_screen_compiles_and_posts_literal_base(self):
        response = httpx.Response(200, json={"results": [], "coverage": {"matched": 0}})
        conditions = [
            {
                "field_id": "roe",
                "op": "gt",
                "value": 10,
                "window": "latest_quarter",
                "unit": "percent",
                "missing": "drop",
            }
        ]
        with patch("httpx.post", return_value=response) as post:
            out = screen_execute(
                conditions, client=FinDataClient("http://127.0.0.1:8000")
            )
        self.assertEqual(out["coverage"]["matched"], 0)
        self.assertEqual(
            post.call_args.args[0], "http://127.0.0.1:8000/api/v1/screen/execute"
        )
        self.assertEqual(
            post.call_args.kwargs["json"]["predicates"][0]["field_id"], "roe"
        )

    def test_sdk_post_rejects_other_endpoints(self):
        from app.tasksdk import DataError

        with self.assertRaises(DataError):
            FinDataClient("http://127.0.0.1:8000").post("/api/delete", {})
