"""Versioned validation-contract primitives shared by chat and automation.

The module is intentionally dependency-free.  Runtime configuration modules may
import it, while orchestrators consume the resulting immutable snapshots without
creating a configuration/database import cycle.
"""

from __future__ import annotations

import copy
import hashlib
import math
from collections.abc import Mapping, Sequence
from typing import Any

CLAIM_SCHEMA_VERSION = 1
CALCULATION_SCHEMA_VERSION = 1
SUPPORTED_CLAIM_SCHEMA_VERSIONS = frozenset({CLAIM_SCHEMA_VERSION})
SUPPORTED_CALCULATION_SCHEMA_VERSIONS = frozenset({CALCULATION_SCHEMA_VERSION})
CLAIM_KINDS = frozenset({"quantitative_fact", "qualitative_fact", "inference"})
CALCULATION_OPERATIONS = frozenset(
    {
        "add",
        "subtract",
        "multiply",
        "divide",
        "ratio",
        "percent_change",
        "sum",
        "average",
        "custom",
    }
)
GAP_SEVERITIES = frozenset({"blocking", "non_blocking"})
LEGACY_GAP_SEVERITY_ALIASES = {
    "high": "blocking",
    "medium": "non_blocking",
    "low": "non_blocking",
}
ARTIFACT_TYPES = frozenset({"report", "rule_output", "structured", "table"})


def report_output_format(output_contract: Mapping[str, Any] | None) -> str:
    """Normalize supported report formats; malformed/legacy values stay Markdown."""
    value = (
        output_contract.get("format") if isinstance(output_contract, Mapping) else None
    )
    return "html" if isinstance(value, str) and "html" in value.lower() else "markdown"


def report_artifact_relpath(output_contract: Mapping[str, Any] | None) -> str:
    """Return the canonical final report path, preserving the historical default."""
    extension = "html" if report_output_format(output_contract) == "html" else "md"
    return f"final/report.{extension}"


_DEFAULT_VALIDATION_CONTRACT: dict[str, Any] = {
    "schema_version": 1,
    "child_result_limits": {
        "facts": 128,
        "calculations": 64,
        "gaps": 64,
        "errors": 32,
        "target_gap_ids": 16,
        "required_dimensions": 32,
        "summary_chars": 1_000,
    },
    "numeric_tolerances": {
        # Preserve the historical evidence matcher and exact conflict matcher.
        "evidence": {"absolute": 0.0001, "relative": 0.0001},
        "conflict": {"absolute": 0.0, "relative": 0.0},
        # Keys are ``metric`` or ``metric|unit``.  Each value may override the
        # evidence and/or conflict tolerance objects above.
        "by_metric_unit": {},
    },
    "report_quality": {
        "dimension_limit": 32,
        "keyword_coverage_threshold": 0.5,
    },
    "artifact_validation": {
        "report_min_chars_without_heading": 200,
        "analysis_min_chars": 12,
    },
}


def validation_contract_defaults() -> dict[str, Any]:
    """Return a detached copy suitable for a config snapshot."""

    return copy.deepcopy(_DEFAULT_VALIDATION_CONTRACT)


def _number(value: Any, *, path: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{path} 必须是数字")
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{path} 必须是数字") from exc
    if not math.isfinite(parsed) or parsed < minimum or parsed > maximum:
        raise ValueError(f"{path} 必须在 {minimum:g}..{maximum:g} 之间")
    return parsed


def _integer(value: Any, *, path: str, minimum: int, maximum: int) -> int:
    parsed = _number(value, path=path, minimum=minimum, maximum=maximum)
    if not parsed.is_integer():
        raise ValueError(f"{path} 必须是整数")
    return int(parsed)


def _tolerance(
    value: Any,
    *,
    path: str,
    base: Mapping[str, Any],
) -> dict[str, float]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{path} 必须是对象")
    unknown = sorted(set(value) - {"absolute", "relative"})
    if unknown:
        raise ValueError(f"{path} 未知字段: {', '.join(unknown)}")
    return {
        key: _number(
            value.get(key, base[key]),
            path=f"{path}.{key}",
            minimum=0.0,
            maximum=1_000_000_000.0,
        )
        for key in ("absolute", "relative")
    }


def validate_validation_contract(value: Any) -> dict[str, Any]:
    """Merge and validate a partial validation policy against legacy defaults."""

    defaults = validation_contract_defaults()
    if value is None:
        return defaults
    if not isinstance(value, Mapping):
        raise ValueError("validation_contract 必须是对象")
    unknown = sorted(set(value) - set(defaults))
    if unknown:
        raise ValueError("validation_contract 未知字段: " + ", ".join(unknown))
    if "schema_version" in value:
        version = _integer(
            value["schema_version"],
            path="validation_contract.schema_version",
            minimum=1,
            maximum=1,
        )
        defaults["schema_version"] = version

    raw_limits = value.get("child_result_limits")
    if raw_limits is not None:
        if not isinstance(raw_limits, Mapping):
            raise ValueError("validation_contract.child_result_limits 必须是对象")
        limits = defaults["child_result_limits"]
        unknown = sorted(set(raw_limits) - set(limits))
        if unknown:
            raise ValueError(
                "validation_contract.child_result_limits 未知字段: "
                + ", ".join(unknown)
            )
        for name, raw in raw_limits.items():
            limits[name] = _integer(
                raw,
                path=f"validation_contract.child_result_limits.{name}",
                minimum=1,
                maximum=100_000,
            )

    raw_numeric = value.get("numeric_tolerances")
    if raw_numeric is not None:
        if not isinstance(raw_numeric, Mapping):
            raise ValueError("validation_contract.numeric_tolerances 必须是对象")
        numeric = defaults["numeric_tolerances"]
        unknown = sorted(set(raw_numeric) - set(numeric))
        if unknown:
            raise ValueError(
                "validation_contract.numeric_tolerances 未知字段: " + ", ".join(unknown)
            )
        for purpose in ("evidence", "conflict"):
            if purpose in raw_numeric:
                numeric[purpose] = _tolerance(
                    raw_numeric[purpose],
                    path=f"validation_contract.numeric_tolerances.{purpose}",
                    base=numeric[purpose],
                )
        if "by_metric_unit" in raw_numeric:
            raw_table = raw_numeric["by_metric_unit"]
            if not isinstance(raw_table, Mapping):
                raise ValueError(
                    "validation_contract.numeric_tolerances.by_metric_unit 必须是对象"
                )
            if len(raw_table) > 256:
                raise ValueError(
                    "validation_contract.numeric_tolerances.by_metric_unit 最多 256 项"
                )
            table: dict[str, dict[str, dict[str, float]]] = {}
            for raw_key, raw_entry in raw_table.items():
                key = str(raw_key).strip().lower()
                path = "validation_contract.numeric_tolerances.by_metric_unit." + key
                if not key or len(key) > 200:
                    raise ValueError(f"{path} key 必须为 1..200 字符")
                if not isinstance(raw_entry, Mapping):
                    raise ValueError(f"{path} 必须是对象")
                unknown = sorted(set(raw_entry) - {"evidence", "conflict"})
                if unknown:
                    raise ValueError(f"{path} 未知字段: {', '.join(unknown)}")
                if not raw_entry:
                    raise ValueError(f"{path} 至少包含 evidence 或 conflict")
                table[key] = {
                    purpose: _tolerance(
                        raw_entry[purpose],
                        path=f"{path}.{purpose}",
                        base=numeric[purpose],
                    )
                    for purpose in ("evidence", "conflict")
                    if purpose in raw_entry
                }
            numeric["by_metric_unit"] = table

    raw_quality = value.get("report_quality")
    if raw_quality is not None:
        if not isinstance(raw_quality, Mapping):
            raise ValueError("validation_contract.report_quality 必须是对象")
        quality = defaults["report_quality"]
        unknown = sorted(set(raw_quality) - set(quality))
        if unknown:
            raise ValueError(
                "validation_contract.report_quality 未知字段: " + ", ".join(unknown)
            )
        if "dimension_limit" in raw_quality:
            quality["dimension_limit"] = _integer(
                raw_quality["dimension_limit"],
                path="validation_contract.report_quality.dimension_limit",
                minimum=1,
                maximum=4_096,
            )
        if "keyword_coverage_threshold" in raw_quality:
            quality["keyword_coverage_threshold"] = _number(
                raw_quality["keyword_coverage_threshold"],
                path=("validation_contract.report_quality.keyword_coverage_threshold"),
                minimum=0.0,
                maximum=1.0,
            )

    raw_artifact = value.get("artifact_validation")
    if raw_artifact is not None:
        if not isinstance(raw_artifact, Mapping):
            raise ValueError("validation_contract.artifact_validation 必须是对象")
        artifact = defaults["artifact_validation"]
        unknown = sorted(set(raw_artifact) - set(artifact))
        if unknown:
            raise ValueError(
                "validation_contract.artifact_validation 未知字段: "
                + ", ".join(unknown)
            )
        for name, raw in raw_artifact.items():
            artifact[name] = _integer(
                raw,
                path=f"validation_contract.artifact_validation.{name}",
                minimum=1,
                maximum=100_000,
            )
    return defaults


def dimension_id(value: Any) -> str:
    """Return a stable ID for a legacy text-only dimension."""

    label = str(value or "").strip()
    digest = hashlib.sha256(label.encode("utf-8")).hexdigest()[:16]
    return f"dim:{digest}"


def dimension_contracts(
    values: Any,
    *,
    default_tier: str = "core",
    limit: int | None = None,
) -> list[dict[str, str]]:
    """Normalize structured or legacy dimensions without fuzzy matching."""

    if isinstance(values, Mapping):
        source: Sequence[Any] = list(values.values())
    elif isinstance(values, Sequence) and not isinstance(
        values, (str, bytes, bytearray)
    ):
        source = values
    elif values in (None, ""):
        source = []
    else:
        source = [values]
    result: list[dict[str, str]] = []
    for item in source[:limit] if limit is not None else source:
        if isinstance(item, Mapping):
            label = str(
                item.get("question")
                or item.get("dimension")
                or item.get("label")
                or item.get("value")
                or ""
            ).strip()
            identifier = str(item.get("id") or item.get("dimension_id") or "").strip()
            tier = str(item.get("tier") or default_tier).strip().lower()
        else:
            label = str(item or "").strip()
            identifier = ""
            tier = default_tier
        if not label:
            continue
        identifier = identifier[:160] or dimension_id(label)
        if tier not in {"core", "degradable", "optional"}:
            tier = default_tier
        record = {"id": identifier, "question": label[:500], "tier": tier}
        if record not in result and not any(
            existing["id"] == identifier for existing in result
        ):
            result.append(record)
    return result
