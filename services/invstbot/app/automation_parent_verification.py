"""Strict, bounded diagnostics for parent supplement fact verification."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .automation_orchestrator_evidence import (
    _evidence_locator_value,
    _freshness_days,
    _parse_as_of,
    _safe_relative,
)


def parse_fact_time(value):
    # Explicit Unix seconds/milliseconds only. Do not reinterpret compact dates
    # or combined timestamps, and never use retrieval time as the quote time.
    text = str(value or "").strip()
    if re.fullmatch(r"[0-9]{10}(?:[0-9]{3})?", text):
        try:
            return datetime.fromtimestamp(
                int(text) / (1000 if len(text) == 13 else 1), timezone.utc
            )
        except (ValueError, OverflowError, OSError):
            return None
    try:
        return _parse_as_of(value)
    except ValueError:
        return None


def locator_value(path, locator):
    """Accept JSON Pointer and simple JSONPath, without search or wildcards."""
    text = locator.strip()
    if not text.startswith("/"):
        text = text.removeprefix("$.")
        text = text.removeprefix("$")
        if not re.fullmatch(r"(?:[\w-]+|\[[0-9]+\])(?:\.[\w-]+|\[[0-9]+\])*", text):
            return False, None
        parts = re.findall(r"[\w-]+", text)
        text = "/" + "/".join(parts)
    return _evidence_locator_value(path, text)


def exact_value_equal(actual, expected):
    """Numeric encoding equivalence only: no rounding, units, or substrings."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, (int, float, str)) and isinstance(
        expected, (int, float, str)
    ):
        try:
            left, right = Decimal(str(actual)), Decimal(str(expected))
        except InvalidOperation:
            return type(actual) is type(expected) and actual == expected
        return left.is_finite() and right.is_finite() and left == right
    return type(actual) is type(expected) and actual == expected


def observed_evidence(root, entries):
    """Register only paths actually read successfully, never model-supplied paths."""
    result = [dict(entry) for entry in entries]
    seen = {entry.get("path") for entry in result}
    for entry in entries:
        reused = str(entry.get("reused_path") or "")
        if entry.get("failed") or entry.get("tool") != "read_run_file" or not reused:
            continue
        path = _safe_relative(root, reused)
        if path is None or not path.is_file():
            continue
        canonical = path.relative_to(root).as_posix()
        if canonical not in seen:
            result.append({**entry, "path": canonical, "reused_from": entry["path"]})
            seen.add(canonical)
    return result


def rejection_detail(fact, index, *, root, evidence, dimensions, config, now):
    """Return all applicable reasons with bounded, JSON-safe audit quantities."""
    detail = {"index": index, "reason_codes": []}

    def note(code, **quantities):
        detail["reason_codes"].append(code)
        for key, value in quantities.items():
            encoded = json.dumps(value, ensure_ascii=False)
            if isinstance(value, str):
                value = value[:240]
            elif len(encoded) > 240:
                value = encoded[:240]
            detail[key] = value

    if not isinstance(fact, Mapping):
        note("missing_required_field", missing_fields="fact must be an object")
    else:
        for key in ("dimension", "evidence_path", "evidence_locator", "as_of"):
            detail[key] = str(fact.get(key) or "")[:240]
        required = (
            "dimension",
            "fact",
            "unit",
            "source",
            "evidence_path",
            "evidence_locator",
            "as_of",
        )
        missing = [key for key in required if not fact.get(key)]
        if "value" not in fact or fact["value"] is None:
            missing.append("value")
        if missing:
            note("missing_required_field", missing_fields=missing)
        if str(fact.get("dimension") or "") not in dimensions:
            note("dimension_not_in_blocking")
        path = _safe_relative(root, str(fact.get("evidence_path") or ""))
        canonical = path.relative_to(root).as_posix() if path is not None else None
        if canonical not in evidence:
            note("evidence_path_not_in_evidence_set", evidence_set_count=len(evidence))
        elif path is None or not path.is_file():
            note("evidence_file_unavailable")
        else:
            found, actual = locator_value(path, str(fact.get("evidence_locator") or ""))
            if not found:
                note("locator_not_found")
            elif not exact_value_equal(actual, fact.get("value")):
                note(
                    "value_mismatch",
                    actual_value=actual,
                    expected_value=fact.get("value"),
                )
        as_of = parse_fact_time(fact.get("as_of"))
        if as_of is None:
            note("as_of_unparsable")
        else:
            age = (now - as_of).total_seconds() / 86400
            freshness = _freshness_days(fact, config)
            freshness = 7 if freshness is None else freshness
            detail.update(age_days=round(age, 6), freshness_days=freshness)
            if age < -1:
                note("as_of_in_future")
            elif age > freshness:
                note("stale_beyond_freshness")
    if not detail["reason_codes"]:
        return None
    detail["reason_code"] = detail["reason_codes"][0]
    return detail


def evidence_path_set(root: Path, entries):
    paths = set()
    for entry in entries:
        if entry.get("failed"):
            continue
        path = _safe_relative(root, str(entry.get("path") or ""))
        if path is not None:
            paths.add(path.relative_to(root).as_posix())
    return paths
