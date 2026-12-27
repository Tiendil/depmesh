from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from enum import StrEnum
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal, NewType, Self, assert_never

import durationpy
import pydantic
from llm_tool_cli.core.entities import BaseEntity, Identifier
from llm_tool_cli.paths import ProjectPathId

from depmesh.domain.entities import FileDigest, FileState, RelationDescription, RelationDirection, RelationId

_CheckContext = NewType("_CheckContext", str)
_CheckDescription = NewType("_CheckDescription", str)
_CheckStatus = NewType("_CheckStatus", str)
_StatusDescription = NewType("_StatusDescription", str)
_ProcessorPrompt = NewType("_ProcessorPrompt", str)
_BatchSize = NewType("_BatchSize", int)

CheckContext = Annotated[_CheckContext, pydantic.StringConstraints(strict=True, min_length=1)]
CheckDescription = Annotated[_CheckDescription, pydantic.StringConstraints(strict=True, min_length=1)]
CheckStatus = Annotated[_CheckStatus, pydantic.StringConstraints(strict=True, min_length=1)]
StatusDescription = Annotated[_StatusDescription, pydantic.StringConstraints(strict=True, min_length=1)]
ProcessorPrompt = Annotated[_ProcessorPrompt, pydantic.StringConstraints(strict=True, min_length=1)]
BatchSize = Annotated[_BatchSize, pydantic.Field(strict=True, gt=0)]

PENDING = CheckStatus("pending")


class FileSelectorName(Identifier):
    __slots__ = ()


ALL_FILES = FileSelectorName("all")


def _validate_declared_file_selector_name(name: FileSelectorName) -> FileSelectorName:
    if name == ALL_FILES:
        raise ValueError("`all` is reserved for the built-in file selection")
    return name


def _validate_command(value: object) -> object:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("a command must be a nonempty array of strings")
    if value[0] == "":
        raise ValueError("a command must start with a nonempty executable name or path")
    return value


DeclaredFileSelectorName = Annotated[FileSelectorName, pydantic.AfterValidator(_validate_declared_file_selector_name)]
CommandArguments = Annotated[
    tuple[pydantic.StrictStr, ...],
    pydantic.BeforeValidator(_validate_command),
]
FileSelectorDefinition = CommandArguments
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
type RecordUpdate = tuple[CheckStatus, CheckReport | None]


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


def _validate_array(value: object) -> object:
    if not isinstance(value, (list, tuple)):
        raise ValueError("expected an array of strings")
    return value


def _validate_unique[T: str](values: tuple[T, ...], info: pydantic.ValidationInfo) -> tuple[T, ...]:
    seen: set[T] = set()
    for value in values:
        if value in seen:
            label = "prerequisite" if info.field_name == "prerequisites" else "status"
            raise ValueError(f"duplicate {label} {value!r}")
        seen.add(value)
    return values


StatusList = Annotated[
    tuple[CheckStatus, ...],
    pydantic.BeforeValidator(_validate_array),
    pydantic.AfterValidator(_validate_unique),
    pydantic.Field(min_length=1),
]


class ProcessorName(Identifier):
    __slots__ = ()


class ProcessorKind(StrEnum):
    constant = "constant"
    command = "command"
    codex = "codex"


class BatchPolicy(StrEnum):
    pair = "pair"
    source = "source"
    target = "target"
    frontier = "frontier"


class _Processor(BaseEntity):
    input: StatusList
    output: StatusList
    batch_by: BatchPolicy = BatchPolicy.pair
    max_batch_size: BatchSize | None = None


class CommandProcessor(_Processor):
    kind: Literal[ProcessorKind.command]
    command: CommandArguments
    timeout: PositiveDuration | None = None


CodexModel = NewType("CodexModel", str)
ReasoningEffort = NewType("ReasoningEffort", str)


class CodexProcessor(_Processor):
    kind: Literal[ProcessorKind.codex]
    prompt: ProcessorPrompt
    model: Annotated[CodexModel, pydantic.StringConstraints(strict=True, pattern=r"\S")] | None = None
    reasoning_effort: Annotated[ReasoningEffort, pydantic.StringConstraints(strict=True, pattern=r"\S")] | None = None
    timeout: PositiveDuration | None = None


class ConstantProcessor(_Processor):
    kind: Literal[ProcessorKind.constant]
    output: Annotated[StatusList, pydantic.Field(max_length=1)]


ProcessorDefinition = Annotated[
    ConstantProcessor | CommandProcessor | CodexProcessor, pydantic.Field(discriminator="kind")
]


class CheckDefinition(BaseEntity):
    """An assessment whose declared relation ID sets the processing order within the check."""

    relation: RelationId
    description: CheckDescription | None = None
    statuses: Mapping[CheckStatus, StatusDescription]
    final_statuses: StatusList
    processors: Mapping[ProcessorName, ProcessorDefinition] = pydantic.Field(default_factory=dict)
    prerequisites: Annotated[
        tuple[CheckName, ...], pydantic.BeforeValidator(_validate_array), pydantic.AfterValidator(_validate_unique)
    ] = ()
    modes: Mapping[ModeName, CheckMode] = pydantic.Field(default_factory=dict)

    @pydantic.field_validator("statuses")
    @classmethod
    def validate_statuses(
        cls, statuses: Mapping[CheckStatus, StatusDescription]
    ) -> Mapping[CheckStatus, StatusDescription]:
        if PENDING not in statuses or len(statuses) < 2:
            raise ValueError(f"check statuses must include {PENDING!r} and at least one result status")
        return statuses

    @pydantic.model_validator(mode="after")
    def validate_final_statuses(self) -> Self:
        for status in self.final_statuses:
            if status == PENDING:
                raise ValueError(f"{PENDING!r} cannot be a final status")
            if status not in self.statuses:
                raise ValueError(f"unknown status {status!r} in final_statuses")
        return self

    @pydantic.model_validator(mode="after")
    def validate_processor_statuses(self) -> Self:
        for name, processor in self.processors.items():
            for status in processor.input:
                if status not in self.statuses:
                    raise ValueError(f"processor {name!r} has unknown input status {status!r}")
                if self.is_final(status):
                    raise ValueError(f"processor {name!r} cannot accept final status {status!r}")
            for status in processor.output:
                if status not in self.statuses:
                    raise ValueError(f"processor {name!r} has unknown output status {status!r}")
        return self

    @pydantic.model_validator(mode="after")
    def validate_transitions(self) -> Self:
        owners: dict[CheckStatus, ProcessorName] = {}
        transitions: TopologicalSorter[CheckStatus] = TopologicalSorter()
        for name, processor in self.processors.items():
            for status in processor.input:
                if status in owners:
                    raise ValueError(f"processors {owners[status]!r} and {name!r} both accept status {status!r}")
                owners[status] = name
            for status in processor.output:
                transitions.add(status, *processor.input)

        try:
            transitions.prepare()
        except CycleError as error:
            cycle = error.args[1]
            path = " ".join(f"{status!r} --{owners[status]}-->" for status in cycle[:-1])
            raise ValueError(f"automatic transition cycle {path} {cycle[-1]!r}") from error
        return self

    def is_final(self, status: CheckStatus) -> bool:
        """Return whether this definition considers the assessment complete."""
        return status in self.final_statuses

    def processor_for(self, status: CheckStatus) -> ProcessorDefinition | None:
        """Return the sole processor accepting this status, if any."""
        return next((processor for processor in self.processors.values() if status in processor.input), None)

    def resolve_mode(self, name: ModeName) -> CheckMode | None:
        """Only checks without declared modes have an implicit default."""
        if not self.modes and name == DEFAULT_MODE_NAME:
            return CheckMode(files=ALL_FILES, policy=PairSelectionPolicy.either)
        return self.modes.get(name)


CheckDefinitions = Mapping[CheckName, CheckDefinition]
