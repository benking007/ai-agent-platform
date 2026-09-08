"""Knowledge graph extraction, idempotency, reindex, and isolation tests."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("MYFUND_DB_NAME", "myfund_test_local")
os.environ.setdefault("MYFUND_TEST_RESET", "1")
os.environ.setdefault("MYFUND_ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.artifacts import write_artifact
from app.auth import get_current_user
from app.db import get_conn, init_db, table_columns
from app.knowledge import _clear_catalog_cache, ingest_markdown_doc
from app.knowledge_routes import read_path_for, router
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "knowledge"


class KnowledgeGraphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory(prefix="myfund-knowledge-")
        self.previous_artifacts_root = config.ARTIFACTS_ROOT
        config.ARTIFACTS_ROOT = Path(self.temp_dir.name)
        with get_conn() as conn:
            conn.execute("DELETE FROM knowledge_edge")
            conn.execute("DELETE FROM knowledge_entity")
            conn.execute("DELETE FROM knowledge_doc")
            conn.execute(
                "DELETE FROM watchlist_item WHERE user_id IN "
                "(SELECT id FROM user WHERE username IN (?, ?))",
                ("knowledge_a", "knowledge_b"),
            )
            conn.execute(
                "DELETE FROM security_catalog WHERE code IN (?, ?, ?, ?, ?)",
                ("600570", "00700", "AAPL", "510300", "000001"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO user (username, password_hash) VALUES (?, ?)",
                ("knowledge_a", "test"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO user (username, password_hash) VALUES (?, ?)",
                ("knowledge_b", "test"),
            )
            self.user_a = int(
                conn.execute(
                    "SELECT id FROM user WHERE username = ?", ("knowledge_a",)
                ).fetchone()["id"]
            )
            self.user_b = int(
                conn.execute(
                    "SELECT id FROM user WHERE username = ?", ("knowledge_b",)
                ).fetchone()["id"]
            )
            catalog_rows = (
                ("600570", "恒生电子", "stock", "CN", "XSHG"),
                ("00700", "腾讯控股", "hk", "HK", "HKEX"),
                ("AAPL", "苹果公司", "us", "US", "NASDAQ"),
                ("510300", "沪深300ETF", "fund", "CN", "OF"),
                ("000001", "平安银行", "stock", "CN", "XSHE"),
                ("000001", "华夏成长混合", "fund", "CN", "OF"),
            )
            conn.executemany(
                "INSERT INTO security_catalog "
                "(code, name, type, market, exchange, kw) VALUES (?, ?, ?, ?, ?, '')",
                catalog_rows,
            )
            conn.execute(
                "INSERT INTO watchlist_item "
                "(user_id, type, symbol, name, market, exchange) "
                "VALUES (?, 'stock', '600570', '恒生电子', 'CN', 'XSHG')",
                (self.user_a,),
            )
        _clear_catalog_cache()

        self.current_user = {"id": self.user_a, "role": "user"}
        self.api = FastAPI()
        self.api.include_router(router)
        self.api.dependency_overrides[get_current_user] = lambda: self.current_user
        self.client = TestClient(self.api)

    def tearDown(self) -> None:
        self.client.close()
        self.api.dependency_overrides.clear()
        config.ARTIFACTS_ROOT = self.previous_artifacts_root
        self.temp_dir.cleanup()

    def _copy_fixture(
        self, name: str, *, user_id: int | None = None
    ) -> tuple[str, Path]:
        owner = self.user_a if user_id is None else int(user_id)
        destination = Path(config.ARTIFACTS_ROOT) / str(owner) / "artifacts" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURES / name, destination)
        return f"{owner}/artifacts/{name}", destination

    def _entities(self, user_id: int | None = None) -> dict[tuple[str, str], dict]:
        owner = self.user_a if user_id is None else int(user_id)
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM knowledge_entity WHERE user_id = ?", (owner,)
            ).fetchall()
        return {
            (row["entity_type"], row["code"] or row["name"]): dict(row) for row in rows
        }

    def test_schema_registered_and_sqlite_tables_exist(self) -> None:
        self.assertTrue(
            {"knowledge_doc", "knowledge_entity", "knowledge_edge"}.issubset(
                set(MYSQL_TABLES)
            )
        )
        self.assertIn("CREATE TABLE IF NOT EXISTS knowledge_doc", MYSQL_SCHEMA)
        with get_conn() as conn:
            for table in ("knowledge_doc", "knowledge_entity", "knowledge_edge"):
                self.assertTrue(table_columns(conn, table))

    def test_extracts_all_supported_entity_classes_and_metadata(self) -> None:
        rel_path, abs_path = self._copy_fixture("multi-market-2026-09-08.md")
        result = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(result["status"], "done", result)

        entities = self._entities()
        self.assertEqual(entities[("stock", "600570.SH")]["name"], "恒生电子")
        self.assertIn(("hk", "00700.HK"), entities)
        self.assertIn(("us", "AAPL"), entities)
        self.assertIn(("fund", "510300"), entities)
        stock_meta = json.loads(entities[("stock", "600570.SH")]["meta"])
        self.assertTrue(stock_meta["watchlisted"])
        self.assertEqual(len(stock_meta["matched_watchlist_ids"]), 1)
        names = {(item["entity_type"], item["name"]) for item in entities.values()}
        self.assertIn(("concept", "人工智能概念"), names)
        self.assertIn(("concept", "黄金板块"), names)
        self.assertIn(("industry", "半导体行业"), names)
        self.assertIn(("date", "2026-09-08"), names)
        with get_conn() as conn:
            document = conn.execute(
                "SELECT * FROM knowledge_doc WHERE user_id = ?", (self.user_a,)
            ).fetchone()
            self.assertEqual(document["doc_date"], "2026-09-08")
            self.assertEqual(document["status"], "done")
            self.assertEqual(document["entity_count"], len(entities))
            edge_types = {
                row["rel_type"]
                for row in conn.execute(
                    "SELECT rel_type FROM knowledge_edge WHERE user_id = ?",
                    (self.user_a,),
                ).fetchall()
            }
        self.assertIn("mentions", edge_types)
        self.assertIn("co_occur", edge_types)

    def test_ambiguous_000001_uses_fund_context(self) -> None:
        rel_path, abs_path = self._copy_fixture("fund-ambiguity.md")
        result = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(result["status"], "done", result)
        entities = self._entities()
        self.assertIn(("fund", "000001"), entities)
        self.assertNotIn(("stock", "000001.SZ"), entities)

    def test_same_content_ingest_is_idempotent(self) -> None:
        rel_path, abs_path = self._copy_fixture("multi-market-2026-09-08.md")
        first = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        with get_conn() as conn:
            before = tuple(
                conn.execute(
                    "SELECT COUNT(*) AS entities, SUM(doc_count) AS docs, "
                    "SUM(mention_total) AS mentions FROM knowledge_entity "
                    "WHERE user_id = ?",
                    (self.user_a,),
                ).fetchone()
            )
            edge_before = tuple(
                conn.execute(
                    "SELECT COUNT(*) AS edges, SUM(weight) AS weight "
                    "FROM knowledge_edge "
                    "WHERE user_id = ?",
                    (self.user_a,),
                ).fetchone()
            )
        second = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        with get_conn() as conn:
            after = tuple(
                conn.execute(
                    "SELECT COUNT(*) AS entities, SUM(doc_count) AS docs, "
                    "SUM(mention_total) AS mentions FROM knowledge_entity "
                    "WHERE user_id = ?",
                    (self.user_a,),
                ).fetchone()
            )
            edge_after = tuple(
                conn.execute(
                    "SELECT COUNT(*) AS edges, SUM(weight) AS weight "
                    "FROM knowledge_edge "
                    "WHERE user_id = ?",
                    (self.user_a,),
                ).fetchone()
            )
            doc_count = conn.execute(
                "SELECT COUNT(*) AS n FROM knowledge_doc WHERE user_id = ?",
                (self.user_a,),
            ).fetchone()["n"]
        self.assertFalse(first["skipped"])
        self.assertTrue(second["skipped"])
        self.assertEqual(doc_count, 1)
        self.assertEqual(before, after)
        self.assertEqual(edge_before, edge_after)

    def test_read_path_for_strips_user_artifacts_prefix(self) -> None:
        self.assertEqual(
            read_path_for(15, "15/artifacts/analyses/x.md"),
            "analyses/x.md",
        )
        self.assertEqual(read_path_for(15, "15/artifacts/x.md"), "x.md")
        self.assertEqual(read_path_for(15, "analyses/x.md"), "analyses/x.md")

    def test_graph_and_details_are_isolated_by_jwt_user(self) -> None:
        rel_path = f"{self.user_a}/artifacts/analyses/x.md"
        abs_path = Path(config.ARTIFACTS_ROOT) / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURES / "name-and-concept.md", abs_path)
        result = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(result["status"], "done", result)

        own_graph = self.client.get("/api/knowledge/graph")
        self.assertEqual(own_graph.status_code, 200, own_graph.text)
        self.assertGreater(len(own_graph.json()["nodes"]), 0)
        entity_id = own_graph.json()["nodes"][0]["id"]
        graph_with_docs = self.client.get(
            "/api/knowledge/graph", params={"include_docs": 1}
        )
        self.assertEqual(graph_with_docs.status_code, 200, graph_with_docs.text)
        doc_nodes = [
            node
            for node in graph_with_docs.json()["nodes"]
            if node.get("node_kind") == "doc"
        ]
        self.assertEqual(len(doc_nodes), 1)
        self.assertEqual(doc_nodes[0]["rel_path"], rel_path)
        self.assertEqual(doc_nodes[0]["read_path"], "analyses/x.md")
        self.assertTrue(
            any(
                link["source_id"] == doc_nodes[0]["id"]
                and link["rel_type"] == "mentions"
                for link in graph_with_docs.json()["links"]
            )
        )
        own_detail = self.client.get(f"/api/knowledge/entities/{entity_id}")
        self.assertEqual(own_detail.status_code, 200, own_detail.text)
        self.assertEqual(own_detail.json()["documents"][0]["rel_path"], rel_path)
        self.assertEqual(
            own_detail.json()["documents"][0]["read_path"], "analyses/x.md"
        )
        own_stats = self.client.get("/api/knowledge/stats")
        self.assertEqual(own_stats.status_code, 200, own_stats.text)
        self.assertEqual(own_stats.json()["doc_count"], 1)
        own_docs = self.client.get("/api/knowledge/docs")
        self.assertEqual(own_docs.status_code, 200, own_docs.text)
        self.assertEqual(own_docs.json()["total"], 1)
        doc_id = own_docs.json()["items"][0]["id"]
        own_doc = self.client.get(f"/api/knowledge/docs/{doc_id}")
        self.assertEqual(own_doc.status_code, 200, own_doc.text)
        self.assertEqual(own_doc.json()["rel_path"], rel_path)
        self.assertEqual(own_doc.json()["read_path"], "analyses/x.md")
        self.assertGreater(len(own_doc.json()["entities"]), 0)

        self.current_user = {"id": self.user_b, "role": "user"}
        other_graph = self.client.get("/api/knowledge/graph")
        self.assertEqual(other_graph.status_code, 200, other_graph.text)
        self.assertEqual(other_graph.json(), {"nodes": [], "links": []})
        hidden = self.client.get(f"/api/knowledge/entities/{entity_id}")
        self.assertEqual(hidden.status_code, 404, hidden.text)
        hidden_doc = self.client.get(f"/api/knowledge/docs/{doc_id}")
        self.assertEqual(hidden_doc.status_code, 404, hidden_doc.text)

    def test_all_routes_require_authentication(self) -> None:
        unauthenticated_api = FastAPI()
        unauthenticated_api.include_router(router)
        with TestClient(unauthenticated_api) as client:
            for method, path in (
                ("get", "/api/knowledge/graph"),
                ("get", "/api/knowledge/stats"),
                ("get", "/api/knowledge/entities/1"),
                ("get", "/api/knowledge/docs"),
                ("get", "/api/knowledge/docs/1"),
                ("post", "/api/knowledge/reindex"),
                ("post", "/api/knowledge/retry-failed"),
            ):
                response = getattr(client, method)(path)
                self.assertEqual(
                    response.status_code, 401, (method, path, response.text)
                )

    def test_task_symbols_create_strong_anchor_edge(self) -> None:
        rel_path, abs_path = self._copy_fixture("name-and-concept.md")
        with get_conn() as conn:
            cursor = conn.execute(
                "INSERT INTO automation_task "
                "(user_id, name, description, task_type, schedule_type, "
                "schedule_value, "
                "symbols, enabled, status, proposal, clarification, timezone, "
                "rejected_reason, definition, source, definition_version) "
                "VALUES (?, '知识任务', '', 'watch', 'daily', '09:00', ?, 1, 'active', "
                "'{}', '[]', 'Asia/Shanghai', '', '{}', 'custom', 0)",
                (self.user_a, '["AAPL"]'),
            )
            task_id = int(cursor.lastrowid)
        result = ingest_markdown_doc(self.user_a, rel_path, abs_path, task_id=task_id)
        self.assertEqual(result["status"], "done", result)
        with get_conn() as conn:
            anchor = conn.execute(
                "SELECT k.weight FROM knowledge_edge k "
                "JOIN knowledge_entity e "
                "ON e.id = k.target_id AND e.user_id = k.user_id "
                "WHERE k.user_id = ? AND k.rel_type = 'task_symbol' "
                "AND e.entity_type = 'us' AND e.code = 'AAPL'",
                (self.user_a,),
            ).fetchone()
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor["weight"], 10)

    def test_failed_document_can_be_retried(self) -> None:
        rel_path = f"{self.user_a}/artifacts/retry.md"
        abs_path = Path(config.ARTIFACTS_ROOT) / rel_path
        failed = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(failed["status"], "failed")
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURES / "name-and-concept.md", abs_path)
        retried = self.client.post("/api/knowledge/retry-failed")
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertEqual(retried.json()["succeeded"], 1)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status FROM knowledge_doc WHERE user_id = ? AND rel_path = ?",
                (self.user_a, rel_path),
            ).fetchone()
        self.assertEqual(row["status"], "done")

    def test_artifact_write_schedules_markdown_with_root_relative_path(self) -> None:
        with patch("app.artifacts._trigger_knowledge_ingest") as trigger:
            result = write_artifact(
                self.user_a,
                "analysis-note",
                "# 分析\n恒生电子",
                "md",
                relative_dir="analyses",
                task_id=12,
                run_id=34,
            )
        self.assertEqual(result["kind"], "analysis")
        self.assertEqual(result["path"], "analyses/analysis-note.md")
        trigger.assert_called_once()
        call_user, call_rel, call_path = trigger.call_args.args
        self.assertEqual(call_user, self.user_a)
        self.assertEqual(
            call_rel,
            f"{self.user_a}/artifacts/analyses/analysis-note.md",
        )
        self.assertTrue(call_path.is_file())
        self.assertEqual(trigger.call_args.kwargs, {"task_id": 12, "run_id": 34})

    def test_reindex_is_idempotent(self) -> None:
        for name in (
            "multi-market-2026-09-08.md",
            "fund-ambiguity.md",
            "name-and-concept.md",
        ):
            self._copy_fixture(name)
        first = self.client.post("/api/knowledge/reindex")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["scanned"], 3)
        self.assertEqual(first.json()["added"], 3)
        with get_conn() as conn:
            counts_before = (
                conn.execute(
                    "SELECT COUNT(*) AS n FROM knowledge_doc WHERE user_id = ?",
                    (self.user_a,),
                ).fetchone()["n"],
                conn.execute(
                    "SELECT COUNT(*) AS n FROM knowledge_entity WHERE user_id = ?",
                    (self.user_a,),
                ).fetchone()["n"],
                conn.execute(
                    "SELECT COUNT(*) AS n FROM knowledge_edge WHERE user_id = ?",
                    (self.user_a,),
                ).fetchone()["n"],
            )
        second = self.client.post("/api/knowledge/reindex")
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["scanned"], 3)
        self.assertEqual(second.json()["added"], 0)
        self.assertEqual(second.json()["skipped"], 3)
        with get_conn() as conn:
            counts_after = (
                conn.execute(
                    "SELECT COUNT(*) AS n FROM knowledge_doc WHERE user_id = ?",
                    (self.user_a,),
                ).fetchone()["n"],
                conn.execute(
                    "SELECT COUNT(*) AS n FROM knowledge_entity WHERE user_id = ?",
                    (self.user_a,),
                ).fetchone()["n"],
                conn.execute(
                    "SELECT COUNT(*) AS n FROM knowledge_edge WHERE user_id = ?",
                    (self.user_a,),
                ).fetchone()["n"],
            )
        self.assertEqual(counts_before, counts_after)


if __name__ == "__main__":
    unittest.main()
