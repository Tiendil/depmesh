from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, NamedTuple, NewType

import pydantic
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import ProjectPathId, is_project_path_id

_FilesetName = NewType("_FilesetName", str)
_PropertyName = NewType("_PropertyName", str)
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


class MissingValue(NamedTuple):
    """A unit value for a missing property; compare by value, not identity."""


MISSING = MissingValue()

# MISSING is a binding value; an absent binding name is UNBOUND.
# Empty binding text remains distinct from either case.
BindingValue = BindingText | MissingValue
BindingMap = Mapping[BindingName, BindingValue]


class BindingGuarantee(StrEnum):
    """Whether a supplied binding name is guaranteed by every successful match."""

    possible = "possible"
    guaranteed = "guaranteed"


BindingAvailability = Mapping[BindingName, BindingGuarantee]


ResolvedProperties = Mapping[DeclaredPropertyName, PropertyValue]


class LiteralConstraint(BaseEntity):
    """One or more literal property values. MISSING selects a missing property."""

    values: frozenset[PropertyValue | MissingValue] = pydantic.Field(min_length=1)


class VariableConstraint(BaseEntity):
    name: BindingName
    optional: bool = False


PropertyConstraint = LiteralConstraint | VariableConstraint


class FilesetPartition:
    """Members of one fileset sharing a resolved property map."""

    __slots__ = ("_fileset", "_properties", "_filenames")

    def __init__(
        self,
        fileset: FilesetName,
        properties: ResolvedProperties,
        filenames: frozenset[ProjectPathId],
    ) -> None:
        if not filenames:
            # Error models reference the semantic types defined in this module.
            from depmesh.filesets.errors import EmptyFilesetPartition

            raise EmptyFilesetPartition(details={"fileset": fileset})
        self._fileset = fileset
        self._properties = dict(properties)
        self._filenames = filenames

    @property
    def fileset(self) -> FilesetName:
        return self._fileset

    @property
    def properties(self) -> ResolvedProperties:
        return self._properties

    @property
    def filenames(self) -> frozenset[ProjectPathId]:
        return self._filenames

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, FilesetPartition)
            and self.fileset == other.fileset
            and self.properties == other.properties
            and self.filenames == other.filenames
        )

    def __repr__(self) -> str:
        return (
            f"FilesetPartition(fileset={self.fileset!r}, properties={dict(self.properties)!r}, "
            f"filenames={self.filenames!r})"
        )
