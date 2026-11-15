"""Explicit platform signers; short capabilities never enter durable payloads."""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Mapping

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .contracts import validate
from .security import EXECUTION_TOKEN_TYPE, SERVICE_TOKEN_TYPE


@dataclass(frozen=True)
class SigningKey:
    issuer: str
    kid: str
    key: Ed25519PrivateKey

    @classmethod
    def from_pem(cls, *, issuer, kid, pem):
        key = serialization.load_pem_private_key(pem.encode() if isinstance(pem, str) else pem, password=None)
        if not isinstance(key, Ed25519PrivateKey) or not issuer:
            raise ValueError("explicit Ed25519 signing identity required")
        validate("Id", kid)
        return cls(issuer, kid, key)

    def sign(self, claims, typ):
        return jwt.encode(claims, self.key, algorithm="EdDSA", headers={"kid": self.kid, "typ": typ})


class PlatformTokenIssuer:
    def __init__(self, *, service_key: SigningKey, execution_key: SigningKey,
                 service_subject="invstbot-control", clock=time.time):
        if service_key.issuer == execution_key.issuer:
            raise ValueError("separate service and execution issuers required")
        if service_key.key.public_key().public_bytes_raw() == execution_key.key.public_key().public_bytes_raw():
            raise ValueError("separate signing keys required")
        if service_subject not in {"invstbot-control", "agim-harness", "agent-gateway"}:
            raise ValueError("unknown service identity")
        self.service_key, self.execution_key = service_key, execution_key
        self.service_subject, self.clock = service_subject, clock

    def service_token(self, audience, scopes, *, ttl=60):
        if type(ttl) is not int or not 1 <= ttl <= 60:
            raise ValueError("service token TTL exceeds the v1 profile")
        now = int(self.clock())
        claims = dict(iss=self.service_key.issuer, aud=audience, sub=self.service_subject,
                      iat=now, nbf=now, exp=now + ttl, jti=str(uuid.uuid4()), scopes=list(scopes))
        validate("ServiceClaims", claims)
        return self.service_key.sign(claims, SERVICE_TOKEN_TYPE)

    def execution_tokens(self, identity: Mapping, *, expires_at):
        now = int(self.clock())
        expiry = min(now + 120, int(expires_at))
        if expiry <= now:
            raise ValueError("cannot authorize an expired execution lease")
        result = {}
        for audience in ("harness", "gateway"):
            claims = dict(identity)
            claims.update(iss=self.execution_key.issuer, aud=audience, sub="agim-harness",
                          iat=now, nbf=now, exp=expiry, jti=str(uuid.uuid4()))
            validate("ExecutionClaims", claims)
            result[audience] = self.execution_key.sign(claims, EXECUTION_TOKEN_TYPE)
        return result
