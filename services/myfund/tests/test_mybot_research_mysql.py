"""Opt-in real MariaDB / MySQL 8 tests; only a fresh socket-only disposable QA instance.

MYBOT_RESEARCH_MYSQL_SOCKET must point below /private/tmp/mybot-research-qa.*.
No application credentials, TCP connection or existing database are used.
"""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
import uuid

import pymysql

from app.db_engine import MysqlConnection
from app.mybot_research_schema import research_schema
from app.mybot_research_state import read_research_state, save_research_result

_SOCKET = os.environ.get("MYBOT_RESEARCH_MYSQL_SOCKET", "")


def _supported_server(version: str) -> bool:
    return "MariaDB" in version or version.split(".", 1)[0] == "8"


def state(report="合成研究：利润假设待核验"):
    return {
        "schema_version": 1, "report": report, "models": [],
        "findings": {
            "schema_version": 1, "as_of": "2026-10-31", "sources": [], "evidence": [], "assumptions": [],
            "theses": [{"id": "demand", "statement": "合成需求判断", "status": "unverified", "evidence_ids": [], "assumption_ids": [], "what_must_be_true": ["订单稳定"], "invalidation_conditions": ["订单下滑"], "rationale": "合成测试缺证据，不是实际投资判断"}],
            "catalysts": [], "open_questions": [], "model_refs": [],
        },
    }


@unittest.skipUnless(_SOCKET, "opt-in disposable MariaDB/MySQL socket not configured")
class ResearchMysqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        socket = Path(_SOCKET).resolve()
        if socket.name != "mysqld.sock" or socket.parent.parent != Path("/private/tmp") or not socket.parent.name.startswith("mybot-research-qa."):
            raise ValueError("refusing a socket outside the new disposable research QA instance")
        cls.socket = str(socket)
        cls.root = pymysql.connect(unix_socket=cls.socket, user="root", password="", autocommit=True, charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor, connect_timeout=3, read_timeout=10, write_timeout=10)
        suffix = uuid.uuid4().hex[:10]
        cls.database = "myfund_test_research_" + suffix
        cls.username = "qa_research_" + suffix
        cls.password = uuid.uuid4().hex
        with cls.root.cursor() as cursor:
            cursor.execute("SELECT @@skip_networking AS disabled_tcp, VERSION() AS version")
            status = cursor.fetchone()
            # 生产是 MySQL 8（TDSQL 8.0.30），本地快测是 MariaDB；两者都接受，但必须 socket-only。
            if int(status["disabled_tcp"]) != 1 or not _supported_server(status["version"]):
                raise ValueError("instance must be socket-only MariaDB or MySQL 8")
            cls.server_version = status["version"]
            cursor.execute(f"CREATE DATABASE `{cls.database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
            cursor.execute(f"CREATE USER '{cls.username}'@'localhost' IDENTIFIED BY %s", (cls.password,))
            cursor.execute(f"GRANT ALL ON `{cls.database}`.* TO '{cls.username}'@'localhost'")
        with cls.connect() as connection:
            connection.execute("CREATE TABLE mybot(id BIGINT PRIMARY KEY,user_id BIGINT NOT NULL) ENGINE=InnoDB")
            connection.execute("CREATE TABLE mybot_run(id BIGINT PRIMARY KEY,user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,status VARCHAR(32) NOT NULL) ENGINE=InnoDB")
            connection.executescript_native(research_schema(mysql=True))

    @classmethod
    def tearDownClass(cls):
        try:
            with cls.root.cursor() as cursor:
                cursor.execute(f"DROP DATABASE `{cls.database}`")
                cursor.execute(f"DROP USER '{cls.username}'@'localhost'")
        finally:
            cls.root.close()

    @classmethod
    def connect(cls):
        raw = pymysql.connect(unix_socket=cls.socket, user=cls.username, password=cls.password, database=cls.database, charset="utf8mb4", autocommit=False, cursorclass=pymysql.cursors.DictCursor, connect_timeout=3, read_timeout=10, write_timeout=10)
        with raw.cursor() as cursor:
            cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute("SET SESSION innodb_lock_wait_timeout=5")
        return MysqlConnection(raw)

    def setUp(self):
        with self.connect() as connection:
            connection.execute("DELETE FROM mybot_research_revision")
            connection.execute("DELETE FROM mybot_run")
            connection.execute("DELETE FROM mybot")
            connection.execute("INSERT INTO mybot(id,user_id) VALUES(10,1),(20,2)")
            connection.execute("INSERT INTO mybot_run(id,user_id,bot_id,status) VALUES(100,1,10,'running'),(101,1,10,'running'),(102,1,10,'running'),(200,2,20,'running')")
        self.barrier = None
        self.run_lock_entered = None
        factory = self._factory
        self.patches = [patch("app.db.get_conn", side_effect=factory), patch("app.mybot_research_state.get_conn", side_effect=factory)]
        for replacement in self.patches:
            replacement.start()
            self.addCleanup(replacement.stop)

    def _factory(self):
        connection = self.connect()
        original = connection._run_once

        def execute(sql, params=None):
            if sql.strip() == "START TRANSACTION" and self.barrier is not None:
                self.barrier.wait(timeout=5)
            if "SELECT status FROM mybot_run" in sql and self.run_lock_entered is not None:
                self.run_lock_entered.set()
            result = original(sql, params)
            # This hook only matches the old, non-locking ownership read. It
            # cannot wait while holding the fixed FOR UPDATE ownership lock.
            if sql.strip() == "SELECT id FROM mybot WHERE id = ? AND user_id = ?" and self.barrier is not None:
                self.barrier.wait(timeout=5)
            return result

        connection._run_once = execute
        return connection

    @staticmethod
    def save(run_id=100, payload=None):
        return save_research_result(1, 10, run_id, topic_key="symbols:600519.sh", state=payload if payload is not None else state())

    def test_actual_mysql_ddl_engine_types_and_unique_indexes(self):
        with self.connect() as connection:
            ddl = connection.execute("SHOW CREATE TABLE mybot_research_revision").fetchone()
            self.assertIn("ENGINE=InnoDB", ddl["Create Table"])
            self.assertIn("mediumtext", ddl["Create Table"].lower())
            indexes = connection.execute("SHOW INDEX FROM mybot_research_revision").fetchall()
            unique_names = {row["Key_name"] for row in indexes if int(row["Non_unique"]) == 0}
            self.assertEqual(len(unique_names), 3)
            connection.executescript_native(research_schema(mysql=True))

    def test_save_read_unicode_idempotency_and_immutable_payload(self):
        first = self.save()
        same = self.save()
        self.assertEqual(same["id"], first["id"])
        with self.assertRaises(ValueError):
            self.save(payload=state("不得覆盖旧研究"))
        saved = read_research_state(1, 10, topic_key=first["topic_key"], version=1)
        self.assertEqual(json.loads(saved["text"])["report"], state()["report"])

    def test_real_mysql_sequential_version_and_stable_id_diff(self):
        self.save()
        changed = state()
        changed["findings"]["theses"][0]["statement"] = "新证据后的合成需求判断"
        second = self.save(101, changed)
        self.assertEqual(second["version"], 2)
        result = json.loads(read_research_state(1, 10, topic_key=second["topic_key"], version=2)["text"])
        self.assertEqual(result["previous_version"], 1)
        self.assertEqual(result["changes"]["conclusion_changed_ids"], ["demand"])

    def test_mysql_owner_run_isolation_and_pinned_pagination(self):
        payload = state("原始证据" * 100)
        first = self.save(payload=payload)
        head = read_research_state(1, 10, topic_key=first["topic_key"], version=1, limit=100)
        self.save(101, state("之后的新版本"))
        tail = read_research_state(1, 10, topic_key=first["topic_key"], version=1, offset=100)
        self.assertEqual(json.loads(head["text"] + tail["text"])["report"], payload["report"])
        self.assertFalse(read_research_state(2, 20, topic_key=first["topic_key"])["ok"])
        with self.assertRaises(ValueError):
            read_research_state(2, 10)
        with self.assertRaises(ValueError):
            save_research_result(1, 10, 200, topic_key="symbols:600519.sh", state=state())

    def test_concurrent_same_topic_versions_are_serialized_under_repeatable_read(self):
        # Force both ordinary ownership reads to establish their InnoDB
        # consistent-read view before either caller obtains the Bot row lock.
        self.barrier = threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.save, run_id) for run_id in (100, 101)]
            results = [future.result(timeout=12) for future in futures]
        self.assertEqual(sorted(item["version"] for item in results), [1, 2])
        self.assertEqual(len({item["id"] for item in results}), 2)

    def test_concurrent_retry_of_same_run_returns_one_immutable_revision(self):
        self.barrier = threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.save, 100) for _ in range(2)]
            results = [future.result(timeout=12) for future in futures]
        self.assertEqual(results[0]["id"], results[1]["id"])
        self.assertEqual(results[0]["version"], 1)
        with self.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM mybot_research_revision").fetchone()[0], 1)

    def test_cancel_row_lock_blocks_late_persist_and_sees_committed_failure(self):
        cancel = self.connect()
        try:
            cancel.execute("START TRANSACTION")
            cancel.execute("UPDATE mybot_run SET status='failed' WHERE id=100")
            self.run_lock_entered = threading.Event()
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.save)
                self.assertTrue(self.run_lock_entered.wait(timeout=4))
                with self.assertRaises(TimeoutError):
                    future.result(timeout=0.1)
                cancel.commit()
                with self.assertRaises(ValueError):
                    future.result(timeout=8)
            with self.connect() as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM mybot_research_revision").fetchone()[0], 0)
        finally:
            cancel.rollback()
            cancel.close()


if __name__ == "__main__":
    unittest.main()
