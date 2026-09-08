"""Conservative routing-intent classifier used only by the Stage-B shadow path.

The classifier is deliberately pure: database/catalog/watchlist access belongs to
``resolve_routing_entities`` and callers pass the resulting immutable entities to
``classify_routing_decision``.  Nothing in this module selects an executor.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)


def _timeout_from_env() -> int:
    try:
        value = int(os.environ.get("MYFUND_ROUTING_SHADOW_TIMEOUT_MS", "300"))
    except (TypeError, ValueError):
        return 300
    return max(1, min(value, 1000))


# 300ms covers occasional pool construction/reconnect latency; a warm pool is
# normally below 15ms, and the shadow boundary remains capped at 1000ms.
ROUTING_SHADOW_TIMEOUT_MS = _timeout_from_env()
ROUTING_DECISION_SCHEMA_VERSION = 1
_ROUTING_SHADOW_SLOTS = threading.BoundedSemaphore(value=4)

RoutingIntent = Literal[
    "task_creation",
    "asset_analysis",
    "screen",
    "aggregate",
    "portfolio",
]

_SCREEN_EXECUTION_KINDS = frozenset(
    {"screen_only", "screen_then_analyze", "screen_then_aggregate"}
)
_EXECUTION_KIND_INTENTS: dict[str, RoutingIntent] = {
    "screen_only": "screen",
    "screen_then_analyze": "screen",
    "screen_then_aggregate": "screen",
    "market_aggregate": "aggregate",
    "portfolio_diagnosis": "portfolio",
    "single_asset_research": "asset_analysis",
}
_ASSET_ENTITY_TYPES = frozenset(
    {"asset", "security", "stock", "equity", "hk", "us", "fund", "etf"}
)
_EXPLICIT_CODE_RE = re.compile(
    r"(?<![0-9A-Za-z])(?:\d{6}(?:\.(?:SH|SZ|BJ|OF))?|\d{5}\.HK)(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_ANALYSIS_TERMS = (
    "分析",
    "评价",
    "诊断",
    "还能拿",
    "值不值",
    "研究",
    "研判",
    "怎么看",
    "值得买",
)
_SCREEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("scan_full_market", re.compile(r"扫描(?:A股)?全市场", re.IGNORECASE)),
    ("automatic_stock_selection", re.compile(r"自动选股", re.IGNORECASE)),
    (
        "filter_targets",
        re.compile(r"筛选[^。！？\n]{0,32}(?:标的|股票|个股)", re.IGNORECASE),
    ),
)
_PORTFOLIO_TERMS = ("我的持仓", "持仓组合", "自选组合", "投资组合")
_AGGREGATE_TERMS = ("市场概览", "大盘概览", "市场汇总", "全市场表现")
_AUTO_PREFIX_RE = re.compile(r"^\s*@auto(?:\s+|$)", re.IGNORECASE)


class ResolvedRoutingEntityV1(BaseModel):
    """One entity already resolved by catalog/watchlist/request context."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    entity_type: str = Field(min_length=1)
    code: str | None = None
    name: str | None = None
    source: str = Field(min_length=1)
    watchlisted: bool = False


class RoutingDecisionV1(BaseModel):
    """Independent shadow envelope; never merged into adaptive decisions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    intent: RoutingIntent
    primary_reason_code: str = Field(min_length=1)
    evidence_codes: tuple[str, ...] = ()
    resolved_entities: tuple[ResolvedRoutingEntityV1, ...] = ()
    schema_version: Literal[1] = ROUTING_DECISION_SCHEMA_VERSION


def _profile_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        return value.model_dump(exclude_none=True, mode="json")
    if isinstance(value, Mapping):
        mapping = dict(value)
        nested = mapping.get("execution_profile")
        if isinstance(nested, BaseModel):
            return nested.model_dump(exclude_none=True, mode="json")
        if isinstance(nested, Mapping):
            return dict(nested)
        return mapping
    return {}


def execution_kind_intent(value: Any) -> RoutingIntent | None:
    """Map an already-resolved ExecutionProfileV1 kind to the v1 intent set."""

    kind = str(_profile_mapping(value).get("execution_kind") or "").strip()
    return _EXECUTION_KIND_INTENTS.get(kind)


def adaptive_existing_intent(
    decision: Mapping[str, Any], *, task_creation: bool = False
) -> RoutingIntent:
    """Comparable coarse intent for the legacy adaptive research decision."""

    if task_creation:
        return "task_creation"
    if decision.get("asset_research") is True:
        return "asset_analysis"
    return "aggregate"


def _coerce_resolved_entities(
    values: Sequence[ResolvedRoutingEntityV1 | Mapping[str, Any]] | None,
) -> tuple[ResolvedRoutingEntityV1, ...]:
    entities: list[ResolvedRoutingEntityV1] = []
    for value in values or ():
        if isinstance(value, ResolvedRoutingEntityV1):
            entities.append(value)
        elif isinstance(value, Mapping):
            entities.append(ResolvedRoutingEntityV1.model_validate(dict(value)))
        else:
            raise TypeError("routing entities must already be resolved objects")
    deduped: dict[tuple[str, str, str], ResolvedRoutingEntityV1] = {}
    for entity in entities:
        key = (
            entity.entity_type.lower(),
            str(entity.code or "").upper(),
            str(entity.name or ""),
        )
        deduped.setdefault(key, entity)
    return tuple(deduped.values())


def _decision(
    intent: RoutingIntent,
    reason: str,
    evidence: Sequence[str],
    entities: tuple[ResolvedRoutingEntityV1, ...],
) -> RoutingDecisionV1:
    return RoutingDecisionV1(
        intent=intent,
        primary_reason_code=reason,
        evidence_codes=tuple(dict.fromkeys(evidence)),
        resolved_entities=entities,
    )


def classify_routing_decision(
    original_text: str,
    *,
    resolved_entities: Sequence[ResolvedRoutingEntityV1 | Mapping[str, Any]] = (),
    execution_profile: Mapping[str, Any] | BaseModel | None = None,
    task_creation: bool = False,
) -> RoutingDecisionV1:
    """Classify conservatively without I/O or mutation.

    Free text enters ``screen`` only for one of three high-confidence lexical
    shapes and only when neither an analysis verb nor a concrete asset exists.
    An explicit execution profile is authoritative before free-text guards.
    """

    text = str(original_text or "").strip()
    if _AUTO_PREFIX_RE.match(text):
        task_creation = True
        text = _AUTO_PREFIX_RE.sub("", text, count=1).strip()
    entities = _coerce_resolved_entities(resolved_entities)

    if task_creation:
        return _decision(
            "task_creation",
            "task_creation_guard",
            ("guard:task_creation",),
            entities,
        )

    profile = _profile_mapping(execution_profile)
    execution_kind = str(profile.get("execution_kind") or "").strip()
    profile_intent = _EXECUTION_KIND_INTENTS.get(execution_kind)
    if profile_intent is not None:
        evidence = (f"execution_kind:{execution_kind}", "source:execution_profile")
        reason = (
            "execution_profile_screen"
            if execution_kind in _SCREEN_EXECUTION_KINDS
            else f"execution_profile_{profile_intent}"
        )
        return _decision(profile_intent, reason, evidence, entities)

    analysis_hits = tuple(term for term in _ANALYSIS_TERMS if term in text)
    explicit_code = _EXPLICIT_CODE_RE.search(text)
    asset_entities = tuple(
        entity
        for entity in entities
        if entity.entity_type.strip().lower() in _ASSET_ENTITY_TYPES
    )
    if explicit_code is not None or asset_entities or analysis_hits:
        evidence: list[str] = []
        if explicit_code is not None:
            evidence.append("guard:explicit_asset_code")
        if asset_entities:
            evidence.append("guard:resolved_asset_entity")
        evidence.extend(f"guard:analysis_verb:{term}" for term in analysis_hits)
        return _decision(
            "asset_analysis", "explicit_asset_analysis_guard", evidence, entities
        )

    for code, pattern in _SCREEN_PATTERNS:
        if pattern.search(text):
            return _decision(
                "screen",
                "high_confidence_free_text_screen",
                (
                    f"text_screen:{code}",
                    "guard:no_analysis_verb",
                    "guard:no_resolved_asset",
                ),
                entities,
            )

    if any(term in text for term in _PORTFOLIO_TERMS):
        return _decision(
            "portfolio",
            "portfolio_context_keyword",
            ("text:portfolio_context",),
            entities,
        )
    if any(term in text for term in _AGGREGATE_TERMS):
        return _decision(
            "aggregate",
            "market_aggregate_keyword",
            ("text:market_aggregate",),
            entities,
        )
    return _decision(
        "asset_analysis",
        "conservative_asset_analysis_fallback",
        ("fallback:no_high_confidence_screen",),
        entities,
    )


def _flatten_symbols(value: Any) -> list[str]:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("[", "{")):
            try:
                return _flatten_symbols(json.loads(stripped))
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
        return [part for part in re.split(r"[,，\s]+", stripped) if part]
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        items: list[str] = []
        for item in value:
            items.extend(_flatten_symbols(item))
        return items
    if isinstance(value, Mapping):
        items: list[str] = []
        for key in ("symbol", "symbols", "code", "codes", "value"):
            if key in value:
                items.extend(_flatten_symbols(value[key]))
        return items
    return []


def resolve_routing_entities(
    original_text: str,
    *,
    symbols: Any = None,
    user_id: int | None = None,
    context_entities: Sequence[ResolvedRoutingEntityV1 | Mapping[str, Any]] = (),
) -> tuple[ResolvedRoutingEntityV1, ...]:
    """Read-only adapter over existing catalog/watchlist and resolved context.

    ``knowledge._extract_entities`` is reused because it already implements the
    security-catalog/watchlist precedence.  Only security-like hits are exposed;
    no knowledge rows or task rows are written.
    """

    resolved = list(_coerce_resolved_entities(context_entities))
    context_symbols = _flatten_symbols(symbols)
    adapter_text = "\n".join(
        part for part in (str(original_text or ""), *context_symbols) if part
    )
    if adapter_text:
        from .db import get_conn
        from .knowledge import _extract_entities

        with get_conn() as conn:
            hits, _catalog, _watchlist = _extract_entities(
                conn, int(user_id or 0), adapter_text
            )
        for hit in hits.values():
            if str(hit.entity_type or "").lower() not in _ASSET_ENTITY_TYPES:
                continue
            resolved.append(
                ResolvedRoutingEntityV1(
                    entity_type=str(hit.entity_type),
                    code=str(hit.code) if hit.code else None,
                    name=str(hit.name) if hit.name else None,
                    source="watchlist" if hit.watchlist_ids else "security_catalog",
                    watchlisted=bool(hit.watchlist_ids),
                )
            )
    return _coerce_resolved_entities(resolved)


def _json_safe(value: Any) -> Any:
    if isinstance(value, BaseModel):
        value = value.model_dump(exclude_none=True, mode="json")
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def run_isolated_shadow_step(
    stage: str,
    operation: Callable[[], Any],
    *,
    timeout_ms: int | None = None,
    log: logging.Logger | None = None,
) -> Any | None:
    """Run one shadow-only operation behind an exception and wall-time boundary."""

    boundary_ms = ROUTING_SHADOW_TIMEOUT_MS if timeout_ms is None else int(timeout_ms)
    boundary_ms = max(1, min(boundary_ms, 1000))
    target_logger = log or logger
    if not _ROUTING_SHADOW_SLOTS.acquire(blocking=False):
        target_logger.warning("routing shadow skipped stage=%s error=capacity", stage)
        return None
    results: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

    def _worker() -> None:
        try:
            results.put_nowait(("ok", operation()))
        except Exception as exc:  # noqa: BLE001 - shadow must never escape
            results.put_nowait(("error", exc))
        finally:
            _ROUTING_SHADOW_SLOTS.release()

    worker = threading.Thread(
        target=_worker,
        name=f"routing-shadow-{stage}",
        daemon=True,
    )
    try:
        worker.start()
    except Exception as exc:  # noqa: BLE001 - shadow must never escape
        _ROUTING_SHADOW_SLOTS.release()
        target_logger.warning(
            "routing shadow failed stage=%s error=%s",
            stage,
            str(exc)[:300] or exc.__class__.__name__,
        )
        return None
    worker.join(boundary_ms / 1000.0)
    if worker.is_alive():
        target_logger.warning(
            "routing shadow timeout stage=%s timeout_ms=%s", stage, boundary_ms
        )
        return None
    try:
        status, value = results.get_nowait()
    except queue.Empty:
        target_logger.warning("routing shadow failed stage=%s error=no_result", stage)
        return None
    if status == "error":
        target_logger.warning(
            "routing shadow failed stage=%s error=%s",
            stage,
            str(value)[:300] or value.__class__.__name__,
        )
        return None
    return value


def run_routing_shadow(
    original_text: str,
    *,
    existing_decision: Mapping[str, Any],
    existing_intent: RoutingIntent,
    execution_profile: Mapping[str, Any] | BaseModel | None = None,
    task_creation: bool = False,
    entity_adapter: Callable[[], Sequence[ResolvedRoutingEntityV1 | Mapping[str, Any]]]
    | None = None,
    metadata: Mapping[str, Any] | None = None,
    event_sink: Callable[[dict[str, Any]], None] | None = None,
    timeout_ms: int | None = None,
    log: logging.Logger | None = None,
) -> dict[str, Any] | None:
    """Adapt, classify, serialize, compare and emit entirely inside isolation."""

    def _operation() -> dict[str, Any]:
        entities = tuple(entity_adapter() if entity_adapter is not None else ())
        decision = classify_routing_decision(
            original_text,
            resolved_entities=entities,
            execution_profile=execution_profile,
            task_creation=task_creation,
        )
        decision_payload = json.loads(decision.model_dump_json())
        legacy_payload = _json_safe(dict(existing_decision))
        payload = {
            "routing_decision": decision_payload,
            "existing_decision": legacy_payload,
            "existing_intent": existing_intent,
            "intent_differs": decision.intent != existing_intent,
        }
        if metadata:
            payload["metadata"] = _json_safe(dict(metadata))
        serialized = json.loads(json.dumps(payload, ensure_ascii=False))
        if event_sink is not None:
            # Known timeout boundary: this runs in the worker.  If join times out,
            # a later append may miss a caller that already inspected its sink.
            # Shadow events therefore remain best-effort until cancellation exists.
            event_sink(serialized)
        return serialized

    return run_isolated_shadow_step(
        "classify", _operation, timeout_ms=timeout_ms, log=log
    )
