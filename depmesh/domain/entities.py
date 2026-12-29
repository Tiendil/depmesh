from __future__ import annotations

from enum import StrEnum
from typing import Annotated, NewType

import pydantic
from llm_tool_cli.core.entities import BaseEntity, Identifier

ArtifactId = NewType("ArtifactId", str)
_FileDigest = NewType("_FileDigest", bytes)
_RelationDescription = NewType("_RelationDescription", str)

FileDigest = Annotated[_FileDigest, pydantic.Field(strict=True, min_length=32, max_length=32)]
RelationDescription = Annotated[
    _RelationDescription,
    pydantic.StringConstraints(strict=True, min_length=1),
]


class FilesetName(Identifier):
    __slots__ = ()
    extra_chars = ".-"


class RelationId(Identifier):
    __slots__ = ()


class RelationDirection(BaseEntity):
    id: RelationId
    description: RelationDescription | None


class FileState(StrEnum):
    present = "present"
    missing = "missing"


class Dependency(BaseEntity):
    relation: RelationId
    artifact: ArtifactId
    state: FileState
