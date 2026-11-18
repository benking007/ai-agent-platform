"""Real private Native coding + Gateway + Chromium + owner product APIs.

Only provider decisions and external quote data are fixtures. Workspace writes,
diagnosis/edit gates, browser acceptance, manifests, versions and bills are real.
"""
from __future__ import annotations

import asyncio
import copy
import json
import multiprocessing
import os
from pathlib import Path
import socket
import ssl
import subprocess
import time
from unittest.mock import patch

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import config
from app.db import get_conn, init_db
from app.mybot_harness_binding import clear_schema_cache
from app.mybot_turn_schema import turn_schema
from invstbot_api.harness.bootstrap import install
from invstbot_api.harness.client import HarnessEndpoint
from invstbot_api.harness.settings import HarnessSettings
from invstbot_api.harness.tokens import PlatformTokenIssuer, SigningKey
from invstbot_api.harness.worker import HarnessWorker
from test_harness_process_e2e import material, _public


GOLDEN = Path(__file__).parents[1] / "app/micro_research_golden_cases/quote_card"


def _calls(messages, items):
    sequence = sum(m.get("role") == "assistant" for m in messages)
    return {"role": "assistant", "tool_calls": [{"index": i, "id": f"call_{sequence}_{i}_{name}", "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}} for i, (name, args) in enumerate(items)]}


async def _coding_decision(claims, request):
    with get_conn() as conn:
        domain = conn.execute("SELECT * FROM invstbot_microapp_run WHERE root_run_id=?", (int(claims["run_id"]),)).fetchone()
    if domain is None:
        return {"role": "assistant", "content": "正常对话仍可继续。"}
    domain = dict(domain)
    with get_conn() as conn:
        run = dict(conn.execute("SELECT * FROM micro_research_run WHERE id=?", (domain["micro_run_id"],)).fetchone())
    messages = request["messages"]
    seen = [(c["function"]["name"], json.loads(c["function"]["arguments"])) for m in messages for c in m.get("tool_calls", [])]
    names = [name for name, _ in seen]
    allowed = {t["function"]["name"] for t in request.get("tools", [])}
    case = json.loads((GOLDEN / "case.json").read_text())
    continuing = domain["mode"] == "continue"
    def proposed(items):
        missing = [name for name, args in items if name not in allowed]
        if missing:
            return _calls(messages, [("load_tools", {"names": list(dict.fromkeys(missing))})])
        return _calls(messages, items)
    if continuing:
        read = {args["path"] for name, args in seen if name == "invstbot_read_file"}
        if read != {"index.html", "manifest.json"}:
            return proposed([("invstbot_read_file", {"path": p, "limit": 8000}) for p in ("index.html", "manifest.json") if p not in read])
        if "invstbot_edit_history" not in names:
            return proposed([("invstbot_edit_history", {"limit": 1})])
        if "invstbot_plan_edit" not in names:
            return proposed([("invstbot_plan_edit", {"diagnosis": "现有代码通过平台桥接读取行情，刷新和异常处理已存在；本次仅改标题。",
                "steps": ["保留原有行情和交互代码，仅修改主标题及清单标题", "重跑已有业务验收和窄屏检查"]})])
    if "invstbot_plan_requirements" not in names:
        requirements = copy.deepcopy(case["requirements"])
        if continuing:
            requirements["functions"].append({"id": "heading", "description": "展示用户修改后的主标题"})
            requirements["acceptance"].append({"id": "new_heading", "function_id": "heading", "description": "主标题按修改要求更新",
                "scenario": "normal", "actions": [], "checks": [{"kind": "text", "selector": "h1", "text_contains": "恒生电子观察"}]})
        return proposed([("invstbot_plan_requirements", requirements)])
    if continuing and "invstbot_edit_file" not in names:
        return proposed([("invstbot_edit_file", {"path": "index.html", "old_text": "<h1>恒生电子 600570</h1>", "new_text": "<h1>恒生电子观察</h1>"}),
            ("invstbot_edit_file", {"path": "manifest.json", "old_text": '"title": "恒生电子行情"', "new_text": '"title": "恒生电子观察"'})])
    if not continuing and "invstbot_write_file" not in names:
        return proposed([("invstbot_write_file", {"path": name, "content": (GOLDEN / name).read_text()}) for name in ("manifest.json", "index.html")])
    if "invstbot_test" not in names:
        return proposed([("invstbot_test", {"assertions": case["test_assertions"]})])
    if "invstbot_visual_qa" not in names:
        return proposed([("invstbot_visual_qa", {})])
    if "invstbot_business_acceptance" not in names:
        return proposed([("invstbot_business_acceptance", {})])
    if "invstbot_micro_candidate" not in names:
        return proposed([("invstbot_micro_candidate", {})])
    return {"role": "assistant", "content": "代码修改已完成，请按平台实际测试结果验收。"}


class MicroProvider:
    async def stream(self, claims, model, request, timeout):
        is_vision = any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]) for m in request["messages"])
        if is_vision:
            advisory_failed = os.environ.get('AGIM_MICRO_SCENARIO') == 'advisory_failed'
            delta = {"role": "assistant", "content": json.dumps({"status": "failed" if advisory_failed else "passed", "summary": "离线评审响应，供链路验收。",
                "issues": ([{'severity': 'major', 'viewport': 'both', 'category': 'layout', 'description': '合成评审失败分支', 'suggestion': '用于验证advisory策略。'}] if advisory_failed else []),
                "suggestions": [], "limitations": ["此处模型判断是测试fixture，不代表真实视觉质量验收。"]}, ensure_ascii=False)}
        else:
            with get_conn() as conn:
                micro = conn.execute("SELECT micro_run_id FROM invstbot_microapp_run WHERE root_run_id=?", (int(claims["run_id"]),)).fetchone()
            if os.environ.get("AGIM_MICRO_SCENARIO") in {"cancel", "delete"} and micro:
                yield json.dumps({"id": "micro_wait", "object": "chat.completion.chunk", "created": 1, "model": "synthetic",
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": "正在准备私有代码。"}, "finish_reason": None}]}, ensure_ascii=False)
                await asyncio.sleep(15)
                yield "[DONE]"
                return
            delta = await _coding_decision(claims, request)
        chunk = {"id": "micro", "object": "chat.completion.chunk", "created": 1, "model": "synthetic",
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
        yield json.dumps(chunk, ensure_ascii=False)
        chunk["choices"][0].update(delta={}, finish_reason="tool_calls" if "tool_calls" in delta else "stop")
        yield json.dumps(chunk)
        chunk["choices"] = []; chunk["usage"] = {"prompt_tokens": 400, "completion_tokens": 40, "total_tokens": 440}
        yield json.dumps(chunk); yield "[DONE]"


def _micro_gateway(pipe, env):
    os.environ.update(env)
    from invstbot_api.gateway import MutualTLSProtocol, prepare_environment, load_trust
    bound = prepare_environment()
    bound.DB_ENGINE, bound.DB_PATH, bound.UPLOAD_DIR = "sqlite", env["DB_PATH"], env["UPLOAD_DIR"]
    bound.MICRO_RESEARCH_DIR = Path(env["MICRO_RESEARCH_DIR"])
    from invstbot_api.agent_gateway.app import create_gateway_app
    from invstbot_api.agent_gateway.store import GatewayStore
    from invstbot_api.agent_gateway.tool_adapter import PlatformToolAdapter
    from invstbot_api.harness.security import InternalAuthenticator
    import uvicorn
    class Tools(PlatformToolAdapter):
        async def startup(self):
            self.component_status = {"micro_workspace": "ready"}
    app = create_gateway_app(InternalAuthenticator(load_trust(env["INVSTBOT_GATEWAY_TRUST_FILE"])), GatewayStore(), MicroProvider(), Tools())
    @app.middleware("http")
    async def trace_errors(request, call_next):
        response = await call_next(request)
        if response.status_code >= 400:
            print("Micro Gateway rejected", request.method, request.url.path, response.status_code, flush=True)
        return response
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, http=MutualTLSProtocol, loop="asyncio", ws="none",
        proxy_headers=False, access_log=False, log_level="warning", ssl_certfile=env["INVSTBOT_GATEWAY_TLS_CERT"],
        ssl_keyfile=env["INVSTBOT_GATEWAY_TLS_KEY"], ssl_ca_certs=env["INVSTBOT_GATEWAY_TLS_CLIENT_CA"], ssl_cert_reqs=ssl.CERT_REQUIRED))
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); sock.listen(64)
    pipe.send(sock.getsockname()[1]); pipe.close(); server.run(sockets=[sock])


@pytest.mark.parametrize("mode", ["create_edit", "advisory_failed", "cancel", "delete"])
def test_native_microapp_owner_flow(tmp_path, monkeypatch, mode):
    runtime = Path(os.environ.get("AGIM_RUNTIME_DIR", ""))
    if not (runtime / "dist-runtime/runtime-service/cli.js").is_file():
        pytest.skip("explicit AGIM_RUNTIME_DIR build required")
    node = os.environ.get("AGIM_NODE_BIN", "/Users/a/.nvm/versions/node/v24.14.0/bin/node")
    build = json.loads((runtime / "dist-runtime/contracts/build.json").read_text())
    monkeypatch.setattr(config, "DB_ENGINE", "sqlite"); monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "product.db"))
    monkeypatch.setattr(config, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(config, "MICRO_RESEARCH_DIR", tmp_path / "micro", raising=False)
    monkeypatch.setenv("MYFUND_DISABLE_DOTENV", "1"); monkeypatch.setenv("MYBOT_HISTORY_SUMMARY_LLM", "0")
    from app import service_role, mybot_stream
    monkeypatch.setattr(service_role, "_ADMISSION_HOOK", None); monkeypatch.setattr(service_role, "_MICROAPP_ADMISSION_HOOK", None)
    monkeypatch.setattr(service_role, "_CONTROL_COMPONENTS", {}); monkeypatch.setattr(mybot_stream, "_REMOTE_STREAM_READER", None)
    clear_schema_cache(); init_db()
    from app.micro_research_schema import schema as product_schema
    from invstbot_api.migrate import apply_migrations
    with get_conn() as conn:
        conn.executescript(turn_schema() + product_schema()); apply_migrations(conn)
        uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES('micro_e2e','unused')").lastrowid)
        bid = int(conn.execute("INSERT INTO mybot(user_id,name,enabled,expert_mounted) VALUES(?,'用户的机器人',1,1)", (uid,)).lastrowid)
        from app.points import _ensure_account
        _ensure_account(conn, uid); conn.execute("UPDATE user_point_account SET balance=1000000 WHERE user_id=?", (uid,))
        conn.execute("UPDATE model SET price_per_1k_input=1000,price_per_1k_output=2000 WHERE catalog='mybot'")
        for model in conn.execute("SELECT id,extra_config FROM model WHERE catalog='mybot'").fetchall():
            extra = json.loads(model['extra_config'] or '{}'); extra['supports_images'] = True
            conn.execute('UPDATE model SET extra_config=? WHERE id=?', (json.dumps(extra), model['id']))
    tls = material(tmp_path); service, execution, native = (Ed25519PrivateKey.generate() for _ in range(3))
    scopes = ["gateway:read", "gateway:write", "models:call", "tools:call"]
    trust = {"audience": "gateway", "service_issuer": "services", "execution_issuer": "executions", "services": {
        "agim-harness": {"keys": {"native": _public(native)}, "certificate_sha256": [tls["native"]["fingerprint"]], "scopes": scopes}},
        "execution_keys": {"execution": _public(execution)}}
    trust_path = tmp_path / "trust.json"; trust_path.write_text(json.dumps(trust))
    browsers = str((Path(__file__).parents[3] / ".artifacts/qa-browsers").resolve())
    env = {"DB_ENGINE": "sqlite", "DB_PATH": config.DB_PATH, "UPLOAD_DIR": config.UPLOAD_DIR,
        "MICRO_RESEARCH_DIR": str(config.MICRO_RESEARCH_DIR), "AGIM_MICRO_SCENARIO": mode,
        "MYFUND_DISABLE_DOTENV": "1", "MYBOT_HISTORY_SUMMARY_LLM": "0", "INVSTBOT_SERVICE_ROLE": "gateway",
        "PLAYWRIGHT_BROWSERS_PATH": browsers, "INVSTBOT_GATEWAY_TLS_CERT": tls["gateway"]["cert"],
        "INVSTBOT_GATEWAY_TLS_KEY": tls["gateway"]["key"], "INVSTBOT_GATEWAY_TLS_CLIENT_CA": tls["ca"],
        "INVSTBOT_GATEWAY_TRUST_FILE": str(trust_path), "INVSTBOT_MICROAPP_HARNESS_ENABLED": "1", "INVSTBOT_MICROAPP_USER_IDS": str(uid)}
    monkeypatch.setenv("INVSTBOT_MICROAPP_HARNESS_ENABLED", "1"); monkeypatch.setenv("INVSTBOT_MICROAPP_USER_IDS", str(uid))
    context = multiprocessing.get_context("spawn"); parent, child = context.Pipe(False)
    gateway = context.Process(target=_micro_gateway, args=(child, env)); gateway.start(); child.close()
    process = None; worker = None; log_path = tmp_path / "native.log"
    try:
        assert parent.poll(15), "Gateway did not start"
        port = parent.recv(); sock = socket.socket(); sock.bind(("127.0.0.1", 0)); native_port = sock.getsockname()[1]; sock.close()
        from cryptography.hazmat.primitives import serialization
        keyfile = tmp_path / "native-signing.key"
        keyfile.write_bytes(native.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        path = tmp_path / "native.json"
        path.write_text(json.dumps({"stateDir": str(tmp_path / "state"), "contractFile": str(Path(__file__).parents[3] / "contracts/harness/v1/schema.json"),
            "host": "127.0.0.1", "port": native_port, "maxExecutions": 4, "maxBlobBytes": 8*1024*1024,
            "gatewayOrigin": f"https://127.0.0.1:{port}", "tls": {"keyFile": tls["native"]["key"], "certFile": tls["native"]["cert"], "caFile": tls["ca"]},
            "serviceIdentity": {"issuer": "services", "kid": "native", "privateKeyFile": str(keyfile), "scopes": scopes},
            "trust": {"serviceIssuer": "services", "executionIssuer": "executions", "services": {"invstbot-control": {
                "keys": {"control": _public(service)}, "certificate_sha256": [tls["control"]["fingerprint"]], "scopes": ["harness:read", "harness:write", "harness:control"]}},
                "executionKeys": {"execution": _public(execution)}}}))
        with log_path.open("wb") as log:
            process = subprocess.Popen([node, "dist-runtime/runtime-service/cli.js", "--config", str(path)], cwd=runtime,
                stdout=log, stderr=subprocess.STDOUT, env={**os.environ, "HOME": str(tmp_path)})
        endpoint = HarnessEndpoint(f"https://127.0.0.1:{native_port}", tls["ca"], tls["control"]["cert"], tls["control"]["key"],
            "native-micro", build["runtime_version"], build["build_sha"])
        settings = HarnessSettings({"local": endpoint}, "local", frozenset({bid}), poll_seconds=.1, heartbeat_seconds=1)
        install(settings=settings)
        issuer = PlatformTokenIssuer(service_key=SigningKey("services", "control", service), execution_key=SigningKey("executions", "execution", execution))
        async def scenario():
            nonlocal worker
            worker = HarnessWorker(settings, issuer)
            for _ in range(100):
                try: await worker.clients["local"].capabilities(); break
                except (OSError, httpx.HTTPError): await asyncio.sleep(.1)
            else: pytest.fail(log_path.read_text())
            from fastapi import FastAPI
            from app import micro_research, mybot
            from app.auth import get_current_user
            app = FastAPI(); app.include_router(micro_research.router); app.include_router(mybot.router)
            app.dependency_overrides[get_current_user] = lambda: {"id": uid}
            quote_requests = []
            async def public_quote(method, params):
                quote_requests.append((method, params))
                assert method == 'quote' and params == {'symbol': '600570', 'market': 'CN'}
                return {'instrument': {'symbol': '600570', 'market': 'CN'}, 'quote': {'price': 42.25}}
            monkeypatch.setattr(micro_research, 'query_public_data', public_quote)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://product.test") as client:
                monkeypatch.setenv("INVSTBOT_SERVICE_ROLE", "api")
                created = await client.post("/api/mybot/micro-apps", json={"title": "行情面板", "prompt": json.loads((GOLDEN/"case.json").read_text())["request"], "bot_id": bid})
                assert created.status_code == 201, created.text
                aid = created.json()["app_id"]
                first = await client.post(f"/api/mybot/micro-apps/{aid}/generate", json={})
                assert first.status_code == 202, first.text
                mid = first.json()["run"]["id"]
                async def tick():
                    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE", "control")
                    await worker.reconcile_once(); await worker.deliver_once()
                async def wait_for(mid, terminal=True):
                    start = time.monotonic()
                    while time.monotonic()-start < 150:
                        await tick()
                        with get_conn() as conn:
                            row = dict(conn.execute("SELECT * FROM micro_research_run WHERE id=?", (mid,)).fetchone())
                            binding = dict(conn.execute("SELECT * FROM invstbot_microapp_run WHERE micro_run_id=?", (mid,)).fetchone())
                            attempts = [dict(r) for r in conn.execute("SELECT * FROM invstbot_model_attempt WHERE run_id=?", (binding["root_run_id"],)).fetchall()]
                        if (terminal and row["status"] not in {"queued", "running"}) or (not terminal and any(r["status"] == "sending" for r in attempts)):
                            return row, binding, attempts
                        await asyncio.sleep(.1)
                    pytest.fail((row, binding, [(a["status"],a["model_key"]) for a in attempts], log_path.read_text()))
                if mode in {"cancel", "delete"}:
                    _, binding, _ = await wait_for(mid, terminal=False)
                    if mode == 'delete':
                        # Preserve the product's stop-before-delete contract.
                        running_delete = await client.delete(f'/api/mybot/micro-apps/{aid}')
                        assert running_delete.status_code == 409, running_delete.text
                    response = await client.post(f"/api/mybot/micro-apps/{aid}/runs/{mid}/stop")
                    assert response.status_code in {200,204}, response.text
                    if mode == 'delete':
                        deleted = await client.delete(f'/api/mybot/micro-apps/{aid}')
                        assert deleted.status_code in {200, 204}, deleted.text
                    for _ in range(80):
                        await tick(); await asyncio.sleep(.1)
                        with get_conn() as conn:
                            attempt = conn.execute("SELECT status,held_points FROM invstbot_model_attempt WHERE run_id=?", (binding["root_run_id"],)).fetchone()
                        if attempt and attempt["status"] == "unknown": break
                    assert attempt["status"] == "unknown" and attempt["held_points"] > 0
                    with get_conn() as conn:
                        assert conn.execute("SELECT COUNT(*) FROM micro_research_candidate WHERE app_id=?", (aid,)).fetchone()[0] == 0
                        assert conn.execute("SELECT COUNT(*) FROM invstbot_engine_public_event WHERE run_id=?", (binding["root_run_id"],)).fetchone()[0] == 0
                    await worker.aclose(); return
                row, binding, attempts = await wait_for(mid)
                assert row["status"] == "passed", (row, [(a["status"], a["stage"]) for a in attempts], log_path.read_text())
                assert attempts and all(a["status"] == "settled" for a in attempts)
                assert 'vision' in {a['stage'] for a in attempts}
                assert json.loads(row["self_test"])["business_acceptance"]["ok"] is True
                if mode == 'advisory_failed':
                    assert json.loads(row['self_test'])['visual_review']['status'] == 'failed'
                    assert sum(a['stage'] == 'vision' for a in attempts) == 1
                    await worker.aclose(); return
                with get_conn() as conn:
                    assert conn.execute("SELECT COUNT(*) FROM invstbot_engine_public_event WHERE run_id=?", (binding["root_run_id"],)).fetchone()[0] == 0
                    assert conn.execute("SELECT COUNT(*) FROM pending_point_charge WHERE ref_id=?", ("micro:"+mid,)).fetchone()[0] == 0
                bots = await client.get("/api/mybots")
                assert bots.status_code == 200 and "microapp_" not in bots.text
                saved = await client.post(f"/api/mybot/micro-apps/{aid}/save", json={"run_id": mid}); assert saved.status_code == 200, saved.text
                published = await client.post(f"/api/mybot/micro-apps/{aid}/publish", json={"version": 1}); assert published.status_code == 200, published.text
                shared = await client.post(f'/api/mybot/micro-apps/{aid}/share')
                assert shared.status_code == 200, shared.text
                token = shared.json()['token']
                quote = {'method': 'quote', 'params': {'symbol': '600570', 'market': 'CN'}}
                live = await client.post(f'/api/public/micro-apps/{token}/data', json=quote)
                assert live.status_code == 200 and live.json()['data']['quote']['price'] == 42.25
                denied = await client.post(f'/api/public/micro-apps/{token}/data', json={'method': 'web_read', 'params': {'url': 'https://example.com'}})
                assert denied.status_code in {403, 422} and len(quote_requests) == 1
                revoked = await client.delete(f'/api/mybot/micro-apps/{aid}/share')
                assert revoked.status_code in {200, 204}, revoked.text
                revoked_read = await client.post(f'/api/public/micro-apps/{token}/data', json=quote)
                assert revoked_read.status_code in {403, 404, 410} and len(quote_requests) == 1
                edited = await client.post(f"/api/mybot/micro-apps/{aid}/generate", json={"instruction": "仅将标题改为恒生电子观察，保留其它功能", "base_version": 1})
                assert edited.status_code == 202, edited.text
                second = edited.json()["run"]["id"]
                row2, binding2, attempts2 = await wait_for(second)
                assert row2["status"] == "passed", (row2, [(a["status"], a["stage"]) for a in attempts2], log_path.read_text())
                with get_conn() as conn:
                    candidate = conn.execute("SELECT html FROM micro_research_candidate WHERE run_id=?", (second,)).fetchone()[0]
                    expected = (GOLDEN/"index.html").read_text().replace("<h1>恒生电子 600570</h1>", "<h1>恒生电子观察</h1>")
                    assert candidate == expected
                    assert conn.execute("SELECT COUNT(*) FROM micro_research_app WHERE user_id=?", (uid,)).fetchone()[0] == 1
                    assert binding2["app_id"] == aid and binding2["base_version"] == 1
                saved2 = await client.post(f"/api/mybot/micro-apps/{aid}/save", json={"run_id": second}); assert saved2.status_code == 200, saved2.text
                published2 = await client.post(f"/api/mybot/micro-apps/{aid}/publish", json={"version": 2}); assert published2.status_code == 200, published2.text
                rolled = await client.post(f"/api/mybot/micro-apps/{aid}/publish", json={"version": 1}); assert rolled.status_code == 200, rolled.text
                history = await client.get(f"/api/mybot/micro-apps/{aid}/history")
                assert history.status_code == 200 and "仅将标题改为" in history.text
                with get_conn() as conn:
                    assert conn.execute("SELECT reserved FROM user_point_account WHERE user_id=?", (uid,)).fetchone()[0] == 0
            await worker.aclose()
        asyncio.run(scenario())
    finally:
        if process:
            process.terminate()
            try: process.wait(10)
            except subprocess.TimeoutExpired: process.kill(); process.wait(5)
        gateway.terminate(); gateway.join(10)
        if gateway.is_alive(): gateway.kill(); gateway.join(5)
        parent.close(); clear_schema_cache()
