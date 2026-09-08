"""Run-scoped GuideBundle snapshot and observation primitives.

C3a is intentionally旁路-only: this module reads and fingerprints the same
runtime-owned guide sources but does not inject content into planners, children,
or executors.  The established ``load_analysis_guide`` flow remains authoritative.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .analysis_guidance import resolve_analysis_guidance
from .asset_registry import get_asset_registry
from .guides_files import (
    GUIDES_DIR,
    guide_report_contract_from_content,
    guide_report_modules_for_request_from_content,
)

logger = logging.getLogger(__name__)

_CONTEXT_CACHE_KEY = "_guide_snapshot_cache"
_CONTEXT_OBSERVATIONS_KEY = "_guide_snapshot_observations"


class GuideSnapshot(BaseModel):
    """Immutable, serializable identity for one run-bound guide source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(min_length=1, max_length=160)
    guide_type: str = Field(min_length=1, max_length=64)
    source_kind: Literal["guide_file", "strategy_revision"]
    revision_id: str = Field(min_length=1, max_length=256)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    built_at: str = Field(min_length=1, max_length=64)


class GuideObservationCounters(BaseModel):
    """Independent C3 metrics; only source reads are active in C3a."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_read_count: int = Field(default=0, ge=0)
    view_build_count: int = Field(default=0, ge=0)
    consumer_injection_count: int = Field(default=0, ge=0)


class _CachedGuideBundle(BaseModel):
    """Context-local payload retained for the later C3b view builder."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    snapshot: GuideSnapshot
    resolution: dict[str, Any]
    contract: dict[str, Any]
    modules: list[dict[str, Any]]
    content: str


class GuideSnapshotCache:
    """Single-flight cache owned by one top-level run context.

    A cache object may safely be exercised with multiple run ids in tests; the
    key includes ``(run_id, guide_type)`` so entries never alias.  Production
    stores the object on the run context, not in module-global state.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._loaded: set[tuple[str, str]] = set()
        self._bundles: dict[tuple[str, str], _CachedGuideBundle | None] = {}
        self._metrics: dict[tuple[str, str], dict[str, int]] = {}

    @staticmethod
    def key(run_id: str, guide_type: str) -> tuple[str, str]:
        return (str(run_id).strip(), str(guide_type).strip().lower())

    def get_or_build(
        self,
        run_id: str,
        guide_type: str,
        builder,
    ) -> _CachedGuideBundle | None:
        key = self.key(run_id, guide_type)
        # The lock covers the source read.  Competing callers for the same key
        # wait for the first build and then reuse it: one actual source read.
        with self._lock:
            if key in self._loaded:
                return self._bundles.get(key)
            counters = self._metrics.setdefault(
                key,
                {
                    "source_read_count": 0,
                    "view_build_count": 0,
                    "consumer_injection_count": 0,
                },
            )
            counters["source_read_count"] += 1
            try:
                bundle = builder()
            except Exception:  # the observation layer must never affect a run
                logger.warning(
                    "guide_snapshot source read failed run_id=%s guide_type=%s",
                    key[0],
                    key[1],
                    exc_info=True,
                )
                bundle = None
            self._bundles[key] = bundle
            self._loaded.add(key)
            return bundle

    def counters(self, run_id: str, guide_type: str) -> GuideObservationCounters:
        with self._lock:
            values = dict(
                self._metrics.get(
                    self.key(run_id, guide_type),
                    {
                        "source_read_count": 0,
                        "view_build_count": 0,
                        "consumer_injection_count": 0,
                    },
                )
            )
        return GuideObservationCounters.model_validate(values)

    def record_view_build(self, run_id: str, guide_type: str) -> None:
        """C3b counter seam; intentionally unused until injection grey release."""

        with self._lock:
            counters = self._metrics.setdefault(
                self.key(run_id, guide_type),
                {
                    "source_read_count": 0,
                    "view_build_count": 0,
                    "consumer_injection_count": 0,
                },
            )
            counters["view_build_count"] += 1

    def record_consumer_injection(self, run_id: str, guide_type: str) -> None:
        """C3b counter seam; intentionally unused until injection grey release."""

        with self._lock:
            counters = self._metrics.setdefault(
                self.key(run_id, guide_type),
                {
                    "source_read_count": 0,
                    "view_build_count": 0,
                    "consumer_injection_count": 0,
                },
            )
            counters["consumer_injection_count"] += 1


def _cache_for_context(context: dict[str, Any] | None) -> GuideSnapshotCache:
    if not isinstance(context, dict):
        return GuideSnapshotCache()
    cached = context.get(_CONTEXT_CACHE_KEY)
    if isinstance(cached, GuideSnapshotCache):
        return cached
    created = GuideSnapshotCache()
    context[_CONTEXT_CACHE_KEY] = created
    return created


def _guide_path(guide_type: str) -> tuple[Path, str]:
    registration = get_asset_registry().guide_registration(guide_type)
    filename = registration.get("file")
    if filename is None:
        raise FileNotFoundError(f"guide type 未配置: {guide_type}")
    base = GUIDES_DIR.resolve()
    path = (GUIDES_DIR / filename).resolve()
    if path.parent != base or path.name != filename:
        raise OSError("分析框架指南路径无效")
    return path, str(filename)


def _read_guide_file(path: Path) -> str:
    """Single patchable source-read seam used by C3a tests and metrics."""

    return path.read_text(encoding="utf-8")


def _strategy_revision_bundle(
    run_id: str,
    guide_type: str,
    resolution: Mapping[str, Any],
) -> _CachedGuideBundle:
    content = json.dumps(
        dict(resolution),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    revision_id = str(
        resolution.get("strategy_revision_id") or "bound_strategy_revision"
    )
    snapshot = GuideSnapshot(
        run_id=run_id,
        guide_type=guide_type,
        source_kind="strategy_revision",
        revision_id=revision_id,
        content_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        built_at=datetime.now(timezone.utc).isoformat(),
    )
    return _CachedGuideBundle(
        snapshot=snapshot,
        resolution=dict(resolution),
        contract={
            "required_dimensions": list(resolution.get("required_dimensions") or []),
            "optional_dimensions": list(resolution.get("optional_dimensions") or []),
        },
        modules=[],
        content=content,
    )


def _guide_file_bundle(
    run_id: str,
    guide_type: str,
    request_text: str,
    resolution: Mapping[str, Any] | None,
) -> _CachedGuideBundle:
    path, filename = _guide_path(guide_type)
    content = _read_guide_file(path)
    contract = guide_report_contract_from_content(guide_type, content)
    modules = guide_report_modules_for_request_from_content(
        guide_type, request_text, content
    )
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    revision_id = f"{filename}:{content_hash[:16]}"
    effective_resolution = dict(resolution or {})
    if not effective_resolution:
        effective_resolution = {
            "status": str(contract.get("status") or "generic_fallback"),
            "source": "guide",
            "reason": str(contract.get("reason") or "guide_unavailable"),
            "asset_types": [guide_type],
            "required_dimensions": [
                str(item.get("label") or item.get("title") or "").strip()
                for item in modules
                if str(item.get("label") or item.get("title") or "").strip()
            ],
            "optional_dimensions": [],
        }
    snapshot = GuideSnapshot(
        run_id=run_id,
        guide_type=guide_type,
        source_kind="guide_file",
        revision_id=revision_id,
        content_hash=content_hash,
        built_at=datetime.now(timezone.utc).isoformat(),
    )
    return _CachedGuideBundle(
        snapshot=snapshot,
        resolution=effective_resolution,
        contract=dict(contract),
        modules=[dict(item) for item in modules],
        content=content,
    )


def build_guide_snapshot(
    run_id: str,
    guide_type: str,
    *,
    request_text: str = "",
    symbols: Sequence[str] | None = None,
    task: Mapping[str, Any] | None = None,
    resolution: Mapping[str, Any] | None = None,
    cache: GuideSnapshotCache | None = None,
    context: dict[str, Any] | None = None,
) -> GuideSnapshot | None:
    """Build one immutable snapshot; failures degrade to ``None``.

    A bound strategy revision uses the existing resolver's higher-priority
    result.  Otherwise a directly requested guide reads its file exactly once.
    """

    normalized_run_id = str(run_id or "").strip()
    normalized_guide_type = str(guide_type or "").strip().lower()
    if not normalized_run_id or not normalized_guide_type:
        return None
    selected_cache = cache or _cache_for_context(context)

    def build() -> _CachedGuideBundle:
        effective_resolution = dict(resolution or {})
        if (
            not effective_resolution
            and isinstance(task, Mapping)
            and task.get("_strategy_revision_bound") is True
        ):
            effective_resolution = resolve_analysis_guidance(
                request_text, symbols, task=task
            )
        if effective_resolution.get("status") == "strategy_revision":
            return _strategy_revision_bundle(
                normalized_run_id, normalized_guide_type, effective_resolution
            )
        return _guide_file_bundle(
            normalized_run_id,
            normalized_guide_type,
            request_text,
            effective_resolution,
        )

    bundle = selected_cache.get_or_build(
        normalized_run_id, normalized_guide_type, build
    )
    return bundle.snapshot if bundle is not None else None


def guide_snapshot_metrics(
    run_id: str,
    guide_type: str,
    *,
    cache: GuideSnapshotCache | None = None,
    context: dict[str, Any] | None = None,
) -> GuideObservationCounters:
    selected_cache = cache or _cache_for_context(context)
    return selected_cache.counters(run_id, guide_type)


def observe_guide_snapshots(
    context: dict[str, Any],
    *,
    run_id: str,
    request_text: str,
    symbols: Sequence[str] | None = None,
    task: Mapping[str, Any] | None = None,
) -> list[GuideSnapshot]:
    """Hook-1: build and log snapshots without changing prompt/injection data."""

    snapshots: list[GuideSnapshot] = []
    cache = _cache_for_context(context)
    resolution: dict[str, Any] | None = None
    guide_types: list[str]
    if isinstance(task, Mapping) and task.get("_strategy_revision_bound") is True:
        try:
            resolution = resolve_analysis_guidance(request_text, symbols, task=task)
        except Exception:
            logger.warning(
                "guide_snapshot strategy resolver failed run_id=%s",
                run_id,
                exc_info=True,
            )
            resolution = None
        guide_types = ["strategy_revision"] if resolution else []
    else:
        guide_types = list(
            get_asset_registry().resolve_types(
                str(request_text or ""),
                tuple(str(item) for item in symbols or ()),
            )
        )
    for guide_type in guide_types:
        snapshot = build_guide_snapshot(
            run_id,
            guide_type,
            request_text=request_text,
            symbols=symbols,
            task=task,
            resolution=resolution,
            cache=cache,
        )
        if snapshot is not None:
            snapshots.append(snapshot)
    observation = {
        "event": "guide_snapshot",
        "run_id": run_id,
        "snapshots": [item.model_dump(mode="json") for item in snapshots],
        "metrics": {
            guide_type: cache.counters(run_id, guide_type).model_dump(mode="json")
            for guide_type in guide_types
        },
    }
    context.setdefault(_CONTEXT_OBSERVATIONS_KEY, []).append(observation)
    logger.info(
        "guide_snapshot %s",
        json.dumps(observation, ensure_ascii=False, sort_keys=True),
    )
    return snapshots


__all__ = [
    "GuideObservationCounters",
    "GuideSnapshot",
    "GuideSnapshotCache",
    "build_guide_snapshot",
    "guide_snapshot_metrics",
    "observe_guide_snapshots",
]
