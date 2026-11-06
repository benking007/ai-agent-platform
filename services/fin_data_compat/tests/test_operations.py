"""Trace/billing correlation, multi-worker metrics, migration and honest watermarks."""
import json
import time

from fastapi.testclient import TestClient
import httpx

from compat.config import Settings
from compat.main import create_app
from compat.store import Store
from compat.runtime_status import runtime_status


def test_trace_correlates_accounting_and_durable_metrics(tmp_path):
    settings = Settings(database=str(tmp_path / "db"), findata_token="private", ops_token="o" * 40)
    upstream = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(503,
        json={"error": "product_window_incomplete"})))
    app = create_app(settings, http_client=upstream)
    with TestClient(app) as client:
        store = app.state.store
        token = store.create_session({"issuer": "https://id.example", "sub": "test"})
        key = store.create_key(store.session(token)["user"]["id"], "one")["api_key"]
        response = client.post("/api/compat/v1/stock/basic-info", headers={"apiKey": key}, json={"stockCode": "600519"})
        assert response.status_code == 503
        trace = response.headers["X-Trace-ID"]
        assert response.json()["data"]["trace_id"] == trace
        with store.transaction() as conn:
            row = dict(conn.execute("SELECT * FROM request_outcomes WHERE trace_id=?", (trace,)).fetchone())
            assert row["business_code"] == 50301
            assert conn.execute("SELECT id FROM api_requests WHERE id=?", (row["reservation_id"],)).fetchone()
        assert client.get("/ops/metrics").status_code == 401
        text = client.get("/ops/metrics", headers={"Authorization": "Bearer " + settings.ops_token}).text
        assert 'code="50301"' in text and 'api="api-007"' in text
        assert key not in text and trace not in text
        # A separate worker reads identical persisted counters.
        assert text.startswith(Store(settings).metrics())
        outcome = dict(trace_id=trace, reference_id="api-007", upstream="findata", code=50301, elapsed=1)
        store.finalize(row["reservation_id"], 503, outcome=outcome)
        assert text.startswith(Store(settings).metrics())
        assert "default-src 'self'" in response.headers["Content-Security-Policy"]


def test_auth_and_parameter_failure_codes_are_preserved(tmp_path):
    app = create_app(Settings(database=str(tmp_path / "db")))
    with TestClient(app) as client:
        result = client.post("/api/compat/v1/stock/basic-info", json={})
        assert result.status_code == 401
        with app.state.store.transaction() as conn:
            assert conn.execute("SELECT business_code FROM request_outcomes").fetchone()[0] == 40101
        assert client.get("/live").json()["service"] == "fin-data-compat"


def test_http_200_spa_does_not_pass_readiness(tmp_path):
    settings = Settings(database=str(tmp_path / "db"), findata_token="f", ifund_pat="p",
                        client_secret="s" * 40, chart_token="c", ops_token="o" * 40)
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, text="<html>SPA</html>")))
    app = create_app(settings, http_client=http)
    with TestClient(app) as client:
        result = client.get("/ops/readiness", headers={"Authorization": "Bearer " + settings.ops_token})
        assert result.status_code == 503
        assert all(item["status"] == "unavailable" for item in result.json()["dependencies"].values())


def test_runtime_staleness_and_expiration_fail_closed(tmp_path):
    path = tmp_path / "status.json"
    now = time.time()
    path.write_text(json.dumps({"generated_at": now, "status": "ready", "products": {
        "api-007": {"status": "ready", "valid_until": now + 60, "row_count": 50}}}))
    assert runtime_status(path, now=now)["status"] == "ready"
    assert runtime_status(path, now=now + 61)["products"]["api-007"]["status"] == "stale"
    assert runtime_status(path, now=now + 181)["status"] == "stale"
    path.write_text("{}")
    assert runtime_status(path)["status"] == "unavailable"


def test_no_additional_charge_cannot_be_overridden_by_operator_units(tmp_path):
    store = Store(Settings(database=str(tmp_path / "db")))
    store.initialize()
    session = store.create_session({"issuer": "https://id.example", "sub": "test"})
    principal = store.session(session)["user"]["id"]
    key = store.create_key(principal, "one")["api_key"]
    with store.transaction() as conn:
        conn.execute("INSERT INTO operation_policies VALUES(?,?,1)", ("api-212", 10000))
    request = store.admit(key, "bis", reference_id="api-212", no_additional_charge=True)
    store.finalize(request, 200)
    assert store.usage(principal)["entitlement"]["used_units"] == 0
    assert store.usage(principal)["used"] == 1  # resource/request limits still apply


def test_verified_undisclosed_is_distinct_from_ready_and_transport_failure(tmp_path):
    path=tmp_path/'status.json'; now=time.time()
    path.write_text(json.dumps({'generated_at':now,'status':'not_ready','products':{'api-263':{
        'status':'not_disclosed','valid_until':now+60,'scope_count':0,'expected_scope_count':8,
        'scope_states':{'not_disclosed':8,'failed':0},'universe':{'total':10,'unknown':2,'secret':'not-public'}}}}))
    state=runtime_status(path,now=now)
    assert state['status']=='not_ready'
    assert state['products']['api-263']['status']=='not_disclosed'
    assert state['products']['api-263']['universe']=={'total':10,'unknown':2}


def test_partial_manifest_cannot_claim_all_platform_data_complete(tmp_path,monkeypatch):
    path=tmp_path/'runtime.json';now=time.time()
    path.write_text(json.dumps({'generated_at':now,'status':'ready','products':{'api-007':{
        'status':'ready','valid_until':now+100,'row_count':10}}}))
    app=create_app(Settings(database=str(tmp_path/'db'),ops_token='o'*40,runtime_status_file=str(path)))
    async def sources():return {'findata':{'status':'ok'}}
    monkeypatch.setattr(app.state.upstream,'readiness',sources)
    with TestClient(app) as client:
        body=client.get('/ops/readiness',headers={'Authorization':'Bearer '+'o'*40}).json()
    assert body['status']=='ready' and body['data_status']=='partial'
    assert body['data_api_expected']==296 and body['data_api_not_ready']==295


def test_partial_scope_survives_cross_worker_snapshot_merge(tmp_path):
    now=time.time();files=[]
    for i,state in enumerate(['ready','partial']):
        path=tmp_path/str(i);files.append(str(path))
        path.write_text(json.dumps({'generated_at':now,'status':'ready' if state=='ready' else 'not_ready',
             'products':{'api-029':{'status':state,'valid_until':now+50-i,'row_count':1}}}))
    merged=runtime_status(','.join(files),now=now)
    assert merged['products']['api-029']['status']=='partial'
    assert merged['products']['api-029']['valid_until']==now+49
    assert merged['status']=='not_ready' and merged['worker_status']=='online'
