"""Real anonymous fixtures + failure, pagination and monitor contract tests."""
from __future__ import annotations

from datetime import datetime
import base64
import hashlib
import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.db_connection import get_connection
from kaipanla.client import Client, Response
from kaipanla.health import monitor
from kaipanla.parsers import SourceError, parse
from kaipanla.registry import DATASETS, request_params
from kaipanla.service import Service, TZ
from kaipanla.store import Store

FIXTURES = Path(__file__).parent / "fixtures" / "kaipanla"
NOW = datetime(2026, 11, 3, 12, tzinfo=TZ).timestamp()


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_bytes())


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("KAIPANLA_TAG_IDS", "")
    monkeypatch.setattr("kaipanla.service.time.time", lambda: NOW)
    return Store(lambda: get_connection(str(tmp_path / "kpl.sqlite")))


class FakeClient:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def fetch(self, dataset, params):
        self.calls.append((dataset, params))
        answer = self.answer(dataset, params)
        return Response(json.dumps(answer).encode(), 200, NOW, 7)


def seed_tags(store):
    parsed = parse("tags", fixture("robot_tag_config"))
    store.record("tags", "801159", None, state="healthy", payload=parsed, details={"row_count": 12}, now=NOW)


def test_all_real_fixtures_have_exact_body_hashes_and_no_identity_parameters():
    manifest = json.loads((FIXTURES / "manifest.json").read_text())
    assert len(manifest) == 25
    for evidence in manifest:
        body = (FIXTURES / evidence["fixture"]).read_bytes()
        assert hashlib.sha256(body).hexdigest() == evidence["body_sha256"]
        assert not {k.lower() for k in evidence["params"]} & {"token", "userid", "deviceid", "cookie", "authorization"}


def test_real_tags_preserve_scope_availability_and_sort_ids():
    robot = parse("tags", fixture("robot_tag_config"))
    other = parse("tags", fixture("tag_config"))
    assert len(robot["items"]) == 12
    assert len(other["items"]) == 7
    assert [row["tag_id"] for row in robot["items"] if not row["is_open"]] == ["17", "9"]
    tag = next(row["raw"] for row in robot["items"] if row["tag_id"] == "20")
    params = request_params("institution_ranking", "801159", "2026-11-02", tag=tag)
    assert params["Type"] == "29"
    assert params["IsZZ"] == "0"
    assert params["PlateID"] == "801159"


@pytest.mark.parametrize("dataset,name,day,count", [
    ("auction", "stock_auction", "2026-11-03", 31),
    ("dragon_tiger", "dragon_tiger", "2026-10-30", 83),
    ("members", "robot_members", "2026-11-02", 30),
    ("institution_ranking", "robot_institution_sort", "2026-11-02", 30),
])
def test_real_data_dates_and_only_verified_columns(dataset, name, day, count):
    data = parse(dataset, fixture(name), day)
    assert data["data_date"] == day and data["row_count"] == count
    assert data["is_complete"] is None
    if dataset == "institution_ranking":
        assert data["upstream_total"] == 1310
        assert "institution_increase" not in data["items"][0]
    if dataset == "auction":
        assert len({row["time_label"] for row in data["items"]}) == 10
        assert [row["sequence"] for row in data["items"]] == list(range(31))


@pytest.mark.parametrize("patch,code", [
    ({"errcode": "1001"}, "auth_required"), ({"errcode": 1016}, "auth_required"),
    ({"errcode": "1020"}, "parameter_rejected"), ({"list": []}, "empty_unverified"),
    ({"Day": []}, "date_missing"), ({"Day": ["2026-10-30"]}, "date_mismatch"),
    ({"list": [["longhuvip.com", "请登录"]]}, "placeholder_wall"),
])
def test_bad_upstream_is_never_accepted_as_good_data(patch, code):
    body = fixture("robot_members")
    body.update(patch)
    with pytest.raises(SourceError) as exc:
        parse("members", body, "2026-11-02")
    assert exc.value.code == code


def test_placeholder_wall_with_valid_column_count_is_restricted():
    body = fixture("robot_members")
    body["list"][0][1] = "longhuvip.com"
    with pytest.raises(SourceError) as exc:
        parse("members", body, "2026-11-02")
    assert exc.value.code == "placeholder_wall" and exc.value.restricted


@pytest.mark.parametrize("params", [{"Token": "0"}, {"UserID": "0"}, {"DeviceID": "x"}, {"url": "https://bad.test"}])
def test_transport_rejects_even_empty_or_zero_identity_and_arbitrary_url(params):
    with pytest.raises(ValueError):
        Client(pace=0).fetch("tags", {"a": DATASETS["tags"].action, "c": DATASETS["tags"].controller, **params})


def test_transport_never_reuses_cookies_or_follows_redirects():
    requests = []

    def handler(request):
        requests.append(request)
        assert "cookie" not in request.headers and "authorization" not in request.headers
        return httpx.Response(302, headers={"Location": "https://login.kaipanla.com/", "Set-Cookie": "identity=bad"})

    client = Client(transport=httpx.MockTransport(handler), pace=0)
    for _ in range(2):
        response = client.fetch("tags", request_params("tags", "801159", None))
        assert response.http_status == 302
    assert len(requests) == 2
    assert all(request.url.host == "apphwshhq.longhuvip.com" for request in requests)


def test_paging_budget_reports_partial_and_monitor_alert(store):
    seed_tags(store)
    service = Service(store, FakeClient(lambda *_: fixture("robot_members")))
    result = service.refresh("members", "801159", "2026-11-02", max_pages=1)
    assert result["status"] == "partial" and result["row_count"] == 30
    assert result["upstream_total"] == 40 and result["is_complete"] is False
    report = monitor(store, now=NOW, expected_date="2026-11-02")
    item = next(row for row in report["datasets"] if row["dataset"] == "members")
    assert item["status"] == "partial" and item["reason_code"] == "page_budget_exceeded"
    assert report["ready"] is False and report["coverage"]["full_market"] is False


def test_failure_preserves_last_success_data_and_exact_evidence(store):
    seed_tags(store)
    body = fixture("robot_members")
    body["Count"] = 30  # Synthetic pagination fixture: one complete query page.
    client = FakeClient(lambda *_: body)
    service = Service(store, client)
    assert service.refresh("members", "801159", "2026-11-02")["is_complete"] is True
    client.answer = lambda *_: {"errcode": "1001"}
    failed = service.refresh("members", "801159", "2026-11-02")
    assert failed["available"] is False and failed["status"] == "restricted"
    cached = service.read("members", "801159", "2026-11-02")
    assert cached["row_count"] == 30 and cached["last_attempt_status"] == "restricted"
    row = next(r for r in store.records() if r["dataset"] == "members")
    assert row["attempts"] == 2 and row["successes"] == 1 and row["consecutive_failures"] == 1
    conn = store.connect()
    try:
        evidence = conn.execute("SELECT * FROM kaipanla_evidence").fetchall()
        assert len(evidence) == 2
        for e in evidence:
            assert hashlib.sha256(base64.b64decode(e["raw_body_json"])).hexdigest() == e["response_sha256"]
    finally:
        conn.close()


def test_repeated_pages_cannot_fake_complete_coverage(store):
    seed_tags(store)
    body = fixture("robot_members")
    body["Count"] = 1000  # Synthetic larger pool requiring ordinary pagination.
    service = Service(store, FakeClient(lambda *_: body))
    result = service.refresh("members", "801159", "2026-11-02")
    assert result["is_complete"] is False and result["row_count"] == 30
    row = next(r for r in store.records() if r["dataset"] == "members")
    assert row["reason_code"] == "pagination_overlap"


def test_config_restriction_does_not_attempt_member_request(store):
    other = parse("tags", fixture("tag_config"))
    store.record("tags", "801821", None, state="healthy", payload=other)
    client = FakeClient(lambda *_: pytest.fail("restricted tag should not be requested"))
    result = Service(store, client).refresh("members", "801821", "2026-11-02")
    assert result["status"] == "restricted" and client.calls == []


def test_monitor_is_stable_cache_only_and_detects_stale_and_missing_calendar(store, monkeypatch):
    seed_tags(store)
    calls = []
    monkeypatch.setattr(Client, "fetch", lambda *_: calls.append(1))
    first = monitor(store, now=NOW, expected_date="2026-11-02")
    later = monitor(store, now=NOW + 60, expected_date="2026-11-02")
    assert first["state_token"] == later["state_token"] and calls == []
    assert first["counts"]["not_checked"] == 4
    stale = monitor(store, now=NOW + 86400, expected_date="2026-11-04")
    assert next(r for r in stale["datasets"] if r["dataset"] == "tags")["status"] == "stale"
    missing = monitor(store, now=NOW)
    assert missing["calendar_status"] == "unavailable" and missing["ready"] is False


def test_collector_lease_prevents_overlap_and_is_owner_scoped(store):
    first = store.acquire(now=100)
    assert first and store.acquire(now=101) is None
    store.release("wrong-owner")
    assert store.acquire(now=102) is None
    store.release(first)
    assert store.acquire(now=103)


def test_cache_apis_and_monitor_never_trigger_upstream(store, monkeypatch):
    import kaipanla.routes as routes
    service = Service(store, FakeClient(lambda *_: pytest.fail("GET must not fetch upstream")))
    monkeypatch.setattr(routes, "get_service", lambda: service)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.get("/api/v1/kaipanla/monitor")
        assert response.status_code == 200 and response.json()["ready"] is False
        assert client.get("/api/v1/kaipanla/capabilities").json()["unavailable_capabilities"]
        response = client.get("/api/v1/kaipanla/auction", params={"symbol": "000785", "date": "2026-11-03"})
        assert response.json()["status"] == "not_collected"
        assert client.get("/api/v1/kaipanla/auction", params={"symbol": "bad", "date": "2026-11-03"}).status_code == 422
        assert client.get("/api/v1/kaipanla/auction", params={"symbol": "000785", "date": "2026-02-31"}).status_code == 400


def test_source_switch_records_disabled_without_network(store, monkeypatch):
    monkeypatch.setenv("KAIPANLA_ENABLED", "0")
    service = Service(store, FakeClient(lambda *_: pytest.fail("disabled source")))
    assert service.refresh("tags", "801159")["status"] == "disabled"
    assert monitor(store, now=NOW)["status"] == "disabled"


def test_complete_pagination_requires_every_unique_row_and_same_date(store):
    seed_tags(store)
    def answer(_dataset, params):
        body = fixture("robot_members")
        if params["st"] == "40":
            extra = [list(row) for row in body["list"][:10]]
            for i, row in enumerate(extra):
                row[0] = str(600900 + i)
            body["list"].extend(extra)
        return body
    result = Service(store, FakeClient(answer)).refresh("members", "801159", "2026-11-02")
    assert result["is_complete"] is True and result["row_count"] == 40
    assert result["universe_complete"] is None


def test_real_small_pool_can_be_collected_without_changing_upstream_scope(store):
    seed_tags(store)
    def answer(_dataset, params):
        return fixture("robot_members_single_response" if params["st"] == "40" else "robot_members")
    client = FakeClient(answer)
    result = Service(store, client).refresh("members", "801159", "2026-11-02")
    assert result["is_complete"] is True and result["row_count"] == 40
    assert [p["Index"] for _, p in client.calls] == ["0", "0"]


def test_network_failure_and_recovery_change_monitor_state(store):
    seed_tags(store)
    client = FakeClient(lambda *_: fixture("stock_auction"))
    service = Service(store, client)
    service.refresh("auction", "000785", "2026-11-03")
    good = monitor(store, now=NOW, expected_date="2026-11-03")
    def fail(*_):
        raise SourceError("network_error", "test network failure")
    client.answer = fail
    service.refresh("auction", "000785", "2026-11-03")
    bad = monitor(store, now=NOW, expected_date="2026-11-03")
    assert bad["state_token"] != good["state_token"]
    item = next(r for r in bad["datasets"] if r["dataset"] == "auction")
    assert item["last_good_row_count"] == 31 and item["consecutive_failures"] == 1
    client.answer = lambda *_: fixture("stock_auction")
    service.refresh("auction", "000785", "2026-11-03")
    recovered = monitor(store, now=NOW, expected_date="2026-11-03")
    assert recovered["state_token"] == good["state_token"]


def test_old_session_is_stale_but_weekend_does_not_age_out_friday(store):
    seed_tags(store)
    payload = parse("auction", fixture("stock_auction"), "2026-11-03")
    store.record("auction", "000785", "2026-11-03", state="healthy", payload=payload, details={"data_date": "2026-11-03"}, now=NOW)
    future = monitor(store, now=NOW + 86400, expected_date="2026-11-04")
    assert next(r for r in future["datasets"] if r["dataset"] == "auction")["status"] == "stale"
    weekend = monitor(store, now=NOW + 3 * 86400, expected_date="2026-11-03")
    assert next(r for r in weekend["datasets"] if r["dataset"] == "tags")["status"] == "healthy"


def test_cron_registration_preserves_operator_disabled_state(store):
    from cron.cron_store import SOURCE_COMMANDS, CRON_SCHEMA, _ensure_builtin_cron_tasks
    from core.db_connection import execute_schema
    conn = store.connect()
    try:
        execute_schema(conn, CRON_SCHEMA)
        _ensure_builtin_cron_tasks(conn)
        conn.execute("UPDATE cron_tasks SET enabled=0,cron_expr='0 20 * * 0-4' WHERE source_id='kaipanla_daily'")
        conn.commit()
        _ensure_builtin_cron_tasks(conn)
        row = conn.execute("SELECT enabled,cron_expr FROM cron_tasks WHERE source_id='kaipanla_daily'").fetchone()
        assert row["enabled"] == 0 and row["cron_expr"] == '0 20 * * 0-4'
        assert SOURCE_COMMANDS["kaipanla_daily"][-1] == "crawl/crawl_kaipanla.py"
    finally:
        conn.close()


def test_duplicate_symbols_or_invalid_tag_sort_never_mark_complete(store):
    seed_tags(store)
    body = fixture("robot_members")
    body["list"][1][0] = body["list"][0][0]
    result = Service(store, FakeClient(lambda *_: body)).refresh("members", "801159", "2026-11-02")
    assert result["reason_code"] == "duplicate_symbols" and not result["available"]
    tags = parse("tags", fixture("robot_tag_config"))
    next(item["raw"] for item in tags["items"] if item["tag_id"] == "3")["TSZB_Type"] = "bad"
    store.record("tags", "801159", None, state="healthy", payload=tags)
    result = Service(store, FakeClient(lambda *_: pytest.fail("bad tag"))).refresh("members", "801159", "2026-11-02")
    assert result["reason_code"] == "schema_changed"


def test_transient_network_failure_retries_but_authentication_walls_do_not(store, monkeypatch):
    monkeypatch.setattr("kaipanla.service.time.sleep", lambda *_: None)
    attempts = []
    def answer(*_):
        attempts.append(1)
        if len(attempts) == 1:
            raise SourceError("network_error", "temporary")
        return fixture("stock_auction")
    service = Service(store, FakeClient(answer))
    assert service.refresh("auction", "000785", "2026-11-03")["available"] is True
    assert len(attempts) == 2
    client = FakeClient(lambda *_: {"errcode": "1001"})
    assert Service(store, client).refresh("auction", "000785", "2026-11-03")["status"] == "restricted"
    assert len(client.calls) == 1


def test_reviewed_bot_catalog_matches_live_kaipanla_routes():
    from kaipanla.routes import router
    baseline = json.loads((Path(__file__).resolve().parents[2] / "invstbot" / "scripts" / "fin_data_openapi_baseline.json").read_text())
    app = FastAPI()
    app.include_router(router)
    paths = app.openapi()["paths"]
    assert len(paths) == 12
    for path, methods in paths.items():
        frozen = baseline["paths"][path]
        assert frozen["methods"] == ["get"]
        live_required = {p["name"] for p in methods["get"].get("parameters", []) if p["required"]}
        frozen_required = {p["name"] for p in frozen["parameters_normalized"] if p["required"]}
        assert live_required == frozen_required
