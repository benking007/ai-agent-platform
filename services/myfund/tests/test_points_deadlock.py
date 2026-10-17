# -*- coding: utf-8 -*-
"""同一 user 的积分闸门串行化，以及 MySQL 1213/1205 的事务级重试。"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev = {
    key: os.environ.get(key)
    for key in (
        "DB_PATH",
        "MYFUND_AGIM_ENABLED",
        "MYFUND_SCHEDULER_ENABLED",
        "MYFUND_ALLOW_DEV_SECRET",
    )
}
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["MYFUND_ALLOW_DEV_SECRET"] = "1"


def tearDownModule() -> None:
    for key, value in _prev.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    try:
        os.unlink(_db.name)
    except OSError:
        pass


from app.db import get_conn, init_db  # noqa: E402
from app.points import (  # noqa: E402
    InsufficientPointsError,
    adjust_points,
    ensure_points_for_run,
    get_balance,
    get_reserved,
    grant_signup,
    release_run_reservation,
)
from app import points as points_mod  # noqa: E402

_DEADLOCK = (
    1213,
    "Deadlock found when trying to get lock; try restarting transaction",
)
_LOCK_WAIT = (1205, "Lock wait timeout exceeded; try restarting transaction")


def _new_user() -> int:
    token = os.urandom(4).hex()
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash, email) VALUES (?, ?, ?)",
            (f"dead_{token}", "unused", f"dead_{token}@example.test"),
        )
        user_id = int(cur.lastrowid)
        grant_signup(user_id, conn=conn)
    return user_id


def _run_together(fns: list):
    ready = threading.Barrier(len(fns))
    errors: list[BaseException] = []
    results: list = []
    lock = threading.Lock()

    def wrap(fn):
        try:
            ready.wait(5)
            value = fn()
        except BaseException as exc:  # noqa: BLE001 - surface worker failures
            with lock:
                errors.append(exc)
            return
        with lock:
            results.append(value)

    threads = [
        threading.Thread(target=wrap, args=(fn,), daemon=True) for fn in fns
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(8)
    alive = [thread for thread in threads if thread.is_alive()]
    return results, errors, alive


class EnsureAccountLockModeTests(unittest.TestCase):
    def test_mysql_existing_row_takes_for_update_and_skips_insert(self):
        conn = _FakeConn(row={"user_id": 7})
        conn.executescript_native = lambda _script: None
        points_mod._ensure_account(conn, 7)
        joined = "\n".join(conn.sql)
        self.assertIn("FOR UPDATE", joined)
        self.assertNotIn("INSERT", joined)

    def test_mysql_missing_row_inserts_after_for_update(self):
        conn = _FakeConn(row=None)
        conn.executescript_native = lambda _script: None
        with patch.object(points_mod, "_has_reserved_column", return_value=True):
            points_mod._ensure_account(conn, 7)
        joined = "\n".join(conn.sql)
        self.assertIn("FOR UPDATE", joined)
        self.assertIn("INSERT OR IGNORE INTO user_point_account", joined)

    def test_sqlite_keeps_insert_or_ignore(self):
        conn = _FakeConn(row=None)
        with patch.object(points_mod, "_has_reserved_column", return_value=True):
            points_mod._ensure_account(conn, 7)
        joined = "\n".join(conn.sql)
        self.assertNotIn("FOR UPDATE", joined)
        self.assertIn("INSERT OR IGNORE INTO user_point_account", joined)


class UserAccountLockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def setUp(self) -> None:
        with points_mod._RESERVATIONS_LOCK:
            points_mod._RESERVATIONS.clear()

    def test_user_lock_is_reentrant(self):
        lock = points_mod._user_account_lock(999001)
        done: list[bool] = []

        def run() -> None:
            with lock:
                with lock:
                    done.append(True)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(done, [True])

    def test_two_threads_same_user_do_not_overlap_or_fail(self):
        user_id = _new_user()
        state = {"active": 0, "peak": 0}
        guard = threading.Lock()
        real = points_mod._lock_account

        def spy(conn, uid):
            with guard:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            try:
                import time

                time.sleep(0.15)
                return real(conn, uid)
            finally:
                with guard:
                    state["active"] -= 1

        def gate(ref):
            return ensure_points_for_run(
                user_id,
                "workflow",
                "flash",
                reserve=True,
                ref_id=ref,
            )

        with patch.object(points_mod, "_lock_account", spy):
            results, errors, alive = _run_together(
                [
                    lambda: gate("workflow-task:125"),
                    lambda: gate("workflow-task:141"),
                ]
            )
        self.assertEqual(alive, [])
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(state["peak"], 1)
        reserved = get_reserved(user_id)
        self.assertEqual(reserved, results[0].points + results[1].points)
        self.assertGreater(release_run_reservation("workflow-task:125"), 0)
        self.assertGreater(release_run_reservation("workflow-task:141"), 0)
        self.assertEqual(get_reserved(user_id), 0)

    def test_same_ref_concurrent_reserves_once(self):
        user_id = _new_user()

        def gate():
            return ensure_points_for_run(
                user_id,
                "workflow",
                "flash",
                reserve=True,
                ref_id="workflow-task:same",
            )

        results, errors, alive = _run_together([gate, gate])
        self.assertEqual(alive, [])
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(get_reserved(user_id), results[0].points)
        release_run_reservation("workflow-task:same")

    def test_different_users_are_not_on_one_global_lock(self):
        first = _new_user()
        second = _new_user()
        entered = threading.Barrier(2)
        real = points_mod._ensure_points_for_run_locked

        def spy(user_id, surface, model_key, *, hint=None, reserve=False, ref_id=None):
            # 屏障放在任何 SQL 之前。SQLite 写锁会把两个连接串行化，不能用它判断进程锁。
            entered.wait(3)
            return real(
                user_id,
                surface,
                model_key,
                hint=hint,
                reserve=reserve,
                ref_id=ref_id,
            )

        def gate(user_id, ref):
            return ensure_points_for_run(
                user_id, "aux", "flash", reserve=True, ref_id=ref
            )

        with patch.object(points_mod, "_ensure_points_for_run_locked", spy):
            results, errors, alive = _run_together(
                [
                    lambda: gate(first, "aux-user-a"),
                    lambda: gate(second, "aux-user-b"),
                ]
            )
        self.assertEqual(alive, [])
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertIsNot(
            points_mod._user_account_lock(first),
            points_mod._user_account_lock(second),
        )
        release_run_reservation("aux-user-a")
        release_run_reservation("aux-user-b")


class InnodbLockRetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def setUp(self) -> None:
        with points_mod._RESERVATIONS_LOCK:
            points_mod._RESERVATIONS.clear()

    def test_1213_then_retry_reserves_once(self):
        user_id, estimate, calls, sleeps = self._flaky_lock(_DEADLOCK, fail_times=1)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(sleeps, [0.05])
        self.assertEqual(get_reserved(user_id), estimate.points)
        self.assertEqual(get_balance(user_id), estimate.balance)
        self.assertEqual(
            points_mod._RESERVATIONS["retry-1213"],
            (user_id, estimate.points),
        )
        release_run_reservation("retry-1213")

    def test_1205_then_retry_reserves_once(self):
        user_id, estimate, calls, sleeps = self._flaky_lock(
            _LOCK_WAIT, fail_times=1, ref="retry-1205"
        )
        self.assertEqual(calls["n"], 2)
        self.assertEqual(sleeps, [0.05])
        self.assertEqual(get_reserved(user_id), estimate.points)
        release_run_reservation("retry-1205")

    def test_retry_after_reserve_sql_does_not_double_reserve(self):
        user_id = _new_user()
        before = get_balance(user_id)
        calls = {"n": 0}
        real = points_mod._add_reserved

        def flaky(conn, uid, pts):
            calls["n"] += 1
            real(conn, uid, pts)
            if calls["n"] == 1:
                raise sqlite3.OperationalError(*_DEADLOCK)

        with (
            patch.object(points_mod, "_add_reserved", flaky),
            patch("app.points.time.sleep") as sleep,
        ):
            estimate = ensure_points_for_run(
                user_id,
                "workflow",
                "flash",
                reserve=True,
                ref_id="retry-after-reserve",
            )
        self.assertEqual(calls["n"], 2)
        self.assertEqual([call.args[0] for call in sleep.mock_calls], [0.05])
        self.assertEqual(get_reserved(user_id), estimate.points)
        self.assertEqual(get_balance(user_id), before)
        self.assertEqual(
            points_mod._RESERVATIONS["retry-after-reserve"],
            (user_id, estimate.points),
        )
        release_run_reservation("retry-after-reserve")

    def test_non_1213_operational_error_is_not_retried(self):
        user_id = _new_user()
        calls = {"n": 0}

        def boom(conn, uid):
            calls["n"] += 1
            raise sqlite3.OperationalError(1064, "syntax error")

        with (
            patch.object(points_mod, "_lock_account", boom),
            patch("app.points.time.sleep") as sleep,
        ):
            with self.assertRaises(sqlite3.OperationalError) as caught:
                ensure_points_for_run(
                    user_id,
                    "workflow",
                    "flash",
                    reserve=True,
                    ref_id="no-retry-1064",
                )
        self.assertEqual(caught.exception.args[0], 1064)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(sleep.mock_calls, [])
        self.assertEqual(get_reserved(user_id), 0)
        self.assertNotIn("no-retry-1064", points_mod._RESERVATIONS)

    def test_lock_message_without_code_is_not_retried(self):
        user_id = _new_user()
        calls = {"n": 0}

        def boom(conn, uid):
            calls["n"] += 1
            raise sqlite3.OperationalError("database is locked")

        with (
            patch.object(points_mod, "_lock_account", boom),
            patch("app.points.time.sleep") as sleep,
        ):
            with self.assertRaises(sqlite3.OperationalError):
                ensure_points_for_run(
                    user_id, "aux", "flash", reserve=True, ref_id="no-retry-text"
                )
        self.assertEqual(calls["n"], 1)
        self.assertEqual(sleep.mock_calls, [])
        self.assertEqual(get_reserved(user_id), 0)

    def test_other_exception_is_not_retried(self):
        user_id = _new_user()
        calls = {"n": 0}

        def boom(conn, uid):
            calls["n"] += 1
            raise RuntimeError("boom")

        with (
            patch.object(points_mod, "_lock_account", boom),
            patch("app.points.time.sleep") as sleep,
        ):
            with self.assertRaises(RuntimeError):
                ensure_points_for_run(
                    user_id, "aux", "flash", reserve=False, ref_id="no-retry-runtime"
                )
        self.assertEqual(calls["n"], 1)
        self.assertEqual(sleep.mock_calls, [])

    def test_insufficient_points_is_not_retried(self):
        user_id = _new_user()
        adjust_points(user_id, -get_balance(user_id), "清空")
        calls = {"n": 0}
        real = points_mod._lock_account

        def spy(conn, uid):
            calls["n"] += 1
            return real(conn, uid)

        with (
            patch.object(points_mod, "_lock_account", spy),
            patch("app.points.time.sleep") as sleep,
        ):
            with self.assertRaises(InsufficientPointsError):
                ensure_points_for_run(
                    user_id,
                    "workflow",
                    "flash",
                    reserve=True,
                    ref_id="no-retry-balance",
                )
        self.assertEqual(calls["n"], 1)
        self.assertEqual(sleep.mock_calls, [])
        self.assertEqual(get_reserved(user_id), 0)

    def test_retries_exhausted_raises_original_error(self):
        user_id = _new_user()
        calls = {"n": 0}

        def always(conn, uid):
            calls["n"] += 1
            raise sqlite3.OperationalError(*_DEADLOCK)

        with (
            patch.object(points_mod, "_lock_account", always),
            patch("app.points.time.sleep") as sleep,
        ):
            with self.assertRaises(sqlite3.OperationalError) as caught:
                ensure_points_for_run(
                    user_id,
                    "workflow",
                    "flash",
                    reserve=True,
                    ref_id="retry-exhausted",
                )
        self.assertEqual(caught.exception.args, _DEADLOCK)
        self.assertEqual(type(caught.exception), sqlite3.OperationalError)
        self.assertEqual(calls["n"], 4)
        self.assertEqual(
            [call.args[0] for call in sleep.mock_calls],
            [0.05, 0.15, 0.45],
        )
        self.assertEqual(get_reserved(user_id), 0)
        self.assertNotIn("retry-exhausted", points_mod._RESERVATIONS)

    def _flaky_lock(self, error_args, *, fail_times: int, ref: str = "retry-1213"):
        user_id = _new_user()
        before = get_balance(user_id)
        calls = {"n": 0}
        real = points_mod._lock_account

        def flaky(conn, uid):
            calls["n"] += 1
            if calls["n"] <= fail_times:
                raise sqlite3.OperationalError(*error_args)
            return real(conn, uid)

        with (
            patch.object(points_mod, "_lock_account", flaky),
            patch("app.points.time.sleep") as sleep,
        ):
            estimate = ensure_points_for_run(
                user_id,
                "workflow",
                "flash",
                reserve=True,
                ref_id=ref,
            )
        self.assertEqual(get_balance(user_id), before)
        return user_id, estimate, calls, [call.args[0] for call in sleep.mock_calls]


class _FakeConn:
    def __init__(self, row):
        self.row = row
        self.sql: list[str] = []

    def execute(self, sql, params=()):
        self.sql.append(" ".join(str(sql).split()))
        return _FakeResult(self.row if "SELECT" in str(sql).upper() else None)


class _FakeResult:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


if __name__ == "__main__":
    unittest.main()
