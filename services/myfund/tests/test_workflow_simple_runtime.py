"""Real local-DB API/runner/watch acceptance; external I/O is deterministic.

tech_snapshot runs as a real child process against a loopback fixture server.
Only the report model, billing and notification transport are mocked.
"""

import asyncio
import copy
import hashlib
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.auth import get_current_user
from app.automation import router
from app.automation_runner import collect_due_tasks, run_automation_task_async
from app.db import get_conn, init_db
from app.workflow.activation import workflow_activation
from app.workflow.lowering import lower_graph
from app.workflow.plan import compile_workflow
from app.workflow.schedule import iter_runner_stages
from app.workflow_runner import parse_workflow
from app.workflow_sentinels import execute_script, workflow_graph
from app.workflow_signals import _watch_tasks, list_signals, poll_watches
from tests.test_tech_snapshot import BASIC, FIXED, QUOTE
from tests.test_workflow_lowering import definition


class SimpleRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (
            config.DB_ENGINE == "mysql"
            and config.MYFUND_DB_HOST in {"127.0.0.1", "localhost"}
            and config.MYFUND_DB_NAME == "myfund_test_local"
            and os.environ.get("MYFUND_TEST_RESET") == "1"
        ):
            raise AssertionError(
                "Use run_tests.sh against local myfund_test_local only"
            )
        cls.tmp = tempfile.TemporaryDirectory(prefix="myfund-simple-runtime-")
        cls.addClassCleanup(cls.tmp.cleanup)
        for key, value in (
            ("ARTIFACTS_ROOT", Path(cls.tmp.name) / "artifacts"),
            ("OBSERVABILITY_DIR", Path(cls.tmp.name) / "obs"),
        ):
            cls.enterClassContext(patch.object(config, key, value))
        cls.enterClassContext(
            patch.dict(os.environ, {"MYFUND_TASKS_ROOT": cls.tmp.name})
        )
        init_db()
        with get_conn() as conn:
            cls.user_id = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES ('simple_runtime', 'unused')"
            ).lastrowid
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_user] = lambda: {"id": cls.user_id}
        cls.client = TestClient(app)
        cls.addClassCleanup(cls.client.close)

    def setUp(self):
        with get_conn() as conn:
            conn.execute("UPDATE automation_task SET enabled = 0")
        self.addCleanup(self.disable_tasks)
        self.last = 112
        self.http_calls = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urlsplit(self.path)
                owner.http_calls.append((parsed.path, parse_qs(parsed.query)))
                payload = (
                    {"items": FIXED}
                    if parsed.path.endswith("/quote/daily")
                    else {"items": [BASIC]}
                    if parsed.path.endswith("/daily-basic")
                    else {"items": [{**QUOTE, "last": owner.last}]}
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def close_server():
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()

        self.addCleanup(close_server)
        base = f"http://127.0.0.1:{server.server_port}"
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "MYFUND_FIN_DATA_BASE": base,
                    "FIN_DATA_BASE_URL": base,
                },
            )
        )
        self.scripts = self.enterContext(
            patch(
                "app.workflow_sentinels.execute_script",
                wraps=execute_script,
            )
        )
        self.writer = self.enterContext(
            patch(
                "app.workflow.harness.render_workflow_report",
                side_effect=self.render,
            )
        )
        self.send = self.enterContext(
            patch(
                "app.notify.send_notification",
                return_value={"ok": True},
            )
        )
        self.enterContext(
            patch(
                "app.workflow_notifications.summarize_notification",
                return_value="固定行情验证已完成。",
            )
        )
        self.enterContext(
            patch(
                "app.automation_runner.resolve_automation_backend", return_value="flash"
            )
        )
        self.enterContext(patch("app.automation_runner.charge_automation_run"))
        self.enterContext(patch("app.automation_runner._notify_run_result"))
        self.enterContext(patch("app.points.get_balance", return_value=1000))
        self.enterContext(patch("app.points.ensure_points_for_run"))

    @staticmethod
    def disable_tasks():
        with get_conn() as conn:
            conn.execute("UPDATE automation_task SET enabled = 0")

    @staticmethod
    def render(*args, **kwargs):
        materials = "\n".join(text for _, text, _ in kwargs["materials"])
        return (f"# 测试报告\n行情材料：\n{materials}\n验证已完成。", None, {}, [], [])

    def create(self, *, op="gt", value=0, value2=None, limit=2, cooldown=90):
        draft = definition()
        graph = draft["params"]["workflow"]
        graph["nodes"][1]["data"] = {"field": "last", "op": op, "value": value}
        if value2 is not None:
            graph["nodes"][1]["data"]["value2"] = value2
        graph["nodes"][2]["data"].update(dailyLimit=limit, cooldownSec=cooldown)
        graph["nodes"].append(
            {"id": "notify", "type": "notify", "data": {"channel": "dingtalk"}}
        )
        graph["edges"].append({"id": "en", "source": "output", "target": "notify"})
        response = self.client.post(
            "/api/automations",
            json={
                "name": "Round 1 isolated acceptance",
                "task_type": "workflow",
                "source": "workflow",
                "plan_type": "repeat",
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "params": draft["params"],
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def stored(self, task):
        with get_conn() as conn:
            return json.loads(
                conn.execute(
                    "SELECT definition FROM automation_task WHERE id = ?",
                    (task["id"],),
                ).fetchone()["definition"]
            )

    def run_task(self, task, trigger="manual", watch_node_id=None):
        return asyncio.run(
            run_automation_task_async(task["id"], trigger, watch_node_id=watch_node_id)
        )

    def poll(self, now):
        # Patch only the signals module's clock, never the global time module.
        with patch("app.workflow_signals.time") as clock:
            clock.time.return_value = now
            asyncio.run(poll_watches())

    def signals(self, task):
        return list_signals(task["id"], 100, 0)["signals"]

    def assert_run(self, result, eligible, skipped):
        self.assertEqual(result["status"], "completed", result)
        manifest = json.loads(Path(result["manifest_path"]).read_text())
        self.assertEqual(manifest["node_results"], result["node_results"])
        nodes = {n["node_id"]: n for n in result["node_results"]}
        self.assertEqual(nodes[eligible]["status"], "ok")
        self.assertEqual(nodes[skipped]["status"], "skipped")
        for node_id in ("prompt", "output", "notify"):
            self.assertEqual(nodes[node_id]["status"], "ok")
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM automation_run WHERE id = ?", (result["run_id"],)
            ).fetchone()
        activation = json.loads(row["sentinel_results"])[0]["activation"]
        self.assertEqual(activation["eligible"], [eligible])
        self.assertEqual(row["status"], "success")
        content = (
            config.ARTIFACTS_ROOT / str(self.user_id) / "artifacts" / row["output_path"]
        ).read_text()
        self.assertIn('"last": 112', content)
        self.assertIn('"ma5": 111.8', content)
        return row

    def test_a_save_read_preserves_display_nodes_and_invalid_save_is_422(self):
        task = self.create()
        original = copy.deepcopy(self.stored(task))
        response = self.client.get(f"/api/automations/{task['id']}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["definition"], original)
        self.assertEqual(
            [n["type"] for n in original["params"]["workflow"]["nodes"]],
            ["product", "indicator", "trigger", "prompt", "output", "notify"],
        )
        runtime = workflow_graph(original)
        self.assertEqual(
            [n["type"] for n in runtime["nodes"]],
            ["data_script", "watch", "prompt", "output", "notify"],
        )
        self.assertIs(lower_graph(runtime), runtime)
        self.assertEqual(workflow_graph(json.dumps(original)), runtime)
        self.assertEqual(self.stored(task), original)
        invalid = copy.deepcopy(original["params"])
        invalid["workflow"]["nodes"][1]["data"]["field"] = "unknown"
        response = self.client.patch(
            f"/api/automations/{task['id']}", json={"params": invalid}
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.stored(task), original)

    def test_b_manual_real_script_material_report_and_mock_notification(self):
        task = self.create()
        original = self.stored(task)
        result = self.run_task(task)
        self.assert_run(result, "product", "trigger")
        self.assertEqual(
            [c.args[0]["id"] for c in self.scripts.call_args_list], ["product"]
        )
        self.assertIn(
            ("/api/v1/realtime/quotes", {"symbols": ["sh600519"]}), self.http_calls
        )
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[1], "workflow_notify")
        self.assertEqual(self.send.call_args.kwargs["task_notify_channel"], "dingtalk")
        self.assertEqual(self.stored(task), original)

    def test_c_watch_real_runner_interval_cooldown_quota_and_miss(self):
        task = self.create()
        original = self.stored(task)
        self.assertIn(task["id"], [t["id"] for t in _watch_tasks()])
        now = datetime(2026, 9, 18, 4, tzinfo=timezone.utc).timestamp()
        self.poll(now)
        signals = self.signals(task)
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0]["node_id"], "trigger")
        self.assertEqual(signals[0]["action"], "trigger_run")
        row = self.assert_run(json.loads(signals[0]["result"]), "trigger", "product")
        self.assertEqual(row["trigger"], "watch")
        self.assertEqual(
            [c.args[0]["id"] for c in self.scripts.call_args_list],
            ["trigger", "trigger"],
        )
        self.poll(now + 30)  # Poll interval blocks all evaluation.
        self.assertEqual(self.scripts.call_count, 2)
        self.poll(now + 60)  # Evaluates but cooldown blocks firing.
        self.assertEqual(self.scripts.call_count, 3)
        self.assertEqual(len(self.signals(task)), 1)
        self.poll(now + 120)
        self.assertEqual(len(self.signals(task)), 2)
        self.poll(now + 240)  # Cooldown elapsed; daily quota still blocks.
        self.assertEqual(len(self.signals(task)), 2)
        self.assertEqual(self.writer.call_count, 2)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.stored(task), original)
        # Editing a condition changes signal_key, but not the node's daily quota.
        params = copy.deepcopy(original["params"])
        params["workflow"]["nodes"][1]["data"]["value"] = 1
        response = self.client.patch(
            f"/api/automations/{task['id']}", json={"params": params}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.poll(now + 360)
        self.assertEqual(len(self.signals(task)), 2)
        self.disable_tasks()
        miss = self.create(value=1000)
        self.poll(now)
        self.assertEqual(self.signals(miss), [])
        with get_conn() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM automation_run WHERE task_id = ?",
                    (miss["id"],),
                ).fetchone()["n"],
                0,
            )
        result = self.run_task(miss, "watch", "trigger")
        self.assertEqual(result["status"], "no_hit")
        self.assertEqual(self.writer.call_count, 2)
        self.assertEqual(self.send.call_count, 2)

    def test_d_between_and_not_between_boundaries_through_poll_and_runner(self):
        now = datetime(2026, 9, 18, 4, tzinfo=timezone.utc).timestamp()
        for op in ("between", "not_between"):
            for last in (9, 10, 20, 21):
                with self.subTest(op=op, last=last):
                    self.disable_tasks()
                    self.last = last
                    task = self.create(op=op, value=10, value2=20, limit=0, cooldown=0)
                    before = self.send.call_count
                    self.poll(now)
                    hit = (10 <= last <= 20) == (op == "between")
                    signals = self.signals(task)
                    self.assertEqual(len(signals), int(hit))
                    self.assertEqual(self.send.call_count - before, int(hit))
                    if hit:
                        result = json.loads(signals[0]["result"])
                        self.assertEqual(result["status"], "completed", result)
                        self.assertEqual(signals[0]["node_id"], "trigger")
                    else:
                        with get_conn() as conn:
                            self.assertEqual(
                                conn.execute(
                                    "SELECT COUNT(*) AS n FROM automation_run WHERE task_id = ?",
                                    (task["id"],),
                                ).fetchone()["n"],
                                0,
                            )

    def test_e_historical_122_125_parse_plan_scheduler_unchanged(self):
        for task_id in (122, 125):
            with self.subTest(task_id=task_id):
                fixture = json.loads(
                    (
                        Path(__file__).parent
                        / f"fixtures/workflow/historical/task_{task_id}.json"
                    ).read_text()
                )
                draft = fixture["definition"]
                canonical = json.dumps(
                    draft, sort_keys=True, ensure_ascii=False, separators=(",", ":")
                )
                self.assertEqual(
                    hashlib.sha256(canonical.encode()).hexdigest(),
                    fixture["definition_sha256"],
                )
                raw = draft["params"]["workflow"]
                self.assertIs(workflow_graph(draft), raw)
                # Exact historical definition copied into the test DB, without API migration.
                task = self.create()
                with get_conn() as conn:
                    conn.execute(
                        "UPDATE automation_task SET definition = ? WHERE id = ?",
                        (json.dumps(draft), task["id"]),
                    )
                stored = self.stored(task)
                self.assertEqual(stored, draft)

                def observations(stored=stored):
                    plan = compile_workflow(stored)
                    return (
                        parse_workflow(stored),
                        plan,
                        tuple(iter_runner_stages(plan, trigger="schedule")),
                        workflow_activation(stored, "manual"),
                        workflow_activation(stored, "schedule"),
                        collect_due_tasks(
                            datetime(2026, 9, 19, 4, tzinfo=timezone.utc)
                        ),
                        _watch_tasks(),
                    )

                # Before the patch: lowering was an identity for these old graphs.
                with patch(
                    "app.workflow.lowering.lower_graph", side_effect=lambda graph: graph
                ):
                    before = observations()
                self.assertEqual(observations(), before)
                self.assertEqual(self.stored(task), draft)
                self.assertIn(task["id"], [t["id"] for t in before[-1]])
                self.assertIn(task["id"], [t["id"] for t in before[-2]])
