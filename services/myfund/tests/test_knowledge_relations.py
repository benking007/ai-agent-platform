"""L3 semantic relation judgment and schema migration tests."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault("MYFUND_DB_NAME", "myfund_test_local")
os.environ.setdefault("MYFUND_TEST_RESET", "1")
os.environ.setdefault("MYFUND_ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")
os.environ["MYFUND_KG_RELATION_OFF"] = "1"

from app import config
from app.db import get_conn, init_db, table_columns
from app.knowledge import (
    _clear_catalog_cache,
    ingest_markdown_doc,
    retry_pending_relation_documents,
)
from app.knowledge_relations import (
    RelationJudgmentError,
    _extract_json_array,
    judge_co_occur_pairs,
    relation_concurrency,
)


class KnowledgeRelationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory(prefix="myfund-relations-")
        self.previous_artifacts_root = config.ARTIFACTS_ROOT
        config.ARTIFACTS_ROOT = Path(self.temp_dir.name)
        with get_conn() as conn:
            conn.execute("DELETE FROM knowledge_edge")
            conn.execute("DELETE FROM knowledge_entity")
            conn.execute("DELETE FROM knowledge_doc")
            conn.execute(
                "DELETE FROM watchlist_item WHERE user_id IN "
                "(SELECT id FROM user WHERE username = 'knowledge_relations')"
            )
            conn.execute(
                "DELETE FROM security_catalog WHERE code IN (?, ?)",
                ("600570", "00700"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO user (username, password_hash) VALUES (?, ?)",
                ("knowledge_relations", "test"),
            )
            self.user_id = int(
                conn.execute(
                    "SELECT id FROM user WHERE username = ?",
                    ("knowledge_relations",),
                ).fetchone()["id"]
            )
            conn.executemany(
                "INSERT INTO security_catalog "
                "(code, name, type, market, exchange, kw) "
                "VALUES (?, ?, ?, ?, ?, '')",
                (
                    ("600570", "恒生电子", "stock", "CN", "XSHG"),
                    ("00700", "腾讯控股", "hk", "HK", "HKEX"),
                ),
            )
            updated = conn.execute(
                "UPDATE model SET enabled = 1, base_url = ?, api_key = ? "
                "WHERE `key` = 'flash'",
                ("https://llm.invalid/v1", "test-key"),
            )
            self.assertEqual(updated.rowcount, 1)
        _clear_catalog_cache()

    def tearDown(self) -> None:
        config.ARTIFACTS_ROOT = self.previous_artifacts_root
        self.temp_dir.cleanup()

    def _document(self) -> tuple[str, Path]:
        rel_path = f"{self.user_id}/artifacts/relation.md"
        path = Path(config.ARTIFACTS_ROOT) / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "# 金融科技\n\n恒生电子与腾讯控股共同服务金融机构数字化转型。\n",
            encoding="utf-8",
        )
        return rel_path, path

    def _edge(self):
        with get_conn() as conn:
            return conn.execute(
                "SELECT * FROM knowledge_edge "
                "WHERE user_id = ? AND rel_type = 'co_occur'",
                (self.user_id,),
            ).fetchone()

    def _pending(self) -> int:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT relation_pending FROM knowledge_doc WHERE user_id = ?",
                (self.user_id,),
            ).fetchone()
        return int(row["relation_pending"])

    @staticmethod
    def _verdict(related: bool):
        def judge(_backend_key, _doc_context, pairs):
            first, second, _evidence = pairs[0]
            return [
                {
                    "a": first["ref"],
                    "b": second["ref"],
                    "related": related,
                    "relation_type": "peer" if related else None,
                    "reason": "两家公司共同服务金融机构数字化转型。"
                    if related
                    else None,
                    "confidence": 0.93 if related else 0.18,
                }
            ]

        return judge

    @staticmethod
    def _candidate_pair():
        return (
            {"ref": "stock:600570", "entity_type": "stock", "name": "恒生电子"},
            {"ref": "hk:00700", "entity_type": "hk", "name": "腾讯控股"},
            "恒生电子与腾讯控股共同服务金融机构数字化转型。",
        )

    @staticmethod
    def _valid_llm_content() -> str:
        return json.dumps(
            [
                {
                    "a": "stock:600570",
                    "b": "hk:00700",
                    "related": True,
                    "relation_type": "peer",
                    "reason": "两家公司共同服务金融机构数字化转型。",
                    "confidence": 0.93,
                }
            ],
            ensure_ascii=False,
        )

    def test_related_verdict_builds_checked_edge_with_note(self) -> None:
        rel_path, path = self._document()
        with (
            patch.dict(os.environ, {"MYFUND_KG_RELATION_OFF": "0"}),
            patch(
                "app.knowledge.judge_co_occur_pairs_sync",
                side_effect=self._verdict(True),
            ),
        ):
            result = ingest_markdown_doc(self.user_id, rel_path, path)

        self.assertEqual(result["status"], "done", result)
        self.assertFalse(result["relation_pending"])
        edge = self._edge()
        self.assertIsNotNone(edge)
        self.assertEqual(edge["relation_type"], "peer")
        self.assertEqual(edge["relation_note"], "两家公司共同服务金融机构数字化转型。")
        self.assertEqual(edge["relation_checked"], 1)

    def test_unrelated_verdict_does_not_build_edge(self) -> None:
        rel_path, path = self._document()
        with (
            patch.dict(os.environ, {"MYFUND_KG_RELATION_OFF": "0"}),
            patch(
                "app.knowledge.judge_co_occur_pairs_sync",
                side_effect=self._verdict(False),
            ),
        ):
            result = ingest_markdown_doc(self.user_id, rel_path, path)

        self.assertEqual(result["status"], "done", result)
        self.assertIsNone(self._edge())
        self.assertEqual(self._pending(), 0)

    def test_judge_exception_marks_document_pending_without_edge(self) -> None:
        rel_path, path = self._document()
        with (
            patch.dict(os.environ, {"MYFUND_KG_RELATION_OFF": "0"}),
            patch(
                "app.knowledge.judge_co_occur_pairs_sync",
                side_effect=TimeoutError("mock timeout"),
            ),
        ):
            result = ingest_markdown_doc(self.user_id, rel_path, path)

        self.assertEqual(result["status"], "done", result)
        self.assertTrue(result["relation_pending"])
        self.assertIsNone(self._edge())
        self.assertEqual(self._pending(), 1)

    def test_bad_json_marks_document_pending_without_edge(self) -> None:
        rel_path, path = self._document()
        with (
            patch.dict(os.environ, {"MYFUND_KG_RELATION_OFF": "0"}),
            patch(
                "app.knowledge_relations.chat_completion",
                new=AsyncMock(return_value={"content": "```json\n[]\n```"}),
            ),
        ):
            result = ingest_markdown_doc(self.user_id, rel_path, path)

        self.assertEqual(result["status"], "done", result)
        self.assertTrue(result["relation_pending"])
        self.assertIsNone(self._edge())
        self.assertEqual(self._pending(), 1)

    def test_extract_json_array_handles_fences_and_affixes(self) -> None:
        expected = '[{"a": 1}]'
        responses = (
            f"```json\n{expected}\n```",
            f"```JSON\n{expected}\n```",
            f"```\n{expected}\n```",
            f"以下是判定结果：\n```json\n{expected}\n```\n请查收。",
        )
        for response in responses:
            with self.subTest(response=response):
                self.assertEqual(_extract_json_array(response), expected)

    def test_judge_accepts_fenced_json(self) -> None:
        mocked = AsyncMock(
            return_value={"content": f"```json\n{self._valid_llm_content()}\n```"}
        )
        with patch("app.knowledge_relations.chat_completion", new=mocked):
            verdicts = asyncio.run(
                judge_co_occur_pairs("flash", "文档上下文", [self._candidate_pair()])
            )

        self.assertTrue(verdicts[0]["related"])
        self.assertEqual(verdicts[0]["relation_type"], "peer")
        self.assertEqual(mocked.await_count, 1)

    def test_judge_retries_once_after_bad_json(self) -> None:
        mocked = AsyncMock(
            side_effect=[
                {"content": "not json"},
                {"content": self._valid_llm_content()},
            ]
        )
        with patch("app.knowledge_relations.chat_completion", new=mocked):
            verdicts = asyncio.run(
                judge_co_occur_pairs("flash", "文档上下文", [self._candidate_pair()])
            )

        self.assertTrue(verdicts[0]["related"])
        self.assertEqual(mocked.await_count, 2)

    def test_judge_raises_after_two_bad_json_responses(self) -> None:
        mocked = AsyncMock(
            side_effect=[{"content": "not json"}, {"content": "still not json"}]
        )
        with (
            patch("app.knowledge_relations.chat_completion", new=mocked),
            self.assertRaises(RelationJudgmentError),
        ):
            asyncio.run(
                judge_co_occur_pairs("flash", "文档上下文", [self._candidate_pair()])
            )

        self.assertEqual(mocked.await_count, 2)

    def test_judge_splits_more_than_eighty_pairs(self) -> None:
        pairs = [
            (
                {"ref": f"entity:{index}", "entity_type": "stock", "name": "甲"},
                {
                    "ref": f"entity:{index + 100}",
                    "entity_type": "stock",
                    "name": "乙",
                },
                "甲与乙属于同一产业主题。",
            )
            for index in range(81)
        ]

        def completion(_backend_key, messages, **kwargs):
            payload = json.loads(messages[1]["content"])
            verdicts = [
                {
                    "a": item["a"]["ref"],
                    "b": item["b"]["ref"],
                    "related": True,
                    "relation_type": "same_concept",
                    "reason": "两者属于同一产业主题。",
                    "confidence": 0.9,
                }
                for item in payload["candidate_pairs"]
            ]
            self.assertEqual(kwargs["temperature"], 0)
            return {"content": json.dumps(verdicts, ensure_ascii=False)}

        mocked = AsyncMock(side_effect=completion)
        with patch("app.knowledge_relations.chat_completion", new=mocked):
            verdicts = asyncio.run(judge_co_occur_pairs("flash", "文档上下文", pairs))

        self.assertEqual(len(verdicts), 81)
        self.assertEqual(mocked.await_count, 2)

    def test_relation_concurrency_is_configurable_and_capped(self) -> None:
        for configured, expected in (
            ("invalid", 3),
            ("0", 1),
            ("2", 2),
            ("99", 5),
        ):
            with (
                self.subTest(configured=configured),
                patch.dict(
                    os.environ,
                    {"MYFUND_KG_RELATION_CONCURRENCY": configured},
                ),
            ):
                self.assertEqual(relation_concurrency(), expected)

    def test_distinct_documents_reach_relation_judge_concurrently(self) -> None:
        documents = []
        for index in range(2):
            rel_path = f"{self.user_id}/artifacts/relation-{index}.md"
            path = Path(config.ARTIFACTS_ROOT) / rel_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                "# 金融科技\n\n恒生电子与腾讯控股共同服务金融机构数字化转型。\n",
                encoding="utf-8",
            )
            documents.append((rel_path, path))

        barrier = threading.Barrier(2)

        def concurrent_judge(_backend_key, _doc_context, pairs):
            barrier.wait(timeout=2)
            return [
                {
                    "a": first["ref"],
                    "b": second["ref"],
                    "related": True,
                    "relation_type": "peer",
                    "reason": "两家公司共同服务金融机构数字化转型。",
                    "confidence": 0.93,
                }
                for first, second, _evidence in pairs
            ]

        with (
            patch.dict(os.environ, {"MYFUND_KG_RELATION_OFF": "0"}),
            patch(
                "app.knowledge.judge_co_occur_pairs_sync",
                side_effect=concurrent_judge,
            ),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            futures = [
                executor.submit(ingest_markdown_doc, self.user_id, rel_path, path)
                for rel_path, path in documents
            ]
            results = [future.result(timeout=4) for future in futures]

        self.assertTrue(all(result["status"] == "done" for result in results))
        self.assertTrue(
            all(not result["relation_pending"] for result in results),
            results,
        )
        edge = self._edge()
        self.assertIsNotNone(edge)
        self.assertEqual(edge["weight"], 2)
        self.assertEqual(len(json.loads(edge["doc_ids"])), 2)

    def test_disabled_switch_falls_back_to_unchecked_edge(self) -> None:
        rel_path, path = self._document()
        with (
            patch.dict(os.environ, {"MYFUND_KG_RELATION_OFF": "1"}),
            patch("app.knowledge.judge_co_occur_pairs_sync") as judge,
        ):
            result = ingest_markdown_doc(self.user_id, rel_path, path)

        self.assertEqual(result["status"], "done", result)
        judge.assert_not_called()
        edge = self._edge()
        self.assertIsNotNone(edge)
        self.assertIsNone(edge["relation_note"])
        self.assertIsNone(edge["relation_type"])
        self.assertEqual(edge["relation_checked"], 0)
        self.assertEqual(self._pending(), 0)

    def test_unavailable_model_falls_back_to_unchecked_edge(self) -> None:
        rel_path, path = self._document()
        with get_conn() as conn:
            conn.execute("UPDATE model SET api_key = '' WHERE `key` = 'flash'")
        with (
            patch.dict(os.environ, {"MYFUND_KG_RELATION_OFF": "0"}),
            patch("app.knowledge.judge_co_occur_pairs_sync") as judge,
        ):
            result = ingest_markdown_doc(self.user_id, rel_path, path)

        self.assertEqual(result["status"], "done", result)
        judge.assert_not_called()
        edge = self._edge()
        self.assertIsNotNone(edge)
        self.assertEqual(edge["relation_checked"], 0)
        self.assertEqual(self._pending(), 0)

    def test_reextract_unrelated_removes_previous_co_occurrence(self) -> None:
        rel_path, path = self._document()
        with patch.dict(os.environ, {"MYFUND_KG_RELATION_OFF": "1"}):
            first = ingest_markdown_doc(self.user_id, rel_path, path)
        self.assertEqual(first["status"], "done", first)
        self.assertIsNotNone(self._edge())

        path.write_text(
            "# 金融科技\n\n恒生电子与腾讯控股出现在更新后的同一段材料中。\n",
            encoding="utf-8",
        )
        with (
            patch.dict(os.environ, {"MYFUND_KG_RELATION_OFF": "0"}),
            patch(
                "app.knowledge.judge_co_occur_pairs_sync",
                side_effect=self._verdict(False),
            ),
        ):
            second = ingest_markdown_doc(self.user_id, rel_path, path)

        self.assertEqual(second["status"], "done", second)
        self.assertFalse(second["created"])
        self.assertIsNone(self._edge())
        self.assertEqual(self._pending(), 0)

    def test_retry_pending_document_rebuilds_related_edge(self) -> None:
        rel_path, path = self._document()
        with (
            patch.dict(os.environ, {"MYFUND_KG_RELATION_OFF": "0"}),
            patch(
                "app.knowledge.judge_co_occur_pairs_sync",
                side_effect=TimeoutError("mock timeout"),
            ),
        ):
            first = ingest_markdown_doc(self.user_id, rel_path, path)
        self.assertTrue(first["relation_pending"])
        self.assertIsNone(self._edge())

        with (
            patch.dict(os.environ, {"MYFUND_KG_RELATION_OFF": "0"}),
            patch(
                "app.knowledge.judge_co_occur_pairs_sync",
                side_effect=self._verdict(True),
            ),
        ):
            summary = retry_pending_relation_documents(self.user_id)

        self.assertEqual(
            summary,
            {"scanned": 1, "updated": 1, "failed": 0, "remaining_pending": 0},
        )
        edge = self._edge()
        self.assertIsNotNone(edge)
        self.assertEqual(edge["relation_checked"], 1)
        self.assertEqual(edge["relation_type"], "peer")

    def test_sqlite_startup_migrates_legacy_knowledge_columns(self) -> None:
        with tempfile.TemporaryDirectory(prefix="myfund-relation-migration-") as root:
            legacy_path = Path(root) / "legacy.sqlite3"
            raw = sqlite3.connect(legacy_path)
            try:
                raw.executescript(
                    """
                    CREATE TABLE knowledge_doc (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL,
                        rel_path TEXT NOT NULL,
                        kind TEXT NOT NULL DEFAULT 'automation',
                        title TEXT,
                        task_id INTEGER,
                        run_id INTEGER,
                        doc_date TEXT,
                        sha256 TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'pending',
                        error TEXT,
                        entity_count INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT,
                        updated_at TEXT,
                        UNIQUE (user_id, rel_path)
                    );
                    CREATE TABLE knowledge_edge (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL,
                        source_id INTEGER NOT NULL,
                        target_id INTEGER NOT NULL,
                        source_kind TEXT NOT NULL,
                        target_kind TEXT NOT NULL,
                        rel_type TEXT NOT NULL,
                        weight INTEGER NOT NULL DEFAULT 1,
                        doc_ids TEXT,
                        created_at TEXT,
                        UNIQUE (
                            user_id, source_kind, source_id,
                            target_kind, target_id, rel_type
                        )
                    );
                    """
                )
                raw.commit()
            finally:
                raw.close()

            previous_db_path = config.DB_PATH
            config.DB_PATH = legacy_path
            try:
                init_db()
                init_db()
                with get_conn() as conn:
                    doc_columns = table_columns(conn, "knowledge_doc")
                    edge_columns = table_columns(conn, "knowledge_edge")
            finally:
                config.DB_PATH = previous_db_path

        self.assertIn("relation_pending", doc_columns)
        self.assertTrue(
            {"relation_note", "relation_type", "relation_checked"}.issubset(
                edge_columns
            )
        )


if __name__ == "__main__":
    unittest.main()
