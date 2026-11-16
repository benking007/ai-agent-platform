"""Bounded retention on real, isolated SQLite transactions; no provider calls."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import uuid
import pytest

from core.db_connection import get_connection
from core import open_market_products as store
from core import open_market_retention as retention


NOW = datetime(2026, 11, 16, tzinfo=timezone.utc)


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = str(tmp_path / "retention.db")
    monkeypatch.setattr(store, "get_connection", lambda: get_connection(db_path=path))
    with closing(get_connection(db_path=path)) as conn:
        store.initialize(conn)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_open_market_snapshot_query ON open_market_snapshot(dataset,subject,captured_at)")
        conn.commit()
    return path


def save(rows, *, dataset="stock_block", start="2026-11-01", end="2026-11-02",
         stamp="2026-11-03T00:00:00+00:00", subject="000001.SZ", watermark=False):
    return store.save_snapshot(dataset, subject, start, end, rows,
        provider=store.expected_provider(dataset), captured_at=stamp, metadata_only=watermark)


def ids(path):
    with closing(get_connection(db_path=path)) as conn:
        return {row["snapshot_id"] for row in conn.execute("SELECT snapshot_id FROM open_market_snapshot").fetchall()}


def prune(**kwargs):
    return retention.prune_snapshots(now=NOW, max_age_hours=0, **kwargs)


def test_superseded_same_window_dates_are_removed_even_when_values_change(database):
    old = save([{"trade_date": "20261101", "value": 1}, {"trade_date": "20261102", "value": 2}])
    new = save([{"trade_date": "20261101", "value": 9}, {"trade_date": "20261102", "value": 8}], stamp="2026-11-04T00:00:00+00:00")
    result = prune(delete_chunk=1)
    assert result["deleted_snapshots"] == 1
    assert result["deleted_records"] == 2
    assert ids(database) == {new}
    with closing(get_connection(db_path=database)) as conn:
        assert not conn.execute("SELECT 1 FROM open_market_record WHERE snapshot_id=%s", (old,)).fetchone()
        assert not conn.execute("SELECT 1 FROM open_market_snapshot_meta WHERE snapshot_id=%s", (old,)).fetchone()


@pytest.mark.parametrize("replacement", [[], [{"trade_date": "20261102", "value": 2}]])
def test_empty_or_missing_date_replacement_preserves_old_json(database, replacement):
    old = save([{"trade_date": "20261101", "value": 1}, {"trade_date": "20261102", "value": 2}])
    new = save(replacement, stamp="2026-11-04T00:00:00+00:00")
    assert prune()["deleted_records"] == 0
    assert ids(database) == {old, new}


def test_expanding_full_history_window_replaces_older_complete_copy(database):
    old = save([{"trade_date": "20261101", "value": 1}], dataset="etf_daily", subject="510300.SH", start="1990-01-01", end="2026-11-01")
    new = save([{"trade_date": "20261101", "value": 2}, {"trade_date": "20261102", "value": 3}],
               dataset="etf_daily", subject="510300.SH", start="1990-01-01", end="2026-11-02", stamp="2026-11-04T00:00:00+00:00")
    result = prune()
    assert result["deleted_snapshots"] == result["deleted_records"] == 1
    assert old not in ids(database) and ids(database) == {new}


@pytest.mark.parametrize("start", ["1990-01-01", "2026-11-02"])
def test_expanding_window_missing_old_date_or_advancing_start_preserves_history(database, start):
    old = save([{"trade_date": "20261101", "value": 1}], dataset="etf_daily", subject="510300.SH", start="1990-01-01", end="2026-11-01")
    new = save([{"trade_date": "20261102", "value": 3}], dataset="etf_daily", subject="510300.SH", start=start, end="2026-11-02", stamp="2026-11-04T00:00:00+00:00")
    assert prune()["deleted_records"] == 0
    assert ids(database) == {old, new}


def test_unique_history_windows_and_latest_empty_are_not_age_expired(database):
    one = save([{"trade_date": "20261101"}], start="2026-11-01", end="2026-11-01")
    two = save([{"trade_date": "20261102"}], start="2026-11-02", end="2026-11-02", stamp="2026-11-04T00:00:00+00:00")
    empty = save([], start="2026-11-03", end="2026-11-03", stamp="2026-11-05T00:00:00+00:00")
    assert prune()["deleted_snapshots"] == 0
    assert ids(database) == {one, two, empty}


def test_broken_watermark_cannot_replace_json(database):
    old = save([{"trade_date": "20261101", "close": 1}], dataset="a_daily")
    new = save([{"trade_date": "20261101", "close": 9}], dataset="a_daily", watermark=True, stamp="2026-11-04T00:00:00+00:00")
    assert prune()["deleted_records"] == 0
    assert ids(database) == {old, new}


def test_legacy_realtime_is_replaced_by_verified_session_slot(database):
    old_slot = save([{"close": 1}], dataset="rt_stock", start="2026-11-01", end="2026-11-01")
    legacy = uuid.uuid4().hex
    with closing(get_connection(db_path=database)) as conn:
        records = conn.execute("SELECT record_key,payload FROM open_market_record WHERE snapshot_id=%s", (old_slot,)).fetchall()
        conn.execute("UPDATE open_market_snapshot SET snapshot_id=%s WHERE snapshot_id=%s", (legacy, old_slot))
        conn.execute("UPDATE open_market_snapshot_meta SET snapshot_id=%s WHERE snapshot_id=%s", (legacy, old_slot))
        for row in records:
            digest = hashlib.sha256((legacy+'\n'+row['record_key']+'\n'+row['payload']).encode()).hexdigest()
            conn.execute("UPDATE open_market_record SET snapshot_id=%s,payload_hash=%s WHERE snapshot_id=%s AND record_key=%s", (legacy, digest, old_slot, row["record_key"]))
        conn.commit()
    new = save([{"close": 2}], dataset="rt_stock", start="2026-11-01", end="2026-11-01", stamp="2026-11-04T00:00:00+00:00")
    result = prune()
    assert result["deleted_snapshots"] == result["deleted_records"] == 1
    assert ids(database) == {new}


def test_future_replacement_never_removes_old_facts(database):
    old = save([{"trade_date": "20261101", "value": 1}])
    new = save([{"trade_date": "20261101", "value": 2}], stamp="2026-11-20T00:00:00+00:00")
    assert prune()["deleted_records"] == 0
    assert ids(database) == {old, new}


@pytest.mark.parametrize("damage", ["hash", "missing_record", "provider", "coverage"])
def test_replacement_integrity_is_verified_before_old_is_deleted(database, damage):
    old = save([{"trade_date": "20261101", "value": 1}])
    new = save([{"trade_date": "20261101", "value": 2}], stamp="2026-11-04T00:00:00+00:00")
    with closing(get_connection(db_path=database)) as conn:
        if damage == "hash":
            conn.execute("UPDATE open_market_record SET payload_hash=NULL WHERE snapshot_id=%s", (new,))
        elif damage == "missing_record":
            conn.execute("DELETE FROM open_market_record WHERE snapshot_id=%s", (new,))
        elif damage == "provider":
            conn.execute("UPDATE open_market_snapshot SET provider='wrong' WHERE snapshot_id=%s", (new,))
        else:
            conn.execute("UPDATE open_market_snapshot_meta SET coverage_spec='{}' WHERE snapshot_id=%s", (new,))
        conn.commit()
    assert prune()["deleted_snapshots"] == 0
    assert ids(database) == {old, new}


def test_current_state_can_use_complete_containing_window_but_realtime_cannot(database):
    old = save([{"name": "old"}], dataset="stock_company", start="1900-01-01", end="2026-11-01")
    new = save([{"name": "new"}], dataset="stock_company", start="1900-01-01", end="2026-11-02", stamp="2026-11-04T00:00:00+00:00")
    rt_old = save([{"close": 1}], dataset="rt_stock", start="2026-11-01", end="2026-11-01")
    rt_new = save([{"close": 2}], dataset="rt_stock", start="2026-11-02", end="2026-11-02", stamp="2026-11-04T00:00:00+00:00")
    assert prune()["deleted_snapshots"] == 1
    assert ids(database) == {new, rt_old, rt_new}
    assert old not in ids(database)


def test_keep_latest_counts_verified_successors_in_same_window(database):
    for value in range(4):
        save([{"trade_date": "20261101", "value": value}], stamp=f"2026-11-0{value+3}T00:00:00+00:00")
    result = prune(keep_latest=2)
    assert result["deleted_snapshots"] == 2
    assert len(ids(database)) == 2


def test_cursor_visits_bounded_pages_without_changing_unique_history(database):
    for day in range(1, 7):
        save([{"trade_date": f"202611{day:02}"}], start=f"2026-11-{day:02}", end=f"2026-11-{day:02}")
    cursor, scanned = None, 0
    for _ in range(10):
        result = prune(cursor=cursor, batch_snapshots=2)
        assert result["scanned_snapshots"] <= 2
        scanned += result["scanned_snapshots"]
        cursor = result["next_cursor"]
        if not result["has_more"]:
            break
    assert scanned == 6 and cursor is None
    assert len(ids(database)) == 6


def test_oversized_record_and_byte_budgets_do_not_partially_erase(database):
    old = save([{"trade_date": "20261101", "body": "x"*1000} for _ in range(3)])
    new = save([{"trade_date": "20261101", "body": "y"*1000} for _ in range(3)], stamp="2026-11-04T00:00:00+00:00")
    result = prune(max_records=5)
    assert result["deleted_snapshots"] == 0
    assert old in result["oversized_snapshot_ids"]
    result = prune(max_bytes=2000)
    assert result["deleted_records"] == 0 and result["budget_exhausted"] == "byte_budget"
    assert ids(database) == {old, new}


def test_record_budget_bounds_reads_plus_deletes(database):
    for value in range(4):
        save([{"trade_date": "20261101", "value": value}], stamp=f"2026-11-0{value+3}T00:00:00+00:00")
    result = prune(max_records=3)
    assert result["verified_records"] + result["deleted_records"] <= 3
    assert result["deleted_snapshots"] <= 1


def test_dry_run_and_external_transaction_do_not_commit_deletions(database):
    old = save([{"trade_date": "20261101", "value": 1}])
    new = save([{"trade_date": "20261101", "value": 2}], stamp="2026-11-04T00:00:00+00:00")
    result = prune(dry_run=True)
    assert result["deleted_snapshots"] == 0 and result["would_delete_snapshots"] == 1
    assert ids(database) == {old, new}
    with closing(get_connection(db_path=database)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        result = prune(conn=conn, commit=False)
        assert result["deleted_snapshots"] == 1 and result["committed"] is False
        conn.rollback()
    assert ids(database) == {old, new}


def test_missing_lookup_index_fails_closed_without_scan(database):
    save([{"trade_date": "20261101"}])
    with closing(get_connection(db_path=database)) as conn:
        # Parent initialize may gain another equivalent index; remove every
        # non-PK index only inside this private test database.
        for row in conn.execute("PRAGMA index_list(open_market_snapshot)").fetchall():
            if row["origin"] != "pk":
                conn.execute('DROP INDEX "' + row["name"].replace('"', '""') + '"')
        conn.commit()
    result = prune()
    assert result["blocked_reason"] == "missing_required_snapshot_indexes"
    assert result["scanned_snapshots"] == 0


def test_time_exhaustion_rolls_back_whole_candidate(database, monkeypatch):
    old = save([{"trade_date": "20261101", "value": 1}, {"trade_date": "20261102", "value": 1}])
    new = save([{"trade_date": "20261101", "value": 2}, {"trade_date": "20261102", "value": 2}], stamp="2026-11-04T00:00:00+00:00")

    def timeout_after_first_delete(conn, header, chunk, budget):
        # Simulate a timeout after a real small DELETE inside the candidate tx.
        key = conn.execute("SELECT record_key FROM open_market_record WHERE snapshot_id=%s LIMIT 1", (header["snapshot_id"],)).fetchone()["record_key"]
        conn.execute("DELETE FROM open_market_record WHERE snapshot_id=%s AND record_key=%s", (header["snapshot_id"], key))
        raise retention._Stop("time_budget")

    monkeypatch.setattr(retention, "_delete", timeout_after_first_delete)
    result = prune(delete_chunk=1)
    assert result["deleted_snapshots"] == 0 and result["budget_exhausted"] == "time_budget"
    assert ids(database) == {old, new}
    with closing(get_connection(db_path=database)) as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM open_market_record WHERE snapshot_id=%s", (old,)).fetchone()["n"] == 2


def test_mysql_sql_uses_existing_indexes_and_row_locks():
    class Cursor:
        def execute(self, sql, params=()):
            self.sql = sql
        def fetchall(self):
            return [{"Key_name": "query", "Seq_in_index": 1, "Column_name": "dataset", "Sub_part": None},
                    {"Key_name": "query", "Seq_in_index": 2, "Column_name": "subject", "Sub_part": None},
                    {"Key_name": "query", "Seq_in_index": 3, "Column_name": "captured_at", "Sub_part": None}]
    class Connection:
        def cursor(self):
            return Cursor()
    assert retention._indexes(Connection(), "open_market_snapshot", True) == [("dataset", "subject", "captured_at")]
