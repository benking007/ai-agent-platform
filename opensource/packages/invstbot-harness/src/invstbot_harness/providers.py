"""Model resolution: explicit ref > bot binding > account default > platform default."""
from __future__ import annotations

from dataclasses import dataclass

from invstbot_contracts import ModelRef, ModelSource


class ProviderUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class ModelPreferences:
    bot: str | None = None
    account: str | None = None


class ProviderResolver:
    def __init__(self, platform_default: str) -> None:
        self.platform_default = ModelRef.parse(platform_default, source=ModelSource.PLATFORM)

    def resolve(
        self,
        explicit: str | None = None,
        preferences: ModelPreferences | None = None,
    ) -> ModelRef:
        prefs = preferences or ModelPreferences()
        for value, source in (
            (explicit, ModelSource.EXPLICIT),
            (prefs.bot, ModelSource.BOT),
            (prefs.account, ModelSource.ACCOUNT),
        ):
            if value:
                return ModelRef.parse(value, source=source)
        return self.platform_default
