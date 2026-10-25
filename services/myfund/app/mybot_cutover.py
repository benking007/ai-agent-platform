# -*- coding: utf-8 -*-
"""P2c 校准切流：embed / 灰区 LLM 可在门控下改 live dest。

开关 ``MYBOT_DECISION_CUTOVER=off|shadow|on``，默认 ``off``。
未设置时 live 仍走 KeywordStub / ``classify_mybot_intent``（以及既有
``MYBOT_DECISION_ROUTING`` 门控），不改东京现网。

``off`` / ``shadow``：live 不跟 embed / LLM；继续写 P2a/P2b 影子审计。
``on`` 级联：
1. 高置信 embed（索引够厚 + 分过阈值 + 无 error）→ live = embed dest
2. 否则灰区 LLM 结构化结果、confidence ≥ 阈值、无 timeout/error → live = LLM dest
3. 否则 fail-closed 回 keyword

超时 / 解析失败 / 薄索引 / 缺 dest **不得**误升 expert。
不改 ``MYBOT_DECISION_ROUTING`` / ``MYBOT_LLM_SHADOW_TIMEOUT_SEC`` 默认。
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Mapping

from .mybot_llm_decision import llm_skip_min_index, llm_skip_min_score

logger = logging.getLogger(__name__)

CutoverMode = str  # off | shadow | on
LIVE_SOURCES = frozenset({"keyword", "embed", "llm"})
_VALID_DEST = frozenset({"local", "expert"})
# 与 ``mybot_decision.HIGH_CONFIDENCE`` 对齐；避免循环 import。
DEFAULT_LLM_MIN_CONF = 0.75


@dataclass(frozen=True)
class CutoverDecision:
    """切流结果：调用方应使用的 dest + 审计字段。"""

    destination: str
    source: str
    reason: str
    fallback: bool = False
    mode: str = "off"
    keyword_destination: str = "local"
    embed_score: float | None = None
    embed_index_size: int | None = None
    embed_error: str | None = None
    llm_confidence: float | None = None
    llm_error: str | None = None
    llm_skipped: bool | None = None
    embed_min_score: float = 0.0
    embed_min_index: int = 0
    llm_min_conf: float = 0.0

    def as_audit(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "live_source": self.source,
            "reason": self.reason,
            "keyword_destination": self.keyword_destination,
            "chosen_destination": self.destination,
            "fallback": self.fallback,
            "embed_score": self.embed_score,
            "embed_index_size": self.embed_index_size,
            "embed_error": self.embed_error,
            "llm_confidence": self.llm_confidence,
            "llm_error": self.llm_error,
            "llm_skipped": self.llm_skipped,
            "thresholds": {
                "embed_min_score": self.embed_min_score,
                "embed_min_index": self.embed_min_index,
                "llm_min_conf": self.llm_min_conf,
            },
        }


def decision_cutover_mode() -> CutoverMode:
    """运行时读 ``MYBOT_DECISION_CUTOVER``。默认 off；未知值当 off。"""
    raw = (os.getenv("MYBOT_DECISION_CUTOVER") or "off").strip().lower()
    if raw in {"off", "shadow", "on"}:
        return raw
    logger.warning("unknown MYBOT_DECISION_CUTOVER=%r; treating as off", raw)
    return "off"


def cutover_llm_min_conf() -> float:
    """LLM 切流最低 confidence。默认复用 P2 on 高置信 0.75。"""
    raw = os.getenv("MYBOT_CUTOVER_LLM_MIN_CONF")
    if raw is None or not str(raw).strip():
        return DEFAULT_LLM_MIN_CONF
    try:
        return min(0.99, max(0.0, float(raw)))
    except (TypeError, ValueError):
        logger.warning("invalid MYBOT_CUTOVER_LLM_MIN_CONF=%r; using default", raw)
        return DEFAULT_LLM_MIN_CONF


def normalize_live_dest(destination: str | None) -> str:
    dest = str(destination or "").strip().lower()
    return dest if dest in _VALID_DEST else "local"


def embed_ready_for_cutover(
    embed: Mapping[str, Any] | None,
    *,
    min_score: float | None = None,
    min_index: int | None = None,
) -> tuple[bool, str]:
    """高置信 embed 可否决定 live。不要求与 keyword dest 一致（否则无法切流）。

    复用 P2b 跳过门槛：默认 score≥0.72 且 index_size≥32。薄索引（东京 ~18）
    即使余弦很高也不得假装高置信。
    """
    score_floor = llm_skip_min_score() if min_score is None else float(min_score)
    index_floor = llm_skip_min_index() if min_index is None else int(min_index)
    if not isinstance(embed, Mapping):
        return False, "embed_missing"
    error = str(embed.get("error") or "").strip()
    if error:
        return False, f"embed_{error}" if not error.startswith("embed_") else error
    dest = str(embed.get("destination") or "").strip()
    if dest not in _VALID_DEST:
        return False, "embed_no_dest"
    try:
        index_size = int(embed.get("index_size") or 0)
    except (TypeError, ValueError):
        index_size = 0
    if index_size < index_floor:
        return False, "embed_thin_index" if index_size > 0 else "embed_empty_index"
    score = _as_float(embed.get("score"))
    if score is None or score < score_floor:
        return False, "embed_low_score"
    return True, "high_confidence_embed"


def llm_ready_for_cutover(
    llm: Mapping[str, Any] | None,
    *,
    min_conf: float | None = None,
) -> tuple[bool, str]:
    """灰区 LLM 可否决定 live。timeout / error / skipped / 低置信一律否。"""
    floor = cutover_llm_min_conf() if min_conf is None else float(min_conf)
    if not isinstance(llm, Mapping):
        return False, "llm_missing"
    if llm.get("skipped"):
        return False, "llm_skipped"
    error = str(llm.get("error") or "").strip()
    if error:
        return False, f"llm_{error}" if not error.startswith("llm_") else error
    dest = str(llm.get("destination") or "").strip()
    if dest not in _VALID_DEST:
        return False, "llm_no_dest"
    confidence = _as_float(llm.get("confidence"))
    if confidence is None or confidence < floor:
        return False, "llm_low_confidence"
    if dest == "expert" and llm.get("needs_expert") is False:
        return False, "llm_expert_inconsistent"
    return True, "llm_confident"


def resolve_cutover(
    *,
    keyword_destination: str,
    current_destination: str | None = None,
    embed: Mapping[str, Any] | None = None,
    llm: Mapping[str, Any] | None = None,
    mode: str | None = None,
    corrected: bool = False,
) -> CutoverDecision:
    """按开关决定 live dest。纠偏 / off / shadow 不跟 embed 或 LLM。"""
    keyword_dest = normalize_live_dest(keyword_destination)
    current_dest = normalize_live_dest(current_destination or keyword_dest)
    resolved_mode = mode if mode in {"off", "shadow", "on"} else decision_cutover_mode()
    min_score = llm_skip_min_score()
    min_index = llm_skip_min_index()
    min_conf = cutover_llm_min_conf()
    embed_score = _as_float(embed.get("score")) if isinstance(embed, Mapping) else None
    embed_index = _as_int(embed.get("index_size")) if isinstance(embed, Mapping) else None
    embed_error = (
        str(embed.get("error") or "").strip() or None
        if isinstance(embed, Mapping)
        else None
    )
    llm_conf = _as_float(llm.get("confidence")) if isinstance(llm, Mapping) else None
    llm_error = (
        str(llm.get("error") or "").strip() or None
        if isinstance(llm, Mapping)
        else None
    )
    llm_skipped = bool(llm.get("skipped")) if isinstance(llm, Mapping) else None

    def _pack(
        destination: str,
        source: str,
        reason: str,
        *,
        fallback: bool,
    ) -> CutoverDecision:
        return CutoverDecision(
            destination=destination,
            source=source,
            reason=reason,
            fallback=fallback,
            mode=resolved_mode,
            keyword_destination=keyword_dest,
            embed_score=embed_score,
            embed_index_size=embed_index,
            embed_error=embed_error,
            llm_confidence=llm_conf,
            llm_error=llm_error,
            llm_skipped=llm_skipped,
            embed_min_score=min_score,
            embed_min_index=min_index,
            llm_min_conf=min_conf,
        )

    if corrected:
        return _pack(current_dest, "keyword", "corrected", fallback=False)
    if resolved_mode != "on":
        reason = "off" if resolved_mode == "off" else "shadow"
        return _pack(current_dest, "keyword", reason, fallback=False)

    ready, reason = embed_ready_for_cutover(
        embed, min_score=min_score, min_index=min_index
    )
    if ready and isinstance(embed, Mapping):
        dest = normalize_live_dest(str(embed.get("destination")))
        return _pack(dest, "embed", reason, fallback=False)

    ready, reason = llm_ready_for_cutover(llm, min_conf=min_conf)
    if ready and isinstance(llm, Mapping):
        dest = normalize_live_dest(str(llm.get("destination")))
        return _pack(dest, "llm", reason, fallback=False)

    return _pack(keyword_dest, "keyword", reason, fallback=True)


def attach_decision_cutover(
    answers: Mapping[str, Any],
    *,
    keyword_destination: str,
    current_destination: str | None = None,
    corrected: bool = False,
) -> tuple[dict[str, Any], CutoverDecision]:
    """把 cutover 审计并进 answers_json。``off`` 不写字段、不改 dest。永不抛。"""
    payload = dict(answers)
    embed = payload.get("embed_shadow")
    llm = payload.get("llm_shadow")
    embed_map = embed if isinstance(embed, Mapping) else None
    llm_map = llm if isinstance(llm, Mapping) else None
    try:
        decision = resolve_cutover(
            keyword_destination=keyword_destination,
            current_destination=current_destination,
            embed=embed_map,
            llm=llm_map,
            corrected=corrected,
        )
    except Exception:  # noqa: BLE001 - 切流失败回 keyword
        logger.exception("decision cutover resolve failed")
        decision = resolve_cutover(
            keyword_destination=keyword_destination,
            current_destination=keyword_destination,
            mode="off",
            corrected=corrected,
        )
        if decision_cutover_mode() == "on":
            decision = CutoverDecision(
                destination=normalize_live_dest(keyword_destination),
                source="keyword",
                reason="unavailable",
                fallback=True,
                mode="on",
                keyword_destination=normalize_live_dest(keyword_destination),
            )
    if decision.mode in {"shadow", "on"}:
        payload["live_source"] = decision.source
        payload["cutover"] = decision.as_audit()
    return payload, decision


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
