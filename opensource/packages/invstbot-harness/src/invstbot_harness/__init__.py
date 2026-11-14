"""InvstBot agent harness: lifecycle, cancellation, events, approvals, capacity,
model resolution and the runtime loop, with pluggable strategies and adapters."""
from .adapters import LLMAdapter, LLMError, LLMResponse, ScriptedAdapter
from .cancel import CancelToken, RunCancelled
from .capacity import CapacityExceeded, CapacityGovernor
from .events import EventEmitter, EventSink
from .harness import (
    AdapterFactory,
    ChildRequest,
    ChildRunRefused,
    Harness,
    PolicyError,
    RunHandle,
    RunTimeout,
)
from .lifecycle import InvalidTransition, RunLifecycle
from .loop import LoopOutcome, run_tool_loop
from .providers import ModelPreferences, ProviderResolver, ProviderUnavailable
from .strategies import (
    LightChatStrategy,
    Strategy,
    StrategyRegistry,
    StrategyRuntime,
    UnknownStrategy,
)

__version__ = "0.1.0"

__all__ = [
    "AdapterFactory",
    "CancelToken",
    "CapacityExceeded",
    "CapacityGovernor",
    "ChildRequest",
    "ChildRunRefused",
    "EventEmitter",
    "EventSink",
    "Harness",
    "InvalidTransition",
    "LLMAdapter",
    "LLMError",
    "LLMResponse",
    "LightChatStrategy",
    "LoopOutcome",
    "ModelPreferences",
    "PolicyError",
    "ProviderResolver",
    "ProviderUnavailable",
    "RunCancelled",
    "RunHandle",
    "RunLifecycle",
    "RunTimeout",
    "ScriptedAdapter",
    "Strategy",
    "StrategyRegistry",
    "StrategyRuntime",
    "UnknownStrategy",
    "run_tool_loop",
]
