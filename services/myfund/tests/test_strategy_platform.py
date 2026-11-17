# -*- coding: utf-8 -*-
"""First-class strategy/portfolio/evaluation regression tests."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

os.environ.setdefault("MYFUND_DB_NAME", "myfund_test")
os.environ.setdefault("MYFUND_TEST_RESET", "1")
os.environ.setdefault("MYFUND_ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from fastapi import HTTPException  # noqa: E402

from app.automation import (  # noqa: E402
    AutomationCreate,
    AutomationPatch,
    insert_automation,
    patch_automation,
    resolve_create_definition,
)
from app.automation_runner import (  # noqa: E402
    _insert_run,
    _load_task,
    _update_run,
    run_automation_task,
)
from app.db import get_conn, init_db, table_columns  # noqa: E402
from app.scripts_runner import task_definition_for_run  # noqa: E402
from app.strategy_contract import build_strategy_snapshot  # noqa: E402
from app.strategy_platform import (  # noqa: E402
    AutomationPortfolioBinding,
    EvaluationComplete,
    EvaluationFeedback,
    PortfolioCreate,
    PositionIn,
    RevisionCreate,
    SnapshotCreate,
    StrategyCreate,
    StrategyPublish,
    bind_automation_portfolio,
    complete_strategy_evaluation,
    create_portfolio,
    create_portfolio_snapshot,
    create_strategy,
    create_strategy_revision,
    ensure_automation_strategy,
    import_automation_strategy,
    list_strategies,
    list_strategy_evaluations,
    publish_strategy,
    update_strategy_evaluation_feedback,
)


class StrategyPlatformTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        username = f"strategy_{uuid.uuid4().hex}"
        with get_conn() as conn:
            self.user_id = int(
                conn.execute(
                    "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                    (username, "x"),
                ).lastrowid
            )
        self.user = {"id": self.user_id, "username": username}

    def _portfolio(self) -> dict:
        result = create_portfolio(
            PortfolioCreate(
                request_id=f"portfolio-{uuid.uuid4().hex}",
                name="核心组合",
                positions=[
                    PositionIn(
                        symbol="510300",
                        asset_type="fund",
                        market="CN",
                        currency="CNY",
                        quantity="10.5000",
                        cost_amount="42.00",
                    )
                ],
            ),
            self.user,
        )
        return result["portfolio"]

    def test_automation_create_accepts_explicit_evaluation_contract(self):
        definition = resolve_create_definition(
            AutomationCreate(
                name="带评估的新任务",
                task_type="CUSTOM_EVAL",
                schedule_type="daily",
                schedule_value="09:30",
                evaluation={
                    "enabled": True,
                    "horizons": ["1d", "1d", "20d"],
                    "benchmark": "000300.SH",
                    "metrics": ["excess_return"],
                },
            )
        )
        self.assertEqual(definition["evaluation"]["horizons"], ["1d", "20d"])

    def test_schema_and_portfolio_snapshot_are_idempotent_and_optimistic(self):
        with get_conn() as conn:
            self.assertTrue(
                {
                    "strategy_id",
                    "strategy_revision_id",
                    "portfolio_snapshot_id",
                    "strategy_hash",
                }.issubset(table_columns(conn, "automation_run"))
            )
        request_id = f"portfolio-{uuid.uuid4().hex}"
        body = PortfolioCreate(
            request_id=request_id,
            name="长期账户",
            positions=[PositionIn(symbol="AAPL", market="US", quantity="2.0")],
        )
        first = create_portfolio(body, self.user)
        replay = create_portfolio(body, self.user)
        self.assertFalse(first["idempotent_replay"])
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(first["portfolio"]["id"], replay["portfolio"]["id"])
        self.assertEqual(
            first["portfolio"]["current_snapshot"]["positions"][0]["quantity"],
            "2",
        )
        with self.assertRaises(HTTPException) as conflicting_request:
            create_portfolio(
                body.model_copy(update={"name": "另一个组合"}), self.user
            )
        self.assertEqual(conflicting_request.exception.status_code, 409)

        portfolio_id = first["portfolio"]["id"]
        snapshot = create_portfolio_snapshot(
            portfolio_id,
            SnapshotCreate(
                request_id="snapshot-2",
                expected_version=1,
                positions=[PositionIn(symbol="AAPL", market="US", quantity="3")],
            ),
            self.user,
        )
        self.assertEqual(snapshot["snapshot"]["version"], 2)
        replay_snapshot = create_portfolio_snapshot(
            portfolio_id,
            SnapshotCreate(
                request_id="snapshot-2",
                expected_version=1,
                positions=[PositionIn(symbol="AAPL", market="US", quantity="3")],
            ),
            self.user,
        )
        self.assertEqual(replay_snapshot["snapshot"]["id"], snapshot["snapshot"]["id"])
        with self.assertRaises(HTTPException) as stale:
            create_portfolio_snapshot(
                portfolio_id,
                SnapshotCreate(
                    request_id="snapshot-stale",
                    expected_version=1,
                    positions=[PositionIn(symbol="AAPL", market="US", quantity="4")],
                ),
                self.user,
            )
        self.assertEqual(stale.exception.status_code, 409)

    def test_concurrent_create_uses_database_idempotency_key(self):
        request_id = f"concurrent-{uuid.uuid4().hex}"
        body = PortfolioCreate(
            request_id=request_id,
            name="并发组合",
            positions=[PositionIn(symbol="510300", quantity="1")],
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: create_portfolio(body, self.user), range(2)))
        self.assertEqual(
            len({result["portfolio"]["id"] for result in results}),
            1,
        )
        self.assertEqual(
            sorted(result["idempotent_replay"] for result in results),
            [False, True],
        )

    def test_automation_revision_run_snapshot_and_evaluation_are_linked(self):
        portfolio = self._portfolio()
        task = insert_automation(
            self.user_id,
            name="可评估策略",
            description="生成明确结论并在未来周期复核",
            task_type="CUSTOM_EVAL",
            schedule_type="daily",
            schedule_value="09:30",
            status="active",
            definition={
                "evaluation": {
                    "enabled": True,
                    "horizons": ["1d", "5d"],
                    "benchmark": "000300.SH",
                    "metrics": ["excess_return", "max_drawdown"],
                }
            },
        )
        self.assertIsNotNone(task["strategy_id"])
        first_revision = int(task["strategy_revision_id"])
        binding = bind_automation_portfolio(
            task["id"],
            AutomationPortfolioBinding(
                portfolio_id=portfolio["id"],
                expected_strategy_revision_id=first_revision,
            ),
            self.user,
        )
        self.assertEqual(binding["portfolio_id"], portfolio["id"])

        patch_automation(
            task["id"],
            AutomationPatch(schedule_value="10:30"),
            self.user,
        )
        with get_conn() as conn:
            updated_task = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?", (task["id"],)
            ).fetchone()
            self.assertNotEqual(updated_task["strategy_revision_id"], first_revision)
            revision_count = conn.execute(
                "SELECT COUNT(*) AS n FROM strategy_revision WHERE strategy_id = ?",
                (task["strategy_id"],),
            ).fetchone()["n"]
            self.assertEqual(int(revision_count), 2)

        run_id = _insert_run(
            task_id=task["id"],
            user_id=self.user_id,
            status="running",
            trigger="manual",
            started_at="2026-09-05 12:00:00",
            finished_at=None,
            output_path=None,
            output_name=None,
            error=None,
        )
        with get_conn() as conn:
            run = conn.execute(
                "SELECT * FROM automation_run WHERE id = ?", (run_id,)
            ).fetchone()
            self.assertEqual(run["strategy_id"], task["strategy_id"])
            self.assertEqual(run["portfolio_snapshot_id"], portfolio["current_snapshot_id"])
            self.assertEqual(len(str(run["strategy_hash"])), 64)
            evaluations = conn.execute(
                "SELECT * FROM strategy_evaluation WHERE run_id = ? ORDER BY horizon",
                (run_id,),
            ).fetchall()
        self.assertEqual([row["horizon"] for row in evaluations], ["1d", "5d"])

        completed = complete_strategy_evaluation(
            evaluations[0]["id"],
            EvaluationComplete(
                metrics={"excess_return": "0.012"},
                outcome={"direction_correct": True},
                evidence=[{"source": "market-close", "as_of": "2026-09-06"}],
            ),
            self.user,
        )
        self.assertEqual(completed["evaluation"]["status"], "completed")
        replayed = complete_strategy_evaluation(
            evaluations[0]["id"],
            EvaluationComplete(
                metrics={"excess_return": "0.012"},
                outcome={"direction_correct": True},
                evidence=[{"source": "market-close", "as_of": "2026-09-06"}],
            ),
            self.user,
        )
        self.assertTrue(replayed["idempotent_replay"])
        feedback = update_strategy_evaluation_feedback(
            evaluations[0]["id"],
            EvaluationFeedback(rating=4, feedback="结论有用，风险解释可更具体"),
            self.user,
        )
        self.assertEqual(feedback["evaluation"]["user_rating"], 4)
        filtered = list_strategy_evaluations(
            status=None,
            run_id=run_id,
            strategy_id=task["strategy_id"],
            limit=100,
            user=self.user,
        )
        self.assertEqual(len(filtered["evaluations"]), 2)

    def test_import_publish_execute_uses_bound_revision_without_task_rollback(self):
        task = insert_automation(
            self.user_id,
            name="版本真源策略",
            description="旧任务说明",
            task_type="CUSTOM_VERSION_SOURCE",
            schedule_type="daily",
            schedule_value="09:30",
            status="active",
            prompt="TASK_V1_PROMPT",
            definition={"params": {"source": "task-v1"}},
        )
        imported = import_automation_strategy(task["id"], self.user)["strategy"]
        initial_revision_id = int(imported["current_revision_id"])
        initial_definition = next(
            revision["definition"]
            for revision in imported["revisions"]
            if int(revision["id"]) == initial_revision_id
        )
        published_definition = deepcopy(initial_definition)
        published_definition["intent"]["prompt"] = "PUBLISHED_V2_PROMPT"
        published_definition["parameters"] = {"source": "published-v2"}
        published_definition["risk_controls"] = {
            "max_drawdown": 0.08,
            "action": "reduce_exposure",
        }
        published_definition["analysis"]["future_signal_model"] = {
            "name": "factor-v2"
        }
        published_definition["trigger"]["schedule"]["jitter_seconds"] = 30
        created = create_strategy_revision(
            imported["id"],
            RevisionCreate(
                expected_current_revision_id=initial_revision_id,
                definition=published_definition,
                change_note="发布定义必须成为执行真源",
            ),
            self.user,
        )["revision"]
        published_revision_id = int(created["id"])
        self.assertEqual(_load_task(task["id"])["prompt"], "TASK_V1_PROMPT")
        publish_strategy(
            imported["id"],
            StrategyPublish(
                revision_id=published_revision_id,
                expected_current_revision_id=published_revision_id,
                status="active",
            ),
            self.user,
        )

        with get_conn() as conn:
            stale_task = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?", (task["id"],)
            ).fetchone()
            self.assertEqual(stale_task["prompt"], "TASK_V1_PROMPT")
            self.assertEqual(
                json.loads(stale_task["definition"])["params"]["source"],
                "task-v1",
            )
            self.assertEqual(
                int(stale_task["strategy_revision_id"]), published_revision_id
            )
            before_count = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM strategy_revision WHERE strategy_id = ?",
                    (imported["id"],),
                ).fetchone()["n"]
            )
            identity = ensure_automation_strategy(conn, stale_task)
            after_count = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM strategy_revision WHERE strategy_id = ?",
                    (imported["id"],),
                ).fetchone()["n"]
            )
        self.assertEqual(identity["strategy_revision_id"], published_revision_id)
        self.assertEqual(before_count, 2)
        self.assertEqual(after_count, before_count)

        captured: dict = {}

        def execute_with_runtime_task(
            task_id,
            trigger,
            extra_prompt=None,
            user_id=None,
            run_id=None,
            started=None,
            cancel_event=None,
        ):
            del trigger, extra_prompt, user_id, started, cancel_event
            runtime_task = _load_task(task_id)
            runtime_package = task_definition_for_run(
                task_id,
                runtime_task,
                {
                    "schema_version": 2,
                    "pipeline": [],
                    "params": {"source": "stale-package"},
                },
            )
            synthetic_package = task_definition_for_run(task_id, runtime_task, None)
            captured["prompt"] = runtime_task["prompt"]
            captured["params"] = runtime_package["params"]
            captured["risk_controls"] = runtime_package["risk_controls"]
            captured["synthetic_risk_controls"] = synthetic_package["risk_controls"]
            captured["analysis_extensions"] = runtime_package["analysis"]
            captured["trigger_extensions"] = runtime_package["trigger"]
            captured["schema_version"] = runtime_task["strategy_schema_version"]
            captured["revision_id"] = runtime_task["strategy_revision_id"]
            captured["snapshot"] = build_strategy_snapshot(
                runtime_task, runtime_package
            )
            with get_conn() as conn:
                conn.execute(
                    "UPDATE automation_run SET status = 'success', finished_at = ? "
                    "WHERE id = ?",
                    ("2026-09-05 12:01:00", run_id),
                )
            return {
                "skipped": False,
                "run_id": run_id,
                "status": "success",
                "output_name": None,
                "output_path": None,
                "error": None,
            }

        with (
            self.assertLogs("myfund.strategy_platform", level="WARNING") as warnings,
            patch(
                "app.scripts_runner.run_task_with_scripts",
                side_effect=execute_with_runtime_task,
            ),
        ):
            result = run_automation_task(task["id"], "manual")

        self.assertEqual(result["status"], "success")
        self.assertEqual(captured["prompt"], "PUBLISHED_V2_PROMPT")
        self.assertEqual(captured["params"], {"source": "published-v2"})
        self.assertEqual(captured["risk_controls"], published_definition["risk_controls"])
        self.assertEqual(
            captured["synthetic_risk_controls"], published_definition["risk_controls"]
        )
        self.assertEqual(captured["schema_version"], 1)
        self.assertEqual(
            captured["analysis_extensions"]["future_signal_model"],
            {"name": "factor-v2"},
        )
        self.assertEqual(
            captured["trigger_extensions"]["schedule"], {"jitter_seconds": 30}
        )
        self.assertTrue(
            any("risk_controls" in message for message in warnings.output),
            warnings.output,
        )
        self.assertEqual(captured["revision_id"], published_revision_id)
        self.assertEqual(captured["snapshot"]["definition"], published_definition)
        with get_conn() as conn:
            run = conn.execute(
                "SELECT strategy_revision_id, strategy_hash "
                "FROM automation_run WHERE id = ?",
                (result["run_id"],),
            ).fetchone()
            binding = conn.execute(
                "SELECT strategy_revision_id FROM strategy_binding "
                "WHERE automation_task_id = ?",
                (task["id"],),
            ).fetchone()
        self.assertEqual(int(run["strategy_revision_id"]), published_revision_id)
        self.assertEqual(len(str(run["strategy_hash"])), 64)
        self.assertEqual(int(binding["strategy_revision_id"]), published_revision_id)

        patched = patch_automation(
            task["id"],
            AutomationPatch(prompt="TASK_API_V3_PROMPT"),
            self.user,
        )
        patched_revision_id = int(patched["strategy_revision_id"])
        self.assertNotEqual(patched_revision_id, published_revision_id)
        patched_runtime = _load_task(task["id"])
        self.assertEqual(patched_runtime["prompt"], "TASK_API_V3_PROMPT")
        self.assertEqual(
            patched_runtime["definition"]["params"],
            {"source": "published-v2"},
        )
        with get_conn() as conn:
            patched_revision = conn.execute(
                "SELECT based_on_revision_id, definition_json "
                "FROM strategy_revision WHERE id = ?",
                (patched_revision_id,),
            ).fetchone()
        self.assertEqual(
            int(patched_revision["based_on_revision_id"]), published_revision_id
        )
        self.assertEqual(
            json.loads(patched_revision["definition_json"])["parameters"],
            {"source": "published-v2"},
        )
        patched_definition = json.loads(patched_revision["definition_json"])
        self.assertEqual(
            patched_definition["risk_controls"], published_definition["risk_controls"]
        )
        self.assertEqual(
            patched_definition["analysis"]["future_signal_model"],
            {"name": "factor-v2"},
        )
        self.assertEqual(
            patched_definition["trigger"]["schedule"]["jitter_seconds"], 30
        )

    def test_unbound_automation_executes_from_task_without_implicit_import(self):
        task = insert_automation(
            self.user_id,
            name="未绑定兼容任务",
            description="兼容旧 task 直跑",
            task_type="CUSTOM_UNBOUND",
            schedule_type="daily",
            schedule_value="09:30",
            status="active",
            prompt="UNBOUND_TASK_PROMPT",
            definition={"params": {"source": "unbound-task"}},
        )
        with get_conn() as conn:
            conn.execute(
                "DELETE FROM strategy_binding WHERE automation_task_id = ?",
                (task["id"],),
            )
            conn.execute(
                "UPDATE automation_task SET strategy_id = NULL, "
                "strategy_revision_id = NULL WHERE id = ?",
                (task["id"],),
            )

        captured: dict = {}

        def execute_unbound(
            task_id,
            trigger,
            extra_prompt=None,
            user_id=None,
            run_id=None,
            started=None,
            cancel_event=None,
        ):
            del trigger, extra_prompt, user_id, started, cancel_event
            runtime_task = _load_task(task_id)
            captured["prompt"] = runtime_task["prompt"]
            captured["params"] = runtime_task["definition"]["params"]
            captured["bound"] = runtime_task.get("_strategy_revision_bound", False)
            with get_conn() as conn:
                conn.execute(
                    "UPDATE automation_run SET status = 'success', finished_at = ? "
                    "WHERE id = ?",
                    ("2026-09-05 12:01:00", run_id),
                )
            return {
                "skipped": False,
                "run_id": run_id,
                "status": "success",
                "output_name": None,
                "output_path": None,
                "error": None,
            }

        with (
            patch(
                "app.strategy_platform.ensure_automation_strategy",
                side_effect=AssertionError("execution must not import an unbound task"),
            ),
            patch(
                "app.scripts_runner.run_task_with_scripts",
                side_effect=execute_unbound,
            ),
        ):
            result = run_automation_task(task["id"], "manual")

        self.assertEqual(result["status"], "success")
        self.assertEqual(captured["prompt"], "UNBOUND_TASK_PROMPT")
        self.assertEqual(captured["params"], {"source": "unbound-task"})
        self.assertFalse(captured["bound"])
        with get_conn() as conn:
            run = conn.execute(
                "SELECT strategy_id, strategy_revision_id "
                "FROM automation_run WHERE id = ?",
                (result["run_id"],),
            ).fetchone()
            binding_count = conn.execute(
                "SELECT COUNT(*) AS n FROM strategy_binding "
                "WHERE automation_task_id = ?",
                (task["id"],),
            ).fetchone()["n"]
        self.assertIsNone(run["strategy_id"])
        self.assertIsNone(run["strategy_revision_id"])
        self.assertEqual(int(binding_count), 0)

    def test_strategy_revision_uses_hash_idempotency_and_optimistic_lock(self):
        created = create_strategy(
            StrategyCreate(
                request_id=f"strategy-{uuid.uuid4().hex}",
                name="估值均值回归",
                definition={
                    "universe": {"symbols": ["510300"]},
                    "evaluation": {"enabled": True, "horizons": ["20d"]},
                },
            ),
            self.user,
        )["strategy"]
        initial_revision = next(
            revision
            for revision in created["revisions"]
            if revision["id"] == created["current_revision_id"]
        )
        self.assertEqual(initial_revision["definition"]["schema_version"], 1)
        current_id = int(created["current_revision_id"])
        new_definition = {
            "universe": {"symbols": ["510300", "510500"]},
            "evaluation": {"enabled": True, "horizons": ["20d"]},
        }
        first = create_strategy_revision(
            created["id"],
            RevisionCreate(
                expected_current_revision_id=current_id,
                definition=new_definition,
                change_note="扩展中证500",
            ),
            self.user,
        )
        replay = create_strategy_revision(
            created["id"],
            RevisionCreate(
                expected_current_revision_id=current_id,
                definition=new_definition,
                change_note="重复请求",
            ),
            self.user,
        )
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(first["revision"]["id"], replay["revision"]["id"])

        published = publish_strategy(
            created["id"],
            StrategyPublish(
                revision_id=first["revision"]["id"],
                expected_current_revision_id=first["revision"]["id"],
                status="shadow",
            ),
            self.user,
        )
        self.assertEqual(published["strategy"]["status"], "shadow")
        published_revision = next(
            revision
            for revision in published["strategy"]["revisions"]
            if revision["id"] == first["revision"]["id"]
        )
        self.assertEqual(
            published_revision["state"], "published"
        )

        with self.assertRaises(HTTPException) as historical_duplicate:
            create_strategy_revision(
                created["id"],
                RevisionCreate(
                    expected_current_revision_id=first["revision"]["id"],
                    definition={
                        "universe": {"symbols": ["510300"]},
                        "evaluation": {"enabled": True, "horizons": ["20d"]},
                    },
                ),
                self.user,
            )
        self.assertEqual(historical_duplicate.exception.status_code, 409)
        self.assertEqual(
            historical_duplicate.exception.detail["revision_id"], current_id
        )

        with self.assertRaises(HTTPException) as stale:
            create_strategy_revision(
                created["id"],
                RevisionCreate(
                    expected_current_revision_id=current_id,
                    definition={"universe": {"symbols": ["AAPL"]}},
                ),
                self.user,
            )
        self.assertEqual(stale.exception.status_code, 409)
        with self.assertRaises(HTTPException) as secret:
            create_strategy(
                StrategyCreate(
                    request_id=f"secret-{uuid.uuid4().hex}",
                    name="非法策略",
                    definition={"provider": {"api_key": "do-not-store"}},
                ),
                self.user,
            )
        self.assertEqual(secret.exception.status_code, 422)
        with self.assertRaises(HTTPException) as non_finite:
            create_strategy(
                StrategyCreate(
                    request_id=f"nan-{uuid.uuid4().hex}",
                    name="不可序列化策略",
                    definition={"threshold": float("nan")},
                ),
                self.user,
            )
        self.assertEqual(non_finite.exception.status_code, 422)
        with self.assertRaises(HTTPException) as unsupported_schema:
            create_strategy(
                StrategyCreate(
                    request_id=f"schema-{uuid.uuid4().hex}",
                    name="未来版本策略",
                    definition={"schema_version": 2, "future_section": {}},
                ),
                self.user,
            )
        self.assertEqual(unsupported_schema.exception.status_code, 422)
        self.assertIn("不支持的 strategy definition", unsupported_schema.exception.detail)

    def test_strategy_platform_routes_are_registered(self):
        from myfund_legacy.main import app

        paths = set(app.openapi()["paths"])
        self.assertTrue(
            {
                "/api/portfolios",
                "/api/strategies",
                "/api/strategies/{strategy_id}/revisions",
                "/api/strategies/automations/{task_id}/evaluation-contract",
                "/api/strategy-evaluations/{evaluation_id}/complete",
            }.issubset(paths)
        )

    def test_horizontal_authorization_hides_other_users_evaluation(self):
        task = insert_automation(
            self.user_id,
            name="权限策略",
            description="",
            task_type="CUSTOM_AUTH",
            schedule_type="daily",
            schedule_value="09:30",
            status="active",
            definition={"evaluation": {"enabled": True, "horizons": ["1d"]}},
        )
        run_id = _insert_run(
            task_id=task["id"],
            user_id=self.user_id,
            status="success",
            trigger="manual",
            started_at="2026-09-05 12:00:00",
            finished_at="2026-09-05 12:01:00",
            output_path=None,
            output_name=None,
            error=None,
        )
        with get_conn() as conn:
            evaluation_id = conn.execute(
                "SELECT id FROM strategy_evaluation WHERE run_id = ?", (run_id,)
            ).fetchone()["id"]
            other_id = int(
                conn.execute(
                    "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                    (f"other_{uuid.uuid4().hex}", "x"),
                ).lastrowid
            )
        with self.assertRaises(HTTPException) as hidden:
            complete_strategy_evaluation(
                evaluation_id,
                EvaluationComplete(metrics={}, outcome={}, evidence=[]),
                {"id": other_id},
            )
        self.assertEqual(hidden.exception.status_code, 404)
        with get_conn() as conn:
            status = conn.execute(
                "SELECT status FROM strategy_evaluation WHERE id = ?", (evaluation_id,)
            ).fetchone()["status"]
        self.assertEqual(status, "pending")


class RollingSchemaCompatibilityTests(unittest.TestCase):
    def test_legacy_schema_keeps_old_automation_available_and_new_api_returns_503(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        handle.close()
        self.addCleanup(lambda: os.path.exists(handle.name) and os.unlink(handle.name))

        class ClosingConnection(sqlite3.Connection):
            def __exit__(self, exc_type, exc, tb):
                try:
                    return super().__exit__(exc_type, exc, tb)
                finally:
                    self.close()

        def connection():
            conn = sqlite3.connect(handle.name, factory=ClosingConnection)
            conn.row_factory = sqlite3.Row
            return conn

        with connection() as conn:
            conn.executescript(
                """
                CREATE TABLE automation_task (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL, name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '', task_type TEXT NOT NULL,
                    schedule_type TEXT NOT NULL, schedule_value TEXT NOT NULL,
                    symbols TEXT NOT NULL DEFAULT '[]', enabled INTEGER NOT NULL,
                    status TEXT NOT NULL, proposal TEXT NOT NULL,
                    clarification TEXT NOT NULL, timezone TEXT NOT NULL,
                    prompt TEXT, notify_channel TEXT, definition TEXT,
                    source TEXT, template_id TEXT, plugin TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE automation_run (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER, user_id INTEGER, task_name TEXT,
                    status TEXT NOT NULL, trigger TEXT, started_at TEXT,
                    finished_at TEXT, output_path TEXT, output_name TEXT,
                    error TEXT, pending_question TEXT, pending_choices TEXT,
                    pending_proposal TEXT, warning TEXT
                );
                """
            )

        with patch("app.automation.get_conn", side_effect=connection):
            task = insert_automation(
                7,
                name="滚动发布旧任务",
                description="",
                task_type="LEGACY",
                schedule_type="daily",
                schedule_value="09:30",
                status="active",
            )
        self.assertIsNone(task["strategy_id"])

        with patch("app.automation_runner.get_conn", side_effect=connection):
            run_id = _insert_run(
                task_id=task["id"],
                user_id=7,
                status="running",
                trigger="manual",
                started_at="2026-09-05 12:00:00",
                finished_at=None,
                output_path=None,
                output_name=None,
                error=None,
            )
            _update_run(
                run_id,
                task_id=task["id"],
                status="success",
                finished_at="2026-09-05 12:01:00",
                outcome_status="partial",
                report_quality_score=0.5,
                report_quality_band="advisory",
            )
        self.assertGreater(run_id, 0)
        with connection() as conn:
            stored = conn.execute(
                "SELECT status FROM automation_run WHERE id = ?", (run_id,)
            ).fetchone()
        self.assertEqual(stored["status"], "success")
        with patch("app.strategy_platform.get_conn", side_effect=connection):
            with self.assertRaises(HTTPException) as unavailable:
                list_strategies({"id": 7})
        self.assertEqual(unavailable.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
