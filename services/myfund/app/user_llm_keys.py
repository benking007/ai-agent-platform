"""BYOK model keys: ``byok:<user_id>:<model_id>:<sig>``.

The key travels through run contexts, billing rows and runtime model lookups
that do not know the requesting user, so it carries a server-side HMAC.
A forged or edited key cannot select another user's provider credentials.
"""
from __future__ import annotations

import hashlib
import hmac

from . import config

BYOK_KEY_PREFIX = "byok:"
_SIG_LEN = 16


def _secret() -> bytes:
    raw = (config.APP_SECRET or config.JWT_SECRET or "").encode("utf-8")
    if raw:
        return raw
    if config.ALLOW_DEV_SECRET:
        return b"invstbot-dev-byok-key"
    raise RuntimeError("APP_SECRET/JWT_SECRET 未配置，无法签发 BYOK 模型 key")


def _sig(user_id: int, model_id: int) -> str:
    msg = f"byok:v1:{int(user_id)}:{int(model_id)}".encode("ascii")
    return hmac.new(_secret(), msg, hashlib.sha256).hexdigest()[:_SIG_LEN]


def make_byok_key(user_id: int, model_id: int) -> str:
    return f"{BYOK_KEY_PREFIX}{int(user_id)}:{int(model_id)}:{_sig(user_id, model_id)}"


def is_byok_model_key(key: object) -> bool:
    return isinstance(key, str) and key.strip().lower().startswith(BYOK_KEY_PREFIX)


def parse_byok_key(key: object) -> tuple[int, int] | None:
    """Return ``(user_id, model_id)`` for a correctly signed key, else ``None``."""
    if not is_byok_model_key(key):
        return None
    parts = str(key).strip()[len(BYOK_KEY_PREFIX):].split(":")
    if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    user_id, model_id = int(parts[0]), int(parts[1])
    if user_id <= 0 or model_id <= 0:
        return None
    try:
        expected = _sig(user_id, model_id)
    except RuntimeError:
        return None
    if not hmac.compare_digest(expected, parts[2]):
        return None
    return user_id, model_id
