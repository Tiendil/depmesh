from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, NewType

import pydantic
from llm_tool_cli.core.entities import BaseEntity

from depmesh.domain import Identifier
from depmesh.domain.entities import RelationId

_CheckDescription = NewType("_CheckDescription", str)

CheckDescription = Annotated[_CheckDescription, pydantic.StringConstraints(strict=True, min_length=1)]


class CheckName(Identifier):
    __slots__ = ()
    label = "check name"


class CheckDefinition(BaseEntity):
    """An assessment of one relation in the declared direction."""

    relation: RelationId
    description: CheckDescription | None = None


CheckDefinitions = Mapping[CheckName, CheckDefinition]
