"""Knowledge graph extraction, idempotency, reindex, and isolation tests."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("MYFUND_DB_NAME", "myfund_test_local")
os.environ.setdefault("MYFUND_TEST_RESET", "1")
os.environ.setdefault("MYFUND_ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")
os.environ["MYFUND_KG_RELATION_OFF"] = "1"

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.artifacts import write_artifact
from app.auth import get_current_user
from app.db import get_conn, init_db, table_columns
from app.knowledge import (
    _clear_catalog_cache,
    _split_markdown_blocks,
    build_co_occur_evidence,
    ingest_markdown_doc,
)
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
                "DELETE FROM security_catalog "
                "WHERE code IN (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "600570",
                    "00700",
                    "AAPL",
                    "510300",
                    "000001",
                    "AI",
                    "ARR",
                    "B",
                    "NVDA",
                    "TSLA",
                    "AVGO",
                    "AMD",
                ),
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
                ("AI", "C3.ai", "us", "US", "NYSE"),
                ("ARR", "ARMOUR Residential", "us", "US", "NYSE"),
                ("B", "Barnes Group", "us", "US", "NYSE"),
                ("NVDA", "英伟达", "us", "US", "NASDAQ"),
                ("TSLA", "特斯拉", "us", "US", "NASDAQ"),
                ("AVGO", "博通", "us", "US", "NASDAQ"),
                ("AMD", "超威半导体", "us", "US", "NASDAQ"),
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

    def _co_occurs(self) -> dict[frozenset[tuple[str, str]], dict]:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT edge.weight, edge.doc_ids, "
                "source.entity_type AS source_type, source.code AS source_code, "
                "source.name AS source_name, target.entity_type AS target_type, "
                "target.code AS target_code, target.name AS target_name "
                "FROM knowledge_edge edge "
                "JOIN knowledge_entity source ON source.id = edge.source_id "
                "AND source.user_id = edge.user_id "
                "JOIN knowledge_entity target ON target.id = edge.target_id "
                "AND target.user_id = edge.user_id "
                "WHERE edge.user_id = ? AND edge.rel_type = 'co_occur'",
                (self.user_a,),
            ).fetchall()
        return {
            frozenset(
                (
                    (row["source_type"], row["source_code"] or row["source_name"]),
                    (row["target_type"], row["target_code"] or row["target_name"]),
                )
            ): dict(row)
            for row in rows
        }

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

    def test_schema_registered_and_sqlite_tables_exist(self) -> None:
        self.assertTrue(
            {"knowledge_doc", "knowledge_entity", "knowledge_edge"}.issubset(
                set(MYSQL_TABLES)
            )
        )
        self.assertIn("CREATE TABLE IF NOT EXISTS knowledge_doc", MYSQL_SCHEMA)
        self.assertIn("relation_pending INT NOT NULL DEFAULT 0", MYSQL_SCHEMA)
        self.assertIn("relation_note TEXT NULL", MYSQL_SCHEMA)
        self.assertIn("relation_type VARCHAR(32) NULL", MYSQL_SCHEMA)
        self.assertIn("relation_checked INT NOT NULL DEFAULT 0", MYSQL_SCHEMA)
        with get_conn() as conn:
            for table in ("knowledge_doc", "knowledge_entity", "knowledge_edge"):
                self.assertTrue(table_columns(conn, table))
            self.assertIn("relation_pending", table_columns(conn, "knowledge_doc"))
            self.assertTrue(
                {"relation_note", "relation_type", "relation_checked"}.issubset(
                    table_columns(conn, "knowledge_edge")
                )
            )

    def test_extracts_narrative_entities_and_metadata(self) -> None:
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
        self.assertNotIn(("industry", "半导体行业"), names)
        # L1b extracts entities only from eligible narrative blocks; the date
        # remains document metadata because it appears only in the heading.
        self.assertNotIn(("date", "2026-09-08"), names)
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

    def test_chinese_abbreviations_do_not_shadow_real_us_tickers(self) -> None:
        rel_path, abs_path = self._copy_fixture("chinese-abbreviations.md")
        result = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(result["status"], "done", result)

        us_codes = {
            code for entity_type, code in self._entities() if entity_type == "us"
        }
        self.assertTrue({"NVDA", "AAPL", "TSLA", "AVGO", "AMD"}.issubset(us_codes))
        self.assertTrue({"AI", "ARR", "B"}.isdisjoint(us_codes))

    def test_ambiguous_000001_uses_fund_context(self) -> None:
        rel_path, abs_path = self._copy_fixture("fund-ambiguity.md")
        result = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(result["status"], "done", result)
        entities = self._entities()
        self.assertIn(("fund", "000001"), entities)
        self.assertNotIn(("stock", "000001.SZ"), entities)

    def test_pure_table_creates_no_entities_or_edges(self) -> None:
        rel_path, abs_path = self._copy_fixture("pure-table.md")
        result = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(result["status"], "done", result)
        self.assertEqual(result["entity_count"], 0)
        self.assertEqual(self._entities(), {})
        with get_conn() as conn:
            edge_count = conn.execute(
                "SELECT COUNT(*) AS n FROM knowledge_edge WHERE user_id = ?",
                (self.user_a,),
            ).fetchone()["n"]
        self.assertEqual(edge_count, 0)
        self.assertEqual(self._co_occurs(), {})

    def test_narrative_co_occurs_only_within_same_paragraph(self) -> None:
        rel_path, abs_path = self._copy_fixture("narrative-blocks.md")
        result = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(result["status"], "done", result)

        entities = self._entities()
        self.assertEqual(
            set(entities),
            {
                ("stock", "600570.SH"),
                ("hk", "00700.HK"),
                ("us", "AAPL"),
            },
        )
        with get_conn() as conn:
            mention_edges = conn.execute(
                "SELECT COUNT(*) AS n FROM knowledge_edge "
                "WHERE user_id = ? AND rel_type = 'mentions'",
                (self.user_a,),
            ).fetchone()["n"]
        self.assertEqual(mention_edges, 3)
        pairs = self._co_occurs()
        expected_pair = frozenset((("stock", "600570.SH"), ("hk", "00700.HK")))
        self.assertEqual(set(pairs), {expected_pair})
        self.assertEqual(pairs[expected_pair]["weight"], 1)
        self.assertEqual(
            json.loads(pairs[expected_pair]["doc_ids"]), [result["doc_id"]]
        )

    def test_co_occur_evidence_is_bounded_to_one_block(self) -> None:
        first_key = ("stock", "600570.SH")
        second_key = ("hk", "00700.HK")
        aliases = {
            first_key: ("恒生电子",),
            second_key: ("腾讯控股",),
        }
        same_block = "恒生电子与腾讯控股共同受益于金融科技投入增长。"
        evidence = build_co_occur_evidence(same_block, aliases)
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0][:2], (second_key, first_key))
        self.assertIn("恒生电子", evidence[0][2])
        self.assertIn("腾讯控股", evidence[0][2])
        self.assertLessEqual(len(evidence[0][2]), 200)

        long_evidence = build_co_occur_evidence(
            "恒生电子" + "中" * 300 + "腾讯控股",
            aliases,
        )
        self.assertEqual(len(long_evidence), 1)
        self.assertIn("恒生电子", long_evidence[0][2])
        self.assertIn("腾讯控股", long_evidence[0][2])
        self.assertLessEqual(len(long_evidence[0][2]), 200)

        cross_block = "恒生电子在第一个段落单独讨论。\n\n腾讯控股在第二段单独讨论。"
        cross_evidence = [
            item
            for block in _split_markdown_blocks(cross_block)
            if block.co_occur_eligible
            for item in build_co_occur_evidence(block.text, aliases)
        ]
        self.assertEqual(cross_evidence, [])

    def test_mixed_table_only_links_entities_repeated_in_narrative(self) -> None:
        rel_path, abs_path = self._copy_fixture("table-and-narrative.md")
        result = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(result["status"], "done", result)

        entities = self._entities()
        self.assertEqual(
            set(entities),
            {("stock", "600570.SH"), ("us", "AAPL")},
        )
        self.assertNotIn(("hk", "00700.HK"), entities)
        for entity in entities.values():
            self.assertEqual(entity["doc_count"], 1)
            self.assertEqual(entity["mention_total"], 3)
        pairs = self._co_occurs()
        expected_pair = frozenset((("stock", "600570.SH"), ("us", "AAPL")))
        self.assertEqual(set(pairs), {expected_pair})
        self.assertEqual(pairs[expected_pair]["weight"], 1)
        self.assertEqual(
            json.loads(pairs[expected_pair]["doc_ids"]), [result["doc_id"]]
        )

    def test_flat_list_creates_no_entities(self) -> None:
        rel_path, abs_path = self._copy_fixture("flat-list.md")
        result = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(result["status"], "done", result)
        self.assertEqual(result["entity_count"], 0)
        self.assertEqual(self._entities(), {})
        self.assertEqual(self._co_occurs(), {})

    def test_reextract_removes_previous_document_co_occurrence(self) -> None:
        rel_path, abs_path = self._copy_fixture("narrative-blocks.md")
        first = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(first["status"], "done", first)
        self.assertEqual(len(self._co_occurs()), 1)

        shutil.copyfile(FIXTURES / "pure-table.md", abs_path)
        second = ingest_markdown_doc(self.user_a, rel_path, abs_path)
        self.assertEqual(second["status"], "done", second)
        self.assertFalse(second["created"])
        self.assertEqual(second["entity_count"], 0)
        self.assertEqual(self._co_occurs(), {})
        self.assertEqual(self._entities(), {})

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
        anchored = self._entities()[("us", "AAPL")]
        self.assertEqual(anchored["doc_count"], 0)
        self.assertEqual(anchored["mention_total"], 0)

    def test_task_symbols_co_occur_only_when_present_in_narrative(self) -> None:
        rel_path = f"{self.user_a}/artifacts/task-symbol-blocks.md"
        abs_path = Path(config.ARTIFACTS_ROOT) / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_text(
            "# 任务锚点\n\n"
            "| 代码 | 备注 |\n"
            "| --- | --- |\n"
            "| TSLA | 仅在表格 |\n\n"
            "恒生电子与 MSFT 在自然语言段落中被同时讨论。\n",
            encoding="utf-8",
        )
        with get_conn() as conn:
            cursor = conn.execute(
                "INSERT INTO automation_task "
                "(user_id, name, description, task_type, schedule_type, "
                "schedule_value, symbols, enabled, status, proposal, clarification, "
                "timezone, rejected_reason, definition, source, definition_version) "
                "VALUES (?, '任务锚点块', '', 'watch', 'daily', '09:00', ?, 1, "
                "'active', '{}', '[]', 'Asia/Shanghai', '', '{}', 'custom', 0)",
                (self.user_a, '["MSFT", "TSLA"]'),
            )
            task_id = int(cursor.lastrowid)

        result = ingest_markdown_doc(self.user_a, rel_path, abs_path, task_id=task_id)
        self.assertEqual(result["status"], "done", result)
        pairs = self._co_occurs()
        expected_pair = frozenset((("stock", "600570.SH"), ("us", "MSFT")))
        self.assertEqual(set(pairs), {expected_pair})
        entities = self._entities()
        self.assertEqual(entities[("us", "MSFT")]["mention_total"], 0)
        self.assertEqual(entities[("us", "TSLA")]["mention_total"], 0)

    def test_task_symbol_only_entity_survives_reextract(self) -> None:
        rel_path, abs_path = self._copy_fixture("pure-table.md")
        with get_conn() as conn:
            cursor = conn.execute(
                "INSERT INTO automation_task "
                "(user_id, name, description, task_type, schedule_type, "
                "schedule_value, symbols, enabled, status, proposal, clarification, "
                "timezone, rejected_reason, definition, source, definition_version) "
                "VALUES (?, '仅锚点', '', 'watch', 'daily', '09:00', ?, 1, "
                "'active', '{}', '[]', 'Asia/Shanghai', '', '{}', 'custom', 0)",
                (self.user_a, '["AAPL"]'),
            )
            task_id = int(cursor.lastrowid)

        first = ingest_markdown_doc(self.user_a, rel_path, abs_path, task_id=task_id)
        self.assertEqual(first["status"], "done", first)
        self.assertEqual(first["entity_count"], 1)
        entity_before = self._entities()[("us", "AAPL")]
        self.assertEqual(entity_before["doc_count"], 0)
        self.assertEqual(entity_before["mention_total"], 0)

        abs_path.write_text("# 重抽\n\n- 600570.SH\n", encoding="utf-8")
        second = ingest_markdown_doc(self.user_a, rel_path, abs_path, task_id=task_id)
        self.assertEqual(second["status"], "done", second)
        self.assertFalse(second["created"])
        self.assertEqual(second["entity_count"], 1)
        entity_after = self._entities()[("us", "AAPL")]
        self.assertEqual(entity_after["id"], entity_before["id"])
        self.assertEqual(entity_after["doc_count"], 0)
        self.assertEqual(entity_after["mention_total"], 0)
        with get_conn() as conn:
            edges = conn.execute(
                "SELECT rel_type, weight FROM knowledge_edge "
                "WHERE user_id = ? AND target_kind = 'entity' AND target_id = ?",
                (self.user_a, entity_after["id"]),
            ).fetchall()
        self.assertEqual(
            [(row["rel_type"], row["weight"]) for row in edges], [("task_symbol", 10)]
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
