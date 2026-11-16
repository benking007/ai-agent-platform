"""Retention races on SQLite and an explicitly selected disposable InnoDB."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import importlib.util
from pathlib import Path
import uuid

import pytest

from core import open_market_products as store
from core import open_market_retention as retention


_spec = importlib.util.spec_from_file_location(
    "retention_transaction_fixture", Path(__file__).with_name("test_snapshot_dedup_mysql.py")
)
_fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fixture)
snapshots = _fixture.snapshots
NOW = datetime(2026, 11, 16, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def lookup_index(snapshots):
    connect, mysql = snapshots
    with closing(connect()) as conn:
        if not retention._required_indexes(conn, mysql):
            conn.execute("CREATE INDEX idx_retention_qa_lookup ON open_market_snapshot(dataset,subject,captured_at)")
        conn.commit()


def save(value, day=13):
    return store.save_snapshot("hk_metrics", "00700.HK", "2026-11-01", "2026-11-13",
        [{"trade_date": "20261113", "value": value}], captured_at=f"2026-11-{day:02}T00:00:00+00:00")


def remaining(connect):
    with closing(connect()) as conn:
        return {row["snapshot_id"] for row in conn.execute("SELECT snapshot_id FROM open_market_snapshot").fetchall()}


def prune(**kwargs):
    return retention.prune_snapshots(now=NOW, max_age_hours=0, **kwargs)


def test_backend_checksums_and_atomic_small_deletes(snapshots):
    connect, _ = snapshots
    old, new = save(1, 12), save(2, 13)
    result = prune(delete_chunk=1)
    assert result["deleted_snapshots"] == result["deleted_records"] == 1
    assert remaining(connect) == {new}
    with closing(connect()) as conn:
        assert not conn.execute("SELECT 1 FROM open_market_record WHERE snapshot_id=%s", (old,)).fetchone()


def test_backend_external_transaction_rollback(snapshots):
    connect, _ = snapshots
    old, new = save(1, 12), save(2, 13)
    with closing(connect()) as conn:
        conn.execute("BEGIN")
        result = prune(conn=conn, commit=False)
        assert result["deleted_snapshots"] == 1
        conn.rollback()
    assert remaining(connect) == {old, new}


def test_backend_legacy_rt_rows_can_retire_into_mutable_session_slot(snapshots):
    connect, _ = snapshots
    slot = store.save_snapshot("rt_stock", "000001.SZ", "2026-11-13", "2026-11-13",
        [{"close": 1}], captured_at="2026-11-13T00:00:00+00:00")
    legacy = uuid.uuid4().hex
    with closing(connect()) as conn:
        conn.execute("INSERT INTO open_market_snapshot SELECT %s,dataset,subject,start_date,end_date,captured_at,row_count,provider FROM open_market_snapshot WHERE snapshot_id=%s", (legacy, slot))
        conn.execute("INSERT INTO open_market_snapshot_meta SELECT %s,provider_api,unit_spec,coverage_spec,schema_version FROM open_market_snapshot_meta WHERE snapshot_id=%s", (legacy, slot))
        for row in conn.execute("SELECT record_key,payload FROM open_market_record WHERE snapshot_id=%s", (slot,)).fetchall():
            digest = hashlib.sha256((legacy+'\n'+row['record_key']+'\n'+row['payload']).encode()).hexdigest()
            conn.execute("INSERT INTO open_market_record(snapshot_id,record_key,payload,payload_hash) VALUES(%s,%s,%s,%s)", (legacy,row['record_key'],row['payload'],digest))
        conn.commit()
    assert store.save_snapshot("rt_stock", "000001.SZ", "2026-11-13", "2026-11-13",
        [{"close": 2}], captured_at="2026-11-13T01:00:00+00:00") == slot
    assert prune()["deleted_records"] == 1
    assert remaining(connect) == {slot}


def test_two_pruners_never_remove_last_valid_replacement(snapshots):
    connect, _ = snapshots
    for value in range(4):
        save(value, value + 10)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: prune(delete_chunk=1), range(2)))
    assert sum(result["deleted_snapshots"] for result in results) == 3
    assert len(remaining(connect)) == 1


def test_consistent_reader_keeps_old_rows_during_prune_commit(snapshots):
    connect, mysql = snapshots
    old, new = save(1, 12), save(2, 13)
    if not mysql:
        with closing(connect()) as setup:
            setup.execute("PRAGMA journal_mode=WAL")
    with closing(connect()) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT snapshot_id FROM open_market_snapshot WHERE snapshot_id=%s", (old,)).fetchone()
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(prune).result(timeout=10)
        assert result["deleted_snapshots"] == 1
        assert reader.execute("SELECT payload FROM open_market_record WHERE snapshot_id=%s", (old,)).fetchone()
        reader.rollback()
    assert remaining(connect) == {new}
