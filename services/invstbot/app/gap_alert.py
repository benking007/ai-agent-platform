"""同一缺口告警在短窗口内只发一次。

进程内记忆，重启后清空。不改 run 的 partial 状态，只去掉重复的通知正文和重复投递。
"""

from __future__ import annotations

import logging
import re
import threading
import time
from difflib import SequenceMatcher
from typing import Any, Iterable, Mapping

logger = logging.getLogger(__name__)

GAP_ALERT_WINDOW_SECONDS = 30 * 60
_NEAR_DUP_RATIO = 0.92
_LOCK = threading.Lock()
_SENT: dict[str, float] = {}

_ROUND_RE = re.compile(r"第\s*\d+\s*轮")
_TS_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?"
    r"|\d{4}-\d{2}-\d{2}"
    r"|\d{2}:\d{2}(?::\d{2})?"
)
_PUNCT_RE = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)


def clear_gap_alert_dedupe() -> None:
    with _LOCK:
        _SENT.clear()


def fingerprint_gap_text(text: str) -> str:
    raw = _ROUND_RE.sub("第N轮", str(text or ""))
    raw = _TS_RE.sub(" ", raw)
    raw = raw.casefold()
    raw = _PUNCT_RE.sub(" ", raw)
    return " ".join(raw.split())


def _same_fingerprint(left: str, right: str) -> bool:
    if left == right:
        return True
    if len(left) < 8 or len(right) < 8:
        return False
    return SequenceMatcher(None, left, right).ratio() >= _NEAR_DUP_RATIO


def dedupe_gap_texts(items: Iterable[object]) -> list[str]:
    kept: list[str] = []
    fingerprints: list[str] = []
    for item in items:
        text = str(item or "").strip()
        if not text:
            continue
        fingerprint = fingerprint_gap_text(text)
        if any(_same_fingerprint(fingerprint, prev) for prev in fingerprints):
            continue
        kept.append(text)
        fingerprints.append(fingerprint)
    return kept


def gap_mapping_fingerprint(item: Mapping[str, Any]) -> str:
    parts = [
        str(item.get("code") or ""),
        str(item.get("dimension") or ""),
        str(
            item.get("description")
            or item.get("reason")
            or item.get("message")
            or ""
        ),
        str(item.get("subagent") or ""),
    ]
    return fingerprint_gap_text(" ".join(parts))


def dedupe_gap_mappings(items: Iterable[Any]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    fingerprints: list[str] = []
    for raw in items:
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        fingerprint = gap_mapping_fingerprint(item)
        if any(_same_fingerprint(fingerprint, prev) for prev in fingerprints):
            continue
        kept.append(item)
        fingerprints.append(fingerprint)
    return kept


def _prune(now: float) -> None:
    stale = [
        key
        for key, sent_at in _SENT.items()
        if now - sent_at >= GAP_ALERT_WINDOW_SECONDS
    ]
    for key in stale:
        _SENT.pop(key, None)


def claim_gap_alert(scope: str, text: str, *, now: float | None = None) -> bool:
    """窗口内第一次返回 True。相同或近义指纹返回 False，调用方应跳过再发。"""
    fingerprint = fingerprint_gap_text(text)
    if not fingerprint:
        return True
    stamp = time.monotonic() if now is None else float(now)
    key = f"{scope}\n{fingerprint}"
    prefix = f"{scope}\n"
    with _LOCK:
        _prune(stamp)
        previous = _SENT.get(key)
        if previous is not None and stamp - previous < GAP_ALERT_WINDOW_SECONDS:
            return False
        for existing, sent_at in _SENT.items():
            if not existing.startswith(prefix):
                continue
            if stamp - sent_at >= GAP_ALERT_WINDOW_SECONDS:
                continue
            if _same_fingerprint(fingerprint, existing[len(prefix) :]):
                return False
        _SENT[key] = stamp
        return True


def filter_repeated_gap_texts(scope: str, items: Iterable[object]) -> list[str]:
    """列表内去重；整段指纹在窗口内已经发过则返回空列表。"""
    cleaned = dedupe_gap_texts(items)
    if not cleaned:
        return []
    if not claim_gap_alert(scope, "；".join(cleaned)):
        logger.info("partial gap alert deduped scope=%s", scope)
        return []
    return cleaned
