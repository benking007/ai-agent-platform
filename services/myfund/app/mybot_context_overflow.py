"""Recognize upstream context-window failures without broadening retry policy.

Only the model request boundary should call this classifier. A local cumulative
token/points budget, an output limit, and a transport error cannot be repaired
by compacting the conversation. No response body, URL, or prompt is retained.
"""
from __future__ import annotations

import re

from .llm import LLMError


_CONTEXT_ERROR_CODES = frozenset({
    "context_length_exceeded",
    "context_window_exceeded",
    "max_context_length_exceeded",
    "maximum_context_length_exceeded",
})
_REQUEST_ERROR_STATUSES = frozenset({400, 413, 422})

# A gateway can return misleading text with an otherwise unrelated HTTP status.
# Even with a request-error status, never recover local budget or output errors.
_NON_CONTEXT_ERRORS = re.compile(
    r"\b(?:budget|quota|insufficient[_\s-]*(?:quota|credits?|balance)|"
    r"rate[_\s-]*limit|tokens?\s+per\s+minute|requests?\s+per\s+minute|tpm|rpm)\b"
    r"|_regular_token_budget|_child_token_budget"
    r"|(?:mybot\s*输入预算|累计.{0,12}(?:预算|用量)|预算|余额|点数|金额|配额|限流)"
    r"|(?:max_tokens|max_completion_tokens|max_output_tokens)\s*"
    r"(?:must|should|has\s+to|needs?\s+to|cannot|can\s+not|is\s+required)"
    r"|(?:output|completion|generated)\s+(?:length|tokens?)\b.{0,32}"
    r"(?:exceed|too\s+(?:large|long)|limit)"
    r"|(?:输出|生成|补全).{0,12}(?:长度|token|令牌).{0,20}(?:超出|超过|上限|过长)",
    re.IGNORECASE,
)

_CONTEXT_MESSAGES = (
    # OpenAI-compatible errors, including the standard maximum/requested counts.
    re.compile(
        r"\b(?:maximum|max)\s+context\s+(?:length|window)\b.{0,180}"
        r"(?:exceed|too\s+long|you\s+requested|messages?\s+resulted\s+in)",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\bcontext\s+(?:length|window)\b.{0,50}"
        r"(?:exceed|too\s+long|over\s+(?:the\s+)?(?:maximum|limit))",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:input|prompt|messages?)\b.{0,70}"
        r"(?:exceed|too\s+long|longer\s+than).{0,70}"
        r"\b(?:model(?:'s)?\s+)?(?:maximum\s+)?context\s+(?:window|length)\b",
        re.IGNORECASE,
    ),
    # Anthropic invalid_request_error. Match an actual error clause, not a URL
    # or an incidental mention of this phrase inside an unrelated explanation.
    re.compile(
        r"(?:^|[:;.!]\s*)\s*prompt\s+(?:is\s+)?too\s+long(?:[.\s:]|$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:输入|请求|提示词|对话|消息).{0,50}(?:超过|超出|大于).{0,50}"
        r"(?:模型)?(?:的)?(?:最大)?上下文(?:窗口|长度)?",
    ),
    re.compile(r"上下文(?:窗口|长度).{0,40}(?:超过|超出|超限|过长)"),
)


def classify_context_overflow(exc: BaseException) -> bool:
    """Return true only for a provider request rejected for context size.

    Unknown status is accepted for compatible providers that omit it, but still
    requires an explicit context code or unambiguous provider error message.
    A successful completion's ``finish_reason=length`` is not an exception and
    intentionally has no path into this classifier.
    """
    if not isinstance(exc, LLMError):
        return False
    status = exc.status_code
    if status is not None and (
        type(status) is not int or status not in _REQUEST_ERROR_STATUSES
    ):
        return False
    reason = exc.reason
    if _NON_CONTEXT_ERRORS.search(reason):
        return False
    # Older compatible adapters sometimes use the code as the whole reason.
    if reason.lower() in _CONTEXT_ERROR_CODES:
        return True
    for attribute in ("error_code", "error_type"):
        code = getattr(exc, attribute, None)
        if isinstance(code, str) and code.strip().lower() in _CONTEXT_ERROR_CODES:
            return True
    return any(pattern.search(reason) for pattern in _CONTEXT_MESSAGES)
