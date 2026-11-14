"""Wires the L1 harness to storage, providers and live event streams."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import AsyncIterator
from typing import Any

from invstbot_contracts import (
    ApprovalMode,
    ApprovalProfile,
    ChatMessage,
    EventKind,
    ModelRef,
    RunDimensions,
    RunEvent,
    RunIdentity,
    RunSpec,
    Surface,
    ToolPolicy,
)
from invstbot_harness import (
    CapacityGovernor,
    Harness,
    LLMAdapter,
    ModelPreferences,
    ProviderResolver,
    ProviderUnavailable,
    StrategyRegistry,
    StrategyRuntime,
)
from invstbot_harness.adapters.openai_compat import OpenAICompatibleAdapter
from invstbot_harness.loop import LoopOutcome
from invstbot_toolbus import MemoryAuditSink, Redactor, ToolBus

from .config import Settings
from .db import Store
from .demo_model import DemoInvestModel
from .market import MarketData
from .netguard import URLGuard
from .security import SecretBox
from .tools import build_registry

logger = logging.getLogger(__name__)

BASE_PROMPT = (
    "You are InvstBot, a personal investment research assistant. "
    "Use the tools for every price, trend or watchlist fact and never invent numbers. "
    "You cannot place trades. Be concise, state the data date, and remind the user "
    "that this is not investment advice when giving an opinion."
)

TOOL_POLICIES = {
    "readonly_market": ToolPolicy(id="readonly_market", access=("read", "interaction")),
    "assistant": ToolPolicy(id="assistant", access=("read", "write", "interaction")),
    "no_tools": ToolPolicy(id="no_tools", tools=()),
}
HISTORY_EXCHANGES = 6


class BotStrategy:
    """Light chat with the bot's persona appended to the base prompt."""

    name = "bot_chat"

    async def run(self, runtime: StrategyRuntime) -> LoopOutcome:
        persona = str(runtime.spec.metadata.get("persona") or "").strip()
        prompt = BASE_PROMPT + (f"\n\nBot instructions from the user:\n{persona}" if persona else "")
        return await runtime.loop(runtime.base_messages(prompt))


class RunService:
    def __init__(
        self,
        *,
        settings: Settings,
        store: Store,
        market: MarketData,
        secret_box: SecretBox,
        url_guard: URLGuard,
        http_transport: Any = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.market = market
        self.secret_box = secret_box
        self.url_guard = url_guard
        self.http_transport = http_transport
        self.redactor = Redactor([settings.platform_llm_api_key or ""])
        self.audit = MemoryAuditSink()
        self.bus = ToolBus(build_registry(), redactor=self.redactor, audit=self.audit)
        strategies = StrategyRegistry()
        strategies.register(BotStrategy(), default_for=[Surface.BOT_CHAT, Surface.ROUTINE])
        self.harness = Harness(
            strategies=strategies,
            bus=self.bus,
            adapters=self._adapter_for,
            resolver=ProviderResolver(settings.platform_model),
            governor=CapacityGovernor({"bot_chat:*": 32, "routine:*": 4}, default_limit=8),
            tool_policies=TOOL_POLICIES,
        )
        self._subscribers: dict[str, set[asyncio.Queue[RunEvent | None]]] = defaultdict(set)
        self._client: Any = None

    # -- model providers -------------------------------------------------

    def _http_client(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.AsyncClient(timeout=90.0, transport=self.http_transport)
        return self._client

    async def aclose(self) -> None:
        for handle_id in list(self._subscribers):
            for queue in self._subscribers[handle_id]:
                queue.put_nowait(None)
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _adapter_for(self, ref: ModelRef, spec: RunSpec) -> LLMAdapter:
        if ref.provider_id == "demo":
            return DemoInvestModel()
        if ref.provider_id == "platform":
            if not self.settings.platform_llm_base_url:
                raise ProviderUnavailable("no platform model is configured on this server")
            return OpenAICompatibleAdapter(
                base_url=self.settings.platform_llm_base_url,
                api_key=self.settings.platform_llm_api_key,
                client=self._http_client(),
            )
        row = self.store.get_provider(int(spec.identity.user_id or 0), ref.provider_id)
        if row is None or ref.model not in row["models"]:
            raise ProviderUnavailable(f"model {ref} is not available for this account")
        api_key = self.secret_box.decrypt(row["api_key_enc"]) if row["api_key_enc"] else None
        if row["api_key_enc"] and api_key is None:
            raise ProviderUnavailable("stored provider key cannot be decrypted; re-enter it")
        self.redactor.add_literal(api_key)
        base_url = self.url_guard.check(row["base_url"])
        return OpenAICompatibleAdapter(base_url=base_url, api_key=api_key, client=self._http_client())

    def available_models(self, user_id: int) -> list[dict[str, str]]:
        models = [{"ref": "demo/invest-demo", "label": "Demo model (no key, mock data)", "source": "platform"}]
        if self.settings.platform_llm_base_url and self.settings.platform_model.startswith("platform/"):
            models.append({"ref": self.settings.platform_model, "label": "Server default", "source": "platform"})
        for row in self.store.list_providers(user_id):
            for model in row["models"]:
                models.append({"ref": f"{row['id']}/{model}", "label": f"{row['name']} · {model}", "source": "byok"})
        return models

    # -- runs --------------------------------------------------------------

    def start(self, *, user: dict[str, Any], bot: dict[str, Any], message: str,
              model_ref: str | None = None) -> dict[str, Any]:
        identity = RunIdentity.new(surface=Surface.BOT_CHAT, user_id=user["id"], bot_id=bot["id"])
        history: list[ChatMessage] = []
        for row in self.store.recent_exchanges(user["id"], bot["id"], HISTORY_EXCHANGES):
            history += [ChatMessage("user", row["prompt"]), ChatMessage("assistant", row["answer"])]
        mode = ApprovalMode(bot["approval_mode"] or user["approval_mode"] or "auto")
        spec = RunSpec(
            identity=identity,
            prompt=message,
            dimensions=RunDimensions(
                tool_policy_id=bot["tool_policy_id"],
                approval_profile=ApprovalProfile(mode=mode),
            ),
            history=tuple(history),
            model_ref=model_ref,
            metadata={"persona": bot["persona"] or ""},
        )
        self.store.create_run(
            id=identity.run_id, user_id=user["id"], bot_id=bot["id"], trace_id=identity.trace_id,
            surface=identity.surface.value, trigger=spec.trigger.value, status="queued", prompt=message,
        )
        handle = self.harness.start(
            spec,
            preferences=ModelPreferences(bot=bot["model_ref"], account=user["default_model_ref"]),
            sinks=[self._persist, self._broadcast],
            services={"store": self.store, "market": self.market},
        )
        handle.task.add_done_callback(lambda task: self._on_done(identity.run_id, task))
        return self.store.get_run(user["id"], identity.run_id)

    def _persist(self, event: RunEvent) -> None:
        self.store.add_event(event.run_id, event.seq, event.kind.value, event.ts_ms, event.data)
        if event.kind is EventKind.STATUS_CHANGED:
            self.store.update_run(event.run_id, status=event.data["to"])
        elif event.kind is EventKind.RUN_FINISHED:
            result = event.data["result"]
            self.store.update_run(
                event.run_id, status=result["status"], answer=result["answer"],
                error=result["error"], model_ref=result["model_ref"], usage=result["usage"],
            )

    def _broadcast(self, event: RunEvent) -> None:
        for queue in list(self._subscribers.get(event.run_id, ())):
            queue.put_nowait(event)

    def _on_done(self, run_id: str, task: asyncio.Task) -> None:
        if task.cancelled() or task.exception() is not None:
            self.store.update_run(run_id, status="failed", error="run task crashed")
        for queue in list(self._subscribers.get(run_id, ())):
            queue.put_nowait(None)

    async def stream(self, run_id: str, after_seq: int = 0) -> AsyncIterator[dict[str, Any]]:
        """Replay stored events after ``after_seq``, then follow live until the run ends."""

        queue: asyncio.Queue[RunEvent | None] = asyncio.Queue()
        self._subscribers[run_id].add(queue)
        try:
            last = after_seq
            finished = False
            for row in self.store.events(run_id, after_seq):
                last = row["seq"]
                finished = finished or row["kind"] == EventKind.RUN_FINISHED.value
                yield {"seq": row["seq"], "kind": row["kind"], "ts_ms": row["ts_ms"], "data": row["data"]}
            handle = self.harness.get(run_id)
            if finished or handle is None or (handle.task and handle.task.done() and queue.empty()):
                return
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield {"keepalive": True}
                    continue
                if event is None:
                    return
                if event.seq <= last:
                    continue
                last = event.seq
                yield {"seq": event.seq, "kind": event.kind.value, "ts_ms": event.ts_ms, "data": event.data}
                if event.kind is EventKind.RUN_FINISHED:
                    return
        finally:
            self._subscribers[run_id].discard(queue)
            if not self._subscribers[run_id]:
                self._subscribers.pop(run_id, None)
