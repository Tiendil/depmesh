from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, NamedTuple, NewType

import pydantic
from llm_tool_cli.core.entities import BaseEntity, Identifier
from llm_tool_cli.paths import ProjectPathId, is_project_path_id

from depmesh.domain.entities import FileDigest
from depmesh.domain.entities import FilesetName as FilesetName  # Public facade for selection expressions.

if TYPE_CHECKING:
    from depmesh.filesets.properties import PropertyTemplate

_PropertyValue = NewType("_PropertyValue", str)
_BindingText = NewType("_BindingText", str)
GitRevision = NewType("GitRevision", str)


def _validate_declared_property_name(value: PropertyName) -> PropertyName:
    if value == IDENTITY_SELECTOR:
        raise ValueError("`identity` is reserved for member selection")
    return value


def _validate_property_value(value: _PropertyValue) -> _PropertyValue:
    if value.startswith("@/") and not is_project_path_id(value):
        raise ValueError("path-valued properties must be canonical project paths")
    return value


class PropertyName(Identifier):
    __slots__ = ()


IDENTITY_SELECTOR = PropertyName("identity")
DeclaredPropertyName = Annotated[PropertyName, pydantic.AfterValidator(_validate_declared_property_name)]
PropertyValue = Annotated[
    _PropertyValue,
    pydantic.StringConstraints(strict=True, min_length=1),
    pydantic.AfterValidator(_validate_property_value),
]


class BindingName(Identifier):
    __slots__ = ()


BindingText = Annotated[_BindingText, pydantic.StringConstraints(strict=True)]


class OperandStep(NamedTuple):
    field: str
    operand_index: int

    def format_diagnostic(self) -> str:
        return f"{self.field}[{self.operand_index}]"


class SelectorStep(NamedTuple):
    """The selector description at the end of a selection location."""

    label: str
    text: str

    def format_diagnostic(self) -> str:
        return f"{self.label} `{self.text}`"


SelectionOwner = NewType("SelectionOwner", str)
type SelectionStep = OperandStep | SelectorStep


def fileset_owner(name: FilesetName) -> SelectionOwner:
    return SelectionOwner(f"fileset `{name}`")


class SelectionLocation(NamedTuple):
    """A diagnostic label for the selection owner and the steps from its root selection."""

    owner: SelectionOwner
    steps: tuple[SelectionStep, ...]

    def add(self, step: SelectionStep) -> SelectionLocation:
        return SelectionLocation(self.owner, (*self.steps, step))

    def format_diagnostic(self) -> str:
        parts: list[str] = [self.owner]
        parts.extend(step.format_diagnostic() for step in self.steps)
        return " > ".join(parts)


PhysicalSelectorKey = NewType("PhysicalSelectorKey", str)
StructuralSelectorKey = NewType("StructuralSelectorKey", str)


class PhysicalSelectorOccurrence(NamedTuple):
    """A physical selector's comparison key and completed location."""

    key: PhysicalSelectorKey
    location: SelectionLocation


class FixedGroupOccurrence(NamedTuple):
    """A fixed group's structural key and location in the selection."""

    key: StructuralSelectorKey
    location: SelectionLocation


class MissingValue(NamedTuple):
    """A unit value for a missing property; compare by value, not identity."""


MISSING = MissingValue()

# MISSING is a binding value; an absent binding name is UNBOUND.
# Empty binding text remains distinct from either case.
BindingValue = BindingText | MissingValue
BindingMap = Mapping[BindingName, BindingValue]
_EMPTY_BINDINGS: BindingMap = MappingProxyType({})


class BindingGuarantee(StrEnum):
    """Whether a supplied binding name is guaranteed by every successful match."""

    possible = "possible"
    guaranteed = "guaranteed"


BindingAvailability = Mapping[BindingName, BindingGuarantee]
type BindingSource = tuple[BindingName, PropertyName | None]


ResolvedProperties = Mapping[DeclaredPropertyName, PropertyValue]


class Constraint(BaseEntity, ABC):
    """A condition on one property of a fileset member."""

    @abstractmethod
    def may_match_template(self, template: PropertyTemplate | None) -> bool:
        """Check whether a property declaration could match without rendering it."""
        ...

    @abstractmethod
    def match(self, value: PropertyValue | MissingValue) -> BindingMap | None:
        """Return the supplied bindings on success, including an empty map, or None on failure."""
        ...

    @abstractmethod
    def comparison_parts(self, property_name: PropertyName) -> tuple[str, ...]:
        """Return the normalized parts of this property's structural key."""
        ...

    @property
    @abstractmethod
    def binding_name(self) -> BindingName | None:
        """Return the name bound on success, if any."""
        ...

    @abstractmethod
    def has_path_literal(self) -> bool:
        """Check whether the constraint contains a literal file identity."""
        ...


class LiteralConstraint(Constraint):
    """One or more literal property values. MISSING selects a missing property."""

    values: frozenset[PropertyValue | MissingValue] = pydantic.Field(min_length=1)

    def may_match_template(self, template: PropertyTemplate | None) -> bool:
        if template is None or not template.root:
            return MISSING in self.values
        return template.root in self.values or bool(template.references())

    def match(self, value: PropertyValue | MissingValue) -> BindingMap | None:
        return _EMPTY_BINDINGS if value in self.values else None

    def comparison_parts(self, property_name: PropertyName) -> tuple[str, ...]:
        # Literal strings are nonempty, so the empty string uniquely represents MISSING.
        literals = sorted(value if isinstance(value, str) else "" for value in self.values)
        return (property_name, "literal", *literals)

    @property
    def binding_name(self) -> None:
        return None

    def has_path_literal(self) -> bool:
        return any(isinstance(value, str) and value.startswith("@/") for value in self.values)


class VariableConstraint(Constraint):
    name: BindingName
    optional: bool

    def may_match_template(self, template: PropertyTemplate | None) -> bool:
        return self.optional or template is not None

    def match(self, value: PropertyValue | MissingValue) -> BindingMap | None:
        if isinstance(value, MissingValue):
            return {self.name: MISSING} if self.optional else None
        return {self.name: BindingText(value)}

    def comparison_parts(self, property_name: PropertyName) -> tuple[str, ...]:
        accepts_missing = self.optional and property_name != IDENTITY_SELECTOR
        return (property_name, "variable", self.name, str(accepts_missing))

    @property
    def binding_name(self) -> BindingName:
        return self.name

    def has_path_literal(self) -> bool:
        return False


PropertyConstraint = LiteralConstraint | VariableConstraint


type FileDigests = dict[ProjectPathId, FileDigest | None]


class FilesetPartition:
    """Members of one fileset sharing a resolved property map."""

    __slots__ = ("_fileset", "_properties", "_files")

    def __init__(self, fileset: FilesetName, properties: ResolvedProperties, files: frozenset[ProjectPathId]) -> None:
        if not files:
            # Error models reference the semantic types defined in this module.
            from depmesh.filesets.errors import EmptyFilesetPartition

            raise EmptyFilesetPartition(details={"fileset": fileset})
        self._fileset = fileset
        self._properties = dict(properties)
        self._files = files

    @property
    def fileset(self) -> FilesetName:
        return self._fileset

    @property
    def properties(self) -> ResolvedProperties:
        return self._properties

    @property
    def files(self) -> frozenset[ProjectPathId]:
        return self._files

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, FilesetPartition)
            and self.fileset == other.fileset
            and self.properties == other.properties
            and self.files == other.files
        )

    def __repr__(self) -> str:
        return (
            f"FilesetPartition(fileset={self.fileset!r}, properties={dict(self.properties)!r}, files={self.files!r})"
        )
