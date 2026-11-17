"""Pure MyBot model budgets, independent of MyFund defaults and live settings."""
from __future__ import annotations

DEFAULT_OUTPUT_TOKENS = 65_536
DEEP_OUTPUT_TOKENS = 131_072
DEFAULT_INPUT_TOKENS = 131_072
DEEP_INPUT_TOKENS = 262_144


def output_tokens_for_effort(level: str | None) -> int:
    """Use the larger allowance only for an explicitly selected max effort."""
    return DEEP_OUTPUT_TOKENS if str(level or "").strip().lower() == "max" else DEFAULT_OUTPUT_TOKENS


def input_tokens_for_effort(level: str | None) -> int:
    """Return the MyBot input allowance; this is separate from output tokens."""
    return DEEP_INPUT_TOKENS if str(level or "").strip().lower() == "max" else DEFAULT_INPUT_TOKENS
