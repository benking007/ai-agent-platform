"""Private, mutually authenticated Gateway process; no product app import.

Run with ``python -m invstbot_api.gateway``. Trust contains public keys and
certificate fingerprints only. Client identity is injected by the TLS protocol
from the verified socket, never by proxy headers or request JSON.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import ssl
import sys

from uvicorn.protocols.http.h11_impl import H11Protocol


def _platform_path():
    path = Path(os.environ.get("INVSTBOT_APP_DIR") or Path(__file__).resolve().parents[2] / "myfund").resolve()
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


class MutualTLSProtocol(H11Protocol):
    def connection_made(self, transport):
        super().connection_made(transport)
        from .harness.security import TLSClientIdentity
        tls = transport.get_extra_info("ssl_object")
        if tls is None or tls.context.verify_mode != ssl.CERT_REQUIRED:
            transport.close()
            return
        certificate = tls.getpeercert(binary_form=True)
        if not certificate:
            transport.close()
            return
        identity = TLSClientIdentity.from_verified_peer(certificate)
        application = self.app  # Per-connection wrapper, never global app state.

        async def verified_scope(scope, receive, send):
            scope = dict(scope)
            scope["invstbot.tls_peer"] = identity
            await application(scope, receive, send)

        self.app = verified_scope


def load_trust(path):
    from .harness.security import ServiceTrust, TrustConfig
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    required = {"audience", "service_issuer", "execution_issuer", "services", "execution_keys"}
    optional = {"max_service_ttl", "max_execution_ttl", "clock_skew"}
    if not isinstance(value, dict) or not required <= set(value) or set(value) - required - optional:
        raise ValueError("invalid Gateway public trust configuration")
    if value["audience"] != "gateway" or not isinstance(value["services"], dict):
        raise ValueError("Gateway trust requires the gateway audience")
    services = {}
    for name, entry in value["services"].items():
        if not isinstance(entry, dict) or set(entry) != {"keys", "certificate_sha256", "scopes"}:
            raise ValueError("invalid service trust entry")
        if not isinstance(entry["keys"], dict) or not isinstance(entry["certificate_sha256"], list) or not isinstance(entry["scopes"], list):
            raise ValueError("invalid service trust types")
        services[name] = ServiceTrust(entry["keys"], frozenset(entry["certificate_sha256"]), frozenset(entry["scopes"]))
    return TrustConfig(value["audience"], value["service_issuer"], value["execution_issuer"],
                       services, value["execution_keys"], **{key: value[key] for key in optional if key in value})


@dataclass(frozen=True)
class GatewaySettings:
    host: str
    port: int
    cert: str
    key: str
    client_ca: str
    trust_file: str

    @classmethod
    def from_environment(cls, env):
        required = ("INVSTBOT_GATEWAY_TLS_CERT", "INVSTBOT_GATEWAY_TLS_KEY", "INVSTBOT_GATEWAY_TLS_CLIENT_CA", "INVSTBOT_GATEWAY_TRUST_FILE")
        if any(not env.get(name) for name in required):
            raise ValueError("explicit Gateway TLS certificate, key, client CA and public trust file are required")
        port = int(env.get("INVSTBOT_GATEWAY_PORT", "8092"))
        if not 1 <= port <= 65535:
            raise ValueError("invalid Gateway port")
        host = env.get("INVSTBOT_GATEWAY_HOST", "127.0.0.1")
        if not host or "/" in host or "://" in host:
            raise ValueError("invalid Gateway bind address")
        return cls(host, port, *(env[name] for name in required))

    def validate_tls(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(self.cert, self.key)
        context.load_verify_locations(cafile=self.client_ca)
        context.verify_mode = ssl.CERT_REQUIRED
        return context


def prepare_environment():
    role = os.environ.setdefault("INVSTBOT_SERVICE_ROLE", "gateway")
    if role != "gateway":
        raise RuntimeError("Gateway entrypoint requires INVSTBOT_SERVICE_ROLE=gateway")
    _platform_path()
    # Loads only the independent InvstBot env. Does not import main, register
    # listeners, start a scheduler, reconcile accounts or run startup DDL.
    from app import config
    return config


def create_application(settings):
    from app.service_role import current_role
    if current_role()!="gateway":
        raise RuntimeError("Private Gateway factory requires the gateway role")
    from .agent_gateway.app import create_gateway_app
    from .agent_gateway.store import GatewayStore
    from .harness.security import InternalAuthenticator
    settings.validate_tls()
    auth = InternalAuthenticator(load_trust(settings.trust_file))
    store = GatewayStore()
    store.ready()  # Missing migrations/privileges fail before a listener opens.
    from app.db import get_conn
    from app.service_commands import validate_schema
    from .harness.bootstrap import install_admission
    with get_conn() as conn:validate_schema(conn)
    install_admission()
    return create_gateway_app(auth, store)


async def check_ready(settings, env):
    """Real TLS/DB readiness; dedicated health-client material is explicit."""
    import httpx
    from urllib.parse import urlsplit
    required = ("INVSTBOT_GATEWAY_CHECK_CA", "INVSTBOT_GATEWAY_CHECK_CERT", "INVSTBOT_GATEWAY_CHECK_KEY")
    if any(not env.get(name) for name in required):
        raise ValueError("Gateway --check requires an explicit check CA, client certificate and client key")
    context = ssl.create_default_context(cafile=env[required[0]])
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(env[required[1]], env[required[2]])
    host = "[::1]" if settings.host == "::" else "127.0.0.1" if settings.host == "0.0.0.0" else settings.host
    if ":" in host and not host.startswith("["):
        host = "[" + host + "]"
    origin = env.get("INVSTBOT_GATEWAY_CHECK_URL") or f"https://{host}:{settings.port}"
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("Gateway readiness requires an explicit HTTPS origin")
    async with httpx.AsyncClient(verify=context, trust_env=False, follow_redirects=False, timeout=5) as client:
        response = await client.get(origin.rstrip("/") + "/health/ready")
        response.raise_for_status()
        result = response.json()
    if result.get("status") != "ready" or result.get("protocol_version") != 1:
        raise RuntimeError("Gateway is not ready")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="probe the private readiness endpoint with mutual TLS")
    args = parser.parse_args(argv)
    prepare_environment()
    settings = GatewaySettings.from_environment(os.environ)
    settings.validate_tls()
    load_trust(settings.trust_file)
    if args.check:
        asyncio.run(check_ready(settings, os.environ))
        print("Gateway ready")
        return
    import uvicorn
    application = create_application(settings)
    uvicorn.run(application, host=settings.host, port=settings.port, http=MutualTLSProtocol,
                loop="asyncio", ws="none", workers=1, proxy_headers=False,
                ssl_certfile=settings.cert, ssl_keyfile=settings.key, ssl_ca_certs=settings.client_ca,
                ssl_cert_reqs=ssl.CERT_REQUIRED, ssl_version=ssl.PROTOCOL_TLS_SERVER,
                timeout_graceful_shutdown=15, limit_concurrency=128, access_log=False)


if __name__ == "__main__":
    main()
