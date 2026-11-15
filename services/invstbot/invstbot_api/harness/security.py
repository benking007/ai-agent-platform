"""Fail-closed identities for the private Harness/Gateway protocol.

Service authentication and execution authorization are intentionally separate.
The TLS identity must come from the transport, never an HTTP header. A service
JWT cannot grant more scopes than the receiving service's local ACL. Execution
claims are checked against live platform state on *each* operation; a valid
signature alone is not permission to execute.

This module has no environment defaults, personal configuration, database
connections, network discovery or signing keys. Callers provide explicit trust
and a current-state resolver. Accounting/audit handlers use service-only scopes
and their own immutable-attempt checks, not an expired execution capability.
"""
from __future__ import annotations

import hashlib
import math
import re
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


SERVICE_TOKEN_TYPE = "invstbot-service+jwt"
EXECUTION_TOKEN_TYPE = "invstbot-execution+jwt"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_DECIMAL_ID = re.compile(r"[1-9][0-9]{0,19}\Z")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
_SCOPE = re.compile(r"[a-z][a-z0-9_.:-]*\Z")
_SERVICES = frozenset({"invstbot-control", "agim-harness", "agent-gateway"})
_IDENTITY_FIELDS = (
    "user_id", "bot_id", "run_id", "execution_id", "session_id",
    "execution_owner", "fencing_token", "goal_revision", "plan_version",
    "capabilities_ref", "policy_ref", "limits_ref",
)
_STANDARD_FIELDS = frozenset({"iss", "aud", "sub", "iat", "nbf", "exp", "jti"})
_CHILD_FIELDS = frozenset({
    "parent_run_id", "parent_execution_id", "parent_fencing_token", "child_id",
    "root_budget_ref", "task_slice_ref", "depth",
})


class InternalAuthError(Exception):
    """A safe protocol error. Never includes a token, key, body or provider data."""

    def __init__(self, code: str, status: int = 401):
        self.code = code
        self.status = status
        super().__init__(code)


@dataclass(frozen=True)
class ServiceTrust:
    """Public keys and transport fingerprints for one service identity."""

    keys: Mapping[str, str | bytes]
    certificate_sha256: frozenset[str]
    scopes: frozenset[str]


@dataclass(frozen=True)
class TrustConfig:
    audience: str
    service_issuer: str
    execution_issuer: str
    services: Mapping[str, ServiceTrust]
    execution_keys: Mapping[str, str | bytes]
    max_service_ttl: int = 60
    max_execution_ttl: int = 120
    clock_skew: int = 2

    def __post_init__(self):
        if self.audience not in {"harness", "gateway"}:
            raise ValueError("explicit private audience required")
        if not self.service_issuer or not self.execution_issuer or self.service_issuer == self.execution_issuer:
            raise ValueError("separate service and execution issuers required")
        if not self.services or not self.execution_keys:
            raise ValueError("explicit service and execution trust required")
        for value, ceiling in ((self.max_service_ttl, 300), (self.max_execution_ttl, 300)):
            if type(value) is not int or not 1 <= value <= ceiling:
                raise ValueError("short-lived token limits required")
        if type(self.clock_skew) is not int or not 0 <= self.clock_skew <= 5:
            raise ValueError("clock skew must be between zero and five seconds")
        services = {}
        service_key_ids = set()
        for subject, trust in self.services.items():
            if subject not in _SERVICES or not trust.keys or not trust.scopes or not trust.certificate_sha256:
                raise ValueError("invalid service trust")
            if any(not _FINGERPRINT.fullmatch(v) for v in trust.certificate_sha256):
                raise ValueError("invalid certificate fingerprint")
            for kid, key in trust.keys.items():
                fingerprint = _public_key_fingerprint(kid, key)
                if fingerprint in service_key_ids:
                    raise ValueError("different services must not share a signing key")
                service_key_ids.add(fingerprint)
            services[subject] = ServiceTrust(
                MappingProxyType(dict(trust.keys)), frozenset(trust.certificate_sha256),
                frozenset(trust.scopes),
            )
        for kid, key in self.execution_keys.items():
            if _public_key_fingerprint(kid, key) in service_key_ids:
                raise ValueError("service and execution signing keys must be separate")
        object.__setattr__(self, "services", MappingProxyType(services))
        object.__setattr__(self, "execution_keys", MappingProxyType(dict(self.execution_keys)))


def _public_key_fingerprint(kid: str, pem: str | bytes) -> bytes:
    if not isinstance(kid, str) or not _ID.fullmatch(kid):
        raise ValueError("invalid key ID")
    try:
        key = serialization.load_pem_public_key(pem.encode() if isinstance(pem, str) else pem)
    except (ValueError, TypeError) as exc:
        raise ValueError("Ed25519 public key required") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("Ed25519 public key required")
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


@dataclass(frozen=True)
class TLSClientIdentity:
    certificate_sha256: str

    @classmethod
    def from_verified_peer(cls, certificate_der: bytes) -> TLSClientIdentity:
        """Use only after the TLS stack verified a client certificate chain."""
        if not certificate_der:
            raise InternalAuthError("AUTH_INVALID")
        return cls(hashlib.sha256(certificate_der).hexdigest())


@dataclass(frozen=True)
class ServicePrincipal:
    subject: str
    scopes: frozenset[str]
    token_id: str


@dataclass(frozen=True)
class ExecutionGrant:
    """Trusted live state, obtained from the platform rather than request JSON.

    `active` is derived from enabled user/Bot, current ownership and a
    nonterminal, nonpaused product state. A child resolver must also check its
    parent's current fence/lease and populate the parent bindings in `identity`.
    """

    identity: Mapping[str, Any]
    lease_until_epoch: float
    active: bool
    runtime_backend: str


@dataclass(frozen=True)
class AuthorizedExecution:
    service: ServicePrincipal
    claims: Mapping[str, Any]
    grant: ExecutionGrant


class InternalAuthenticator:
    def __init__(self, config: TrustConfig, *, clock: Callable[[], float] = time.time):
        self.config = config
        self.clock = clock

    def _decode(self, token, *, keys, issuer, typ, max_ttl):
        try:
            if not isinstance(token, str) or not 1 <= len(token) <= 16384:
                raise ValueError("token size")
            header = jwt.get_unverified_header(token)
            if set(header) != {"alg", "kid", "typ"} or header["alg"] != "EdDSA" or header["typ"] != typ:
                raise ValueError("token header")
            key = keys.get(header["kid"])
            if key is None:
                raise ValueError("unknown key")
            claims = jwt.decode(
                token, key, algorithms=["EdDSA"], issuer=issuer,
                audience=self.config.audience,
                options={"require": list(_STANDARD_FIELDS), "verify_exp": False,
                         "verify_iat": False, "verify_nbf": False},
            )
            if claims["aud"] != self.config.audience or not isinstance(claims["jti"], str) or not _ID.fullmatch(claims["jti"]):
                raise ValueError("claims")
            iat, nbf, exp = (claims[k] for k in ("iat", "nbf", "exp"))
            if any(type(v) is not int for v in (iat, nbf, exp)) or not iat <= nbf < exp:
                raise ValueError("time claims")
            now = self.clock()
            if exp - iat > max_ttl or iat > now + self.config.clock_skew or nbf > now + self.config.clock_skew or exp <= now:
                raise ValueError("token expired or not yet valid")
            return claims
        except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
            raise InternalAuthError("AUTH_INVALID") from exc

    def authenticate_service(self, token: str, *, tls_peer: TLSClientIdentity,
                             required_scope: str, allowed_services: frozenset[str]) -> ServicePrincipal:
        """Verify both transport identity and a route-scoped service token."""
        try:
            if not isinstance(token, str) or not 1 <= len(token) <= 16384:
                raise InternalAuthError("AUTH_INVALID")
            # Unverified `sub` is only a selector for a preconfigured trust entry.
            # No key/issuer/URL from the request is followed.
            untrusted = jwt.decode(token, options={"verify_signature": False})
            subject = untrusted.get("sub")
            trust = self.config.services.get(subject)
            if trust is None or not isinstance(tls_peer, TLSClientIdentity) or tls_peer.certificate_sha256 not in trust.certificate_sha256:
                raise InternalAuthError("AUTH_INVALID")
            claims = self._decode(token, keys=trust.keys, issuer=self.config.service_issuer,
                                  typ=SERVICE_TOKEN_TYPE, max_ttl=self.config.max_service_ttl)
            if set(claims) != _STANDARD_FIELDS | {"scopes"} or claims["sub"] != subject:
                raise InternalAuthError("AUTH_INVALID")
            scopes = claims["scopes"]
            if not isinstance(scopes, list) or not scopes or any(not isinstance(s, str) or not _SCOPE.fullmatch(s) for s in scopes) or len(set(scopes)) != len(scopes):
                raise InternalAuthError("AUTH_INVALID")
            effective = frozenset(scopes) & trust.scopes
            if subject not in allowed_services or required_scope not in effective:
                raise InternalAuthError("CAPABILITY_DENIED", 403)
            return ServicePrincipal(subject, effective, claims["jti"])
        except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
            raise InternalAuthError("AUTH_INVALID") from exc

    def authorize_execution(self, service_token: str, execution_token: str, *,
                            tls_peer: TLSClientIdentity, required_scope: str,
                            allowed_services: frozenset[str],
                            resolve: Callable[[str], ExecutionGrant | None]) -> AuthorizedExecution:
        service = self.authenticate_service(service_token, tls_peer=tls_peer,
                                            required_scope=required_scope, allowed_services=allowed_services)
        claims = self._decode(execution_token, keys=self.config.execution_keys,
                              issuer=self.config.execution_issuer,
                              typ=EXECUTION_TOKEN_TYPE, max_ttl=self.config.max_execution_ttl)
        _validate_execution_claims(claims)
        try:
            grant = resolve(claims["execution_id"])
        except Exception as exc:
            raise InternalAuthError("AUTHORITY_UNAVAILABLE", 503) from exc
        if grant is None:
            raise InternalAuthError("CAPABILITY_DENIED", 403)
        if (not isinstance(grant, ExecutionGrant) or type(grant.active) is not bool
                or type(grant.lease_until_epoch) not in {int, float}
                or not math.isfinite(grant.lease_until_epoch)):
            raise InternalAuthError("AUTHORITY_UNAVAILABLE", 503)
        if not grant.active or grant.runtime_backend != "agim":
            raise InternalAuthError("RUN_NOT_EXECUTABLE", 409)
        if grant.lease_until_epoch <= self.clock():
            raise InternalAuthError("LEASE_EXPIRED", 409)
        fields = _IDENTITY_FIELDS + tuple(k for k in _CHILD_FIELDS if k in claims)
        if any(type(grant.identity.get(k)) is not type(claims[k]) or grant.identity.get(k) != claims[k] for k in fields):
            raise InternalAuthError("STALE_FENCE", 409)
        # Prevent a root capability being used against a child binding, or vice versa.
        if bool(claims.get("child_id")) != bool(grant.identity.get("child_id")):
            raise InternalAuthError("CAPABILITY_DENIED", 403)
        return AuthorizedExecution(service, MappingProxyType(claims), grant)


def _validate_execution_claims(claims: dict) -> None:
    allowed = _STANDARD_FIELDS | set(_IDENTITY_FIELDS)
    child = "child_id" in claims
    if child:
        allowed |= _CHILD_FIELDS
    if set(claims) != allowed:
        raise InternalAuthError("AUTH_INVALID")
    for field in ("user_id", "bot_id", "run_id"):
        if not isinstance(claims[field], str) or not _DECIMAL_ID.fullmatch(claims[field]):
            raise InternalAuthError("AUTH_INVALID")
    for field in ("fencing_token", "goal_revision", "plan_version"):
        if type(claims[field]) is not int or claims[field] < 1:
            raise InternalAuthError("AUTH_INVALID")
    for field in ("sub", "execution_id", "session_id", "execution_owner", "capabilities_ref", "policy_ref", "limits_ref"):
        if not isinstance(claims[field], str) or not _ID.fullmatch(claims[field]):
            raise InternalAuthError("AUTH_INVALID")
    if claims["sub"] != "agim-harness":
        raise InternalAuthError("AUTH_INVALID")
    try:
        if str(uuid.UUID(claims["execution_id"])) != claims["execution_id"]:
            raise ValueError("noncanonical execution ID")
    except ValueError as exc:
        raise InternalAuthError("AUTH_INVALID") from exc
    if child:
        for field in ("parent_execution_id", "child_id", "root_budget_ref", "task_slice_ref"):
            if not isinstance(claims[field], str) or not _ID.fullmatch(claims[field]):
                raise InternalAuthError("AUTH_INVALID")
        if claims["parent_run_id"] != claims["run_id"] or type(claims["parent_fencing_token"]) is not int or claims["parent_fencing_token"] < 1 or claims["depth"] != 1 or type(claims["depth"]) is not int:
            raise InternalAuthError("AUTH_INVALID")
