"""Evidence provenance, freshness, and numeric comparison helpers."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .automation_policy import AUTOMATION_FRESHNESS_DAYS
from .validation_contracts import (
    validate_validation_contract,
    validation_contract_defaults,
)


def _deep_merge_mapping(
    base: Mapping[str, Any], override: Mapping[str, Any]
) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = _deep_merge_mapping(merged[key], value)
        else:
            merged[key] = value
    return merged


def _validation_policy(task_policy: Mapping[str, Any] | None) -> dict[str, Any]:
    """Resolve the versioned gate policy while retaining legacy call support."""

    policy = dict(task_policy) if isinstance(task_policy, Mapping) else {}
    configured = policy.get("validation_contract")
    if not isinstance(configured, Mapping):
        configured = policy.get("_validation_contract")
    merged = _deep_merge_mapping(
        validation_contract_defaults(),
        configured if isinstance(configured, Mapping) else {},
    )
    for key in ("child_result_limits", "numeric_tolerances"):
        if isinstance(policy.get(key), Mapping):
            merged[key] = _deep_merge_mapping(merged[key], policy[key])
    return validate_validation_contract(merged)


def _numeric_tolerance(
    policy: Mapping[str, Any],
    *,
    purpose: str,
    metric: Any = "",
    unit: Any = "",
) -> tuple[Decimal, Decimal]:
    numeric = policy.get("numeric_tolerances")
    numeric = numeric if isinstance(numeric, Mapping) else {}
    selected = numeric.get(purpose)
    selected = selected if isinstance(selected, Mapping) else {}
    table = numeric.get("by_metric_unit")
    table = table if isinstance(table, Mapping) else {}
    metric_key = str(metric or "").strip().lower()
    unit_key = str(unit or "").strip().lower()
    for key in (f"{metric_key}|{unit_key}", metric_key):
        entry = table.get(key)
        override = entry.get(purpose) if isinstance(entry, Mapping) else None
        if isinstance(override, Mapping):
            selected = override
            break
    try:
        absolute = Decimal(str(selected.get("absolute", 0)))
        relative = Decimal(str(selected.get("relative", 0)))
    except (InvalidOperation, TypeError, ValueError):
        absolute = Decimal(0)
        relative = Decimal(0)
    return max(Decimal(0), absolute), max(Decimal(0), relative)


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


def _safe_relative(root: Path, value: str) -> Path | None:
    try:
        candidate = (root / str(value)).resolve()
        candidate.relative_to(root)
    except (OSError, ValueError):
        return None
    return candidate


def _parse_as_of(value: Any) -> datetime | None:
    from .market_time import BEIJING_TZ, is_date_only, parse_market_ts

    text = str(value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{4}-Q[1-4]", text):
        year = int(text[:4])
        month = int(text[-1]) * 3
        return datetime(year, month, 28, tzinfo=timezone.utc)
    if re.fullmatch(r"\d{4}-\d{2}", text):
        text += "-01"
    if not is_date_only(text):
        parsed_ts = parse_market_ts(text, naive_tz=BEIJING_TZ)
        if parsed_ts is not None:
            return parsed_ts
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _freshness_days(
    fact: Mapping[str, Any], task_policy: Mapping[str, Any]
) -> float | None:
    per_metric = task_policy.get("freshness_by_metric")
    metric = str(fact.get("metric") or "")
    if isinstance(per_metric, Mapping) and metric in per_metric:
        try:
            return float(per_metric[metric])
        except (TypeError, ValueError):
            return None
    if "freshness_days" in task_policy:
        try:
            return float(task_policy["freshness_days"])
        except (TypeError, ValueError):
            return None
    source = str(fact.get("source_type") or "").lower()
    metric_lower = metric.lower()
    for key, days in AUTOMATION_FRESHNESS_DAYS.items():
        if key in source or key in metric_lower:
            return float(days)
    return None


def _registered_evidence_paths(child_root: Path) -> set[str]:
    manifest = _read_json(child_root / "manifest.json", {})
    files = manifest.get("files") if isinstance(manifest, dict) else {}
    result: set[str] = set()
    if isinstance(files, dict):
        for bucket in ("inputs", "derived"):
            for entry in files.get(bucket) or []:
                if isinstance(entry, Mapping) and entry.get("path"):
                    result.add(str(entry["path"]))
    return result


def _child_evidence_sources(
    child_root: Path | None, facts: Sequence[Mapping[str, Any]]
) -> list[str]:
    """Collect trusted source markers from registered child evidence."""
    sources: list[str] = []
    for fact in facts:
        sources.extend(
            [str(fact.get("source_type") or ""), str(fact.get("evidence_path") or "")]
        )
    if child_root is None:
        return sources
    manifest = _read_json(child_root / "manifest.json", {})
    files = manifest.get("files") if isinstance(manifest, Mapping) else {}
    entries = files.get("derived") if isinstance(files, Mapping) else []
    for entry in entries or []:
        if not isinstance(entry, Mapping):
            continue
        path = str(entry.get("path") or "")
        candidate = _safe_relative(child_root, path)
        if not path or candidate is None or not candidate.is_file():
            continue
        sources.extend(
            [
                path,
                str(entry.get("tool") or ""),
                str(entry.get("source") or ""),
            ]
        )
        # news may transparently fall back to web_search; preserve that marker
        # even though the persisted filename still names the outer news tool.
        if str(entry.get("tool") or "") == "news":
            try:
                sources.append(
                    candidate.read_text(encoding="utf-8", errors="replace")[:8192]
                )
            except OSError:
                pass
    return sources


def _lookup_locator(data: Any, locator: str) -> Any:
    text = str(locator or "").strip()
    if not text:
        raise KeyError("empty locator")
    current = data
    if text.startswith("/"):
        parts = [
            part.replace("~1", "/").replace("~0", "~") for part in text.split("/")[1:]
        ]
    else:
        parts = [part.strip() for part in re.split(r"[./]", text) if part.strip()]
    for part in parts:
        current = current[int(part)] if isinstance(current, list) else current[part]
    return current


def _numbers_close(
    left: Any,
    right: Any,
    *,
    policy: Mapping[str, Any] | None = None,
    purpose: str = "evidence",
    metric: Any = "",
    unit: Any = "",
) -> bool:
    try:
        actual = Decimal(str(left))
        expected = Decimal(str(right))
    except (InvalidOperation, ValueError, TypeError):
        return False
    if actual == expected:
        return True
    delta = abs(actual - expected)
    scale = max(abs(actual), abs(expected), Decimal(1))
    active_policy = (
        policy if isinstance(policy, Mapping) else validation_contract_defaults()
    )
    absolute, relative = _numeric_tolerance(
        active_policy,
        purpose=purpose,
        metric=metric,
        unit=unit,
    )
    return delta <= max(absolute, scale * relative)


def _value_in_data(
    node: Any,
    value: float,
    *,
    policy: Mapping[str, Any],
    metric: Any,
    unit: Any,
) -> bool:
    if _numbers_close(node, value, policy=policy, metric=metric, unit=unit):
        return True
    if isinstance(node, Mapping):
        return any(
            _value_in_data(item, value, policy=policy, metric=metric, unit=unit)
            for item in node.values()
        )
    if isinstance(node, list):
        return any(
            _value_in_data(item, value, policy=policy, metric=metric, unit=unit)
            for item in node
        )
    return False


def _evidence_contains_value(
    path: Path,
    locator: str,
    value: float,
    *,
    policy: Mapping[str, Any],
    metric: Any,
    unit: Any,
) -> bool:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if path.suffix.lower() == ".json":
        try:
            data = json.loads(raw)
            current = _lookup_locator(data, locator) if locator else data
            if _value_in_data(
                current,
                value,
                policy=policy,
                metric=metric,
                unit=unit,
            ):
                return True
        except (KeyError, IndexError, ValueError, TypeError, InvalidOperation):
            pass
    return str(value) in raw


def _evidence_locator_value(path: Path, locator: str) -> tuple[bool, Any]:
    """Resolve claim evidence without treating confidence as a substitute."""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False, None
    if path.suffix.lower() != ".json":
        return (bool(locator) and locator in raw), raw
    try:
        return True, _lookup_locator(json.loads(raw), locator)
    except (KeyError, IndexError, ValueError, TypeError):
        return False, None


def _gap_id(round_no: int, dimension: str) -> str:
    digest = hashlib.sha256(f"{round_no}:{dimension}".encode()).hexdigest()[:12]
    return f"gap:{digest}"


def _ledger_requests(ledger: Any) -> dict[str, Any]:
    if isinstance(ledger, Mapping):
        requests = ledger.get("requests")
        return dict(requests) if isinstance(requests, Mapping) else {}
    if isinstance(ledger, (str, Path)):
        payload = _read_json(Path(ledger), {})
        return _ledger_requests(payload)
    return {}
