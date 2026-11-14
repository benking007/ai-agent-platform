"""Settings from environment variables (``INVSTBOT_*``)."""
from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

DEMO_MODEL = "demo/invest-demo"


def _flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    secret_key: str
    database_url: str = "sqlite:///./invstbot.db"
    # Separate key for provider credentials; derived from secret_key when unset.
    encryption_key: str | None = None
    findata_url: str | None = None
    platform_model: str = DEMO_MODEL
    platform_llm_base_url: str | None = None
    platform_llm_api_key: str | None = field(default=None, repr=False)
    allow_private_provider_urls: bool = False
    allow_registration: bool = True
    token_ttl_sec: int = 7 * 24 * 3600
    cors_origins: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if len(self.secret_key) < 16:
            raise ValueError("INVSTBOT_SECRET_KEY must be at least 16 characters")

    @classmethod
    def from_env(cls) -> Settings:
        secret = os.environ.get("INVSTBOT_SECRET_KEY", "").strip()
        if not secret:
            if not _flag("INVSTBOT_DEV"):
                raise RuntimeError(
                    "INVSTBOT_SECRET_KEY is required (or set INVSTBOT_DEV=1 for a throwaway key)"
                )
            secret = secrets.token_urlsafe(32)
            logger.warning(
                "INVSTBOT_DEV=1: using a random secret; tokens and stored provider keys "
                "will not survive a restart"
            )
        origins = tuple(
            origin.strip()
            for origin in os.environ.get("INVSTBOT_CORS_ORIGINS", "").split(",")
            if origin.strip()
        )
        return cls(
            secret_key=secret,
            database_url=os.environ.get("INVSTBOT_DATABASE_URL", "sqlite:///./invstbot.db"),
            encryption_key=os.environ.get("INVSTBOT_ENCRYPTION_KEY") or None,
            findata_url=os.environ.get("INVSTBOT_FINDATA_URL") or None,
            platform_model=os.environ.get("INVSTBOT_PLATFORM_MODEL") or DEMO_MODEL,
            platform_llm_base_url=os.environ.get("INVSTBOT_PLATFORM_LLM_BASE_URL") or None,
            platform_llm_api_key=os.environ.get("INVSTBOT_PLATFORM_LLM_API_KEY") or None,
            allow_private_provider_urls=_flag("INVSTBOT_ALLOW_PRIVATE_PROVIDER_URLS"),
            allow_registration=_flag("INVSTBOT_ALLOW_REGISTRATION", True),
            token_ttl_sec=int(os.environ.get("INVSTBOT_TOKEN_TTL_SEC") or 7 * 24 * 3600),
            cors_origins=origins,
        )
