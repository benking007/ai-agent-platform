"""Explicit runtime pools; importing the module reads no environment or keys."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Mapping

from .client import HarnessEndpoint


@dataclass(frozen=True)
class HarnessSettings:
    pools: Mapping[str, HarnessEndpoint]
    primary_pool: str
    bot_ids: frozenset[int] | None = None
    max_parallel_runs: int = 2
    poll_seconds: float = 1.0
    heartbeat_seconds: float = 10.0

    def __post_init__(self):
        if not self.pools or self.primary_pool not in self.pools:
            raise ValueError("explicit primary Agim pool required")
        if len({v.instance_id for v in self.pools.values()}) != len(self.pools):
            raise ValueError("pool instances must have distinct identities")
        if not 1 <= self.max_parallel_runs <= 16 or not 0.1 <= self.poll_seconds <= 30 or not 1 <= self.heartbeat_seconds <= 30:
            raise ValueError("invalid bounded worker capacity")

    @classmethod
    def from_environment(cls, env):
        backend = env.get("INVSTBOT_HARNESS_BACKEND", "legacy")
        if backend == "legacy":
            return None
        if backend != "agim":
            raise ValueError("unknown InvstBot harness backend")
        raw = json.loads(env.get("INVSTBOT_AGIM_POOLS", "{}"))
        if not isinstance(raw, dict):
            raise ValueError("Agim pools must be an explicit object")
        pools = {name: HarnessEndpoint(**value) for name, value in raw.items()}
        ids = env.get("INVSTBOT_AGIM_BOT_IDS", "").strip()
        # Empty is no rollout, '*' is an explicit full rollout. Merely
        # installing Agim must not silently route all existing users to it.
        allowed = None if ids == "*" else frozenset(int(x.strip()) for x in ids.split(",") if x.strip())
        if allowed is not None and any(x < 1 for x in allowed):
            raise ValueError("invalid Bot rollout IDs")
        return cls(pools, env.get("INVSTBOT_AGIM_PRIMARY_POOL", ""), allowed,
                   int(env.get("INVSTBOT_AGIM_MAX_PARALLEL", "2")))

    @property
    def primary(self):
        return self.pools[self.primary_pool]

    @staticmethod
    def runtime_pin(endpoint):
        value = endpoint.runtime_version + ":" + endpoint.build_sha
        if len(value) > 128:
            raise ValueError("runtime pin exceeds database contract")
        return value

    def select(self, bot_id):
        return self.primary if self.bot_ids is None or int(bot_id) in self.bot_ids else None

    def endpoint_for(self, *, runtime_pin, instance_id=None):
        for endpoint in self.pools.values():
            if self.runtime_pin(endpoint) == runtime_pin and (instance_id is None or endpoint.instance_id == instance_id):
                return endpoint
        raise ValueError("pinned runtime pool is not available; refusing engine substitution")
