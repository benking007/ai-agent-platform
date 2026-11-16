"""Pure config/signing plus private transport framing, no external services."""
import asyncio
import copy
import json
from pathlib import Path
from unittest.mock import AsyncMock,Mock,patch

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from invstbot_api.harness.bootstrap import install
from invstbot_api.harness.client import HarnessClient,HarnessEndpoint,HarnessTransportError
from invstbot_api.harness.contracts import SCHEMA_PATH
from invstbot_api.harness.settings import HarnessSettings
from invstbot_api.harness.tokens import PlatformTokenIssuer,SigningKey
from invstbot_api.harness.worker import HarnessWorker


def fixture(name):return json.loads((SCHEMA_PATH.parent/"fixtures"/name).read_text())


def endpoint(**overrides):
    fields=dict(base_url="https://private.test:8443",ca_file="explicit-ca",cert_file="explicit-cert",key_file="explicit-key",
                instance_id="pool-1",runtime_version="agim@1.0",build_sha="build1")
    return HarnessEndpoint(**dict(fields,**overrides))


def issuer():
    return PlatformTokenIssuer(service_key=SigningKey("platform-services","s1",Ed25519PrivateKey.generate()),
        execution_key=SigningKey("platform-executions","e1",Ed25519PrivateKey.generate()),clock=lambda:10000)


def identity():
    claims=fixture("claims.execution.json")
    return {k:v for k,v in claims.items() if k not in {"iss","aud","sub","iat","nbf","exp","jti"}}


def test_config_and_api_install_never_read_keys_or_construct_private_clients(monkeypatch):
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","api")
    from app import service_role
    from app import mybot_stream
    monkeypatch.setattr(mybot_stream,"_REMOTE_STREAM_READER",None)
    monkeypatch.setattr(service_role,"_CONTROL_COMPONENTS",{})
    monkeypatch.setattr(service_role,"_ADMISSION_HOOK",None)
    env={"INVSTBOT_HARNESS_BACKEND":"agim","INVSTBOT_AGIM_POOLS":json.dumps({"primary":endpoint().__dict__}),"INVSTBOT_AGIM_PRIMARY_POOL":"primary"}
    with patch("invstbot_api.harness.worker.load_issuer") as keys,patch("invstbot_api.harness.worker.HarnessClient") as client:
        settings=HarnessSettings.from_environment(env)
        assert settings.bot_ids==frozenset()
        install(settings=settings)
        with pytest.raises(RuntimeError,match="API role"):HarnessWorker.from_environment(settings)
        keys.assert_not_called();client.assert_not_called()
    assert install(env={"INVSTBOT_HARNESS_BACKEND":"legacy"}) is None


def test_rollout_and_pool_pin_never_fall_back_to_a_different_runtime_or_instance():
    first=endpoint();second=endpoint(instance_id="pool-2",runtime_version="agim@2.0")
    settings=HarnessSettings({"first":first,"second":second},"first",frozenset({23}))
    assert settings.select(23)==first and settings.select(24) is None
    assert settings.endpoint_for(runtime_pin=HarnessSettings.runtime_pin(second),instance_id="pool-2")==second
    for pin,instance in (("unknown:build","pool-1"),(HarnessSettings.runtime_pin(first),"pool-2")):
        with pytest.raises(ValueError,match="refusing engine substitution"):settings.endpoint_for(runtime_pin=pin,instance_id=instance)
    with pytest.raises(ValueError):HarnessSettings({"a":first,"b":first},"a")


@pytest.mark.parametrize("url",["http://private.test","https://user:password@private.test","https://private.test/path","https://private.test?query=1","https://private.test/#frag"])
def test_endpoint_rejects_noncanonical_or_credential_bearing_origins(url):
    with pytest.raises(ValueError):endpoint(base_url=url)


def test_short_dual_audience_capabilities_and_header_domains_are_separate():
    signer=issuer();data=identity()
    caps=signer.execution_tokens(data,expires_at=10009)
    harness=jwt.decode(caps["harness"],options={"verify_signature":False})
    gateway=jwt.decode(caps["gateway"],options={"verify_signature":False})
    assert (harness["aud"],gateway["aud"])==("harness","gateway")
    assert harness["exp"]==gateway["exp"]==10009 and harness["jti"]!=gateway["jti"]
    assert jwt.get_unverified_header(caps["harness"])["typ"]=="invstbot-execution+jwt"
    with pytest.raises(ValueError):signer.execution_tokens(data,expires_at=10000)
    with pytest.raises(ValueError):signer.service_token("harness",["harness:read"],ttl=61)
    client=HarnessClient(endpoint(),signer,transport=httpx.MockTransport(lambda request:httpx.Response(503)))
    normal=client._headers(["harness:write"],identity=data,expires_at=10009,key="create-1")
    renewed=client._headers(["harness:write"],identity=data,expires_at=10009,key="renew-1",renewal=True)
    assert "Authorization" in normal and "Authorization" not in renewed and "X-Execution-Capability" in renewed
    assert "X-Gateway-Capability" in normal and "X-Gateway-Capability" in renewed
    service=jwt.decode(normal["X-Service-Authorization"].removeprefix("Bearer "),options={"verify_signature":False})
    assert service["sub"]=="invstbot-control" and "user_id" not in service
    asyncio.run(client.aclose())


@pytest.mark.asyncio
async def test_http_client_disables_proxy_environment_redirects_and_hidden_retries(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY","http://proxy.invalid:9999")
    requests=[]
    def redirect(request):requests.append(request);return httpx.Response(302,headers={"location":"https://foreign.invalid"})
    client=HarnessClient(endpoint(),issuer(),transport=httpx.MockTransport(redirect))
    try:
        assert client.http._trust_env is False and not client.http.follow_redirects
        with pytest.raises(HarnessTransportError):await client.capabilities()
        assert len(requests)==1 and requests[0].url.host=="private.test"
    finally:await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad",["truncated","large","gap","wrong_id","wrong_execution","schema","invalid_utf8"])
async def test_sse_rejects_unacknowledgeable_or_unbounded_frames(bad):
    event=fixture("event.activity.json");eid=event["execution_id"]
    if bad=="gap":event["event_seq"]=4;event["event_id"]=f"{eid}:4"
    elif bad=="wrong_id":event["event_id"]=f"{eid}:9"
    elif bad=="wrong_execution":event["execution_id"]="00000000-0000-4000-8000-000000000000"
    elif bad=="schema":event["unrecognized_field"]=True
    raw=("data: "+json.dumps(event)+( "" if bad=="truncated" else "\n\n")).encode()
    if bad=="large":raw=b"data: "+b"x"*65537
    if bad=="invalid_utf8":raw=b"data: \xff\n\n"
    client=HarnessClient(endpoint(),issuer(),transport=httpx.MockTransport(lambda request:httpx.Response(200,content=raw,headers={"content-type":"text/event-stream"})))
    try:
        with pytest.raises(HarnessTransportError) as exc:
            _=[value async for value in client.events(eid,1)]
        assert exc.value.code==("EVENT_GAP" if bad=="gap" else "EVENT_INTEGRITY")
    finally:await client.aclose()


@pytest.mark.asyncio
async def test_initial_remote_identity_violation_quarantines_but_pending_create_404_does_not():
    store=Mock();data=identity();store.execution_context.return_value={"binding":data}
    client=Mock(capabilities=AsyncMock(return_value={}),snapshot=AsyncMock(return_value={**data,"execution_owner":"wrong"}),aclose=AsyncMock())
    worker=HarnessWorker(HarnessSettings({"primary":endpoint()},"primary"),issuer(),store=store,gateway=Mock(),builder=Mock(),client_factory=lambda *_:client)
    worker._client=lambda _: ("primary",client)
    try:
        with pytest.raises(ValueError):await worker.monitor(data["execution_id"])
        store.quarantine.assert_called_once_with(data["execution_id"],"EVENT_INTEGRITY")
        store.quarantine.reset_mock();client.snapshot.side_effect=HarnessTransportError("NOT_FOUND",status=404)
        with pytest.raises(HarnessTransportError):await worker.monitor(data["execution_id"])
        store.quarantine.assert_not_called()
    finally:await worker.aclose()


@pytest.mark.asyncio
async def test_monitor_transient_failure_backoff_prevents_one_second_reconnect_storm():
    data=identity();binding={**data,"status":"accepted"}
    store=Mock();store.terminal_final_holds.return_value=[];store.active_bindings.return_value=[binding];store.execution_context.return_value={"state":{"phase":"running"}};store.agim_candidates.return_value=[]
    client=Mock(aclose=AsyncMock())
    worker=HarnessWorker(HarnessSettings({"primary":endpoint()},"primary"),issuer(),store=store,gateway=Mock(),builder=Mock(),client_factory=lambda *_:client)
    worker.monitor=AsyncMock(side_effect=httpx.ConnectError("synthetic outage"))
    try:
        await worker.reconcile_once();await asyncio.sleep(0)
        await worker.reconcile_once();await worker.reconcile_once()
        assert worker.monitor.call_count==1
        assert worker.monitor_retry_after[data["execution_id"]]>asyncio.get_running_loop().time()
    finally:await worker.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('route',['capabilities','snapshot','events_error'])
async def test_response_body_bound_closes_untrusted_chunked_stream_without_retry(route):
    class Endless(httpx.AsyncByteStream):
        def __init__(self):self.chunks=0;self.closed=False
        async def __aiter__(self):
            for _ in range(200):
                self.chunks+=1
                yield b'x'*1024
        async def aclose(self):self.closed=True
    stream=Endless();requests=[]
    def serve(request):
        requests.append(request)
        return httpx.Response(503 if route=='events_error' else 200,stream=stream)
    client=HarnessClient(endpoint(),issuer(),transport=httpx.MockTransport(serve))
    client.RESPONSE_BYTES=1024;client.SNAPSHOT_BYTES=1024
    eid=fixture('event.activity.json')['execution_id']
    try:
        with pytest.raises(HarnessTransportError,match='PROTOCOL_INVALID'):
            if route=='capabilities':await client.capabilities()
            elif route=='snapshot':await client.snapshot(eid)
            else:_=[event async for event in client.events(eid)]
        assert stream.closed and stream.chunks<200 and len(requests)==1
    finally:await client.aclose()


@pytest.mark.asyncio
async def test_small_structured_remote_error_preserves_recovery_code_and_details():
    packet={'error':{'code':'STALE_FENCE','message':'safe','retryable':False,'request_id':'request-1',
        'details':{'current_fencing_token':4,'plan_version':2}}}
    client=HarnessClient(endpoint(),issuer(),transport=httpx.MockTransport(lambda request:httpx.Response(409,json=packet)))
    try:
        with pytest.raises(HarnessTransportError) as error:await client.snapshot(fixture('event.activity.json')['execution_id'])
        assert error.value.code=='STALE_FENCE' and error.value.status==409 and error.value.details==packet['error']['details']
    finally:await client.aclose()
