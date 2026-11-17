# -*- coding: utf-8 -*-
"""SQLite connection ownership regressions."""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_previous_engine = os.environ.get("DB_ENGINE")
_previous_path = os.environ.get("DB_PATH")
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name

from app import config  # noqa: E402
from app.db import get_conn  # noqa: E402


def tearDownModule():
    if _previous_engine is None:
        os.environ.pop("DB_ENGINE", None)
    else:
        os.environ["DB_ENGINE"] = _previous_engine
    if _previous_path is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _previous_path
    try:
        os.unlink(_db.name)
    except FileNotFoundError:
        pass


class SqliteConnectionLifecycleTests(unittest.TestCase):
    def test_context_manager_closes_owned_connection(self):
        previous_engine = config.DB_ENGINE
        previous_path = config.DB_PATH
        config.DB_ENGINE = "sqlite"
        config.DB_PATH = _db.name
        self.addCleanup(setattr, config, "DB_ENGINE", previous_engine)
        self.addCleanup(setattr, config, "DB_PATH", previous_path)

        connection = get_conn()
        with connection as conn:
            conn.execute("CREATE TABLE lifecycle_test (id INTEGER PRIMARY KEY)")
        with self.assertRaises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")


if __name__ == "__main__":
    unittest.main()
