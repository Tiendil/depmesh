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


class RelationDirection(BaseEntity):
    id: RelationId
    description: RelationDescription | None = None


class FileState(StrEnum):
    present = "present"
    missing = "missing"


class Dependency(BaseEntity):
    relation: RelationId
    artifact: ArtifactId
    state: FileState
