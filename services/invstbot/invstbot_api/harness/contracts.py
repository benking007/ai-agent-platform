"""Validate the single versioned wire artifact without remote schema lookups."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import rfc8785
from jsonschema import Draft202012Validator, FormatChecker

SCHEMA_PATH = Path(__file__).resolve().parents[4] / "contracts/harness/v1/schema.json"
_UTC_MILLIS = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\Z")


class ContractViolation(ValueError):
    code = "SCHEMA_INVALID"

    def __init__(self, name):
        # Invalid values may contain user data or credentials. Do not stringify
        # jsonschema's error (it includes the offending instance).
        super().__init__(f"Invalid internal contract: {name}")


@lru_cache(maxsize=1)
def artifact():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return schema


_FORMATS = FormatChecker()


@_FORMATS.checks("date-time")
def _utc_millis(value):
    if not isinstance(value, str):
        return True
    if not _UTC_MILLIS.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
        return True
    except ValueError:
        return False


@lru_cache(maxsize=128)
def _validator(name):
    schema = artifact()
    if name not in schema["$defs"]:
        raise ValueError("Unknown internal contract")
    # All refs stay within this checked-in artifact; no HTTP resolution.
    return Draft202012Validator({
        "$schema": schema["$schema"], "$id": schema["$id"],
        "$defs": schema["$defs"], "$ref": f"#/$defs/{name}",
    }, format_checker=_FORMATS)


def validate(name, value):
    if not _validator(name).is_valid(value):
        raise ContractViolation(name)
    return value


def canonical_bytes(value):
    return rfc8785.dumps(value)


def digest(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def utc_millis(value):
    from datetime import timezone
    if value.tzinfo is None:
        raise ValueError("timezone-aware UTC instant required")
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
