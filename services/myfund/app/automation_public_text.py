"""Reader-facing fragments for deterministic automation fallbacks.

Diagnostics stay in the original JSON. Never interpolate them into prose.
The editable writing policy lives in AGENTS.automation.md.
"""

from __future__ import annotations

import re

from .orchestration_core import sanitize_report_body

INTERNAL_MECHANISM_RE = re.compile(
    r"主代理|子代理|[主子]\s*agent|编排|轮次|第\s*\d+\s*轮|工具|证据核验|"
    r"预算|上下文压缩|受信磁盘|确定性校验|最终化原因|脚本|超时|"
    r"\b(?:tokens?|budget|checkpoint\w*|gaps?|evidence\w*|automation_parent|"
    r"child\w*|blocking|harness|timeout|error|exception|traceback)\b|"
    r"\bHTTP\s*\d{3}\b|\bERR[-_ ]?\d+\b|错误码|"
    r"\b(?:tool|evidence|parent|child|automation|checkpoint|input|output|cached|"
    r"target_gap|gap|scope|subtask|verification|recovery|run|finalization|"
    r"missing|covered|required|resolved|remaining|reason|error|"
    r"read|web|data_index|fin_data)_[a-zA-Z0-9_]+\b|"
    r"\b[A-Z][A-Z0-9]*_\d+\b|"
    r"\b[\w.-]+\.(?:json|jsonl)\b",
    re.IGNORECASE,
)


def business_text(value: object, fallback: str = "") -> str:
    """Keep business clauses; discard diagnostic clauses rather than rename errors."""
    text = str(value if value is not None else "").replace("待核验", "待确认")
    parts = re.split(r"(?<=[。；;\n])", text)
    clean = "".join(part for part in parts if not INTERNAL_MECHANISM_RE.search(part))
    return sanitize_report_body(clean).strip() or fallback
