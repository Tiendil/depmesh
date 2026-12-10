from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, NamedTuple, NewType

import pydantic
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import FileGlobPattern, ProjectPathId, glob_capture_names, is_project_path_id

_FilesetName = NewType("_FilesetName", str)
_PropertyName = NewType("_PropertyName", str)
_PropertyTemplate = NewType("_PropertyTemplate", str)
_PropertyValue = NewType("_PropertyValue", str)
_BindingName = NewType("_BindingName", str)
_BindingText = NewType("_BindingText", str)


def _validate_fileset_name(value: _FilesetName) -> _FilesetName:
    if value.startswith("@/"):
        raise ValueError("fileset names must not begin with `@/`")
    return value


def _validate_declared_property_name(value: _PropertyName) -> _PropertyName:
    if value == IDENTITY_SELECTOR:
        raise ValueError("`identity` is reserved for member selection")
    return value


def _validate_identity(value: ProjectPathId) -> ProjectPathId:
    if not is_project_path_id(value):
        raise ValueError("file identity must be a canonical project path")
    return value


def _validate_property_value(value: _PropertyValue) -> _PropertyValue:
    if value.startswith("@/") and not is_project_path_id(value):
        raise ValueError("path-valued properties must be canonical project paths")
    return value


FilesetName = Annotated[
    _FilesetName,
    pydantic.StringConstraints(strict=True, strip_whitespace=False, min_length=1),
    pydantic.AfterValidator(_validate_fileset_name),
]
PropertyName = Annotated[
    _PropertyName,
    pydantic.StringConstraints(strict=True, strip_whitespace=False, pattern=r"^[a-z0-9_]+$"),
]
IDENTITY_SELECTOR = PropertyName("identity")
DeclaredPropertyName = Annotated[PropertyName, pydantic.AfterValidator(_validate_declared_property_name)]
PropertyTemplate = Annotated[_PropertyTemplate, pydantic.StringConstraints(strict=True, strip_whitespace=False)]
PropertyValue = Annotated[
    _PropertyValue,
    pydantic.StringConstraints(strict=True, strip_whitespace=False, min_length=1),
    pydantic.AfterValidator(_validate_property_value),
]
BindingName = Annotated[
    _BindingName,
    pydantic.StringConstraints(strict=True, strip_whitespace=False, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$"),
]
BindingText = Annotated[_BindingText, pydantic.StringConstraints(strict=True, strip_whitespace=False)]
CanonicalIdentity = Annotated[
    ProjectPathId,
    pydantic.StringConstraints(strict=True, strip_whitespace=False),
    pydantic.AfterValidator(_validate_identity),
]


class MissingValue(NamedTuple):
    """A unit value for a missing property; compare by value, not identity."""


MISSING = MissingValue()

# MISSING is a binding value; an absent binding name is UNBOUND.
# Empty binding text remains distinct from either case.
BindingValue = BindingText | MissingValue
Bindings = Mapping[BindingName, BindingValue]

PropertyDefinitions = Mapping[DeclaredPropertyName, PropertyTemplate]
ResolvedProperties = Mapping[DeclaredPropertyName, PropertyValue]


class LiteralConstraint(BaseEntity):
    """One or more literal property values. MISSING selects a missing property."""

    values: frozenset[PropertyValue | MissingValue] = pydantic.Field(min_length=1)


class VariableConstraint(BaseEntity):
    name: BindingName
    optional: bool = False


PropertyConstraint = LiteralConstraint | VariableConstraint


class ExactPathSelection(BaseEntity):
    path: CanonicalIdentity


class GlobSelection(BaseEntity):
    pattern: Annotated[FileGlobPattern, pydantic.StringConstraints(strict=True, strip_whitespace=False, min_length=1)]

    @pydantic.field_validator("pattern")
    @classmethod
    def validate_pattern(cls, value: FileGlobPattern) -> FileGlobPattern:
        names = glob_capture_names(value)
        if names.is_err():
            raise ValueError("; ".join(error.format_message() for error in names.unwrap_err()))
        return value


class FilesetSelection(BaseEntity):
    fileset: FilesetName


class PropertySelection(BaseEntity):
    fileset: FilesetName | None = None
    properties: Mapping[PropertyName, PropertyConstraint] = pydantic.Field(min_length=1)

    @pydantic.model_validator(mode="after")
    def validate_identity_constraint(self) -> PropertySelection:
        if isinstance(self.properties.get(IDENTITY_SELECTOR), LiteralConstraint):
            raise ValueError("`identity` must use a variable constraint")
        return self


class UnionSelection(BaseEntity):
    alternatives: tuple[SelectionExpression, ...]


class IntersectionSelection(BaseEntity):
    operands: tuple[SelectionExpression, ...] = pydantic.Field(min_length=1)


class DifferenceSelection(BaseEntity):
    include: SelectionExpression
    exclude: SelectionExpression


SelectionExpression = (
    ExactPathSelection
    | GlobSelection
    | FilesetSelection
    | PropertySelection
    | UnionSelection
    | IntersectionSelection
    | DifferenceSelection
)

UnionSelection.model_rebuild(_types_namespace={"SelectionExpression": SelectionExpression})
IntersectionSelection.model_rebuild(_types_namespace={"SelectionExpression": SelectionExpression})
DifferenceSelection.model_rebuild(_types_namespace={"SelectionExpression": SelectionExpression})


class FilesetDefinition(BaseEntity):
    selection: SelectionExpression
    properties: PropertyDefinitions = pydantic.Field(default_factory=dict)


class FilesetCatalog(BaseEntity):
    definitions: Mapping[FilesetName, FilesetDefinition] = pydantic.Field(default_factory=dict)


class FilesetPartition(BaseEntity):
    fileset: FilesetName
    properties: ResolvedProperties
    filenames: frozenset[CanonicalIdentity] = pydantic.Field(min_length=1)
