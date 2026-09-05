# -*- coding: utf-8 -*-
"""First-class strategy/portfolio/evaluation regression tests."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
import uuid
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
from app.automation_runner import _insert_run  # noqa: E402
from app.db import get_conn, init_db, table_columns  # noqa: E402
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

    def test_strategy_platform_routes_are_registered(self):
        from app.main import app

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
        self.assertGreater(run_id, 0)
        with patch("app.strategy_platform.get_conn", side_effect=connection):
            with self.assertRaises(HTTPException) as unavailable:
                list_strategies({"id": 7})
        self.assertEqual(unavailable.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
