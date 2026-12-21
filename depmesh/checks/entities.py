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


class CheckName(Identifier):
    __slots__ = ()
    label = "check name"


class CheckDefinition(BaseEntity):
    """An assessment of one relation in the declared direction."""

    relation: RelationId
    description: CheckDescription | None = None
    statuses: tuple[CheckStatus, ...] = (CheckStatus("passed"), CheckStatus("failed"), PENDING)

    @pydantic.field_validator("statuses", mode="before")
    @classmethod
    def validate_status_array(cls, value: object) -> object:
        if not isinstance(value, (list, tuple)):
            raise ValueError("check statuses must be an array of strings")
        return value

    @pydantic.field_validator("statuses")
    @classmethod
    def validate_statuses(cls, statuses: tuple[CheckStatus, ...]) -> tuple[CheckStatus, ...]:
        seen: set[CheckStatus] = set()
        for status in statuses:
            if status in seen:
                raise ValueError(f"duplicate check status {status!r}")
            seen.add(status)
        if PENDING not in seen or len(seen) < 2:
            raise ValueError(f"check statuses must include {PENDING!r} and at least one result status")
        return statuses


CheckDefinitions = Mapping[CheckName, CheckDefinition]
