"""Lifecycle plus physical-maintenance integration, disposable databases only."""
from datetime import datetime

from core.db_connection import execute_schema, get_connection
from kaipanla.full_market import SCHEMA as QUEUE_SCHEMA
from kaipanla.retention import cleanup
from kaipanla.service import TZ
from kaipanla.store import Store


def test_sunday_reclaims_prior_deletion_space_even_without_new_expired_rows(tmp_path):
    now = datetime(2026, 11, 8, 3, 20, tzinfo=TZ).timestamp()
    path = tmp_path / "weekly-retention.sqlite"
    store = Store(lambda: get_connection(str(path)))
    conn = store.connect()
    # Simulate weekday expiry having already removed old data. The one
    # remaining response is fresh, so Sunday's lifecycle deletes zero rows.
    conn.executemany("INSERT INTO kaipanla_evidence VALUES (?,?,?,?,?,?,?,?,?)", [
        (f"synthetic-{index}", "key", "auction", "{}", "hash", "A" * 16384, 200, 1, now)
        for index in range(100)
    ])
    conn.commit()
    conn.execute("DELETE FROM kaipanla_evidence WHERE evidence_id<>'synthetic-0'")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    before = path.stat().st_size
    report = cleanup(store, apply=True, now=now)
    assert report["status"] == "healthy" and report["deleted_rows"] == 0
    assert report["space"]["maintenance_completed"] is True
    assert report["space"]["os_reclaimed"] is True
    assert report["space"]["deleted_tables"] == []
    assert "kaipanla_evidence" in report["space"]["maintenance_tables"]
    assert path.stat().st_size < before
    conn = store.connection()
    try:
        assert conn.execute("SELECT COUNT(*) AS n FROM kaipanla_evidence").fetchone()["n"] == 1
        assert conn.execute("SELECT expires_at FROM kaipanla_collection_lease").fetchone()["expires_at"] == 0
    finally:
        conn.close()


def test_largest_allowed_batch_cleans_composite_task_keys_without_sql_depth_failure(tmp_path):
    now = datetime(2026, 11, 3, 3, 20, tzinfo=TZ).timestamp()
    old = now - 8 * 86400
    store = Store(lambda: get_connection(str(tmp_path / "large-task-batch.sqlite")))
    conn = store.connect()
    execute_schema(conn, QUEUE_SCHEMA)
    conn.execute("INSERT INTO kaipanla_full_market_runs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("old-run", "2026-10-01", "synthetic", "[]", 2000, "completed", 2000, old, old, old, None))
    conn.executemany("INSERT INTO kaipanla_full_market_tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", [
        ("old-run", f"{index:06d}", "auction", index, "2026-10-01", "succeeded", 1, old, old, None, "[]", 1, 0)
        for index in range(2000)
    ])
    conn.commit()
    conn.close()
    report = cleanup(store, apply=True, now=now, batch_size=2000)
    assert report["status"] == "healthy" and report["has_more"] is False
    assert report["deleted_rows"] == 2001
    assert next(row for row in report["tables"] if row["table"] == "kaipanla_full_market_tasks")["deleted_rows"] == 2000
