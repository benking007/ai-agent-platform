"""Actual Node native harness + HTTPS Gateway + platform control integration.

Run with AGIM_RUNTIME_DIR pointing at a separately built Agim runtime checkout.
Only the paid provider stream is synthetic. Native Pi, real platform tool
handler, mTLS/JWT/capabilities, SQL lifecycle and points ledger are all real.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import time
from unittest.mock import patch

import pytest
import httpx
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

from app import config
from app.db import get_conn, init_db
from app.mybot_harness_binding import harness_binding_schema, clear_schema_cache
from app.mybot_turn_schema import turn_schema
from invstbot_api.agent_gateway.ledger_schema import sqlite_ledger_schema
from invstbot_api.agent_gateway.schema import gateway_schema
from invstbot_api.harness.bootstrap import install
from invstbot_api.harness.client import HarnessEndpoint
from invstbot_api.harness.settings import HarnessSettings
from invstbot_api.harness.store import engine_schema
from invstbot_api.harness.tokens import PlatformTokenIssuer, SigningKey
from invstbot_api.harness.worker import HarnessWorker


class SyntheticProvider:
    async def stream(self, claims, model, request, timeout):
        if os.environ.get("AGIM_SYNTHETIC_SCENARIO", "").startswith("children"):
            if os.environ.get("AGIM_SYNTHETIC_SCENARIO") == "children_cancel" and claims.get("child_id"):
                chunk = {"id": "child_cancel", "object": "chat.completion.chunk", "created": 1, "model": "synthetic",
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": "私有子报告尚在分析中。"}, "finish_reason": None}]}
                yield json.dumps(chunk, ensure_ascii=False)
                await asyncio.sleep(10)
                yield "[DONE]"
                return
            delta = await _children_delta(claims, request)
            chunk = {"id": "children", "object": "chat.completion.chunk", "created": 1, "model": "synthetic",
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
            yield json.dumps(chunk, ensure_ascii=False)
            chunk["choices"][0].update(delta={}, finish_reason="tool_calls" if "tool_calls" in delta else "stop")
            yield json.dumps(chunk)
            chunk["choices"] = []
            chunk["usage"] = {"prompt_tokens": 400, "completion_tokens": 40, "total_tokens": 440}
            yield json.dumps(chunk)
            yield "[DONE]"
            return
        if os.environ.get("AGIM_SYNTHETIC_SCENARIO") == "cancel":
            chunk = {"id": "synthetic_cancel", "object": "chat.completion.chunk", "created": 1, "model": "synthetic",
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": "正在核对。"}, "finish_reason": None}]}
            yield json.dumps(chunk, ensure_ascii=False)
            # Deliberately omit usage when interrupted: this must remain an
            # unknown charged risk, rather than becoming a free cancelled call.
            await asyncio.sleep(10)
            yield "[DONE]"
            return
        seen = {c["function"]["name"] for m in request["messages"] for c in m.get("tool_calls", [])}
        if os.environ.get("AGIM_SYNTHETIC_SCENARIO") == "clarification":
            name, arguments = "ask_user", {"question": "请确认需要核对哪个市场的时间？"}
        elif "discover_tools" not in seen:
            name, arguments = "discover_tools", {"query": "agim_now", "limit": 1}
        elif "load_tools" not in seen:
            name, arguments = "load_tools", {"names": ["agim_now"]}
        elif "agim_now" not in seen:
            name, arguments = "agim_now", {}
        else:
            name, arguments = None, None
        delta = {"role": "assistant", "content": "已经核对当前时间😀。本轮任务已完成。"}
        if name:
            delta = {"role": "assistant", "tool_calls": [{"index": 0, "id": "call_" + name, "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)}}]}
        chunk = {"id": "synthetic", "object": "chat.completion.chunk", "created": 1, "model": "synthetic",
                 "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
        yield json.dumps(chunk, ensure_ascii=False)
        chunk["choices"][0].update(delta={}, finish_reason="tool_calls" if name else "stop")
        yield json.dumps(chunk)
        chunk["choices"] = []
        chunk["usage"] = {"prompt_tokens": 400, "completion_tokens": 40, "total_tokens": 440}
        yield json.dumps(chunk)
        yield "[DONE]"


async def _children_delta(claims, request):
    """Script only model decisions; plans, receipts and child acceptance are real."""
    def calls(items):
        return {"role": "assistant", "tool_calls": [{"index": i, "id": "call_" + name + str(i), "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}} for i, (name, args) in enumerate(items)]}
    seen = {call["function"]["name"] for msg in request["messages"] for call in msg.get("tool_calls", [])}
    if claims.get("child_id"):
        if "load_tools" not in seen:
            return calls([("load_tools", {"names": ["quote_a_realtime"]})])
        if "quote_a_realtime" not in seen:
            # Both child sessions deliberately use the same tool-call ID. The
            # shared root ledger must count them as two distinct real actions.
            return calls([("quote_a_realtime", {"symbol": "600570"})])
        await asyncio.sleep(.2)
        return {"role": "assistant", "content": "私有子报告：测试行情价格为 42.5，来源为本轮平台行情回执。"}
    from invstbot_api.agent_gateway.contract import controller
    plan = await asyncio.to_thread(controller(claims).snapshot)
    if "revise_plan" not in seen:
        definition = {key: plan[key] for key in ("schema_version", "goal", "must_answer", "input_ids")}
        definition["tasks"] = [
            {"task_id": "facts", "title": "并行核查两份资料", "kind": "evidence", "question_ids": plan["must_answer"],
             "depends_on": [], "required": True, "acceptance": ["平台实际材料"]},
            {"task_id": "answer", "title": "整理答复", "kind": "respond", "question_ids": plan["must_answer"],
             "depends_on": ["facts"], "required": True, "supersedes_task_id": "respond", "acceptance": ["实际答复"]}]
        return calls([("revise_plan", {"definition": definition, "reason": "two independent evidence checks"})])
    if "dispatch_child" not in seen:
        return calls([("dispatch_child", {"task_id": "facts", "objective": f"独立核查资料 {i}，通过平台行情工具验证数值", "evidence_refs": []}) for i in (1, 2)])
    task = next(t for t in plan["tasks"] if t["task_id"] == "facts")
    if task["status"] != "completed":
        with get_conn() as conn:
            rows = conn.execute("SELECT result_json FROM invstbot_harness_child WHERE run_id=? ORDER BY child_id", (int(claims["run_id"]),)).fetchall()
        results = [json.loads(r[0]) for r in rows]
        assert len(results) == 2 and all(r["acceptance"] == "accepted" for r in results), results
        assert "私有子报告" in json.dumps(request["messages"], ensure_ascii=False), "parent did not receive accepted child reports"
        binding = {k: task[k] for k in ("task_id", "task_revision", "task_state_version")}
        return calls([("complete_task", {"task_binding": binding, "proposed_status": "completed",
            "evidence_refs": list(dict.fromkeys(ref for r in results for ref in r["evidence_refs"])), "answer_ref": None})])
    return {"role": "assistant", "content": "两个独立核查已完成，平台行情测试数值为 42.5。本轮任务已完成。"}


def _gateway(pipe, env):
    os.environ.update(env)
    from invstbot_api.gateway import MutualTLSProtocol, prepare_environment, load_trust
    child_config = prepare_environment()
    # spawn imports this test module before entering the target; bind the
    # disposable child DB explicitly rather than reuse collection-time config.
    child_config.DB_ENGINE, child_config.DB_PATH = env["DB_ENGINE"], env["DB_PATH"]
    child_config.UPLOAD_DIR = env["UPLOAD_DIR"]
    from invstbot_api.agent_gateway.app import create_gateway_app
    from invstbot_api.agent_gateway.tool_adapter import PlatformToolAdapter
    from invstbot_api.agent_gateway.store import GatewayStore
    from invstbot_api.harness.security import InternalAuthenticator
    import uvicorn
    if env["AGIM_SYNTHETIC_SCENARIO"].startswith("children"):
        from app import agent_tools
        async def synthetic_market_data(symbols):
            assert symbols == ["sh600570"]
            await asyncio.sleep(.4)
            return {
                "source": "open_financedb:rt_k",
                "partial": False,
                "missing_codes": [],
                "failed_batches": [],
                "items": [{
                    "symbol": "sh600570",
                    "name": "隔离测试行情",
                    "close": 42.5,
                    "last": 42.5,
                    "change": None,
                    "change_percent": None,
                }],
                "unavailable_fields": {"change": "源没有该字段"},
            }
        agent_tools._fetch_a_share_realtime = synthetic_market_data
    class LocalTools(PlatformToolAdapter):
        async def startup(self):
            # This scenario uses the built-in clock, with no MCP/network need.
            self.component_status = {"local_clock": "ready"}
    app = create_gateway_app(InternalAuthenticator(load_trust(env["INVSTBOT_GATEWAY_TRUST_FILE"])),
                             GatewayStore(), SyntheticProvider(), LocalTools())
    @app.middleware("http")
    async def trace_test_errors(request, call_next):
        response = await call_next(request)
        if response.status_code >= 400:
            print("E2E Gateway rejected", request.method, request.url.path, response.status_code, flush=True)
        return response
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, http=MutualTLSProtocol,
        loop="asyncio", ws="none", proxy_headers=False, access_log=False, log_level="warning",
        ssl_certfile=env["INVSTBOT_GATEWAY_TLS_CERT"], ssl_keyfile=env["INVSTBOT_GATEWAY_TLS_KEY"],
        ssl_ca_certs=env["INVSTBOT_GATEWAY_TLS_CLIENT_CA"], ssl_cert_reqs=ssl.CERT_REQUIRED))
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); sock.listen(64)
    pipe.send(sock.getsockname()[1]); pipe.close()
    server.run(sockets=[sock])


def material(root):
    key = Ed25519PrivateKey.generate()
    def cert(name, private, *, ca=False):
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        now = datetime.now(timezone.utc)
        builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject if ca else authority.subject)
            .public_key(private.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(private.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=ca, crl_sign=ca, encipher_only=False, decipher_only=False), critical=True))
        if not ca:
            builder = (builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False))
        return builder.sign(key, algorithm=None)
    authority = cert("isolated E2E CA", key, ca=True)
    (root / "ca.pem").write_bytes(authority.public_bytes(serialization.Encoding.PEM))
    result = {"ca": str(root / "ca.pem")}
    for name in ("control", "gateway", "native"):
        private = Ed25519PrivateKey.generate(); leaf = cert(name, private)
        cert_path, key_path = root / (name + ".pem"), root / (name + ".key")
        cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        key_path.chmod(0o600)
        result[name] = {"cert": str(cert_path), "key": str(key_path), "fingerprint": hashlib.sha256(leaf.public_bytes(serialization.Encoding.DER)).hexdigest()}
    return result


def _public(key):
    return key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


@pytest.mark.parametrize("mode", ["success", "clarification", "cancel", "children", "children_cancel"])
def test_real_node_gateway_control_and_product_api(tmp_path, monkeypatch, mode):
    runtime_path = os.environ.get("AGIM_RUNTIME_DIR")
    if not runtime_path:
        pytest.skip("AGIM_RUNTIME_DIR required for separate Agim build integration")
    runtime = Path(runtime_path)
    node = os.environ.get("AGIM_NODE_BIN") or shutil.which("node")
    assert node and (runtime / "dist-runtime/runtime-service/cli.js").is_file()
    build = json.loads((runtime / "dist-runtime/contracts/build.json").read_text())
    monkeypatch.setattr(config, "DB_ENGINE", "sqlite")
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "product.db"))
    monkeypatch.setattr(config, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("MYBOT_HISTORY_SUMMARY_LLM", "0")
    monkeypatch.setenv("MYFUND_DISABLE_DOTENV", "1")
    from app import service_role, mybot_stream
    # Register restoration BEFORE install mutates global adapters. Registering
    # monkeypatch undo in finally would restore the test hook and leak it into
    # the following legacy database fixture.
    monkeypatch.setattr(service_role, "_ADMISSION_HOOK", None)
    monkeypatch.setattr(service_role, "_CONTROL_COMPONENTS", {})
    monkeypatch.setattr(mybot_stream, "_REMOTE_STREAM_READER", None)
    clear_schema_cache(); init_db()
    with get_conn() as conn:
        from app.service_commands import command_schema
        from invstbot_api.harness.children import child_schema
        from invstbot_api.harness.child_runtime_store import child_runtime_schema
        conn.executescript(turn_schema() + harness_binding_schema() + sqlite_ledger_schema() + gateway_schema() + engine_schema() + command_schema() + child_schema() + child_runtime_schema())
        uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES('process_e2e','unused')").lastrowid)
        bid = int(conn.execute("INSERT INTO mybot(user_id,name,enabled,expert_mounted) VALUES(?,'进程测试',1,1)", (uid,)).lastrowid)
        from app.points import _ensure_account
        _ensure_account(conn, uid)
        conn.execute("UPDATE user_point_account SET balance=1000000 WHERE user_id=?", (uid,))
        # Historical column names say 1k; the actual platform price unit is
        # one million tokens. Choose synthetic rates that produce >0 points
        # for this short stream, so the real deduction is observable.
        conn.execute("UPDATE model SET price_per_1k_input=1000,price_per_1k_output=2000 WHERE catalog='mybot'")
    tls = material(tmp_path)
    service, execution, native = (Ed25519PrivateKey.generate() for _ in range(3))
    scopes = ["gateway:read", "gateway:write", "models:call", "tools:call"]
    gateway_trust = {"audience": "gateway", "service_issuer": "services", "execution_issuer": "executions",
        "services": {"agim-harness": {"keys": {"native": _public(native)}, "certificate_sha256": [tls["native"]["fingerprint"]], "scopes": scopes}},
        "execution_keys": {"execution": _public(execution)}}
    trust_path = tmp_path / "gateway-trust.json"; trust_path.write_text(json.dumps(gateway_trust))
    env = {"DB_ENGINE": "sqlite", "DB_PATH": config.DB_PATH, "UPLOAD_DIR": config.UPLOAD_DIR,
        "AGIM_SYNTHETIC_SCENARIO": mode,
        "MYFUND_DISABLE_DOTENV": "1", "INVSTBOT_SERVICE_ROLE": "gateway", "MYBOT_HISTORY_SUMMARY_LLM": "0",
        "INVSTBOT_GATEWAY_TLS_CERT": tls["gateway"]["cert"], "INVSTBOT_GATEWAY_TLS_KEY": tls["gateway"]["key"],
        "INVSTBOT_GATEWAY_TLS_CLIENT_CA": tls["ca"], "INVSTBOT_GATEWAY_TRUST_FILE": str(trust_path)}
    context = multiprocessing.get_context("spawn"); parent, child = context.Pipe(False)
    gateway = context.Process(target=_gateway, args=(child, env)); gateway.start(); child.close()
    process = None; worker = None
    log_path = tmp_path / "native.log"
    try:
        assert parent.poll(15), "Gateway process did not start"
        gateway_port = parent.recv()
        sock = socket.socket(); sock.bind(("127.0.0.1", 0)); native_port = sock.getsockname()[1]; sock.close()
        native_key = tmp_path / "native-signing.key"
        native_key.write_bytes(native.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        config_path = tmp_path / "native.json"
        config_path.write_text(json.dumps({"stateDir": str(tmp_path / "native-state"), "contractFile": str(Path(__file__).parents[3] / "contracts/harness/v1/schema.json"),
            "host": "127.0.0.1", "port": native_port, "maxExecutions": 4, "maxBlobBytes": 8 * 1024 * 1024,
            "gatewayOrigin": f"https://127.0.0.1:{gateway_port}",
            "tls": {"keyFile": tls["native"]["key"], "certFile": tls["native"]["cert"], "caFile": tls["ca"]},
            "serviceIdentity": {"issuer": "services", "kid": "native", "privateKeyFile": str(native_key), "scopes": scopes},
            "trust": {"serviceIssuer": "services", "executionIssuer": "executions",
                "services": {"invstbot-control": {"keys": {"control": _public(service)}, "certificate_sha256": [tls["control"]["fingerprint"]],
                    "scopes": ["harness:read", "harness:write", "harness:control"]}}, "executionKeys": {"execution": _public(execution)}}}))
        with log_path.open("wb") as log:
            process = subprocess.Popen([node, "dist-runtime/runtime-service/cli.js", "--config", str(config_path)], cwd=runtime, stdout=log, stderr=subprocess.STDOUT,
                env={**os.environ, "HOME": str(tmp_path), "MYFUND_DISABLE_DOTENV": "1"})
        endpoint = HarnessEndpoint(f"https://127.0.0.1:{native_port}", tls["ca"], tls["control"]["cert"], tls["control"]["key"],
                                   "native-local", build["runtime_version"], build["build_sha"])
        settings = HarnessSettings({"local": endpoint}, "local", frozenset({bid}), poll_seconds=.1, heartbeat_seconds=1)
        install(settings=settings)
        issuer = PlatformTokenIssuer(service_key=SigningKey("services", "control", service), execution_key=SigningKey("executions", "execution", execution))
        async def scenario():
            nonlocal worker
            worker = HarnessWorker(settings, issuer)
            from invstbot_api.harness.child_worker import ChildSupervisor
            worker.child_supervisor = ChildSupervisor(settings, issuer, clients=worker.clients)
            for _ in range(100):
                try:
                    await worker.clients["local"].capabilities(); break
                except (OSError, httpx.HTTPError):
                    await asyncio.sleep(.1)
            else:
                pytest.fail("Native process did not start: " + log_path.read_text())
            from fastapi import FastAPI
            from app import mybot
            from app.auth import get_current_user
            app = FastAPI(); app.include_router(mybot.router)
            app.dependency_overrides[get_current_user] = lambda: {"id": uid}
            monkeypatch.setenv("INVSTBOT_SERVICE_ROLE", "api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://product.test") as client:
                accepted = await client.post(f"/api/mybots/{bid}/messages", json={"text": "执行两个独立资料核查的委派验收" if mode.startswith("children") else "请核对当前时间", "client_request_id": "process-e2e"})
                assert accepted.status_code == 202, accepted.text
                rid = accepted.json()["run_id"]
                monkeypatch.setenv("INVSTBOT_SERVICE_ROLE", "control")
                started = time.monotonic()
                cancelled = False
                peak_children = 0
                with patch("app.mybot._persist_run_proposal"), patch("app.mybot.persist_history_focus"), patch("app.mybot_wake.finalize_schedule_wake"):
                    while time.monotonic() - started < 35:
                        await worker.reconcile_once(); await worker.deliver_once()
                        await worker.child_supervisor.tick()
                        with get_conn() as conn:
                            row = dict(conn.execute("SELECT status,answer,error FROM mybot_run WHERE id=?", (rid,)).fetchone())
                            sent = conn.execute("SELECT COUNT(*) FROM invstbot_model_attempt WHERE run_id=? AND status IN ('sending','unknown')", (rid,)).fetchone()[0]
                            peak_children = max(peak_children, conn.execute("SELECT COUNT(*) FROM invstbot_harness_child WHERE run_id=? AND status='running'", (rid,)).fetchone()[0])
                        if ((mode == "cancel" and sent) or (mode == "children_cancel" and sent >= 2 and peak_children == 2)) and not cancelled:
                            response = await client.post(f"/api/mybots/{bid}/runs/{rid}/control", json={
                                "action": "cancel", "expected_plan_version": 2 if mode == "children_cancel" else 1, "client_request_id": "cancel-in-flight"})
                            assert response.status_code == 200, response.text
                            cancelled = True
                            await worker.reconcile_once(); await worker.deliver_once()
                        if row["status"] not in {"queued", "running"}:
                            break
                        await asyncio.sleep(.1)
                with get_conn() as conn:
                    attempts = [dict(r) for r in conn.execute("SELECT * FROM invstbot_model_attempt WHERE run_id=?", (rid,)).fetchall()]
                    calls = [dict(r) for r in conn.execute("SELECT * FROM invstbot_gateway_call WHERE run_id=? AND kind='tool'", (rid,)).fetchall()]
                    terminal_events = [json.loads(r[0]) for r in conn.execute("SELECT payload_json FROM invstbot_engine_event WHERE run_id=? ORDER BY event_seq DESC LIMIT 2", (rid,)).fetchall()]
                    if row["status"] not in {"succeeded", "waiting_user", "cancelled"}:
                        from invstbot_api.agent_gateway.store import GatewayStore
                        import base64
                        objects = [dict(r) for r in conn.execute("SELECT * FROM invstbot_gateway_object WHERE run_id=?", (rid,)).fetchall()]
                        command_row = conn.execute("SELECT payload_json FROM invstbot_engine_delivery WHERE run_id=? AND kind='create' LIMIT 1", (rid,)).fetchone()
                        debug = Path(".artifacts/agim-service-spec/e2e-native-fixture.json")
                        debug.parent.mkdir(parents=True, exist_ok=True)
                        debug.write_text(json.dumps({"command": json.loads(command_row[0]) if command_row else None,
                            "snapshots": {o["object_id"]: GatewayStore.snapshot(o) for o in objects if o["kind"].startswith("snapshot:")},
                            "blobs": {o["object_id"]: base64.b64encode(GatewayStore.raw(o)).decode() for o in objects if not o["kind"].startswith("snapshot:")}}, ensure_ascii=False))
                expected = {"success": "succeeded", "clarification": "waiting_user", "cancel": "cancelled", "children": "succeeded", "children_cancel": "cancelled"}[mode]
                assert row["status"] == expected, (row, [(a["status"], a.get("error_code")) for a in attempts],
                                                       [c["status"] for c in calls], terminal_events, log_path.read_text())
                if mode == "children_cancel":
                    assert cancelled and len(attempts) == 4 and not calls
                    for _ in range(100):
                        await worker.reconcile_once(); await worker.deliver_once(); await worker.child_supervisor.tick()
                        with get_conn() as conn:
                            children = [dict(r) for r in conn.execute("SELECT * FROM invstbot_harness_child WHERE run_id=?", (rid,)).fetchall()]
                            outstanding = [dict(r) for r in conn.execute("SELECT status,held_points FROM invstbot_model_attempt WHERE run_id=? AND execution_id IN (SELECT execution_id FROM invstbot_harness_child WHERE run_id=?)", (rid, rid)).fetchall()]
                            private_states = [r[0] for r in conn.execute("SELECT native_status FROM invstbot_child_runtime").fetchall()]
                        if len(children) == 2 and all(c["status"] == "cancelled" for c in children) and private_states == ["closed", "closed"] and all(a["status"] == "unknown" for a in outstanding):
                            break
                        await asyncio.sleep(.1)
                    assert len(children) == 2 and all(c["status"] == "cancelled" and not c["candidate_live"] for c in children)
                    assert private_states == ["closed", "closed"]
                    assert len(outstanding) == 2 and all(a["status"] == "unknown" and a["held_points"] > 0 for a in outstanding)
                    assert "私有子报告" not in (row["answer"] or "")
                    await worker.aclose()
                    return
                if mode == "cancel":
                    assert cancelled and len(attempts) == 1 and not calls
                    for _ in range(50):
                        await worker.reconcile_once(); await worker.deliver_once()
                        with get_conn() as conn:
                            attempt = conn.execute("SELECT status,held_points FROM invstbot_model_attempt WHERE run_id=?", (rid,)).fetchone()
                            status = conn.execute("SELECT status FROM mybot_run WHERE id=?", (rid,)).fetchone()[0]
                        if attempt["status"] == "unknown":
                            break
                        await asyncio.sleep(.1)
                    assert status == "cancelled" and attempt["status"] == "unknown" and attempt["held_points"] > 0
                    await worker.aclose()
                    return
                if mode == "clarification":
                    assert "请确认需要核对哪个市场" in row["answer"]
                    assert len(attempts) == 1 and attempts[0]["status"] == "settled" and not calls
                    from app.mybot_stream import load_run_stream
                    events, closed = load_run_stream(rid)
                    assert closed and events[-1]["status"] == "waiting_user"
                    await worker.aclose()
                    return
                assert "本轮任务已完成" in row["answer"]
                assert len(attempts) == (10 if mode == "children" else 4) and all(a["status"] == "settled" for a in attempts)
                assert len(calls) == (2 if mode == "children" else 1) and all(c["status"] == "succeeded" for c in calls)
                if mode == "children":
                    with get_conn() as conn:
                        children = [dict(r) for r in conn.execute("SELECT * FROM invstbot_harness_child WHERE run_id=?", (rid,)).fetchall()]
                        assert len(children) == 2 and peak_children == 2
                        assert len({c["session_id"] for c in children}) == 2
                        assert all(c["status"] == "closed" and json.loads(c["result_json"])["acceptance"] == "accepted" for c in children)
                        assert conn.execute("SELECT COUNT(*) FROM mybot_run WHERE bot_id=?", (bid,)).fetchone()[0] == 1
                        assert conn.execute("SELECT COUNT(*) FROM invstbot_harness_binding WHERE run_id=?", (rid,)).fetchone()[0] == 1
                        budget = json.loads(conn.execute("SELECT budget_json FROM mybot_turn_state WHERE run_id=?", (rid,)).fetchone()[0])
                        assert len(budget["proxy_model_steps"]) == 10
                    assert "私有子报告" not in row["answer"], "private leaf answer was incorrectly published"
                with get_conn() as conn:
                    account = conn.execute("SELECT balance,reserved FROM user_point_account WHERE user_id=?", (uid,)).fetchone()
                    assert 0 < account["balance"] < 1000000 and account["reserved"] == 0
                from app.mybot_stream import load_run_stream
                events, closed = load_run_stream(rid)
                assert closed and events[-1]["kind"] == "done" and events[-1]["status"] == "succeeded"
                assert not any("reasoning_content" in json.dumps(e) for e in events)
            await worker.aclose()
        # Import here as the scenario checks expected HTTP startup failures.
        asyncio.run(scenario())
    finally:
        if process:
            process.terminate()
            try: process.wait(10)
            except subprocess.TimeoutExpired: process.kill(); process.wait(5)
        gateway.terminate(); gateway.join(10)
        if gateway.is_alive(): gateway.kill(); gateway.join(5)
        parent.close()
        clear_schema_cache()
