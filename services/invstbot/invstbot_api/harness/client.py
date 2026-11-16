"""Private mTLS transport. No browser auth, personal configuration or retries.

Durable dispatch/replay decisions belong to the ControlWorker, not HTTPX.
Signing happens at send time so no bearer credential is stored in an outbox.
"""
from __future__ import annotations

import json
import ssl
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .contracts import validate


class HarnessTransportError(Exception):
    def __init__(self, code, *, status=503, details=None):
        self.code, self.status, self.details = code, status, details or {}
        super().__init__(code)


@dataclass(frozen=True)
class HarnessEndpoint:
    base_url: str
    ca_file: str
    cert_file: str
    key_file: str
    instance_id: str
    runtime_version: str
    build_sha: str

    def __post_init__(self):
        url = urlsplit(self.base_url)
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in {"", "/"}:
            raise ValueError("explicit HTTPS service origin required")
        if not all((self.ca_file, self.cert_file, self.key_file, self.runtime_version, self.build_sha)):
            raise ValueError("explicit mutual TLS and runtime pin required")
        validate("Id", self.instance_id)

    def ssl_context(self):
        context = ssl.create_default_context(cafile=self.ca_file)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(self.cert_file, self.key_file)
        return context


class HarnessClient:
    # A snapshot contains at most two 1M-character answer copies. 32 MiB also
    # accommodates valid JSON which escapes every Unicode scalar as surrogates.
    # Ordinary acknowledgements/errors/capabilities are much smaller. Bound the
    # decoded body before JSON parsing, including when Content-Length is absent.
    SNAPSHOT_BYTES = 32 * 1024 * 1024
    RESPONSE_BYTES = 65536

    def __init__(self, endpoint: HarnessEndpoint, issuer, *, transport=None):
        self.endpoint, self.issuer = endpoint, issuer
        self.http = httpx.AsyncClient(
            base_url=endpoint.base_url.rstrip("/"),
            transport=transport or httpx.AsyncHTTPTransport(verify=endpoint.ssl_context(), retries=0),
            trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(connect=5, read=45, write=10, pool=5),
        )

    async def aclose(self):
        await self.http.aclose()

    def _headers(self, scopes, *, key=None, identity=None, expires_at=None, renewal=False):
        headers = {"X-Service-Authorization": "Bearer " + self.issuer.service_token("harness", scopes)}
        if key:
            headers["Idempotency-Key"] = key
            headers["X-Request-ID"] = key
        if identity is not None:
            caps = self.issuer.execution_tokens(identity, expires_at=expires_at)
            headers["X-Execution-Capability" if renewal else "Authorization"] = "Bearer " + caps["harness"]
            headers["X-Gateway-Capability"] = "Bearer " + caps["gateway"]
        return headers

    @staticmethod
    def _result(response):
        if response.is_success:
            try:
                return response.json()
            except ValueError:
                raise HarnessTransportError("PROTOCOL_INVALID") from None
        try:
            error = response.json()["error"]
            validate("Error", {"error": error})
            code, details = error["code"], error["details"]
        except (ValueError, KeyError, TypeError):
            code, details = "UPSTREAM_UNAVAILABLE", {}
        raise HarnessTransportError(code, status=response.status_code, details=details)

    async def _request(self, method, path, *, snapshot=False, **kwargs):
        async with self.http.stream(method, path, **kwargs) as response:
            body = await _bounded_body(response, self.SNAPSHOT_BYTES if snapshot and response.is_success else self.RESPONSE_BYTES)
            return self._result(httpx.Response(response.status_code, content=body))

    async def capabilities(self):
        value = validate("Capabilities", await self._request("GET", "/internal/harness/v1/capabilities", headers=self._headers(["harness:read"])))
        required = {"replay", "ack", "snapshot", "proxy-model", "fenced-tools", "session-cas"}
        if (1 not in value["protocol_versions"] or not required <= set(value["features"])
                or "openai_chat" not in value["model_protocols"]
                or value["runtime_version"] != self.endpoint.runtime_version
                or value["build_sha"] != self.endpoint.build_sha):
            raise HarnessTransportError("PROTOCOL_UNSUPPORTED", status=422)
        return value

    async def create(self, body, *, identity, expires_at, key):
        validate("ExecutionCreate", body)
        value = await self._request("POST", "/internal/harness/v1/executions", snapshot=True, json=body,
            headers=self._headers(["harness:write"], key=key, identity=identity, expires_at=expires_at))
        return validate("ExecutionSnapshot", value)

    async def create_child(self,body,*,identity,expires_at,key):
        validate("ChildExecutionCreate",body)
        value=await self._request("POST", "/internal/harness/v1/child-executions",snapshot=True,json=body,
            headers=self._headers(["harness:write"],key=key,identity=identity,expires_at=expires_at))
        return validate("ExecutionSnapshot",value)

    async def snapshot(self, execution_id):
        validate("UUID", execution_id)
        value = await self._request("GET", f"/internal/harness/v1/executions/{execution_id}/snapshot", snapshot=True,
                                       headers=self._headers(["harness:read"]))
        return validate("ExecutionSnapshot", value)

    async def ack(self, execution_id, seq):
        body = validate("Ack", {"execution_id": execution_id, "acked_seq": seq})
        value = await self._request("POST", f"/internal/harness/v1/executions/{execution_id}/ack", json=body,
                                       headers=self._headers(["harness:write"], key=f"ack:{execution_id}:{seq}"))
        return validate("Ack", value)

    async def renew(self, body, *, identity, expires_at, key):
        validate("AuthorizationUpdate", body)
        value = await self._request("PUT", f"/internal/harness/v1/executions/{body['execution_id']}/authorization", json=body,
            headers=self._headers(["harness:write"], key=key, identity=identity, expires_at=expires_at, renewal=True))
        return validate("AuthorizationUpdate", value)

    async def control(self, body):
        validate("Control", body)
        value = await self._request("POST", f"/internal/harness/v1/executions/{body['execution_id']}/controls", json=body,
                                       headers=self._headers(["harness:control"], key=body["control_id"]))
        return validate("ControlAccepted", value)

    async def events(self, execution_id, after_seq=0):
        validate("UUID", execution_id)
        if type(after_seq) is not int or after_seq < 0:
            raise ValueError("invalid event cursor")
        headers = self._headers(["harness:read"])
        headers["Last-Event-ID"] = str(after_seq)
        url = f"/internal/harness/v1/executions/{execution_id}/events"
        async with self.http.stream("GET", url, params={"after_seq": after_seq}, headers=headers) as response:
            if not response.is_success:
                body = await _bounded_body(response, self.RESPONSE_BYTES)
                self._result(httpx.Response(response.status_code, content=body))
            data = []
            frame_bytes = 0
            cursor = after_seq
            async for line in _bounded_lines(response):
                frame_bytes += len(line.encode("utf-8")) + 1
                if frame_bytes > 65536:
                    raise HarnessTransportError("EVENT_INTEGRITY", status=409)
                if line == "":
                    if data:
                        try:
                            value = json.loads("\n".join(data))
                        except ValueError:
                            raise HarnessTransportError("EVENT_INTEGRITY", status=409) from None
                        try:event = validate("HarnessEvent", value)
                        except ValueError:raise HarnessTransportError("EVENT_INTEGRITY",status=409) from None
                        if (event["execution_id"] != execution_id
                                or event["event_id"] != f"{execution_id}:{event['event_seq']}"):
                            raise HarnessTransportError("EVENT_INTEGRITY", status=409)
                        if event["event_seq"]!=cursor+1:
                            raise HarnessTransportError("EVENT_GAP",status=409)
                        cursor=event["event_seq"]
                        yield event
                    data, frame_bytes = [], 0
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip(" "))
            if data:
                # A truncated SSE frame is not a durable event or ACK prefix.
                raise HarnessTransportError("EVENT_INTEGRITY", status=409)


async def _bounded_lines(response):
    """Bound a partial line before HTTPX's line decoder can accumulate it."""
    pending=b""
    async for chunk in response.aiter_bytes(chunk_size=65536):
        pending+=chunk
        while b"\n" in pending:
            line,pending=pending.split(b"\n",1)
            if len(line)>65536:raise HarnessTransportError("EVENT_INTEGRITY",status=409)
            try:yield line.rstrip(b"\r").decode("utf-8",errors="strict")
            except UnicodeError:raise HarnessTransportError("EVENT_INTEGRITY",status=409) from None
        if len(pending)>65536:raise HarnessTransportError("EVENT_INTEGRITY",status=409)
    if pending:
        try:yield pending.rstrip(b"\r").decode("utf-8",errors="strict")
        except UnicodeError:raise HarnessTransportError("EVENT_INTEGRITY",status=409) from None


async def _bounded_body(response, limit):
    body = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=65536):
        if len(body) + len(chunk) > limit:
            # Never include the remote body or headers in logs/exceptions.
            raise HarnessTransportError("PROTOCOL_INVALID", status=502)
        body.extend(chunk)
    return bytes(body)
