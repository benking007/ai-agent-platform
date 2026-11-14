"""Model provider references and their public (key-free) representation."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ._serde import Serializable


class ModelSource(str, Enum):
    """Where a resolved model came from, highest precedence first."""

    EXPLICIT = "explicit"
    BOT = "bot"
    ACCOUNT = "account"
    PLATFORM = "platform"


RESOLUTION_ORDER = (
    ModelSource.EXPLICIT,
    ModelSource.BOT,
    ModelSource.ACCOUNT,
    ModelSource.PLATFORM,
)


class ProviderKind(str, Enum):
    OPENAI_COMPATIBLE = "openai_compatible"
    SCRIPTED = "scripted"


@dataclass(frozen=True)
class ModelRef(Serializable):
    """``<provider_id>/<model>``; the provider owns credentials, never the ref."""

    provider_id: str
    model: str
    source: ModelSource = ModelSource.EXPLICIT

    @classmethod
    def parse(cls, value: str, *, source: ModelSource = ModelSource.EXPLICIT) -> ModelRef:
        provider_id, sep, model = str(value or "").strip().partition("/")
        if not sep or not provider_id or not model:
            raise ValueError(f"model ref must be '<provider>/<model>': {value!r}")
        return cls(provider_id=provider_id, model=model, source=source)

    def __str__(self) -> str:
        return f"{self.provider_id}/{self.model}"


@dataclass(frozen=True)
class ProviderPublic(Serializable):
    """What an API may return about a provider. Never carries the key itself."""

    id: str
    name: str
    kind: ProviderKind
    base_url: str | None = None
    models: tuple[str, ...] = ()
    has_key: bool = False
    key_hint: str | None = None


def key_hint(secret: str | None) -> str | None:
    """Last four characters only, and only for keys long enough to hide."""

    text = str(secret or "")
    if len(text) < 12:
        return None
    return f"…{text[-4:]}"
