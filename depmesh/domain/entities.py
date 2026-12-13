from __future__ import annotations

from enum import StrEnum
from typing import Annotated, NewType

import pydantic
from llm_tool_cli.core.entities import BaseEntity

ArtifactId = NewType("ArtifactId", str)
_RelationId = NewType("_RelationId", str)
_RelationDescription = NewType("_RelationDescription", str)

RelationId = Annotated[
    _RelationId,
    pydantic.StringConstraints(strict=True, pattern=r"^[a-z0-9_]+$"),
]
RelationDescription = Annotated[
    _RelationDescription,
    pydantic.StringConstraints(strict=True, min_length=1),
]


class Relation(BaseEntity):
    id: RelationId
    description: RelationDescription | None = None


class RelationPair(BaseEntity):
    """One relation with independently named canonical and reverse directions."""

    id: RelationId
    reverse_id: RelationId
    description: RelationDescription | None = None
    reverse_description: RelationDescription | None = None

    @pydantic.model_validator(mode="after")
    def validate_distinct_ids(self) -> RelationPair:
        if self.id == self.reverse_id:
            raise ValueError("canonical and reverse relation ids must differ")
        return self


class FileState(StrEnum):
    present = "present"
    missing = "missing"


class Dependency(BaseEntity):
    relation: RelationId
    dependency: ArtifactId
    state: FileState
