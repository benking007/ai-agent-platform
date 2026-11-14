import asyncio
import datetime as dt
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from invstbot_selfhost.app import create_app
from invstbot_selfhost.config import Settings
from invstbot_selfhost.market import HttpMarketData, MockMarketData, UnknownSymbol
from invstbot_selfhost.mock_findata import create_mock_findata_app
from invstbot_selfhost.netguard import UnsafeURL, URLGuard

PUBLIC = URLGuard(allow_private=False, resolver=lambda host: ["93.184.216.34"])
PRIVATE = URLGuard(allow_private=False, resolver=lambda host: ["10.0.0.7"])
BYOK_KEY = "sk-user-supplied-key-0123456789"


def fake_llm(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    fake_llm.requests.append({"auth": request.headers.get("authorization"), "body": body, "url": str(request.url)})
    last = body["messages"][-1]
    if last["role"] == "user":
        return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {"content": "", "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "market_quote", "arguments": "{\"symbol\": \"NOVA.US\"}"}}]}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})
    return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": "NOVA quoted via BYOK"}}],
                                     "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}})


fake_llm.requests = []


@pytest.fixture
def make_client(tmp_path):
    clients = []

    def factory(db_name="t.db", **kwargs):
        settings = Settings(secret_key="test-secret-key-0123456789", database_url=f"sqlite:///{tmp_path / db_name}")
        kwargs.setdefault("url_guard", PUBLIC)
        kwargs.setdefault("http_transport", httpx.MockTransport(fake_llm))
        kwargs.setdefault("market", MockMarketData(today=dt.date(2026, 11, 13)))
        client = TestClient(create_app(settings, **kwargs))
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


def signup(client, email="a@example.com"):
    session = client.post("/api/v1/auth/register", json={"email": email, "password": "password123"}).json()
    client.headers["Authorization"] = f"Bearer {session['token']}"
    bot = client.get("/api/v1/bots").json()["items"][0]
    return session, bot


def events(client, run_id, after=0):
    out = []
    with client.stream("GET", f"/api/v1/runs/{run_id}/events", params={"after": after}) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("data: "):
                out.append(json.loads(line[6:]))
    return out


def wait_for(client, run_id, predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = client.get(f"/api/v1/runs/{run_id}").json()
        if predicate(run):
            return run
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} never matched: {run}")


def test_health_auth_and_contract_header(make_client):
    client = make_client()
    health = client.get("/api/v1/health")
    assert health.json()["ok"] is True and health.headers["InvstBot-Contract"] == "1"
    assert client.get("/api/v1/me").status_code == 401
    session, bot = signup(client)
    assert bot["name"] == "InvstBot" and bot["tool_policy_id"] == "assistant"
    assert client.post("/api/v1/auth/register", json={"email": "a@example.com", "password": "password123"}).status_code == 409
    assert client.post("/api/v1/auth/login", json={"email": "a@example.com", "password": "wrong-pass"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": "A@example.com", "password": "password123"}).status_code == 200
    client.headers["Authorization"] = "Bearer forged.token"
    assert client.get("/api/v1/me").status_code == 401
    assert client.get("/").status_code == 200 and "InvstBot" in client.get("/").text


def test_chat_run_with_demo_model_streams_events(make_client):
    client = make_client()
    _, bot = signup(client)
    run = client.post(f"/api/v1/bots/{bot['id']}/runs", json={"message": "ACME.US 最近走势怎么样"}).json()
    stream = events(client, run["id"])
    kinds = [e["kind"] for e in stream]
    assert kinds[0] == "run_started" and kinds[-1] == "run_finished"
    assert [e["seq"] for e in stream] == list(range(1, len(stream) + 1))
    assert {"tool_started", "tool_completed", "answer"} <= set(kinds)
    tools = [e["data"]["name"] for e in stream if e["kind"] == "tool_completed"]
    assert tools == ["market_quote", "market_history"]
    final = client.get(f"/api/v1/runs/{run['id']}").json()
    assert final["status"] == "completed" and "Acme Robotics" in final["answer"]
    assert final["model_ref"] == "demo/invest-demo" and final["usage"]["total_tokens"] > 0
    tail = events(client, run["id"], after=len(stream) - 2)
    assert [e["seq"] for e in tail] == [len(stream) - 1, len(stream)]
    history = client.get(f"/api/v1/bots/{bot['id']}/runs").json()["items"]
    assert [r["id"] for r in history] == [run["id"]]


def test_write_tool_waits_for_approval(make_client):
    client = make_client()
    _, bot = signup(client)
    run = client.post(f"/api/v1/bots/{bot['id']}/runs", json={"message": "add GOLD.ETF to my watchlist"}).json()
    waiting = wait_for(client, run["id"], lambda r: r["pending_approvals"])
    assert waiting["status"] == "waiting_user"
    assert client.get("/api/v1/watchlist").json()["items"] == []
    approval_id = waiting["pending_approvals"][0]
    assert client.post(f"/api/v1/runs/{run['id']}/approvals/{approval_id}", json={"approved": True}).status_code == 200
    stream = events(client, run["id"])
    assert "approval_requested" in [e["kind"] for e in stream]
    assert wait_for(client, run["id"], lambda r: r["status"] == "completed")
    assert [q["symbol"] for q in client.get("/api/v1/watchlist").json()["items"]] == ["GOLD.ETF"]
    assert client.post(f"/api/v1/runs/{run['id']}/approvals/{approval_id}", json={"approved": True}).status_code == 404


def test_never_ask_and_readonly_bots(make_client):
    client = make_client()
    signup(client)
    assert client.put("/api/v1/settings", json={"approval_mode": "never"}).json()["approval_mode"] == "never"
    bot = client.post("/api/v1/bots", json={"name": "Writer"}).json()
    run = client.post(f"/api/v1/bots/{bot['id']}/runs", json={"message": "add NOVA.US to watchlist"}).json()
    events(client, run["id"])
    assert [q["symbol"] for q in client.get("/api/v1/watchlist").json()["items"]] == ["NOVA.US"]

    reader = client.post("/api/v1/bots", json={"name": "Reader", "tool_policy_id": "readonly_market"}).json()
    run = client.post(f"/api/v1/bots/{reader['id']}/runs", json={"message": "add ACME.US to watchlist"}).json()
    stream = events(client, run["id"])
    assert "tool_started" not in [e["kind"] for e in stream]
    assert [q["symbol"] for q in client.get("/api/v1/watchlist").json()["items"]] == ["NOVA.US"]
    assert client.post("/api/v1/bots", json={"name": "x", "tool_policy_id": "root"}).status_code == 422


def test_byok_provider_key_is_encrypted_hidden_and_used(make_client):
    fake_llm.requests.clear()
    client = make_client()
    signup(client)
    created = client.post("/api/v1/providers", json={
        "name": "Mine", "base_url": "https://llm.example/v1", "api_key": BYOK_KEY, "models": ["m1", "m1", "m2"]}).json()
    assert created["has_key"] and created["key_hint"] == "…6789" and created["models"] == ["m1", "m2"]
    listing = client.get("/api/v1/providers").text
    assert BYOK_KEY not in listing and "api_key" not in listing
    stored = client.app.state.store.list_providers(1)[0]["api_key_enc"]
    assert BYOK_KEY not in stored

    refs = [m["ref"] for m in client.get("/api/v1/models").json()["items"]]
    assert f"{created['id']}/m1" in refs
    client.put("/api/v1/settings", json={"default_model_ref": f"{created['id']}/m1"})
    bot = client.get("/api/v1/bots").json()["items"][0]
    run = client.post(f"/api/v1/bots/{bot['id']}/runs", json={"message": "how is NOVA"}).json()
    stream = events(client, run["id"])
    final = client.get(f"/api/v1/runs/{run['id']}").json()
    assert final["status"] == "completed", final
    assert final["answer"] == "NOVA quoted via BYOK" and final["model_ref"] == f"{created['id']}/m1"
    assert final["usage"]["total_tokens"] == 40
    assert fake_llm.requests[0]["auth"] == f"Bearer {BYOK_KEY}"
    assert fake_llm.requests[0]["url"] == "https://llm.example/v1/chat/completions"
    assert {t["function"]["name"] for t in fake_llm.requests[0]["body"]["tools"]} >= {"market_quote", "watchlist_add"}
    assert BYOK_KEY not in json.dumps(stream)

    _, bot_b = signup(client, "b@example.com")
    run_b = client.post(f"/api/v1/bots/{bot_b['id']}/runs", json={"message": "hi", "model_ref": f"{created['id']}/m1"}).json()
    events(client, run_b["id"])
    stolen = client.get(f"/api/v1/runs/{run_b['id']}").json()
    assert stolen["status"] == "failed" and "not available" in stolen["error"]
    assert client.get(f"/api/v1/runs/{run['id']}").status_code == 404
    assert client.get("/api/v1/providers").json()["items"] == []


def test_provider_url_guard(make_client):
    client = make_client(url_guard=PRIVATE)
    signup(client)
    body = {"name": "x", "base_url": "https://internal.example/v1", "api_key": "k" * 20, "models": ["m"]}
    assert client.post("/api/v1/providers", json=body).status_code == 422
    with pytest.raises(UnsafeURL):
        PUBLIC.check("http://llm.example/v1")
    with pytest.raises(UnsafeURL):
        PUBLIC.check("https://user:pw@llm.example/v1")
    assert URLGuard(allow_private=True).check("http://localhost:11434/v1") == "http://localhost:11434/v1"


def test_cancel_running_tool(make_client):
    class SlowMarket(MockMarketData):
        async def quote(self, symbol):
            await asyncio.sleep(30)

    client = make_client(market=SlowMarket())
    _, bot = signup(client)
    run = client.post(f"/api/v1/bots/{bot['id']}/runs", json={"message": "ACME.US price"}).json()
    wait_for(client, run["id"], lambda r: r["status"] == "running")
    time.sleep(0.05)
    assert client.post(f"/api/v1/runs/{run['id']}/cancel").json() == {"cancelled": True}
    final = wait_for(client, run["id"], lambda r: r["status"] == "cancelled")
    assert final["error"] == "cancelled by user"


def test_unfinished_runs_fail_on_restart(make_client):
    client = make_client(db_name="restart.db")
    _, bot = signup(client)
    client.app.state.store.create_run(id="run-x", user_id=1, bot_id=bot["id"], trace_id="t", surface="bot_chat",
                                      trigger="user", status="running", prompt="p")
    restarted = make_client(db_name="restart.db")
    restarted.headers["Authorization"] = client.headers["Authorization"]
    assert restarted.get("/api/v1/runs/run-x").json()["status"] == "failed"


def test_market_endpoints_and_watchlist(make_client):
    client = make_client()
    signup(client)
    assert client.get("/api/v1/quotes/acme.us").json()["source"] == "mock"
    assert client.get("/api/v1/quotes/NOPE.XX").status_code == 404
    assert len(client.get("/api/v1/history/GOLD.ETF", params={"days": 10}).json()["items"]) == 10
    assert [i["symbol"] for i in client.get("/api/v1/instruments/search", params={"q": "示例"}).json()["items"]]
    assert client.post("/api/v1/watchlist", json={"symbol": "NOPE.XX"}).status_code == 404
    assert client.post("/api/v1/watchlist", json={"symbol": "csi.demo"}).json() == {"symbol": "CSI.DEMO"}
    assert client.delete("/api/v1/watchlist/CSI.DEMO").status_code == 204


def test_mock_market_is_deterministic():
    async def scenario():
        a = MockMarketData(today=dt.date(2026, 1, 5))
        b = MockMarketData(today=dt.date(2026, 1, 5))
        assert await a.quote("ACME.US") == await b.quote("ACME.US")
        with pytest.raises(UnknownSymbol):
            await a.quote("ZZZ")

    asyncio.run(scenario())


def test_http_market_data_speaks_mock_findata_contract():
    async def scenario():
        app = create_mock_findata_app(MockMarketData(today=dt.date(2026, 3, 2)))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://findata") as client:
            data = HttpMarketData("http://findata", client=client)
            quote = await data.quote("nova.us")
            assert quote["symbol"] == "NOVA.US" and quote["as_of"] == "2026-03-02"
            assert len(await data.history("NOVA.US", 5)) == 5
            assert (await data.search("acme"))[0]["symbol"] == "ACME.US"
            with pytest.raises(UnknownSymbol):
                await data.quote("NOPE.XX")

    asyncio.run(scenario())
