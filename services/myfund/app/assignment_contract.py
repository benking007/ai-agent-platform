"""Optional stage metadata carried by orchestration assignments.

The legacy assignment envelope remains dictionary-based.  This module only
validates and projects the v0.4 stage fields so callers can opt in without
adding default keys to existing assignments.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

ASSIGNMENT_STAGE_FIELDS = (
    "stage",
    "depends_on",
    "subject_type",
    "subject_scope",
    "analysis_topk",
    "candidate_snapshot_ref",
    "group_keys",
)

AssignmentStage = Annotated[StrictInt, Field(ge=1, le=2)]
AssignmentSubjectType = Literal["asset", "sector", "portfolio", "market"]
AssignmentSubjectScope = Literal[
    "candidate_ref",
    "universe",
    "watchlist",
    "group",
    "single",
    "topk",
]
PositiveStrictInt = Annotated[StrictInt, Field(ge=1)]


class AssignmentStageContract(BaseModel):
    """Additive stage fields; every field is optional for legacy assignments."""

    model_config = ConfigDict(extra="forbid")

    stage: AssignmentStage | None = None
    depends_on: str | None = Field(default=None, min_length=1, max_length=256)
    subject_type: AssignmentSubjectType | None = None
    subject_scope: AssignmentSubjectScope | None = None
    analysis_topk: PositiveStrictInt | None = None
    candidate_snapshot_ref: str | None = Field(
        default=None, min_length=1, max_length=256
    )
    group_keys: list[str] | None = Field(default=None, max_length=200)

    @field_validator("depends_on", "candidate_snapshot_ref")
    @classmethod
    def normalize_reference(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("assignment 引用不接受空值")
        return normalized

    @field_validator("group_keys")
    @classmethod
    def normalize_group_keys(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        normalized: list[str] = []
        for raw in value:
            item = raw.strip()
            if not item:
                raise ValueError("group_keys 不接受空值")
            if item not in normalized:
                normalized.append(item)
        return normalized


def assignment_stage_value(source: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and return only stage fields explicitly present in ``source``."""

    raw = {key: source[key] for key in ASSIGNMENT_STAGE_FIELDS if key in source}
    if not raw:
        return {}
    return AssignmentStageContract.model_validate(raw).model_dump(
        exclude_unset=True,
        mode="json",
    )


__all__ = [
    "ASSIGNMENT_STAGE_FIELDS",
    "AssignmentStageContract",
    "assignment_stage_value",
]
