"""Private service auth, including real mutual TLS in an isolated process."""
from __future__ import annotations

import copy
import hashlib
import http.client
import ipaddress
import json
import multiprocessing
import ssl
import sys
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import uuid4

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from invstbot_api.harness.security import (  # noqa: E402
    EXECUTION_TOKEN_TYPE, SERVICE_TOKEN_TYPE, ExecutionGrant,
    InternalAuthError, InternalAuthenticator, ServiceTrust, TLSClientIdentity,
    TrustConfig,
)


def public(key):
    return key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


def token(key, payload, *, kid, typ):
    return jwt.encode(payload, key, algorithm="EdDSA", headers={"kid": kid, "typ": typ})


def setup_trust(*, now=10000, fingerprint="a" * 64):
    service_key, execution_key = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    config = TrustConfig(
        audience="gateway", service_issuer="platform-services", execution_issuer="platform-executions",
        services={"agim-harness": ServiceTrust({"svc-1": public(service_key)}, frozenset({fingerprint}),
                                               frozenset({"tools:call", "models:call"}))},
        execution_keys={"exec-1": public(execution_key)},
    )
    common = {"iat": now, "nbf": now, "exp": now + 60, "aud": "gateway", "sub": "agim-harness"}
    service = {**common, "iss": "platform-services", "jti": "service-1", "scopes": ["tools:call"]}
    execution = {**common, "iss": "platform-executions", "jti": "execution-1", "user_id": "17",
                 "bot_id": "23", "run_id": "901", "execution_id": str(uuid4()), "session_id": "session-17-23",
                 "execution_owner": "control-7", "fencing_token": 42, "goal_revision": 2, "plan_version": 4,
                 "capabilities_ref": "caps-42", "policy_ref": "policy-2", "limits_ref": "limits-901"}
    grant = ExecutionGrant({k: v for k, v in execution.items() if k not in common and k not in {"iss", "jti"}},
                           now + 300, True, "agim")
    return config, service_key, execution_key, service, execution, grant


def authorize(data, *, service_change=None, execution_change=None, grant=None, peer=None, now=10000,
              service_typ=SERVICE_TOKEN_TYPE, execution_typ=EXECUTION_TOKEN_TYPE):
    config, service_key, execution_key, service, execution, original_grant = data
    service, execution = copy.deepcopy(service), copy.deepcopy(execution)
    service.update(service_change or {})
    execution.update(execution_change or {})
    return InternalAuthenticator(config, clock=lambda: now).authorize_execution(
        token(service_key, service, kid="svc-1", typ=service_typ),
        token(execution_key, execution, kid="exec-1", typ=execution_typ),
        tls_peer=peer or TLSClientIdentity("a" * 64), required_scope="tools:call",
        allowed_services=frozenset({"agim-harness"}), resolve=lambda _: grant or original_grant,
    )


def test_matching_transport_service_execution_and_current_state():
    result = authorize(setup_trust())
    assert result.claims["run_id"] == "901"
    assert result.service.subject == "agim-harness"
    with pytest.raises(TypeError):
        result.claims["run_id"] = "902"


@pytest.mark.parametrize("change", [
    {"aud": "harness"}, {"iss": "web-login"}, {"sub": "admin"}, {"exp": 10000},
    {"iat": 10004, "nbf": 10004}, {"exp": 10400}, {"iat": True}, {"fencing_token": True},
    {"run_id": 901}, {"run_id": "0"}, {"execution_id": "not-a-uuid"}, {"jti": ""},
    {"provider_key": "forbidden-test-value"}, {"child_id": "partial-child"},
    {"session_id": "_session"}, {"policy_ref": ".policy"}, {"jti": ":token"},
])
def test_rejects_malformed_or_wrong_domain_execution_claims(change):
    with pytest.raises(InternalAuthError) as exc:
        authorize(setup_trust(), execution_change=change)
    assert exc.value.code == "AUTH_INVALID"


@pytest.mark.parametrize("change", [
    {"scopes": ["control:write"]}, {"scopes": ["tools:call", "control:write"], "sub": "invstbot-control"},
    {"aud": ["gateway", "harness"]}, {"exp": 10200}, {"scopes": ["tools:call", "tools:call"]},
])
def test_service_scope_and_domain_are_not_claimed_by_caller(change):
    with pytest.raises(InternalAuthError):
        authorize(setup_trust(), service_change=change)


def test_signed_token_cannot_expand_receiver_acl():
    data = setup_trust()
    config, sk, _, service, _, _ = data
    service["scopes"] = ["tools:call", "control:write"]
    signed = token(sk, service, kid="svc-1", typ=SERVICE_TOKEN_TYPE)
    with pytest.raises(InternalAuthError) as exc:
        InternalAuthenticator(config, clock=lambda: 10000).authenticate_service(
            signed, tls_peer=TLSClientIdentity("a" * 64), required_scope="control:write",
            allowed_services=frozenset({"agim-harness"}),
        )
    assert exc.value.status == 403


@pytest.mark.parametrize("field,value", [("fencing_token", 43), ("user_id", "18"), ("run_id", "902"),
                                        ("session_id", "other"), ("plan_version", 5), ("policy_ref", "new-policy")])
def test_valid_signature_is_not_live_authorization(field, value):
    data = setup_trust()
    original = data[-1]
    identity = {**original.identity, field: value}
    with pytest.raises(InternalAuthError) as exc:
        authorize(data, grant=ExecutionGrant(identity, 10300, True, "agim"))
    assert exc.value.code == "STALE_FENCE"


@pytest.mark.parametrize("active,backend,lease,code", [
    (False, "agim", 10300, "RUN_NOT_EXECUTABLE"),
    (True, "legacy", 10300, "RUN_NOT_EXECUTABLE"),
    (True, "agim", 10000, "LEASE_EXPIRED"),
])
def test_revocation_pause_terminal_and_lease_fail_closed(active, backend, lease, code):
    data = setup_trust()
    with pytest.raises(InternalAuthError) as exc:
        authorize(data, grant=ExecutionGrant(data[-1].identity, lease, active, backend))
    assert exc.value.code == code


def test_transport_fingerprint_cannot_be_replaced_by_a_token():
    with pytest.raises(InternalAuthError):
        authorize(setup_trust(), peer=TLSClientIdentity("b" * 64))


@pytest.mark.parametrize("service_typ,execution_typ", [("JWT", EXECUTION_TOKEN_TYPE),
                                                       (SERVICE_TOKEN_TYPE, "JWT")])
def test_web_jwt_token_types_are_rejected(service_typ, execution_typ):
    with pytest.raises(InternalAuthError):
        authorize(setup_trust(), service_typ=service_typ, execution_typ=execution_typ)


def test_key_domains_are_separate_and_configuration_is_immutable():
    config, sk, _, _, _, _ = setup_trust()
    with pytest.raises(ValueError, match="separate"):
        TrustConfig("gateway", "services", "executions", config.services, {"exec-1": public(sk)})
    with pytest.raises(TypeError):
        config.execution_keys["new"] = public(sk)
    with pytest.raises(ValueError, match="key ID"):
        TrustConfig("gateway", "services", "executions", config.services, {"-invalid-kid": public(sk)})


def certificate(key, *, name, issuer, signer, ca=False, server=False):
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer or subject)
               .public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(datetime.now(timezone.utc) - timedelta(minutes=1))
               .not_valid_after(datetime.now(timezone.utc) + timedelta(hours=1))
               .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), critical=False)
               .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                                           key_encipherment=False, data_encipherment=False,
                                           key_agreement=False, key_cert_sign=ca, crl_sign=ca,
                                           encipher_only=False, decipher_only=False), critical=True))
    if not ca:
        builder = builder.add_extension(x509.ExtendedKeyUsage([
            ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
    if server:
        builder = builder.add_extension(x509.SubjectAlternativeName([
            x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
    return builder.sign(signer, algorithm=None)


def _probe_process(pipe, raw_config, ca_path, cert_path, key_path, state_path):
    """No DB, model, user env, platform lifespan or external network is started."""
    config = TrustConfig(
        "gateway", "platform-services", "platform-executions",
        {"agim-harness": ServiceTrust(raw_config["service_keys"], frozenset(raw_config["fingerprints"]),
                                     frozenset({"tools:call"}))}, raw_config["execution_keys"],
    )
    auth = InternalAuthenticator(config)

    def resolve(_):
        state = json.loads(Path(state_path).read_text())
        return ExecutionGrant(state["identity"], state["lease"], state["active"], "agim")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            try:
                result = auth.authorize_execution(
                    self.headers.get("X-Service-Authorization", "").removeprefix("Bearer "),
                    self.headers.get("Authorization", "").removeprefix("Bearer "),
                    tls_peer=TLSClientIdentity.from_verified_peer(self.connection.getpeercert(binary_form=True)),
                    required_scope="tools:call", allowed_services=frozenset({"agim-harness"}), resolve=resolve,
                )
                status, body = 200, {"run_id": result.claims["run_id"]}
            except InternalAuthError as exc:
                status, body = exc.status, {"error": exc.code}
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    context.load_verify_locations(cafile=ca_path)
    context.verify_mode = ssl.CERT_REQUIRED
    server.socket = context.wrap_socket(server.socket, server_side=True)
    pipe.send(server.server_address[1])
    pipe.close()
    server.serve_forever(poll_interval=0.1)


def test_real_service_process_requires_mutual_tls_both_tokens_and_live_fence(tmp_path):
    ca_key, server_key, client_key = [Ed25519PrivateKey.generate() for _ in range(3)]
    ca = certificate(ca_key, name="test-ca", issuer=None, signer=ca_key, ca=True)
    server = certificate(server_key, name="gateway", issuer=ca.subject, signer=ca_key, server=True)
    client = certificate(client_key, name="agim-harness", issuer=ca.subject, signer=ca_key)
    paths = {}
    for name, value in (("ca", ca), ("server", server), ("client", client)):
        paths[name] = tmp_path / f"{name}.pem"
        paths[name].write_bytes(value.public_bytes(serialization.Encoding.PEM))
    for name, key in (("server_key", server_key), ("client_key", client_key)):
        paths[name] = tmp_path / f"{name}.pem"
        paths[name].write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                                serialization.PrivateFormat.PKCS8,
                                                serialization.NoEncryption()))
        paths[name].chmod(0o600)
    fingerprint = hashlib.sha256(client.public_bytes(serialization.Encoding.DER)).hexdigest()
    data = setup_trust(now=int(time.time()), fingerprint=fingerprint)
    config, sk, ek, service, execution, grant = data
    state_path = tmp_path / "live-state.json"
    state = {"identity": dict(grant.identity), "lease": grant.lease_until_epoch, "active": True}
    state_path.write_text(json.dumps(state))
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe(duplex=False)
    process = context.Process(target=_probe_process, args=(child, {
        "service_keys": dict(config.services["agim-harness"].keys),
        "fingerprints": [fingerprint], "execution_keys": dict(config.execution_keys),
    }, str(paths["ca"]), str(paths["server"]), str(paths["server_key"]), str(state_path)))
    process.start()
    child.close()
    try:
        assert parent.poll(10), "isolated TLS server did not start"
        port = parent.recv()
        tls = ssl.create_default_context(cafile=str(paths["ca"]))
        tls.load_cert_chain(str(paths["client"]), str(paths["client_key"]))
        headers = {
            "X-Service-Authorization": "Bearer " + token(sk, service, kid="svc-1", typ=SERVICE_TOKEN_TYPE),
            "Authorization": "Bearer " + token(ek, execution, kid="exec-1", typ=EXECUTION_TOKEN_TYPE),
        }

        def request(context, request_headers):
            connection = http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=3)
            try:
                connection.request("GET", "/tools/probe", headers=request_headers)
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        assert request(tls, headers) == (200, {"run_id": "901"})
        assert request(tls, {"Authorization": headers["Authorization"]})[0] == 401
        assert request(tls, {"X-Service-Authorization": headers["X-Service-Authorization"]})[0] == 401
        # A forged transport identity header is irrelevant; live revocation wins.
        state["identity"]["fencing_token"] += 1
        state_path.write_text(json.dumps(state))
        assert request(tls, {**headers, "X-Client-Cert": fingerprint}) == (409, {"error": "STALE_FENCE"})
        uncredentialed_tls = ssl.create_default_context(cafile=str(paths["ca"]))
        with pytest.raises((ssl.SSLError, OSError, http.client.HTTPException)):
            request(uncredentialed_tls, headers)
    finally:
        parent.close()
        process.terminate()
        process.join(timeout=5)
        if process.is_alive():
            process.kill()
            process.join(timeout=5)
