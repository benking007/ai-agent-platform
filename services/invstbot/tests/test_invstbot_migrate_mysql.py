"""Packaged migration CLI DDL against a disposable socket-only MariaDB."""
import os
import unittest

import test_mybot_research_mysql as mysql
from invstbot_api.migrate import apply_migrations,check_schema


@unittest.skipUnless(os.environ.get("MYBOT_RESEARCH_MYSQL_SOCKET"),"disposable socket-only MySQL not configured")
class MigrationMysqlTests(unittest.TestCase):
    connect=classmethod(mysql.ResearchMysqlTests.connect.__func__)
    tearDownClass=classmethod(mysql.ResearchMysqlTests.tearDownClass.__func__)

    @classmethod
    def setUpClass(cls):mysql.ResearchMysqlTests.setUpClass.__func__(cls)

    def test_complete_packaged_additive_migrations_and_readonly_index_check(self):
        with self.connect() as conn:
            with self.assertRaises(Exception):check_schema(conn)
            self.assertEqual(len(apply_migrations(conn)),5)
            self.assertEqual(len(apply_migrations(conn)),5)
            check_schema(conn)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0],5)
            conn.execute("ALTER TABLE invstbot_engine_delivery DROP INDEX idx_engine_delivery_queue")
            with self.assertRaisesRegex(RuntimeError,"required index missing"):check_schema(conn)
