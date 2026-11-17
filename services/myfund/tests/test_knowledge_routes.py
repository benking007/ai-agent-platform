"""myfund knowledge HTTP routes on top of the InvstBot knowledge graph fixture."""

from __future__ import annotations

import shutil
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "invstbot" / "tests"))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_knowledge import FIXTURES, KnowledgeGraphFixture  # noqa: E402

from app import config
from app.auth import get_current_user
from app.db import get_conn
from app.knowledge import ingest_markdown_doc
from myfund_legacy.knowledge_routes import read_path_for, router


class KnowledgeRoutesTests(KnowledgeGraphFixture):
    def setUp(self) -> None:
        super().setUp()
        self.current_user = {"id": self.user_a, "role": "user"}
        self.api = FastAPI()
        self.api.include_router(router)
        self.api.dependency_overrides[get_current_user] = lambda: self.current_user
        self.client = TestClient(self.api)

    def tearDown(self) -> None:
        self.client.close()
        self.api.dependency_overrides.clear()
        super().tearDown()

    def _wait_for_reindex_status(
        self, expected: str = "completed", timeout: float = 5
    ) -> dict:
        deadline = time.monotonic() + timeout
        latest: dict = {}
        while time.monotonic() < deadline:
            response = self.client.get("/api/knowledge/reindex/status")
            self.assertEqual(response.status_code, 200, response.text)
            latest = response.json()
            if latest["status"] == expected:
                return latest
            time.sleep(0.01)
        self.fail(f"reindex did not reach {expected}: {latest}")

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

    def test_edge_payloads_include_relation_metadata(self) -> None:
        rel_path, abs_path = self._copy_fixture("narrative-blocks.md")
        result = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(result["status"], "done", result)

        graph = self.client.get("/api/knowledge/graph", params={"include_docs": 1})
        self.assertEqual(graph.status_code, 200, graph.text)
        links = graph.json()["links"]
        self.assertTrue(links)
        relation_fields = {
            "relation_note",
            "relation_type",
            "relation_checked",
        }
        self.assertTrue(all(relation_fields.issubset(link) for link in links))

        stock_id = next(
            node["id"]
            for node in graph.json()["nodes"]
            if node.get("code") == "600570.SH"
        )
        entity_detail = self.client.get(f"/api/knowledge/entities/{stock_id}")
        self.assertEqual(entity_detail.status_code, 200, entity_detail.text)
        self.assertTrue(entity_detail.json()["related_entities"])
        self.assertTrue(
            relation_fields.issubset(entity_detail.json()["related_entities"][0])
        )
        self.assertTrue(entity_detail.json()["documents"][0]["edges"])
        self.assertTrue(
            relation_fields.issubset(entity_detail.json()["documents"][0]["edges"][0])
        )

        document_detail = self.client.get(f"/api/knowledge/docs/{result['doc_id']}")
        self.assertEqual(document_detail.status_code, 200, document_detail.text)
        self.assertTrue(document_detail.json()["entities"])
        self.assertTrue(relation_fields.issubset(document_detail.json()["entities"][0]))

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
                ("get", "/api/knowledge/reindex/status"),
                ("post", "/api/knowledge/retry-failed"),
            ):
                response = getattr(client, method)(path)
                self.assertEqual(
                    response.status_code, 401, (method, path, response.text)
                )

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

    def test_reindex_is_idempotent(self) -> None:
        for name in (
            "multi-market-2026-09-08.md",
            "fund-ambiguity.md",
            "name-and-concept.md",
        ):
            self._copy_fixture(name)
        first = self.client.post("/api/knowledge/reindex")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertTrue(first.json()["started"])
        self.assertEqual(first.json()["status"], "running")
        first_status = self._wait_for_reindex_status()
        self.assertEqual(first_status["progress"]["scanned"], 3)
        self.assertEqual(first_status["last_summary"]["added"], 3)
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
        self.assertTrue(second.json()["started"])
        second_status = self._wait_for_reindex_status()
        self.assertEqual(second_status["progress"]["scanned"], 3)
        self.assertEqual(second_status["last_summary"]["added"], 0)
        self.assertEqual(second_status["last_summary"]["skipped"], 3)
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

    def test_reindex_status_prevents_duplicate_background_jobs(self) -> None:
        entered = threading.Event()
        both_users_entered = threading.Event()
        release = threading.Event()
        call_lock = threading.Lock()
        call_count = 0
        summary = {
            "started": True,
            "scanned": 1,
            "added": 1,
            "updated": 0,
            "skipped": 0,
            "failed": 0,
        }

        def blocked_reindex(_user_id, *, progress_callback=None):
            nonlocal call_count
            if progress_callback is not None:
                progress_callback(
                    {key: summary[key] for key in summary if key != "started"}
                )
            with call_lock:
                call_count += 1
                entered.set()
                if call_count == 2:
                    both_users_entered.set()
            if not release.wait(timeout=3):
                raise TimeoutError("test did not release reindex worker")
            return summary

        try:
            with patch(
                "app.knowledge.reindex_user_documents",
                side_effect=blocked_reindex,
            ) as reindex:
                first = self.client.post("/api/knowledge/reindex")
                self.assertEqual(first.status_code, 200, first.text)
                self.assertTrue(first.json()["started"])
                self.assertEqual(first.json()["status"], "running")
                self.assertTrue(entered.wait(timeout=1))

                running = self.client.get("/api/knowledge/reindex/status")
                self.assertEqual(running.status_code, 200, running.text)
                self.assertTrue(running.json()["running"])
                self.assertTrue(running.json()["busy"])
                self.assertEqual(running.json()["progress"]["scanned"], 1)

                duplicate = self.client.post("/api/knowledge/reindex")
                self.assertEqual(duplicate.status_code, 200, duplicate.text)
                self.assertFalse(duplicate.json()["started"])
                self.assertEqual(duplicate.json()["status"], "running")
                self.assertEqual(reindex.call_count, 1)

                self.current_user = {"id": self.user_b, "role": "user"}
                other_user = self.client.post("/api/knowledge/reindex")
                self.assertEqual(other_user.status_code, 200, other_user.text)
                self.assertTrue(other_user.json()["started"])
                self.assertEqual(other_user.json()["status"], "running")
                self.assertTrue(both_users_entered.wait(timeout=1))
                self.assertEqual(reindex.call_count, 2)

                release.set()
                self.current_user = {"id": self.user_a, "role": "user"}
                completed = self._wait_for_reindex_status()
                self.assertFalse(completed["running"])
                self.assertFalse(completed["busy"])
                self.assertIsNotNone(completed["started_at"])
                self.assertIsNotNone(completed["finished_at"])
                self.assertEqual(completed["last_summary"], summary)
                self.current_user = {"id": self.user_b, "role": "user"}
                other_completed = self._wait_for_reindex_status()
                self.assertEqual(other_completed["last_summary"], summary)
        finally:
            release.set()
            self.current_user = {"id": self.user_a, "role": "user"}


if __name__ == "__main__":
    unittest.main()
