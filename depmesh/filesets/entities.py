from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator, Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, NamedTuple, NewType, assert_never

import pydantic
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import ProjectPathId, is_project_path_id

from depmesh.domain import Identifier
from depmesh.domain.entities import FileState

if TYPE_CHECKING:
    from depmesh.filesets.properties import PropertyTemplate

_FilesetName = NewType("_FilesetName", str)
_PropertyValue = NewType("_PropertyValue", str)
_BindingName = NewType("_BindingName", str)
_BindingText = NewType("_BindingText", str)


def _validate_fileset_name(value: _FilesetName) -> _FilesetName:
    if value.startswith("@/"):
        raise ValueError("fileset names must not begin with `@/`")
    return value


def _validate_declared_property_name(value: PropertyName) -> PropertyName:
    if value == IDENTITY_SELECTOR:
        raise ValueError("`identity` is reserved for member selection")
    return value


def _validate_property_value(value: _PropertyValue) -> _PropertyValue:
    if value.startswith("@/") and not is_project_path_id(value):
        raise ValueError("path-valued properties must be canonical project paths")
    return value


FilesetName = Annotated[
    _FilesetName,
    pydantic.StringConstraints(strict=True, min_length=1),
    pydantic.AfterValidator(_validate_fileset_name),
]


class PropertyName(Identifier):
    __slots__ = ()
    label = "property name"


IDENTITY_SELECTOR = PropertyName("identity")
DeclaredPropertyName = Annotated[PropertyName, pydantic.AfterValidator(_validate_declared_property_name)]
PropertyValue = Annotated[
    _PropertyValue,
    pydantic.StringConstraints(strict=True, min_length=1),
    pydantic.AfterValidator(_validate_property_value),
]
BindingName = Annotated[
    _BindingName,
    pydantic.StringConstraints(strict=True, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$"),
]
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
    steps: tuple[SelectionStep, ...] = ()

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
    optional: bool = False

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


FileDigest = NewType("FileDigest", bytes)
type FileDigests = dict[ProjectPathId, FileDigest | None]


class FileStates(Mapping[ProjectPathId, FileState]):
    """Project paths and their observed file states."""

    __slots__ = ("_present_filenames", "_missing_filenames")

    def __init__(
        self,
        *,
        present_filenames: Iterable[ProjectPathId] = (),
        missing_filenames: Iterable[ProjectPathId] = (),
    ) -> None:
        present = frozenset(present_filenames)
        missing = frozenset(missing_filenames)
        # A path observed missing by any operand still needs to be rematched.
        self._present_filenames = present if present.isdisjoint(missing) else present - missing
        self._missing_filenames = missing

    @classmethod
    def for_file(cls, filename: ProjectPathId, state: FileState) -> FileStates:
        match state:
            case FileState.present:
                return cls(present_filenames=(filename,))
            case FileState.missing:
                return cls(missing_filenames=(filename,))
        assert_never(state)

    def __getitem__(self, filename: ProjectPathId) -> FileState:
        if filename in self._missing_filenames:
            return FileState.missing
        if filename in self._present_filenames:
            return FileState.present
        raise KeyError(filename)

    def __iter__(self) -> Iterator[ProjectPathId]:
        yield from self._present_filenames
        yield from self._missing_filenames

    def __len__(self) -> int:
        return len(self._present_filenames) + len(self._missing_filenames)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, FileStates):
            return (
                self._present_filenames == other._present_filenames
                and self._missing_filenames == other._missing_filenames
            )
        return super().__eq__(other)

    def __repr__(self) -> str:
        return (
            f"FileStates(present_filenames={self._present_filenames!r}, "
            f"missing_filenames={self._missing_filenames!r})"
        )

    @property
    def missing_filenames(self) -> frozenset[ProjectPathId]:
        return self._missing_filenames

    @property
    def filenames(self) -> frozenset[ProjectPathId]:
        if not self._missing_filenames:
            return self._present_filenames
        if not self._present_filenames:
            return self._missing_filenames
        return self._present_filenames | self._missing_filenames

    @classmethod
    def merge(cls, collections: Iterable[FileStates]) -> FileStates:
        """Combine files, retaining any missing observation for each path."""
        present: set[ProjectPathId] = set()
        missing: set[ProjectPathId] = set()
        for files in collections:
            present.update(files._present_filenames)
            missing.update(files._missing_filenames)
        return cls(present_filenames=present, missing_filenames=missing)

    def intersect(self, other: FileStates) -> FileStates:
        """Keep shared paths, retaining any missing observation for them."""
        present = self._present_filenames & other._present_filenames
        missing = (
            (self._missing_filenames & other._present_filenames)
            | (self._present_filenames & other._missing_filenames)
            | (self._missing_filenames & other._missing_filenames)
        )
        return FileStates(present_filenames=present, missing_filenames=missing)

    def without(self, exclusions: Iterable[frozenset[ProjectPathId]]) -> FileStates:
        """Remove the supplied paths from both states."""
        present = set(self._present_filenames)
        missing = set(self._missing_filenames)
        for filenames in exclusions:
            present.difference_update(filenames)
            missing.difference_update(filenames)
            if not present and not missing:
                break
        return FileStates(present_filenames=present, missing_filenames=missing)


class FilesetPartition:
    """Members of one fileset sharing a resolved property map."""

    __slots__ = ("_fileset", "_properties", "_files")

    def __init__(self, fileset: FilesetName, properties: ResolvedProperties, files: FileStates) -> None:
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
    def files(self) -> FileStates:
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
