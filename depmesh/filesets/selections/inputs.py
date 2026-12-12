"""Pydantic input types for the shorthand selection language."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated

import pydantic
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import FileGlobPattern, ProjectPathId, normalize_project_path_id

from depmesh.filesets.entities import (
    MISSING,
    FilesetName,
    LiteralConstraint,
    MissingValue,
    PropertyName,
    PropertyValue,
    VariableConstraint,
)
from depmesh.filesets.selections import (
    DifferenceSelection,
    ExactPathSelection,
    FilesetSelection,
    GlobSelection,
    IntersectionSelection,
    PropertySelection,
    UnionSelection,
)


def _normalize_identity(value: str) -> ProjectPathId:
    result = normalize_project_path_id(value)
    if result.is_err():
        raise ValueError(result.unwrap_err()[0].format_message())
    return result.unwrap()


def _variable_constraint(value: str) -> VariableConstraint:
    return VariableConstraint.model_validate({"name": value[1:].removesuffix("?"), "optional": value.endswith("?")})


def _literal_value(value: str) -> PropertyValue | MissingValue:
    if not value:
        return MISSING
    if value.startswith("$$"):
        value = value[1:]
    elif value.startswith("$"):
        raise ValueError("a leading dollar sign in a literal property value must be escaped with `$$`")
    if value.startswith("@/"):
        value = _normalize_identity(value)
    return PropertyValue(value)


def _literal_constraint(value: str | tuple[str, ...]) -> LiteralConstraint:
    values = (value,) if isinstance(value, str) else value
    return LiteralConstraint(values=frozenset(_literal_value(item) for item in values))


type _VariableInput = Annotated[str, pydantic.StringConstraints(strict=True, pattern=r"^\$[^$]")]
type _PropertyConstraintInput = (
    Annotated[VariableConstraint, pydantic.ValidateAs(_VariableInput, _variable_constraint)]
    | Annotated[
        LiteralConstraint,
        pydantic.ValidateAs(pydantic.StrictStr | tuple[pydantic.StrictStr, ...], _literal_constraint),
    ]
)


class _GlobInput(BaseEntity):
    glob: Annotated[FileGlobPattern, pydantic.StringConstraints(strict=True)]


class _PropertyInput(BaseEntity):
    fileset: FilesetName | None = None
    properties: Mapping[PropertyName, _PropertyConstraintInput]


class _UnionInput(BaseEntity):
    union: tuple[SelectionInput, ...]


class _IntersectionInput(BaseEntity):
    intersection: tuple[SelectionInput, ...]


class _DifferenceInput(BaseEntity):
    difference: tuple[SelectionInput, SelectionInput]


type _PathInput = Annotated[str, pydantic.StringConstraints(strict=True, pattern=r"^@/")]
type SelectionInput = (
    Annotated[
        ExactPathSelection,
        pydantic.ValidateAs(_PathInput, lambda path: ExactPathSelection(path=_normalize_identity(path))),
    ]
    | Annotated[FilesetSelection, pydantic.ValidateAs(FilesetName, lambda name: FilesetSelection(fileset=name))]
    | Annotated[GlobSelection, pydantic.ValidateAs(_GlobInput, lambda value: GlobSelection(pattern=value.glob))]
    | Annotated[
        PropertySelection,
        pydantic.ValidateAs(
            _PropertyInput, lambda value: PropertySelection(fileset=value.fileset, properties=value.properties)
        ),
    ]
    | Annotated[
        UnionSelection, pydantic.ValidateAs(_UnionInput, lambda value: UnionSelection(alternatives=value.union))
    ]
    | Annotated[
        IntersectionSelection,
        pydantic.ValidateAs(_IntersectionInput, lambda value: IntersectionSelection(operands=value.intersection)),
    ]
    | Annotated[
        DifferenceSelection,
        pydantic.ValidateAs(
            _DifferenceInput,
            lambda value: DifferenceSelection(include=value.difference[0], exclude=value.difference[1]),
        ),
    ]
)
