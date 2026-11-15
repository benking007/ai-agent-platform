"""Actual Uvicorn HTTPS/mTLS transport, isolated from product startup and DB."""
import asyncio
import hashlib
import http.client
import json
import multiprocessing
from pathlib import Path
import socket
import ssl
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from invstbot_api.gateway import GatewaySettings, check_ready, load_trust
from invstbot_api.harness.security import ExecutionGrant, InternalAuthenticator, SERVICE_TOKEN_TYPE, EXECUTION_TOKEN_TYPE
from test_harness_security import certificate, public, setup_trust, token


def _gateway_process(pipe, env, state_path):
    import os
    os.environ.update(env)
    from invstbot_api.gateway import MutualTLSProtocol, prepare_environment
    prepare_environment()
    from invstbot_api.agent_gateway.app import create_gateway_app
    import uvicorn
    class Store:
        def ready(self): pass
        def get_snapshot(self,claims,ref): return {"run_id":claims["run_id"],"ref":ref}
    class Tools:
        component_status={}
        async def startup(self): pass
        async def close(self): pass
    def authority(_):
        value=json.loads(Path(state_path).read_text())
        return ExecutionGrant(value["identity"],value["lease"],value["active"],"agim")
    settings=GatewaySettings.from_environment(env)
    app=create_gateway_app(InternalAuthenticator(load_trust(settings.trust_file)),Store(),tool_adapter=Tools(),authority_resolver=authority)
    assert "app.main" not in __import__("sys").modules
    config=uvicorn.Config(app,host="127.0.0.1",port=0,http=MutualTLSProtocol,loop="asyncio",ws="none",proxy_headers=False,
        ssl_certfile=settings.cert,ssl_keyfile=settings.key,ssl_ca_certs=settings.client_ca,ssl_cert_reqs=ssl.CERT_REQUIRED,
        ssl_version=ssl.PROTOCOL_TLS_SERVER,access_log=False,log_level="error")
    server=uvicorn.Server(config)
    sock=socket.socket();sock.bind(("127.0.0.1",0));sock.listen(64)
    pipe.send(sock.getsockname()[1]);pipe.close()
    server.run(sockets=[sock])


def tls_material(tmp_path):
    ca_key=Ed25519PrivateKey.generate()
    ca=certificate(ca_key,name="test CA",issuer=None,signer=ca_key,ca=True)
    paths={}
    for name,server in (("server",True),("client",False),("other",False)):
        key=Ed25519PrivateKey.generate()
        cert=certificate(key,name=name,issuer=ca.subject,signer=ca_key,server=server)
        certpath=tmp_path/(name+".pem");keypath=tmp_path/(name+".key")
        certpath.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        keypath.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
        paths[name]=(str(certpath),str(keypath),hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest())
    capath=tmp_path/"ca.pem";capath.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    paths["ca"]=str(capath)
    return paths


def test_trust_loader_rejects_unknown_fields_and_requires_public_keys(tmp_path):
    config,_,_,_,_,_=setup_trust()
    value={"audience":"gateway","service_issuer":config.service_issuer,"execution_issuer":config.execution_issuer,
        "services":{name:{"keys":{k:v.decode() for k,v in entry.keys.items()},"certificate_sha256":list(entry.certificate_sha256),"scopes":list(entry.scopes)} for name,entry in config.services.items()},
        "execution_keys":{k:v.decode() for k,v in config.execution_keys.items()}}
    path=tmp_path/"trust.json";path.write_text(json.dumps(value))
    assert load_trust(path).audience=="gateway"
    value["provider_key"]="forbidden";path.write_text(json.dumps(value))
    with pytest.raises(ValueError):load_trust(path)
    with pytest.raises(ValueError):GatewaySettings.from_environment({})


def test_gateway_uvicorn_injects_verified_tls_peer_and_rejects_spoofed_headers(tmp_path):
    paths=tls_material(tmp_path)
    now=int(time.time())
    config,sk,ek,svc,exe,grant=setup_trust(now=now,fingerprint=paths["client"][2])
    svc["scopes"]=["gateway:read"]
    trust={"audience":"gateway","service_issuer":config.service_issuer,"execution_issuer":config.execution_issuer,
        "services":{"agim-harness":{"keys":{"svc-1":public(sk).decode()},"certificate_sha256":[paths["client"][2]],"scopes":["gateway:read"]}},
        "execution_keys":{"exec-1":public(ek).decode()}}
    trust_path=tmp_path/"trust.json";trust_path.write_text(json.dumps(trust))
    state_path=tmp_path/"state.json";state={"identity":dict(grant.identity),"lease":grant.lease_until_epoch,"active":True};state_path.write_text(json.dumps(state))
    env={"INVSTBOT_SERVICE_ROLE":"gateway","MYFUND_DISABLE_DOTENV":"1","DB_ENGINE":"sqlite","DB_PATH":str(tmp_path/"unused.db"),
        "INVSTBOT_GATEWAY_TLS_CERT":paths["server"][0],"INVSTBOT_GATEWAY_TLS_KEY":paths["server"][1],
        "INVSTBOT_GATEWAY_TLS_CLIENT_CA":paths["ca"],"INVSTBOT_GATEWAY_TRUST_FILE":str(trust_path)}
    context=multiprocessing.get_context("spawn");parent,child=context.Pipe(False)
    process=context.Process(target=_gateway_process,args=(child,env,str(state_path)));process.start();child.close()
    try:
        assert parent.poll(15),"Gateway did not start";port=parent.recv()
        def request(client="client",headers=None,path=None):
            ctx=ssl.create_default_context(cafile=paths["ca"])
            if client:ctx.load_cert_chain(*paths[client][:2])
            connection=http.client.HTTPSConnection("127.0.0.1",port,context=ctx,timeout=3)
            try:
                connection.request("GET",path or "/internal/agent-gateway/v1/snapshots/test-ref",headers=headers or {})
                reply=connection.getresponse();return reply.status,json.loads(reply.read())
            finally:connection.close()
        for _ in range(80):
            try:
                if request(path="/health/ready")[0]==200:break
            except OSError:time.sleep(.05)
        else:pytest.fail("Gateway did not become ready")
        headers={"X-Service-Authorization":"Bearer "+token(sk,svc,kid="svc-1",typ=SERVICE_TOKEN_TYPE),
                 "Authorization":"Bearer "+token(ek,exe,kid="exec-1",typ=EXECUTION_TOKEN_TYPE)}
        assert request(headers=headers)==(200,{"run_id":"901","ref":"test-ref"})
        status,body=request("other",{**headers,"X-Client-Cert-SHA256":paths["client"][2]})
        assert status==401 and body["error"]["code"]=="AUTH_INVALID"
        with pytest.raises((OSError,ssl.SSLError,http.client.HTTPException)):request(None,headers)
        state["active"]=False;state_path.write_text(json.dumps(state))
        status,body=request(headers=headers)
        assert status==409 and body["error"]["code"]=="RUN_NOT_EXECUTABLE"
        check_env={**env,"INVSTBOT_GATEWAY_CHECK_CA":paths["ca"],"INVSTBOT_GATEWAY_CHECK_CERT":paths["client"][0],"INVSTBOT_GATEWAY_CHECK_KEY":paths["client"][1]}
        settings=GatewaySettings("127.0.0.1",port,env["INVSTBOT_GATEWAY_TLS_CERT"],env["INVSTBOT_GATEWAY_TLS_KEY"],paths["ca"],str(trust_path))
        asyncio.run(check_ready(settings,check_env))
        assert not (tmp_path/"unused.db").exists()
    finally:
        process.terminate();process.join(10)
        if process.is_alive():process.kill();process.join(5)
        parent.close()
