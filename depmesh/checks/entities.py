from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from enum import StrEnum
from typing import Annotated, NewType, assert_never

import durationpy
import pydantic
from llm_tool_cli.core.entities import BaseEntity, Identifier
from llm_tool_cli.paths import ProjectPathId

from depmesh.domain.entities import FileDigest, FileState, RelationDescription, RelationDirection, RelationId

_CheckContext = NewType("_CheckContext", str)
_CheckDescription = NewType("_CheckDescription", str)
_CheckStatus = NewType("_CheckStatus", str)

CheckContext = Annotated[_CheckContext, pydantic.StringConstraints(strict=True, min_length=1)]
CheckDescription = Annotated[_CheckDescription, pydantic.StringConstraints(strict=True, min_length=1)]
CheckStatus = Annotated[_CheckStatus, pydantic.StringConstraints(strict=True, min_length=1)]

PENDING = CheckStatus("pending")


class FileSelectorName(Identifier):
    __slots__ = ()


ALL_FILES = FileSelectorName("all")


def _validate_declared_file_selector_name(name: FileSelectorName) -> FileSelectorName:
    if name == ALL_FILES:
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


class ModeName(Identifier):
    __slots__ = ()


DEFAULT_MODE_NAME = ModeName("default")


class PairSelectionPolicy(StrEnum):
    """Which canonical endpoints must belong to the selected files."""

    source = "source"
    target = "target"
    both = "both"
    either = "either"

    def matches(self, *, source_selected: bool, target_selected: bool) -> bool:
        """Return whether the original file selection includes the required canonical endpoints."""
        match self:
            case PairSelectionPolicy.source:
                return source_selected
            case PairSelectionPolicy.target:
                return target_selected
            case PairSelectionPolicy.both:
                return source_selected and target_selected
            case PairSelectionPolicy.either:
                return source_selected or target_selected
        assert_never(self)


class CheckMode(BaseEntity):
    files: FileSelectorName
    policy: PairSelectionPolicy


class CheckFileSelection(BaseEntity):
    """A check's pair policy and selected paths. None selects all files."""

    paths: frozenset[ProjectPathId] | None
    policy: PairSelectionPolicy

    def matches_pair(self, *, source: ProjectPathId, target: ProjectPathId) -> bool:
        """Return whether the selection includes this pair in canonical rule order."""
        if self.paths is None:
            return True
        return self.policy.matches(source_selected=source in self.paths, target_selected=target in self.paths)


class DirectorySelection(BaseEntity):
    """Match stored endpoints below a normalized project directory."""

    directory: ProjectPathId
    policy: PairSelectionPolicy


type RecordFileSelection = CheckFileSelection | DirectorySelection
# A named mode belongs to each check. A directly supplied selector and policy apply to every selected check.
type RecordSelection = ModeName | CheckMode | RecordFileSelection


class CheckName(Identifier):
    __slots__ = ()


RecordId = NewType("RecordId", int)
RecordLimit = NewType("RecordLimit", int)
RecordCount = NewType("RecordCount", int)
RecordCutoff = NewType("RecordCutoff", int)
type RecordCounts = dict[CheckName, dict[CheckStatus, RecordCount]]
CheckReport = NewType("CheckReport", str)


def _duration_input(value: object) -> timedelta:
    if isinstance(value, str):
        return durationpy.from_str(value)
    if isinstance(value, timedelta):
        return value
    raise ValueError('Expected a duration string such as "1h"')


PositiveDuration = Annotated[
    timedelta,
    pydantic.Field(strict=True, ge=timedelta.resolution),
    pydantic.BeforeValidator(_duration_input),
]


class RecordQueryScope(StrEnum):
    """Which records a query can return after applying its filters."""

    current = "current"
    frontier = "frontier"
    obsolete = "obsolete"


class RecordField(StrEnum):
    """Fields available for both ordering and selecting query output."""

    record_id = "record_id"
    check = "check"
    relation = "relation"
    source = "source"
    source_state = "source_state"
    target = "target"
    target_state = "target_state"
    status = "status"
    check_description = "check_description"
    relation_description = "relation_description"
    report = "report"


type RecordFieldValue = (
    RecordId
    | CheckName
    | RelationId
    | ProjectPathId
    | FileState
    | CheckStatus
    | CheckDescription
    | RelationDescription
    | CheckReport
    | None
)


class CheckRecordContext(BaseEntity):
    """The check description and canonical relation shared by its records."""

    description: CheckDescription | None
    relation: RelationDirection


class RecordIdentity(BaseEntity):
    """Inputs that identify an assessment, with endpoints in canonical rule order."""

    check: CheckName
    source: ProjectPathId
    source_digest: FileDigest | None
    target: ProjectPathId
    target_digest: FileDigest | None


class RecordFilters(BaseEntity):
    """Match stored values exactly. An empty set leaves that field unrestricted.

    The optional cutoff selects only results updated before that time, in microseconds since the Unix epoch.
    """

    record_ids: frozenset[RecordId] = frozenset()
    statuses: frozenset[CheckStatus] = frozenset()
    sources: frozenset[ProjectPathId] = frozenset()
    targets: frozenset[ProjectPathId] = frozenset()
    updated_before: RecordCutoff | None = None


class RecordDetails(BaseEntity):
    """The stored assessment and file states observed by the scan."""

    record_id: RecordId
    check: CheckName
    source: ProjectPathId
    source_state: FileState
    target: ProjectPathId
    target_state: FileState
    status: CheckStatus
    report: CheckReport | None

    def field_value(self, field: RecordField, context: CheckRecordContext) -> RecordFieldValue:
        """Read the same unformatted value for ordering and output."""
        match field:
            case RecordField.record_id:
                return self.record_id
            case RecordField.check:
                return self.check
            case RecordField.relation:
                return context.relation.id
            case RecordField.source:
                return self.source
            case RecordField.source_state:
                return self.source_state
            case RecordField.target:
                return self.target
            case RecordField.target_state:
                return self.target_state
            case RecordField.status:
                return self.status
            case RecordField.check_description:
                return context.description
            case RecordField.relation_description:
                return context.relation.description
            case RecordField.report:
                return self.report
        assert_never(field)


class CheckDefinition(BaseEntity):
    """An assessment whose declared relation ID sets the processing order within the check."""

    relation: RelationId
    description: CheckDescription | None = None
    statuses: tuple[CheckStatus, ...] = (CheckStatus("passed"), CheckStatus("failed"), PENDING)
    prerequisites: tuple[CheckName, ...] = ()
    modes: Mapping[ModeName, CheckMode] = pydantic.Field(default_factory=dict)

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

    def resolve_mode(self, name: ModeName) -> CheckMode | None:
        """Only checks without declared modes have an implicit default."""
        if not self.modes and name == DEFAULT_MODE_NAME:
            return CheckMode(files=ALL_FILES, policy=PairSelectionPolicy.either)
        return self.modes.get(name)


CheckDefinitions = Mapping[CheckName, CheckDefinition]
