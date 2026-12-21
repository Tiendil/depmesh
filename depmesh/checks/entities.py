from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, NewType

import pydantic
from llm_tool_cli.core.entities import BaseEntity

from depmesh.domain import Identifier
from depmesh.domain.entities import RelationId

_CheckDescription = NewType("_CheckDescription", str)
_CheckStatus = NewType("_CheckStatus", str)

CheckDescription = Annotated[_CheckDescription, pydantic.StringConstraints(strict=True, min_length=1)]
CheckStatus = Annotated[_CheckStatus, pydantic.StringConstraints(strict=True, min_length=1)]

PENDING = CheckStatus("pending")


class FileSelectorName(Identifier):
    __slots__ = ()
    label = "file selector name"


def _validate_declared_file_selector_name(name: FileSelectorName) -> FileSelectorName:
    if name == "all":
        raise ValueError("`all` is reserved for the built-in file selection")
    return name


def _validate_file_selector_command(value: object) -> object:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("a file selector command must be a nonempty array of strings")
    if value[0] == "":
        raise ValueError("a file selector command must start with a nonempty executable name or path")
    return value


DeclaredFileSelectorName = Annotated[FileSelectorName, pydantic.AfterValidator(_validate_declared_file_selector_name)]
FileSelectorDefinition = Annotated[
    tuple[pydantic.StrictStr, ...],
    pydantic.BeforeValidator(_validate_file_selector_command),
]
FileSelectorDefinitions = Mapping[DeclaredFileSelectorName, FileSelectorDefinition]


class CheckName(Identifier):
    __slots__ = ()
    label = "check name"


class CheckDefinition(BaseEntity):
    """An assessment of one relation in the declared direction."""

    relation: RelationId
    description: CheckDescription | None = None
    statuses: tuple[CheckStatus, ...] = (CheckStatus("passed"), CheckStatus("failed"), PENDING)
    prerequisites: tuple[CheckName, ...] = ()

    @pydantic.field_validator("statuses", "prerequisites", mode="before")
    @classmethod
    def validate_array(cls, value: object, info: pydantic.ValidationInfo) -> object:
        if not isinstance(value, (list, tuple)):
            raise ValueError(f"check {info.field_name} must be an array of strings")
        return value

    @pydantic.field_validator("statuses", "prerequisites")
    @classmethod
    def validate_unique[T: str](cls, values: tuple[T, ...], info: pydantic.ValidationInfo) -> tuple[T, ...]:
        seen: set[T] = set()
        for value in values:
            if value in seen:
                label = "check status" if info.field_name == "statuses" else "prerequisite"
                raise ValueError(f"duplicate {label} {value!r}")
            seen.add(value)
        return values

    @pydantic.field_validator("statuses")
    @classmethod
    def validate_statuses(cls, statuses: tuple[CheckStatus, ...]) -> tuple[CheckStatus, ...]:
        if PENDING not in statuses or len(statuses) < 2:
            raise ValueError(f"check statuses must include {PENDING!r} and at least one result status")
        return statuses


CheckDefinitions = Mapping[CheckName, CheckDefinition]
