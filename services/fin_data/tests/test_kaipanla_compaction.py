"""Physical maintenance on temporary SQLite files and fake MySQL only."""
from datetime import datetime

import pytest

from core.db_connection import get_connection
from kaipanla import compaction
from kaipanla.service import TZ
from kaipanla.store import Store

SUNDAY = datetime(2026, 11, 8, 3, tzinfo=TZ).timestamp()
MONDAY = datetime(2026, 11, 9, 3, tzinfo=TZ).timestamp()
TABLE = "kaipanla_evidence"


@pytest.fixture
def fragmented_store(tmp_path):
    path = tmp_path / "maintenance.sqlite"
    store = Store(lambda: get_connection(str(path)))
    conn = store.connect()
    # Synthetic payloads only; deletion here simulates the caller's completed
    # purge. reclaim_space itself must not execute business-row mutations.
    rows = [(f"test-{i}", "key", "auction", "{}", "hash", "A" * 16384, 200, 1, 1.0) for i in range(100)]
    conn.executemany("INSERT INTO kaipanla_evidence VALUES (?,?,?,?,?,?,?,?,?)", rows)
    conn.execute("CREATE TABLE unrelated_live_data (id INTEGER PRIMARY KEY, content TEXT)")
    conn.execute("INSERT INTO unrelated_live_data VALUES (1,'must survive shared DB VACUUM')")
    conn.commit()
    conn.execute("DELETE FROM kaipanla_evidence WHERE evidence_id<>'test-0'")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return store, path


def counts(store):
    conn = store.connect()
    try:
        return (conn.execute("SELECT COUNT(*) FROM kaipanla_evidence").fetchone()[0],
                conn.execute("SELECT content FROM unrelated_live_data").fetchone()[0])
    finally:
        conn.close()


def test_dry_run_reports_reusable_pages_and_never_vacuums(fragmented_store):
    store, path = fragmented_store
    size = path.stat().st_size
    report = compaction.reclaim_space(store, now=SUNDAY, deleted_tables=(TABLE,))
    assert report["status"] == "dry_run" and report["reason_code"] == "dry_run"
    assert report["internal_space_reusable"] is True and report["os_reclaimed"] is False
    assert report["maintenance_completed"] is False and path.stat().st_size == size
    assert report["sqlite_before"]["free_ratio"] >= 0.2
    assert counts(store)[0] == 1


def test_empty_database_dry_run_creates_no_schema(tmp_path):
    statements = []
    def connection():
        conn = get_connection(str(tmp_path / "empty.sqlite"))
        conn._conn.set_trace_callback(statements.append)
        return conn
    store = Store(connection)
    report = compaction.reclaim_space(store, now=SUNDAY, deleted_tables=(TABLE,))
    assert report["status"] == "dry_run" and report["os_reclaimed"] is False
    assert store._ready is False
    conn = connection()
    try:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []
    finally:
        conn.close()
    assert not any(sql.lstrip().upper().startswith(("CREATE", "ALTER", "INSERT", "DELETE", "UPDATE")) for sql in statements)


def test_weekday_does_not_vacuum_even_after_apply(fragmented_store):
    store, path = fragmented_store
    before = path.stat().st_size
    report = compaction.reclaim_space(store, apply=True, now=MONDAY, deleted_tables=(TABLE,))
    assert report["reason_code"] == "outside_weekly_window"
    assert report["os_reclaimed"] is False and path.stat().st_size == before


def test_sunday_vacuum_really_shrinks_only_a_temporary_database(fragmented_store):
    store, path = fragmented_store
    before, business_rows = path.stat().st_size, counts(store)
    renewals = []
    report = compaction.reclaim_space(store, apply=True, now=SUNDAY, deleted_tables=(TABLE,),
                                      renew_lease=lambda: renewals.append(True) or True)
    assert report["status"] == "reclaimed" and report["maintenance_completed"] is True
    assert report["os_reclaimed"] is True and path.stat().st_size < before
    assert report["sqlite_after"]["freelist_count"] == 0
    assert report["maintenance_scope"] == "entire_shared_database"
    assert report["os_reclaim_verification"] == "database_and_wal_file_lengths"
    assert len(renewals) == 2
    assert counts(store) == business_rows


def test_sunday_explicit_maintenance_retries_old_fragmentation_without_new_deletions(fragmented_store):
    store, path = fragmented_store
    before, business_rows = path.stat().st_size, counts(store)
    report = compaction.reclaim_space(store, apply=True, now=SUNDAY,
                                      maintenance_tables=(TABLE, "core_instruments"))
    assert report["status"] == "reclaimed" and report["os_reclaimed"] is True
    assert report["deleted_tables"] == [] and report["maintenance_tables"] == [TABLE]
    assert report["eligible_tables"] == [TABLE] and report["ignored_tables"] == 1
    assert path.stat().st_size < before and counts(store) == business_rows


def test_explicit_maintenance_still_requires_whitelist_and_weekly_apply(fragmented_store):
    store, path = fragmented_store
    before = path.stat().st_size
    for options, reason in [
        ({"apply": True, "now": SUNDAY, "maintenance_tables": ("core_instruments", "kaipanla_collection_lease")},
         "no_eligible_maintenance_tables"),
        ({"apply": True, "now": MONDAY, "maintenance_tables": (TABLE,)}, "outside_weekly_window"),
        ({"now": SUNDAY, "maintenance_tables": (TABLE,)}, "dry_run"),
    ]:
        report = compaction.reclaim_space(store, **options)
        assert report["reason_code"] == reason and report["os_reclaimed"] is False
        assert path.stat().st_size == before


def test_sqlite_busy_skips_maintenance_and_preserves_deleted_data_state(fragmented_store):
    store, path = fragmented_store
    before = path.stat().st_size
    blocker = store.connect()
    try:
        blocker.execute("BEGIN IMMEDIATE")
        report = compaction.reclaim_space(store, apply=True, now=SUNDAY, deleted_tables=(TABLE,))
    finally:
        blocker.rollback()
        blocker.close()
    assert report["status"] == "skipped" and report["reason_code"] == "sqlite_busy"
    assert report["os_reclaimed"] is False and report["maintenance_completed"] is False
    assert path.stat().st_size == before and counts(store)[0] == 1


def test_only_whitelisted_deletions_can_trigger_whole_database_vacuum(fragmented_store):
    store, path = fragmented_store
    before = path.stat().st_size
    report = compaction.reclaim_space(store, apply=True, now=SUNDAY,
                                      deleted_tables=("core_instruments", "kaipanla_collection_lease", "x`; DROP TABLE anything"))
    assert report["reason_code"] == "no_eligible_deleted_tables" and report["eligible_tables"] == []
    assert report["ignored_tables"] == 3 and report["os_reclaimed"] is False
    assert path.stat().st_size == before
    # Mixed input only reports the six dedicated, allowlisted names.
    report = compaction.reclaim_space(store, now=SUNDAY,
                                      deleted_tables=(table for table in (TABLE, TABLE, "core_instruments")))
    assert report["eligible_tables"] == [TABLE] and report["ignored_tables"] == 1


def test_lost_lease_skips_vacuum(fragmented_store):
    store, path = fragmented_store
    before = path.stat().st_size
    report = compaction.reclaim_space(store, apply=True, now=SUNDAY, deleted_tables=(TABLE,), renew_lease=lambda: False)
    assert report["status"] == "skipped" and report["reason_code"] == "collector_lease_lost"
    assert not report["maintenance_completed"] and path.stat().st_size == before


def test_small_freelist_does_not_rebuild_database(fragmented_store):
    store, _path = fragmented_store
    conn = store.connect()
    conn.execute("VACUUM")
    conn.close()
    report = compaction.reclaim_space(store, apply=True, now=SUNDAY, deleted_tables=(TABLE,))
    assert report["reason_code"] == "fragmentation_below_threshold" and report["os_reclaimed"] is False


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows
    def fetchone(self):
        return self.rows[0] if self.rows else None
    def fetchall(self):
        return self.rows


class FakeMysql:
    def __init__(self, queries, *, database="actual_database", fail=False):
        self.queries, self.database, self.fail = queries, database, fail
        self.closed = False
    def execute(self, sql, params=None):
        self.queries.append((sql, params))
        if sql.startswith("SELECT DATABASE"):
            return FakeCursor([{"db_name": self.database}])
        if "information_schema.TABLES" in sql:
            assert params[0] == "actual_database" and params[1] in compaction.ALLOWED_TABLES
            return FakeCursor([{"data_free": 500, "data_length": 1000, "index_length": 100}])
        if sql.startswith("OPTIMIZE"):
            if self.fail:
                raise RuntimeError("sensitive connection detail must never appear in report")
            assert sql == "OPTIMIZE TABLE `actual_database`.`kaipanla_evidence`"
            return FakeCursor([{"Table": "actual_database.kaipanla_evidence", "Op": "optimize", "Msg_type": "status", "Msg_text": "OK"}])
        raise AssertionError(sql)
    def close(self):
        self.closed = True


def fake_mysql_store(monkeypatch, *, mismatch=False, fail=False):
    queries, calls, connections = [], [], []
    def factory(**kwargs):
        calls.append(kwargs)
        conn = FakeMysql(queries, database="another_database" if mismatch and kwargs else "actual_database", fail=fail)
        connections.append(conn)
        return conn
    monkeypatch.setattr(compaction, "get_connection", factory)
    class FakeStore:
        connection = staticmethod(factory)
        def connect(self):
            return factory()
    return FakeStore(), queries, calls, connections


def test_mysql_checks_actual_database_and_uses_independent_long_timeout_connection(monkeypatch):
    store, queries, calls, connections = fake_mysql_store(monkeypatch)
    report = compaction.reclaim_space(store, apply=True, now=SUNDAY, deleted_tables=(TABLE, "core_instruments"))
    assert report["status"] == "completed" and report["maintenance_completed"] is True
    assert report["per_table"][0]["status"] == "optimize_succeeded"
    assert report["os_reclaimed"] is False and report["reason_code"] == "server_file_reclaim_not_verified"
    assert calls == [{}, {"read_timeout": 600, "write_timeout": 600}]
    assert all(conn.closed for conn in connections)
    assert sum(sql.startswith("OPTIMIZE") for sql, _ in queries) == 1


def test_mysql_database_mismatch_never_optimizes(monkeypatch):
    store, queries, _calls, _connections = fake_mysql_store(monkeypatch, mismatch=True)
    report = compaction.reclaim_space(store, apply=True, now=SUNDAY, deleted_tables=(TABLE,))
    assert report["status"] == "maintenance_required" and report["reason_code"] == "mysql_database_mismatch"
    assert not any(sql.startswith("OPTIMIZE") for sql, _ in queries)


def test_mysql_errors_are_nonfatal_and_do_not_leak_connection_details(monkeypatch):
    store, _queries, _calls, _connections = fake_mysql_store(monkeypatch, fail=True)
    report = compaction.reclaim_space(store, apply=True, now=SUNDAY, deleted_tables=(TABLE,))
    assert report["status"] == "error" and report["os_reclaimed"] is False
    assert report["reason_code"] == "mysql_maintenance_failed"
    assert "sensitive" not in str(report)


def test_unverified_custom_mysql_factory_requires_manual_maintenance(monkeypatch):
    store, queries, _calls, _connections = fake_mysql_store(monkeypatch)
    store.connection = lambda: FakeMysql(queries)
    report = compaction.reclaim_space(store, apply=True, now=SUNDAY, deleted_tables=(TABLE,))
    assert report["reason_code"] == "independent_mysql_connection_unverified"
    assert not any(sql.startswith("OPTIMIZE") for sql, _ in queries)
