"""Independent snapshot publication contracts on SQLite and opt-in QA InnoDB.

MySQL is deliberately socket-only. No DB_HOST, production credentials or TCP
fallback is accepted; every test owns a random database on a disposable server.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

import pytest

from core import db_config, db_connection
from core import open_market_products as store


class _MysqlConnection:
    def __init__(self, raw):
        self.raw = raw

    def cursor(self):
        return db_connection._MySQLCursorWrapper(self.raw.cursor())

    def execute(self, sql, params=None):
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()


@pytest.fixture(params=["sqlite", "mysql"])
def snapshots(request, tmp_path, monkeypatch):
    mysql = request.param == "mysql"
    admin = None
    database = None
    if mysql:
        socket = os.environ.get("SNAPSHOT_MYSQL_QA_SOCKET")
        if not socket:
            pytest.skip("Set SNAPSHOT_MYSQL_QA_SOCKET to a disposable socket-only QA server")
        resolved = str(Path(socket).resolve())
        if not re.fullmatch(r"/private/tmp/fin-snapshot-mysql-qa\.[^/]+/server\.sock", resolved):
            pytest.fail("Snapshot checks require a real /private/tmp/fin-snapshot-mysql-qa.*/server.sock")
        import pymysql
        options = dict(unix_socket=resolved, user="root", password="", charset="utf8mb4",
                       cursorclass=pymysql.cursors.DictCursor, connect_timeout=3,
                       read_timeout=10, write_timeout=10, autocommit=False)
        admin = pymysql.connect(**options)
        with admin.cursor() as cur:
            cur.execute("SELECT @@skip_networking AS disabled, @@datadir AS directory")
            server = cur.fetchone()
            assert server["disabled"] == 1
            assert Path(server["directory"]).resolve().parent == Path(resolved).parent
        database = "snapshot_test_" + uuid.uuid4().hex
        with admin.cursor() as cur:
            cur.execute("CREATE DATABASE `" + database + "` CHARACTER SET utf8mb4 COLLATE utf8mb4_bin")
        admin.commit()

        def connect():
            raw = pymysql.connect(database=database, **options)
            with raw.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cur.execute("SET SESSION innodb_lock_wait_timeout=5")
            return _MysqlConnection(raw)
    else:
        path = str(tmp_path / "snapshots.db")

        def connect():
            raw = sqlite3.connect(path, timeout=10, check_same_thread=False)
            raw.row_factory = sqlite3.Row
            raw.execute("PRAGMA journal_mode=WAL")
            return db_connection._SQLiteConnectionWrapper(raw)

    monkeypatch.setattr(db_config, "is_mysql", lambda: mysql)
    monkeypatch.setattr(db_connection, "is_mysql", lambda: mysql)
    monkeypatch.setattr(store, "get_connection", connect)
    with closing(connect()) as conn:
        store.initialize(conn)
    try:
        yield connect, mysql
    finally:
        if admin is not None:
            with admin.cursor() as cur:
                cur.execute("DROP DATABASE `" + database + "`")
            admin.commit()
            admin.close()


def _row(value=1):
    return {"ts_code": "00700.HK", "trade_date": "20261113", "total_mv": value}


def _save(rows, *, captured="2026-11-13T08:00:00+00:00", **kwargs):
    return store.save_snapshot("hk_metrics", "00700.HK", "2026-11-01", "2026-11-13",
                               rows, captured_at=captured, **kwargs)


def _counts(connect):
    with closing(connect()) as conn:
        return tuple(conn.execute("SELECT COUNT(*) AS n FROM " + table).fetchone()["n"]
                     for table in ("open_market_snapshot", "open_market_record", "open_market_snapshot_meta"))


def test_multiset_reordering_reuses_complete_batch_and_preserves_duplicates(snapshots):
    connect, _ = snapshots
    first = _save([_row(1), _row(2), _row(1)])
    repeat = _save([_row(1), _row(1), _row(2)], captured="2026-11-13T09:00:00+00:00")
    assert repeat == first
    assert _counts(connect) == (1, 3, 1)
    # Removing one identical item changes the multiset; a set hash would lose it.
    different = _save([_row(1), _row(2)], captured="2026-11-13T10:00:00+00:00")
    assert different != first
    assert _counts(connect) == (2, 5, 2)


def test_a_b_a_reuses_a_but_serves_its_latest_observation(snapshots):
    connect, _ = snapshots
    a = _save([_row(1)])
    b = _save([_row(2)], captured="2026-11-13T09:00:00+00:00")
    a_again = _save([_row(1)], captured="2026-11-13T10:00:00+00:00")
    assert a == a_again and a != b
    assert store.snapshot("hk_metrics", "00700.HK", "2026-11-01", "2026-11-13") == [_row(1)]
    assert _counts(connect) == (2, 2, 2)
    # A delayed older observation must not move A backward below B.
    assert _save([_row(1)], captured="2026-11-13T08:30:00+00:00") == a
    assert store.snapshot("hk_metrics", "00700.HK", "2026-11-01", "2026-11-13") == [_row(1)]


def test_different_offsets_and_fractional_precision_sort_by_true_observation_time(snapshots):
    _, _ = snapshots
    newest = _save([_row(1)], captured="2026-11-13T08:00:00.000100Z")
    older = _save([_row(2)], captured="2026-11-13T15:59:59.999999+08:00")
    assert newest != older
    assert store.snapshot("hk_metrics", "00700.HK", "2026-11-01", "2026-11-13") == [_row(1)]
    # The same immutable content observed without fractional digits is older.
    assert _save([_row(1)], captured="2026-11-13T08:00:00+00:00") == newest
    assert store.snapshot("hk_metrics", "00700.HK", "2026-11-01", "2026-11-13") == [_row(1)]


def test_eight_concurrent_publishers_commit_only_one_complete_batch(snapshots):
    connect, _ = snapshots
    ready = threading.Barrier(8)

    def publish(_):
        ready.wait(timeout=5)
        return _save([_row(i) for i in range(11)])

    with ThreadPoolExecutor(max_workers=8) as workers:
        ids = list(workers.map(publish, range(8)))
    assert len(set(ids)) == 1
    assert _counts(connect) == (1, 11, 1)
    assert store.verify_written_snapshot(ids[0]) == 11


def test_four_processes_publish_one_database_batch(snapshots, tmp_path):
    connect, mysql = snapshots
    with closing(connect()) as conn:
        target = conn.raw.db.decode() if mysql else conn.execute("PRAGMA database_list").fetchone()["file"]
    root = Path(__file__).resolve().parents[1]
    environment = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(root) + os.pathsep + str(root / "tests"),
                   "DB_TYPE": "sqlite", "DB_HOST": "127.0.0.1", "DB_NAME": "snapshot_test",
                   "DB_USER": "unused", "DB_PASSWORD": "unused", "DB_SQLITE_PATH": str(tmp_path / "unused.db"),
                   "SNAPSHOT_TEST_TARGET": target, "SNAPSHOT_TEST_MYSQL": str(int(mysql)),
                   "SNAPSHOT_TEST_GATE": str(tmp_path / "start"),
                   "SNAPSHOT_MYSQL_QA_SOCKET": os.environ.get("SNAPSHOT_MYSQL_QA_SOCKET", "")}
    program = r'''
import os,pathlib,sqlite3,time
from core import db_config,db_connection,open_market_products as store
from test_snapshot_dedup_mysql import _MysqlConnection
mysql=os.environ['SNAPSHOT_TEST_MYSQL']=='1'
db_config.is_mysql=lambda:mysql
db_connection.is_mysql=lambda:mysql
def connect():
    if mysql:
        import pymysql
        return _MysqlConnection(pymysql.connect(unix_socket=os.environ['SNAPSHOT_MYSQL_QA_SOCKET'],
            database=os.environ['SNAPSHOT_TEST_TARGET'],user='root',password='',charset='utf8mb4',
            cursorclass=pymysql.cursors.DictCursor,connect_timeout=3,read_timeout=10,write_timeout=10))
    conn=sqlite3.connect(os.environ['SNAPSHOT_TEST_TARGET'],timeout=10)
    conn.row_factory=sqlite3.Row
    return db_connection._SQLiteConnectionWrapper(conn)
store.get_connection=connect
gate=pathlib.Path(os.environ['SNAPSHOT_TEST_GATE'])
gate.with_name('ready-'+str(os.getpid())).write_text('ready')
deadline=time.monotonic()+15
while not gate.exists():
    if time.monotonic()>deadline:raise RuntimeError('parent did not release publisher barrier')
    time.sleep(.01)
print(store.save_snapshot('hk_metrics','00700.HK','2026-11-01','2026-11-13',
    [{'ts_code':'00700.HK','trade_date':'20261113','total_mv':i} for i in range(9)],
    captured_at='2026-11-13T08:00:00+00:00'),flush=True)
'''
    processes = [subprocess.Popen([sys.executable, "-c", program], env=environment,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(4)]
    try:
        deadline = time.monotonic() + 15
        while len(list(tmp_path.glob("ready-*"))) != 4:
            if time.monotonic() > deadline:
                pytest.fail("isolated publisher processes did not reach their barrier")
            time.sleep(.01)
        (tmp_path / "start").write_text("start")
        identities = []
        for proc in processes:
            output, errors = proc.communicate(timeout=15)
            assert proc.returncode == 0, errors
            identities.append(output.strip())
        assert len(set(identities)) == 1
        assert _counts(connect) == (1, 9, 1)
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)


def test_failed_owner_rolls_back_slot_and_waiting_publisher_takes_over(snapshots, monkeypatch):
    connect, _ = snapshots
    inserted = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(store, "RECORD_INSERT_BATCH", 2)

    class FailingConnection:
        def __init__(self):
            self.conn = connect()

        def cursor(self):
            inner = self.conn.cursor()

            class Cursor:
                def executemany(self, sql, rows):
                    result = inner.executemany(sql, rows)
                    if "INSERT INTO open_market_record" in sql:
                        inserted.set()
                        assert release.wait(5)
                        raise RuntimeError("simulated connection loss before commit")
                    return result

                def __getattr__(self, name):
                    return getattr(inner, name)
            return Cursor()

        def __getattr__(self, name):
            return getattr(self.conn, name)

    rows = [_row(i) for i in range(5)]
    first = FailingConnection()
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            failed = workers.submit(_save, rows, conn=first)
            assert inserted.wait(5)
            waiting = workers.submit(_save, rows)
            release.set()
            with pytest.raises(RuntimeError, match="simulated connection loss"):
                failed.result(timeout=10)
            identity = waiting.result(timeout=10)
    finally:
        first.close()
    assert _counts(connect) == (1, 5, 1)
    assert store.verify_written_snapshot(identity) == 5


def test_external_transaction_rollback_does_not_publish_or_refresh(snapshots):
    connect, mysql = snapshots
    identity = _save([_row(1)])
    with closing(connect()) as conn:
        conn.execute("START TRANSACTION" if mysql else "BEGIN IMMEDIATE")
        assert _save([_row(1)], captured="2026-11-13T12:00:00+00:00", conn=conn, commit=False) == identity
        _save([_row(2)], captured="2026-11-13T13:00:00+00:00", conn=conn, commit=False)
        conn.rollback()
    assert _counts(connect) == (1, 1, 1)
    with closing(connect()) as conn:
        stamp = conn.execute("SELECT captured_at FROM open_market_snapshot WHERE snapshot_id=%s", (identity,)).fetchone()["captured_at"]
    assert "08:00:00" in stamp


def test_duplicate_claim_uses_current_read_even_with_old_mysql_rr_view(snapshots):
    connect, mysql = snapshots
    if not mysql:
        pytest.skip("MySQL repeatable-read stale-view regression")
    with closing(connect()) as stale:
        # MariaDB 13 defaults to strict snapshot-write conflicts, unlike MySQL
        # repeatable-read. Exercise MySQL's normal current-read semantics here;
        # the next test separately checks MariaDB's strict 1020 behavior.
        if stale.execute("SHOW VARIABLES LIKE 'innodb_snapshot_isolation'").fetchone():
            stale.execute("SET SESSION innodb_snapshot_isolation=OFF")
        stale.execute("START TRANSACTION")
        assert stale.execute("SELECT COUNT(*) AS n FROM open_market_snapshot").fetchone()["n"] == 0
        identity = _save([_row(1), _row(2)])
        assert _save([_row(2), _row(1)], conn=stale, commit=False) == identity
        stale.commit()
    assert _counts(connect) == (1, 2, 1)


def test_strict_mariadb_snapshot_conflict_keeps_borrowed_transaction_owned_by_caller(snapshots):
    connect, mysql = snapshots
    if not mysql:
        pytest.skip("MariaDB snapshot-write conflict regression")
    with closing(connect()) as stale:
        if not stale.execute("SHOW VARIABLES LIKE 'innodb_snapshot_isolation'").fetchone():
            pytest.skip("Server has MySQL current-read semantics, not MariaDB strict snapshot isolation")
        import pymysql
        stale.execute("SET SESSION innodb_snapshot_isolation=ON")
        stale.execute("CREATE TABLE caller_transaction_marker (id INTEGER PRIMARY KEY)")
        stale.commit()
        stale.execute("START TRANSACTION")
        stale.execute("INSERT INTO caller_transaction_marker(id) VALUES(1)")
        assert stale.execute("SELECT COUNT(*) AS n FROM open_market_snapshot").fetchone()["n"] == 0
        identity = _save([_row(1), _row(2)])
        with pytest.raises(pymysql.err.OperationalError) as conflict:
            _save([_row(2), _row(1)], conn=stale, commit=False)
        assert conflict.value.args[0] == 1020
        # MariaDB itself aborts the transaction on 1020. Nothing belonging to
        # the caller may have been committed by the failed publication.
        assert stale.execute("SELECT COUNT(*) AS n FROM caller_transaction_marker").fetchone()["n"] == 0
        stale.rollback()
        stale.execute("START TRANSACTION")
        assert _save([_row(2), _row(1)], conn=stale, commit=False) == identity
        stale.commit()
    assert _counts(connect) == (1, 2, 1)


def test_verified_recollection_rebuilds_damaged_batch_before_refreshing(snapshots):
    connect, _ = snapshots
    rows = [_row(i) for i in range(70)]
    identity = _save(rows)
    with closing(connect()) as conn:
        key = conn.execute("SELECT record_key FROM open_market_record WHERE snapshot_id=%s ORDER BY record_key DESC LIMIT 1", (identity,)).fetchone()["record_key"]
        conn.execute("UPDATE open_market_record SET payload=%s WHERE snapshot_id=%s AND record_key=%s", ('{"damaged":true}', identity, key))
        conn.commit()
    with pytest.raises(store.ProductUnavailable, match="integrity"):
        store.snapshot("hk_metrics", "00700.HK", "2026-11-01", "2026-11-13")
    assert _save(rows, captured="2026-11-13T12:00:00+00:00") == identity
    assert store.verify_written_snapshot(identity) == len(rows)
    restored = store.snapshot("hk_metrics", "00700.HK", "2026-11-01", "2026-11-13")
    assert sorted(restored, key=lambda row: row["total_mv"]) == rows
    assert _counts(connect) == (1, len(rows), 1)
    with closing(connect()) as conn:
        stamp = conn.execute("SELECT captured_at FROM open_market_snapshot WHERE snapshot_id=%s", (identity,)).fetchone()["captured_at"]
    assert "12:00:00" in stamp


def test_interrupted_repair_rolls_back_all_replacement_rows_and_observation_time(snapshots, monkeypatch):
    connect, _ = snapshots
    rows = [_row(i) for i in range(7)]
    identity = _save(rows)
    with closing(connect()) as conn:
        key = conn.execute("SELECT record_key FROM open_market_record WHERE snapshot_id=%s ORDER BY record_key DESC LIMIT 1", (identity,)).fetchone()["record_key"]
        conn.execute("UPDATE open_market_record SET payload=%s WHERE snapshot_id=%s AND record_key=%s", ('{"damaged":true}', identity, key))
        conn.commit()

    def inventory():
        with closing(connect()) as conn:
            return tuple([dict(row) for row in conn.execute("SELECT * FROM " + table + " ORDER BY snapshot_id" + suffix).fetchall()]
                         for table, suffix in (("open_market_snapshot", ""),
                                               ("open_market_record", ",record_key"),
                                               ("open_market_snapshot_meta", "")))

    before = inventory()
    monkeypatch.setattr(store, "RECORD_INSERT_BATCH", 2)

    class InterruptedRepair:
        def __init__(self):
            self.conn = connect()

        def cursor(self):
            inner = self.conn.cursor()

            class Cursor:
                def executemany(self, sql, values):
                    result = inner.executemany(sql, values)
                    if "INSERT INTO open_market_record" in sql:
                        raise RuntimeError("repair interrupted after first replacement batch")
                    return result

                def __getattr__(self, name):
                    return getattr(inner, name)
            return Cursor()

        def __getattr__(self, name):
            return getattr(self.conn, name)

    with closing(InterruptedRepair()) as conn:
        with pytest.raises(RuntimeError, match="repair interrupted"):
            _save(rows, captured="2026-11-13T12:00:00+00:00", conn=conn)
    assert inventory() == before
    with pytest.raises(store.ProductUnavailable, match="integrity"):
        store.snapshot("hk_metrics", "00700.HK", "2026-11-01", "2026-11-13")
    assert _save(rows, captured="2026-11-13T13:00:00+00:00") == identity
    assert store.verify_written_snapshot(identity) == len(rows)


def test_delayed_repair_preserves_last_verified_observation_ahead_of_b(snapshots):
    connect, _ = snapshots
    identity = _save([_row(1)], captured="2026-11-13T12:00:00+00:00")
    _save([_row(2)], captured="2026-11-13T11:00:00+00:00")
    with closing(connect()) as conn:
        conn.execute("UPDATE open_market_record SET payload=%s WHERE snapshot_id=%s", ('{"damaged":true}', identity))
        conn.commit()
    assert _save([_row(1)], captured="2026-11-13T08:00:00+00:00") == identity
    assert store.snapshot("hk_metrics", "00700.HK", "2026-11-01", "2026-11-13") == [_row(1)]
    with closing(connect()) as conn:
        stamp = conn.execute("SELECT captured_at FROM open_market_snapshot WHERE snapshot_id=%s", (identity,)).fetchone()["captured_at"]
    assert "12:00:00" in stamp


def test_mutable_snapshot_reader_sees_one_generation_during_atomic_replacement(snapshots, monkeypatch):
    connect, _ = snapshots
    ready = threading.Event()
    changed = threading.Event()
    old = [{"ts_code": "00700.HK", "trade_time": "2026-11-13T15:00:00+08:00", "close": 1}]
    new = old + [{"ts_code": "00001.HK", "trade_time": "2026-11-13T15:00:00+08:00", "close": 2}]
    identity = store.save_snapshot("rt_stock", "00700.HK", "2026-11-13", "2026-11-13",
                                   old, captured_at="2026-11-13T08:00:00+00:00")

    class PausingConnection:
        def __init__(self):
            self.conn = connect()

        def cursor(self):
            inner = self.conn.cursor()

            class Cursor:
                pause = False

                def execute(self, sql, params=None):
                    self.pause = sql.startswith("SELECT snapshot_id,row_count,provider,start_date,end_date")
                    return inner.execute(sql, params)

                def fetchone(self):
                    result = inner.fetchone()
                    if self.pause:
                        self.pause = False
                        ready.set()
                        assert changed.wait(5)
                    return result

                def __getattr__(self, name):
                    return getattr(inner, name)
            return Cursor()

        def __getattr__(self, name):
            return getattr(self.conn, name)

    # Only the reader borrows this hook; the writer gets its own real connection.
    reader_thread = None

    def controlled_connect():
        return PausingConnection() if threading.get_ident() == reader_thread else connect()

    def read():
        nonlocal reader_thread
        reader_thread = threading.get_ident()
        return store.snapshot("rt_stock", "00700.HK", "2026-11-13", "2026-11-13")

    monkeypatch.setattr(store, "get_connection", controlled_connect)
    with ThreadPoolExecutor(max_workers=1) as workers:
        pending = workers.submit(read)
        assert ready.wait(5)
        try:
            assert store.save_snapshot("rt_stock", "00700.HK", "2026-11-13", "2026-11-13",
                                       new, captured_at="2026-11-13T09:00:00+00:00") == identity
        finally:
            changed.set()
        assert pending.result(timeout=10) == old
