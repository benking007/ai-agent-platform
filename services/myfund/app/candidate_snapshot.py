"""Frozen CandidateSnapshot schema and pure JSON codecs for staged screening."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    field_validator,
    model_validator,
)

CandidateSnapshotKind = Literal[
    "screen_only",
    "screen_then_analyze",
    "screen_then_aggregate",
]
NonNegativeStrictInt = Annotated[StrictInt, Field(ge=0)]
SnapshotSchemaVersion = Annotated[StrictInt, Field(ge=1, le=1)]
SnapshotStage = Annotated[StrictInt, Field(ge=1, le=1)]
FiniteStrictFloat = Annotated[StrictFloat, Field(allow_inf_nan=False)]
SNAPSHOT_RELATIVE_PATH = Path("derived/orchestration/candidate_snapshot.json")


class CandidateSnapshotCandidate(BaseModel):
    """One immutable candidate and its stage-one evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    subject_key: str = Field(min_length=1, max_length=256)
    subject_type: str = Field(min_length=1, max_length=32)
    name: str | None = Field(default=None, max_length=256)
    score: FiniteStrictFloat
    evidence: dict[str, Any]

    @field_validator("subject_key", "subject_type")
    @classmethod
    def normalize_required_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("candidate 标识不接受空值")
        return normalized

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


class CandidateSnapshotCoverage(BaseModel):
    """Coverage receipt frozen with the candidate set."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    data_as_of: str | None = None
    scanned: NonNegativeStrictInt
    matched: NonNegativeStrictInt
    truncated: StrictBool
    truncated_count: NonNegativeStrictInt
    per_predicate: list[dict[str, Any]]


class CandidateSnapshot(BaseModel):
    """Version-one stage-one result with C2-aligned coverage semantics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: SnapshotSchemaVersion = 1
    snapshot_id: str = Field(min_length=1, max_length=256)
    run_id: str = Field(min_length=1, max_length=256)
    stage: SnapshotStage = 1
    kind: CandidateSnapshotKind
    as_of: str
    universe: dict[str, Any]
    conditions_ast: list[Any] | dict[str, Any]
    candidates: list[CandidateSnapshotCandidate]
    coverage: CandidateSnapshotCoverage
    created_at: str
    empty_reason: str | None = Field(default=None, max_length=1000)

    @field_validator("snapshot_id", "run_id")
    @classmethod
    def normalize_required_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("CandidateSnapshot 标识不接受空值")
        return normalized

    @field_validator("empty_reason")
    @classmethod
    def normalize_empty_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @field_validator("as_of")
    @classmethod
    def validate_as_of(cls, value: str) -> str:
        text = value.strip()
        try:
            parsed = date.fromisoformat(text)
        except (TypeError, ValueError) as exc:
            raise ValueError("as_of 必须是 ISO 日期 YYYY-MM-DD") from exc
        if parsed.isoformat() != text:
            raise ValueError("as_of 必须是 ISO 日期 YYYY-MM-DD")
        return text

    @field_validator("created_at")
    @classmethod
    def validate_created_at(cls, value: str) -> str:
        text = value.strip()
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            datetime.fromisoformat(normalized)
        except (TypeError, ValueError) as exc:
            raise ValueError("created_at 必须是 ISO 日期时间") from exc
        if "T" not in text:
            raise ValueError("created_at 必须是 ISO 日期时间")
        return text

    @model_validator(mode="after")
    def require_empty_reason_for_empty_candidates(self):
        if not self.candidates and not self.empty_reason:
            raise ValueError("空 candidates 必须提供 empty_reason")
        return self


def validate_candidate_snapshot(
    value: CandidateSnapshot | Mapping[str, Any],
) -> CandidateSnapshot:
    """Validate an in-memory snapshot without writing or executing anything."""

    if isinstance(value, CandidateSnapshot):
        return value
    return CandidateSnapshot.model_validate(value)


def serialize_candidate_snapshot(
    value: CandidateSnapshot | Mapping[str, Any],
) -> str:
    """Return canonical UTF-8 JSON text suitable for a future run artifact."""

    snapshot = validate_candidate_snapshot(value)
    return json.dumps(
        snapshot.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def deserialize_candidate_snapshot(value: str | bytes | bytearray) -> CandidateSnapshot:
    """Parse and validate CandidateSnapshot JSON from a future run artifact."""

    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8")
    try:
        payload = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("CandidateSnapshot 必须是有效 JSON") from exc
    if not isinstance(payload, Mapping):
        # Keep one public codec error family for callers and tolerant readers.
        raise ValueError("CandidateSnapshot JSON 顶层必须是对象")  # noqa: TRY004
    return CandidateSnapshot.model_validate(payload)


def snapshot_path(run_dir: str | Path) -> Path:
    """Return the shared snapshot path below an automation or chat run root."""

    return Path(run_dir).expanduser().resolve() / SNAPSHOT_RELATIVE_PATH


def write_snapshot(
    snapshot: CandidateSnapshot | Mapping[str, Any], run_dir: str | Path
) -> Path:
    """Atomically persist one validated snapshot below ``run_dir``."""

    target = snapshot_path(run_dir)
    payload = serialize_candidate_snapshot(snapshot)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return target


def read_snapshot(run_dir: str | Path) -> CandidateSnapshot | None:
    """Read a validated snapshot; missing or damaged artifacts are unavailable."""

    try:
        payload = snapshot_path(run_dir).read_bytes()
        return deserialize_candidate_snapshot(payload)
    except (OSError, TypeError, UnicodeError, ValueError):
        return None


__all__ = [
    "SNAPSHOT_RELATIVE_PATH",
    "CandidateSnapshot",
    "CandidateSnapshotCandidate",
    "CandidateSnapshotCoverage",
    "deserialize_candidate_snapshot",
    "read_snapshot",
    "serialize_candidate_snapshot",
    "snapshot_path",
    "validate_candidate_snapshot",
    "write_snapshot",
]
