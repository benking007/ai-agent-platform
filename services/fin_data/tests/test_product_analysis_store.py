"""Shared atomic resources retain source dates and obey the same disk bounds."""
from product_analysis.store import Store


def put_resource(store, key, payload, *, now, ttl=21600):
    owner = store.acquire(key, now=now, seconds=10)
    assert owner is not None
    assert store.put_resource(key, payload, now=now, ttl=ttl, owner=owner)
    store.release(key, owner)


def test_resource_persists_raw_atomic_response_and_separate_expiry_metadata(tmp_path):
    path = tmp_path / "atomic.sqlite"
    store = Store(path)
    payload = {"code": "600570", "count": 1, "records": [{"year": "2027", "eps_avg": 2.0,
                                                           "n_institutions": 12}], "as_of": None}
    put_resource(store, "eps:600570", payload, now=100)
    another_worker = Store(path)
    cached = another_worker.resource("eps:600570")
    assert cached == {"payload": payload, "fetched_at": 100, "expires_at": 21700}
    assert cached["payload"]["as_of"] is None
    assert "fetched_at" not in cached["payload"]
    cached["payload"]["records"][0]["eps_avg"] = 99
    assert another_worker.resource("eps:600570")["payload"] == payload
    # Read callers can distinguish an expired resource without rewriting dates.
    assert another_worker.resource("eps:600570")["expires_at"] <= 21700


def test_resource_uses_shared_lease_and_fences_late_workers(tmp_path):
    store = Store(tmp_path / "leases.sqlite")
    old = store.acquire("eps", now=100, seconds=1)
    assert store.acquire("eps", now=100.5, seconds=10) is None
    new = store.acquire("eps", now=102, seconds=10)
    assert new is not None
    assert not store.put_resource("eps", {"stale": True}, now=102, ttl=100, owner=old)
    assert store.put_resource("eps", {"value": 2}, now=102, ttl=100, owner=new)
    store.release("eps", old)
    assert store.acquire("eps", now=103, seconds=10) is None
    assert store.resource("eps")["payload"] == {"value": 2}


def test_resource_retention_is_fetch_time_based_with_strict_seven_day_boundary(tmp_path):
    store = Store(tmp_path / "retention.sqlite")
    day7 = 7 * 86400
    put_resource(store, "old", {"as_of": "2099-01-01"}, now=99)
    put_resource(store, "boundary", {"as_of": "2000-01-01"}, now=100)
    put_resource(store, "recent", {"as_of": None}, now=101)
    report = store.monitor(now=100 + day7)
    assert store.resource("old") is None
    assert store.resource("boundary")["payload"]["as_of"] == "2000-01-01"
    assert report["storage"]["resource_rows"] == 2
    # Resources are not business modules and do not masquerade as module health.
    assert report["storage"]["module_rows"] == 0
    assert sum(report["module_states"].values()) == 0
    store.monitor(now=101 + day7)
    assert store.resource("boundary") is None
    assert store.resource("recent") is not None


def test_resource_row_cap_and_shared_payload_byte_cap_cover_all_three_tables(tmp_path):
    store = Store(tmp_path / "bounds.sqlite", max_rows=2, max_bytes=1000)
    for n in range(5):
        put_resource(store, f"r{n}", {"raw": "r" * 160}, now=100 + n)
    assert store.monitor(now=105)["storage"]["resource_rows"] <= 2
    owner = store.acquire("module", now=106, seconds=10)
    store.put_module("module", {"status": "ok", "raw": "m" * 160}, now=106, ttl=100, owner=owner)
    snapshot_id = store.put_snapshot({"data": "s" * 400}, now=107)
    report = store.monitor(now=107)["storage"]
    assert report["payload_bytes"] <= 1000
    assert report["module_rows"] <= 2 and report["resource_rows"] <= 2 and report["snapshot_rows"] <= 2
    assert store.snapshot(snapshot_id, now=107) is not None
    # Check the actual combined bytes, not only a reported cap constant.
    with store.connect() as conn:
        actual = sum(conn.execute(f"SELECT COALESCE(SUM(bytes),0) FROM {table}").fetchone()[0]
                     for table in ("pa_modules", "pa_resources", "pa_snapshots"))
    assert actual == report["payload_bytes"]


def test_oversize_atomic_resource_is_not_persisted_or_claimed_success(tmp_path):
    store = Store(tmp_path / "size.sqlite", max_bytes=100)
    owner = store.acquire("large", now=100, seconds=10)
    assert not store.put_resource("large", {"data": "x" * 1000}, now=100, ttl=100, owner=owner)
    assert store.resource("large") is None
