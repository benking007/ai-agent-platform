"""Seven-day lifecycle contracts against isolated SQLite, never live storage."""
from datetime import datetime
import hashlib
import json
import sqlite3

import pytest

from core.db_connection import execute_schema, get_connection
from kaipanla.client import Response
from kaipanla.full_market import SCHEMA as QUEUE_SCHEMA
from kaipanla.retention import cleanup
from kaipanla.store import Store, dumps, query_key

NOW = 1793685600.0
DAY_SECONDS = 86400
CUTOFF = NOW - 7 * DAY_SECONDS
OLD = CUTOFF - 1
BASE_TABLES = ("kaipanla_snapshots", "kaipanla_ingestion", "kaipanla_evidence")
QUEUE_TABLES = ("kaipanla_full_market_runs", "kaipanla_full_market_tasks", "kaipanla_full_market_circuits")


@pytest.fixture(autouse=True)
def forbid_upstream(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Retention must never access an upstream data service")
    monkeypatch.setattr("kaipanla.client.Client.fetch", forbidden)
    monkeypatch.setattr("httpx.Client.request", forbidden)
    monkeypatch.setattr("httpx.Client.send", forbidden)


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "retention.sqlite"
    value = Store(lambda: get_connection(str(path)))
    value.test_path = path
    conn = value.connect()
    try:
        execute_schema(conn, QUEUE_SCHEMA)
        conn.commit()
    finally:
        conn.close()
    return value


def sql(store, statement, params=()):
    conn = store.connection()
    try:
        cur = conn.execute(statement, params)
        result = [dict(row) for row in cur.fetchall()] if cur.description else None
        conn.commit()
        return result
    finally:
        conn.close()


def rows(store, table):
    assert table in {*BASE_TABLES, *QUEUE_TABLES, "kaipanla_collection_lease"}
    return sql(store, f"SELECT * FROM {table}")


def database_dump(path):
    conn = sqlite3.connect(str(path))
    try:
        return "\n".join(conn.iterdump())
    finally:
        conn.close()


def table_names(path):
    conn = sqlite3.connect(str(path))
    try:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def table_report(report, name):
    return next(item for item in report["tables"] if item["table"] == name)


def evidence(store, *, stamp=OLD):
    return store.evidence("auction", "retention-test", {}, Response(b'{"errcode":"0"}', 200, stamp, 1))


def snapshot(store, symbol, *, stamp=OLD, requested_date="2026-10-01", refs=()):
    payload = {"data_date": requested_date, "items": [{"symbol": symbol, "price": 1}],
               "row_count": 1, "evidence_ids": list(refs)}
    store.record("auction", symbol, requested_date, state="healthy", payload=payload,
                 details={"evidence_ids": list(refs)}, now=stamp)
    return query_key("auction", symbol, requested_date)


def queue_run(store, run_id, *, updated_at=OLD, refs=()):
    day = f"2026-10-{int(hashlib.sha256(run_id.encode()).hexdigest(), 16) % 27 + 1:02d}"
    # Caller-generated distinct names may hash to one day; the run identity is
    # independently stable, and tests supply no more than two distinct runs.
    used = {row["requested_date"] for row in rows(store, "kaipanla_full_market_runs")}
    if day in used:
        day = "2026-09-01"
    sql(store, "INSERT INTO kaipanla_full_market_runs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, day, "synthetic-master", "[]", 1, "completed", 1, OLD, updated_at, updated_at, None))
    sql(store, "INSERT INTO kaipanla_full_market_tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, "600570", "auction", 0, day, "succeeded", 1, updated_at, updated_at, None,
         dumps(list(refs)), 1, 0))
    sql(store, "INSERT INTO kaipanla_full_market_circuits VALUES (?,?,?,?,?)",
        (run_id, "stock_profile", "source_auth_restricted", "auth_required", updated_at))


def assert_cutoff(report):
    value = report["cutoff_at"]
    actual = datetime.fromisoformat(value).timestamp() if isinstance(value, str) else value
    assert actual == CUTOFF
    assert report["retention_days"] == 7


def test_dry_run_reports_expired_rows_without_writes_or_lease(store, monkeypatch):
    snapshot(store, "600570")
    evidence(store)
    queue_run(store, "old-run")
    before = database_dump(store.test_path)
    monkeypatch.setattr(store, "acquire", lambda *_args, **_kwargs: pytest.fail("dry-run acquired a lease"))
    monkeypatch.setattr(store, "renew", lambda *_args, **_kwargs: pytest.fail("dry-run renewed a lease"))
    report = cleanup(store, now=NOW)
    assert report["apply"] is False and report["deleted_rows"] == 0
    assert "space" in report
    assert report["status"] in {"healthy", "partial"}
    assert_cutoff(report)
    assert table_report(report, "kaipanla_snapshots")["eligible_rows"] == 1
    assert all(item["deleted_rows"] == 0 for item in report["tables"])
    assert database_dump(store.test_path) == before


def test_dry_run_predicts_complete_cascade_deletions_per_table(store):
    expired_snapshot_ref, retained_snapshot_ref, expired_task_ref, retained_task_ref, orphan = [evidence(store) for _ in range(5)]
    snapshot(store, "600570", refs=[expired_snapshot_ref])
    retained = snapshot(store, "600519", stamp=NOW - 1, refs=[retained_snapshot_ref])
    sql(store, "UPDATE kaipanla_ingestion SET last_attempt_at=? WHERE cache_key=?", (OLD, retained))
    queue_run(store, "expired-run", refs=[expired_task_ref])
    queue_run(store, "retained-run", updated_at=CUTOFF, refs=[retained_task_ref])
    before = database_dump(store.test_path)
    preview = cleanup(store, now=NOW)
    assert preview["status"] == "healthy" and preview["deleted_rows"] == 0
    assert database_dump(store.test_path) == before
    expected = {item["table"]: item["eligible_rows"] for item in preview["tables"]}
    assert expected["kaipanla_snapshots"] == 1
    assert expected["kaipanla_ingestion"] == 1
    assert expected["kaipanla_full_market_runs"] == 1
    assert expected["kaipanla_full_market_tasks"] == 1
    assert expected["kaipanla_full_market_circuits"] == 1
    assert expected["kaipanla_evidence"] == 3
    applied = cleanup(store, apply=True, now=NOW, batch_size=100, max_batches=100)
    assert applied["status"] == "healthy" and applied["has_more"] is False
    assert {item["table"]: item["deleted_rows"] for item in applied["tables"]} == expected
    assert applied["deleted_rows"] == sum(expected.values())
    assert {row["evidence_id"] for row in rows(store, "kaipanla_evidence")} == {retained_snapshot_ref, retained_task_ref}
    assert orphan not in {row["evidence_id"] for row in rows(store, "kaipanla_evidence")}


@pytest.mark.parametrize("apply", [False, True])
def test_database_without_kaipanla_tables_is_safely_skipped_without_ddl(tmp_path, monkeypatch, apply):
    path = tmp_path / "uninitialized.sqlite"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE unrelated_cache (value TEXT)")
    conn.execute("INSERT INTO unrelated_cache VALUES ('preserve')")
    conn.commit(); conn.close()
    value = Store(lambda: get_connection(str(path)))
    before = database_dump(path)
    monkeypatch.setattr(value, "connect", lambda: pytest.fail("cleanup initialized Kaipanla schema"))
    monkeypatch.setattr(value, "acquire", lambda *_args, **_kwargs: pytest.fail("empty database acquired a lease"))
    report = cleanup(value, apply=apply, now=NOW)
    assert report["deleted_rows"] == 0 and report["has_more"] is False
    assert report["status"] == "healthy"
    assert table_names(path) == {"unrelated_cache"} and database_dump(path) == before


def test_age_uses_fetch_time_with_strict_seven_day_boundary_and_cleanup_is_idempotent(store):
    snapshot(store, "600570", stamp=OLD, requested_date="2026-11-03")
    snapshot(store, "600519", stamp=CUTOFF, requested_date="2026-01-01")
    snapshot(store, "000785", stamp=NOW - 1, requested_date="2020-01-01")
    report = cleanup(store, apply=True, now=NOW)
    assert report["status"] == "healthy" and report["has_more"] is False
    assert_cutoff(report)
    assert {row["scope_key"] for row in rows(store, "kaipanla_snapshots")} == {"600519", "000785"}
    assert {row["scope_key"] for row in rows(store, "kaipanla_ingestion")} == {"600519", "000785"}
    assert table_report(report, "kaipanla_snapshots")["deleted_rows"] == 1
    assert len(rows(store, "kaipanla_collection_lease")) == 1
    second = cleanup(store, apply=True, now=NOW)
    assert second["deleted_rows"] == 0 and second["has_more"] is False


def test_recent_failure_and_its_evidence_survive_while_expired_last_good_snapshot_is_removed(store):
    old_good = evidence(store)
    recent_failure = evidence(store, stamp=NOW - 1)
    snapshot(store, "600570", refs=[old_good])
    store.record("auction", "600570", "2026-10-01", state="failed", reason_code="network_error",
                 details={"evidence_ids": [recent_failure]}, now=NOW - 1)
    cleanup(store, apply=True, now=NOW)
    assert rows(store, "kaipanla_snapshots") == []
    attempts = rows(store, "kaipanla_ingestion")
    assert len(attempts) == 1 and attempts[0]["result_state"] == "failed"
    assert attempts[0]["reason_code"] == "network_error" and attempts[0]["last_attempt_at"] == NOW - 1
    assert {row["evidence_id"] for row in rows(store, "kaipanla_evidence")} == {recent_failure}


def test_old_ingestion_is_protected_if_its_snapshot_is_still_retained(store):
    key = snapshot(store, "600570", stamp=NOW - 1)
    sql(store, "UPDATE kaipanla_ingestion SET last_attempt_at=? WHERE cache_key=?", (OLD, key))
    cleanup(store, apply=True, now=NOW)
    assert len(rows(store, "kaipanla_snapshots")) == 1
    assert len(rows(store, "kaipanla_ingestion")) == 1


def test_old_evidence_is_protected_by_each_remaining_reference_location(store):
    snapshot_ref, ingestion_ref, task_ref, orphan = [evidence(store) for _ in range(4)]
    snapshot_key = snapshot(store, "600570", stamp=NOW - 1, refs=[snapshot_ref])
    # Isolate protection by snapshot payload rather than matching ingestion.
    sql(store, "UPDATE kaipanla_ingestion SET details_json='{}' WHERE cache_key=?", (snapshot_key,))
    store.record("auction", "600519", "2026-10-02", state="failed", reason_code="network_error",
                 details={"evidence_ids": [ingestion_ref]}, now=NOW - 1)
    queue_run(store, "current-run", updated_at=NOW - 1, refs=[task_ref])
    report = cleanup(store, apply=True, now=NOW)
    assert report["status"] == "healthy"
    assert {row["evidence_id"] for row in rows(store, "kaipanla_evidence")} == {snapshot_ref, ingestion_ref, task_ref}
    assert table_report(report, "kaipanla_evidence")["deleted_rows"] == 1
    assert orphan not in {row["evidence_id"] for row in rows(store, "kaipanla_evidence")}


def test_expired_run_children_are_deleted_before_parent_and_release_evidence(store):
    expired_ref = evidence(store)
    retained_ref = evidence(store)
    queue_run(store, "old-run", refs=[expired_ref])
    queue_run(store, "current-run", updated_at=CUTOFF, refs=[retained_ref])
    # Foreign-key-like triggers make the dependency order externally observable.
    sql(store, """CREATE TRIGGER no_parent_before_children BEFORE DELETE ON kaipanla_full_market_runs
        BEGIN
          SELECT CASE WHEN EXISTS(SELECT 1 FROM kaipanla_full_market_tasks WHERE run_id=OLD.run_id)
            OR EXISTS(SELECT 1 FROM kaipanla_full_market_circuits WHERE run_id=OLD.run_id)
            THEN RAISE(ABORT, 'run deleted before children') END;
        END""")
    report = cleanup(store, apply=True, now=NOW)
    assert report["status"] == "healthy"
    for table in QUEUE_TABLES:
        assert {row["run_id"] for row in rows(store, table)} == {"current-run"}
    assert {row["evidence_id"] for row in rows(store, "kaipanla_evidence")} == {retained_ref}


@pytest.mark.parametrize("location", ["snapshot", "ingestion", "task"])
@pytest.mark.parametrize("bad_json", ['{"evidence_ids":["partial-id"', '{"evidence_ids":', 'not-json'])
def test_invalid_reference_json_fails_closed_for_evidence_but_allows_other_expiry(store, location, bad_json):
    protected_unknown = evidence(store)
    snapshot(store, "600570", stamp=OLD)
    if location == "snapshot":
        key = snapshot(store, "600519", stamp=NOW - 1)
        sql(store, "UPDATE kaipanla_snapshots SET payload_json=? WHERE cache_key=?", (bad_json, key))
    elif location == "ingestion":
        store.record("auction", "600519", "2026-10-02", state="failed", now=NOW - 1)
        sql(store, "UPDATE kaipanla_ingestion SET details_json=? WHERE scope_key='600519'", (bad_json,))
    else:
        queue_run(store, "current-run", updated_at=NOW - 1)
        sql(store, "UPDATE kaipanla_full_market_tasks SET evidence_ids_json=?", (bad_json,))
    report = cleanup(store, apply=True, now=NOW)
    assert report["status"] == "partial"
    assert {row["evidence_id"] for row in rows(store, "kaipanla_evidence")} == {protected_unknown}
    assert not any(row["scope_key"] == "600570" for row in rows(store, "kaipanla_snapshots"))
    assert table_report(report, "kaipanla_evidence")["deleted_rows"] == 0


def test_global_delete_budget_is_bounded_across_tables_and_eventually_finishes(store):
    for index in range(5):
        ref = evidence(store)
        snapshot(store, f"{600570 + index:06d}", refs=[ref])
    before = sum(len(rows(store, table)) for table in (*BASE_TABLES, *QUEUE_TABLES))
    first = cleanup(store, apply=True, now=NOW, batch_size=1, max_batches=2)
    after = sum(len(rows(store, table)) for table in (*BASE_TABLES, *QUEUE_TABLES))
    assert 0 < first["deleted_rows"] <= 2 and before - after == first["deleted_rows"]
    assert sum(item["deleted_rows"] for item in first["tables"]) == first["deleted_rows"]
    assert first["has_more"] is True and first["status"] == "partial"
    for _ in range(20):
        current = cleanup(store, apply=True, now=NOW, batch_size=1, max_batches=2)
        assert current["deleted_rows"] <= 2
        if not current["has_more"]:
            break
    else:
        pytest.fail("Bounded retention batches made no eventual progress")
    assert all(rows(store, table) == [] for table in (*BASE_TABLES, *QUEUE_TABLES))


@pytest.mark.parametrize("location,bad_shape", [
    ("snapshot", '[]'), ("snapshot", '{"evidence_ids":"unrecognized-reference"}'),
    ("ingestion", '{"evidence_ids":{"unexpected":"shape"}}'),
    ("task", '{"evidence_ids":[]}'), ("task", '[1]'),
    ("snapshot", '{"evidence_ids":null}'), ("ingestion", '{"evidence_ids":null}'),
    ("task", 'null'),
])
def test_changed_reference_structure_cannot_be_interpreted_as_no_references(store, location, bad_shape):
    unknown_reference = evidence(store)
    if location == "snapshot":
        key = snapshot(store, "600570", stamp=NOW - 1)
        sql(store, "UPDATE kaipanla_snapshots SET payload_json=? WHERE cache_key=?", (bad_shape, key))
    elif location == "ingestion":
        store.record("auction", "600570", "2026-10-01", state="failed", now=NOW - 1)
        sql(store, "UPDATE kaipanla_ingestion SET details_json=?", (bad_shape,))
    else:
        queue_run(store, "current-run", updated_at=NOW - 1)
        sql(store, "UPDATE kaipanla_full_market_tasks SET evidence_ids_json=?", (bad_shape,))
    report = cleanup(store, apply=True, now=NOW)
    assert report["status"] == "partial"
    assert {row["evidence_id"] for row in rows(store, "kaipanla_evidence")} == {unknown_reference}


@pytest.mark.parametrize("limit", ["MAX_REFERENCE_ROWS", "MAX_REFERENCE_IDS", "MAX_EVIDENCE_SCAN_ROWS"])
def test_bounded_reference_or_evidence_scan_never_deletes_from_a_truncated_view(store, monkeypatch, limit):
    import kaipanla.retention as retention
    refs = [evidence(store) for _ in range(3)]
    snapshot(store, "600570", stamp=NOW - 1, refs=refs[:2])
    monkeypatch.setattr(retention, limit, 1)
    report = cleanup(store, apply=True, now=NOW)
    assert report["status"] == "partial" and report["has_more"] is True
    assert {row["evidence_id"] for row in rows(store, "kaipanla_evidence")} == set(refs)
    assert table_report(report, "kaipanla_evidence")["deleted_rows"] == 0


def test_active_collector_lease_blocks_cleanup_without_mutation(store):
    snapshot(store, "600570")
    owner = store.acquire(now=NOW)
    assert owner
    before = database_dump(store.test_path)
    try:
        report = cleanup(store, apply=True, now=NOW)
        assert report["status"] == "busy" and report["deleted_rows"] == 0
        assert database_dump(store.test_path) == before
    finally:
        store.release(owner)


def test_lease_renewal_failure_stops_before_unprotected_deletion(store, monkeypatch):
    snapshot(store, "600570")
    before = {table: rows(store, table) for table in (*BASE_TABLES, *QUEUE_TABLES)}
    renewals = []
    def lost(*_args, **_kwargs):
        renewals.append(True)
        return False
    monkeypatch.setattr(store, "renew", lost)
    report = cleanup(store, apply=True, now=NOW)
    assert renewals and report["status"] in {"partial", "busy"} and report["deleted_rows"] == 0
    assert {table: rows(store, table) for table in (*BASE_TABLES, *QUEUE_TABLES)} == before


def test_lease_loss_between_batches_preserves_backlog_for_a_later_safe_run(store, monkeypatch):
    for index in range(3):
        snapshot(store, f"{600570 + index:06d}")
    initial = len(rows(store, "kaipanla_snapshots"))
    original = store.renew
    def lost_after_one_committed_batch(*args, **kwargs):
        return False if len(rows(store, "kaipanla_snapshots")) < initial else original(*args, **kwargs)
    monkeypatch.setattr(store, "renew", lost_after_one_committed_batch)
    first = cleanup(store, apply=True, now=NOW, batch_size=1)
    assert first["status"] == "partial" and first["has_more"] is True
    assert first["deleted_rows"] == 1 and len(rows(store, "kaipanla_snapshots")) == initial - 1
    assert len(rows(store, "kaipanla_ingestion")) == initial
    monkeypatch.setattr(store, "renew", original)
    second = cleanup(store, apply=True, now=NOW, batch_size=1)
    assert second["has_more"] is False
    assert rows(store, "kaipanla_snapshots") == [] and rows(store, "kaipanla_ingestion") == []


@pytest.mark.parametrize("params", [
    {"retention_days": 0}, {"retention_days": -1}, {"retention_days": True}, {"retention_days": 7.5},
    {"batch_size": 0}, {"batch_size": -1}, {"batch_size": True}, {"batch_size": 1.5},
    {"max_batches": 0}, {"max_batches": -1}, {"max_batches": True}, {"max_batches": 1.5},
    {"now": float("nan")}, {"now": float("inf")}, {"now": True}, {"apply": "yes"},
])
def test_invalid_parameters_never_modify_tables_or_lease(store, params):
    snapshot(store, "600570")
    before = database_dump(store.test_path)
    options = {"apply": True, "now": NOW, **params}
    with pytest.raises(ValueError):
        cleanup(store, **options)
    assert database_dump(store.test_path) == before
