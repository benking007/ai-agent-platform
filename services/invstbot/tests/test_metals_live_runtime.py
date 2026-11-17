"""Opt-in live fin-data / real runner acceptance on the isolated local test DB.

Run MYFUND_METALS_LIVE=1 ./run_tests.sh tests/test_metals_live_runtime.py.
Only report generation, billing and external transport are replaced; outbox is real.
"""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app import config, notify
from app.auth import get_current_user
from app.automation import router
from app.automation_runner import run_automation_task_async
from app.db import get_conn, init_db
from app.workflow_signals import _poll_task
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.test_workflow_lowering import definition


@unittest.skipUnless(os.getenv("MYFUND_METALS_LIVE") == "1", "opt-in live fin-data")
class MetalsLiveRuntimeTests(unittest.TestCase):
    def test_live_miss_and_hit_with_real_outbox_and_cleanup(self):
        self.assertEqual(config.DB_ENGINE, "mysql")
        self.assertEqual(config.MYFUND_DB_NAME, "myfund_test_local")
        self.assertIn(config.MYFUND_DB_HOST, {"127.0.0.1", "localhost"})
        init_db()
        evidence = Path("/tmp/myfund-metals-evidence")
        evidence.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="myfund-metals-live-") as tmp:
            self.enterContext(
                patch.object(config, "ARTIFACTS_ROOT", Path(tmp) / "artifacts")
            )
            self.enterContext(
                patch.object(config, "OBSERVABILITY_DIR", Path(tmp) / "obs")
            )
            self.enterContext(
                patch.dict(
                    os.environ,
                    {
                        "MYFUND_TASKS_ROOT": tmp,
                        "MYFUND_FIN_DATA_BASE": "http://127.0.0.1:8000",
                        "FIN_DATA_BASE_URL": "http://127.0.0.1:8000",
                    },
                )
            )
            adapter = MagicMock()
            adapter.send.return_value = notify.SendResult(
                ok=True, detail={"transport": "captured-no-external-send"}
            )
            self.enterContext(
                patch.object(notify.ADAPTER_REGISTRY, "get", return_value=adapter)
            )
            self.enterContext(
                patch(
                    "app.workflow.harness.render_workflow_report",
                    side_effect=lambda *a, **k: (
                        "# 金属验证\n"
                        + "\n".join(text for _, text, _ in k["materials"])
                        + "\n验证完成。",
                        None,
                        {},
                        [],
                        [],
                    ),
                )
            )
            self.enterContext(
                patch(
                    "app.workflow_notifications.summarize_notification",
                    return_value="贵金属条件验证完成。",
                )
            )
            self.enterContext(
                patch(
                    "app.automation_runner.resolve_automation_backend",
                    return_value="flash",
                )
            )
            self.enterContext(patch("app.automation_runner.charge_automation_run"))
            self.enterContext(patch("app.automation_runner._notify_run_result"))
            self.enterContext(patch("app.points.get_balance", return_value=1000))
            self.enterContext(patch("app.points.ensure_points_for_run"))
            with get_conn() as conn:
                uid = conn.execute(
                    "INSERT INTO user (username,password_hash) VALUES ('metals_live_acceptance','unused')"
                ).lastrowid
                conn.execute(
                    "INSERT INTO notification_channel (user_id,platform,config,enabled,is_default) VALUES (?, 'dingtalk', '{}', 1, 1)",
                    (uid,),
                )
            app = FastAPI()
            app.include_router(router)
            app.dependency_overrides[get_current_user] = lambda: {"id": uid}
            client = TestClient(app)
            self.addCleanup(client.close)
            task_ids = []
            try:
                for threshold in (200, 40):
                    draft = definition()
                    graph = draft["params"]["workflow"]
                    graph["nodes"][0]["data"]["symbol"] = "XAUUSD"
                    graph["nodes"][1]["data"] = {
                        "field": "gsr",
                        "op": "gte",
                        "value": threshold,
                    }
                    graph["nodes"][2]["data"].update(offHours=True, cooldownSec=0)
                    graph["nodes"].append(
                        {
                            "id": "notify",
                            "type": "notify",
                            "data": {"channel": "dingtalk"},
                        }
                    )
                    graph["edges"].append(
                        {"id": "en", "source": "output", "target": "notify"}
                    )
                    res = client.post(
                        "/api/automations",
                        json={
                            "name": f"metals temporary {threshold}",
                            "task_type": "workflow",
                            "source": "workflow",
                            "enabled": False,
                            "plan_type": "repeat",
                            "schedule_type": "daily",
                            "schedule_value": "08:30",
                            "params": draft["params"],
                        },
                    )
                    self.assertEqual(res.status_code, 201, res.text)
                    tid = res.json()["id"]
                    task_ids.append(tid)
                    with get_conn() as conn:
                        task = dict(
                            conn.execute(
                                "SELECT * FROM automation_task WHERE id=?", (tid,)
                            ).fetchone()
                        )
                    fired = _poll_task(task)
                    self.assertEqual(len(fired), int(threshold == 40))
                    if threshold == 200:
                        # Manual preview is the existing data branch and must succeed even on a miss.
                        result = asyncio.run(run_automation_task_async(tid, "manual"))
                    else:
                        result = asyncio.run(
                            run_automation_task_async(
                                tid, "watch", watch_node_id="trigger"
                            )
                        )
                    self.assertEqual(result["status"], "completed", result)
                    with get_conn() as conn:
                        row = dict(
                            conn.execute(
                                "SELECT * FROM automation_run WHERE id=?",
                                (result["run_id"],),
                            ).fetchone()
                        )
                        outbox = [
                            dict(r)
                            for r in conn.execute(
                                "SELECT id,kind,status,payload FROM notification_outbox WHERE user_id=?",
                                (uid,),
                            ).fetchall()
                        ]
                    self.assertEqual(row["status"], "success")
                    self.assertTrue(outbox)
                    self.assertTrue(all(r["status"] == "sent" for r in outbox))
                    artifact = (
                        config.ARTIFACTS_ROOT
                        / str(uid)
                        / "artifacts"
                        / row["output_path"]
                    ).read_text()
                    self.assertIn('"gsr":', artifact)
                    self.assertIn('"xau_usd":', artifact)
                    (evidence / f"runtime-{threshold}.json").write_text(
                        json.dumps(
                            {
                                "task_id": tid,
                                "run": result,
                                "sentinel_results": json.loads(row["sentinel_results"]),
                                "outbox": outbox,
                                "fired": len(fired),
                                "transport": "captured; no external messages",
                                "report": "deterministic test renderer",
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    (evidence / f"artifact-{threshold}.md").write_text(artifact)
                    if threshold == 200:
                        self.assertIn('"hit": false', artifact)
                    else:
                        self.assertIn('"hit": true', artifact)
                    self.assertEqual(
                        client.delete(f"/api/automations/{tid}").status_code, 204
                    )
                self.assertEqual(
                    adapter.send.call_count, 2
                )  # manual preview + triggered run
            finally:
                for tid in task_ids:
                    client.delete(f"/api/automations/{tid}")
                with get_conn() as conn:
                    conn.execute("DELETE FROM user WHERE id=?", (uid,))
                    self.assertEqual(
                        conn.execute(
                            "SELECT COUNT(*) AS n FROM automation_task WHERE user_id=?",
                            (uid,),
                        ).fetchone()["n"],
                        0,
                    )
                (evidence / "runtime-cleanup.json").write_text(
                    json.dumps(
                        {
                            "temporary_tasks_deleted": task_ids,
                            "temporary_user_deleted": uid,
                            "production_tasks_touched": False,
                        }
                    )
                )
