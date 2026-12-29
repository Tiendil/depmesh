from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import timedelta
from enum import StrEnum
from typing import Annotated, Literal, NewType, Self, assert_never

import durationpy
import pydantic
from llm_tool_cli.core.entities import BaseEntity, CheckedId, Identifier
from llm_tool_cli.paths import ProjectConfigPath, ProjectPathId

from depmesh.checks.processors import parse_processor
from depmesh.domain.entities import (
    FileDigest,
    FilesetName,
    FileState,
    RelationDescription,
    RelationDirection,
    RelationId,
)

_CheckDescription = NewType("_CheckDescription", str)
_CheckStatus = NewType("_CheckStatus", str)
_StatusDescription = NewType("_StatusDescription", str)
_BatchSize = NewType("_BatchSize", int)
_JobCount = NewType("_JobCount", int)

CheckDescription = Annotated[_CheckDescription, pydantic.StringConstraints(strict=True, min_length=1)]
CheckStatus = Annotated[_CheckStatus, pydantic.StringConstraints(strict=True, min_length=1)]
StatusDescription = Annotated[_StatusDescription, pydantic.StringConstraints(strict=True, min_length=1)]
BatchSize = Annotated[_BatchSize, pydantic.Field(strict=True, gt=0)]
JobCount = Annotated[_JobCount, pydantic.Field(strict=True, gt=0)]

PENDING = CheckStatus("pending")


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


class RecordDirectory(BaseEntity):
    """A directory supplied instead of a named fileset or an explicit set of paths."""

    directory: ProjectPathId


class RecordSelection(BaseEntity):
    """File and policy overrides. Each omitted value comes from the check."""

    # Keep FilesetName last. Its string serializer would also accept the path set and directory.
    files: frozenset[ProjectPathId] | RecordDirectory | FilesetName | None
    policy: PairSelectionPolicy | None


class CheckFileSelection(BaseEntity):
    """A check's pair policy and selected paths. None selects all files."""

    paths: frozenset[ProjectPathId] | None
    policy: PairSelectionPolicy

    def matches_pair(self, *, source: ProjectPathId, target: ProjectPathId) -> bool:
        """Return whether the selection includes this pair in canonical rule order."""
        if self.paths is None:
            return True
        return self.policy.matches(source_selected=source in self.paths, target_selected=target in self.paths)


class DirectorySelection(RecordDirectory):
    """Match stored endpoints below a normalized project directory."""

    policy: PairSelectionPolicy


type RecordFileSelection = CheckFileSelection | DirectorySelection


class CheckName(Identifier):
    __slots__ = ()


class ActionRequestId(CheckedId):
    __slots__ = ()
    prefix = "AR"


RecordId = NewType("RecordId", int)


class CheckedRecordId(CheckedId):
    __slots__ = ()
    prefix = "CR"

    @classmethod
    def decode(cls, value: object) -> RecordId:
        """Recover the positive database ID from a checked string."""
        if not isinstance(value, str):
            raise ValueError("Expected a checked record ID string")
        number = cls(value).number
        if number == 0:
            raise ValueError("A record ID must be positive")
        return RecordId(number)


def _record_id_input(value: object, info: pydantic.ValidationInfo) -> object:
    return CheckedRecordId.decode(value) if info.mode == "json" else value


JsonRecordId = Annotated[
    RecordId,
    pydantic.BeforeValidator(_record_id_input, json_schema_input_type=CheckedRecordId),
    pydantic.PlainSerializer(CheckedRecordId.build, return_type=str, when_used="json"),
]
RecordLimit = NewType("RecordLimit", int)
RecordCount = NewType("RecordCount", int)
DispatchCount = NewType("DispatchCount", int)
ActionRequestDigest = NewType("ActionRequestDigest", bytes)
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


_PositiveTimedelta = Annotated[timedelta, pydantic.Field(strict=True, ge=timedelta.resolution)]
PositiveDuration = Annotated[_PositiveTimedelta, pydantic.BeforeValidator(_duration_input)]
# A single poll() wait must fit in a signed 32-bit millisecond count.
ProcessorTimeout = Annotated[
    _PositiveTimedelta,
    pydantic.Field(le=timedelta(days=24)),
    pydantic.BeforeValidator(_duration_input),
]


class ProcessingLimits(BaseEntity):
    """Bounds for one invocation. With no bounds, the whole selection can advance."""

    at_most: Annotated[RecordLimit, pydantic.Field(gt=0)] | None
    max_dispatches: Annotated[DispatchCount, pydantic.Field(gt=0)] | None
    launch_window: _PositiveTimedelta | None
    frontier: bool
    jobs: JobCount


class ProcessingOptions(BaseEntity):
    """Inputs for a fresh invocation, before resolving filesets and check defaults."""

    config_path: ProjectConfigPath
    check_names: tuple[CheckName, ...]
    relation_filters: tuple[RelationId, ...]
    selection: RecordSelection
    scan: bool
    limits: ProcessingLimits

    def is_equivalent_to(self, other: Self) -> bool:
        """Ignore filter order for request reuse while preserving it for diagnostics on replay."""
        return (
            self.config_path == other.config_path
            and set(self.check_names) == set(other.check_names)
            and set(self.relation_filters) == set(other.relation_filters)
            and self.selection == other.selection
            and self.scan == other.scan
            and self.limits == other.limits
        )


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
    """Match stored values exactly. An omitted criterion leaves that field unrestricted.

    An empty set has the same meaning as omitting that criterion.
    The optional cutoff selects only results updated before that time, in microseconds since the Unix epoch.
    """

    record_ids: frozenset[RecordId] = frozenset()
    statuses: frozenset[CheckStatus] = frozenset()
    sources: frozenset[ProjectPathId] = frozenset()
    targets: frozenset[ProjectPathId] = frozenset()
    updated_before: RecordCutoff | None = None


class RecordDetails(BaseEntity):
    """The stored assessment and file states observed by the scan."""

    record_id: JsonRecordId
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


ProcessorKind = NewType("ProcessorKind", str)


class BatchPolicy(StrEnum):
    pair = "pair"
    source = "source"
    target = "target"
    frontier = "frontier"


class ProcessorConfig(BaseEntity):
    """Fields shared by the configuration models of all processor modules."""

    kind: ProcessorKind
    input: StatusList
    output: StatusList
    batch_by: BatchPolicy = BatchPolicy.pair
    max_batch_size: BatchSize | None = None


class ActionRequestConfig(BaseEntity):
    """Ask the caller to choose an output for one record."""

    kind: Literal["action_request"]
    input: StatusList
    output: StatusList
    text: pydantic.StrictStr

    @pydantic.field_validator("text")
    @classmethod
    def validate_text(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("action request text must contain non-whitespace characters")
        # Accept only named fields and escaped braces. Python's full format syntax allows attribute access.
        for token in re.finditer(r"{{|}}|{(\w+)}|[{}]", text):
            if token[0] not in ("{{", "}}") and token[1] not in RecordDetails.model_fields:
                raise ValueError(f"invalid action request placeholder at offset {token.start()}")
        return text

    def render(self, record: RecordDetails) -> str:
        """Insert record values once, including any literal braces in a report."""
        values = record.model_dump(mode="json")
        values["report"] = record.report or ""
        return self.text.format_map(values)


class ActionRequest(BaseEntity):
    """The decision offered for one current record."""

    record_id: RecordId
    text: str
    transitions: tuple[CheckStatus, ...]

    @classmethod
    def from_record(cls, record: RecordDetails, processor: ActionRequestConfig) -> Self:
        return cls(record_id=record.record_id, text=processor.render(record), transitions=processor.output)

    @property
    def digest(self) -> ActionRequestDigest:
        """Compare offers without persisting another copy of a rendered report."""
        return ActionRequestDigest(hashlib.sha256(self.model_dump_json().encode()).digest())


ProcessorDefinition = Annotated[
    ActionRequestConfig | pydantic.SerializeAsAny[ProcessorConfig], pydantic.BeforeValidator(parse_processor)
]


class CheckDefinition(BaseEntity):
    """An assessment whose declared relation ID sets the processing order within the check."""

    relation: RelationId
    description: CheckDescription | None = None
    statuses: Mapping[CheckStatus, StatusDescription]
    processors: Mapping[ProcessorName, ProcessorDefinition]
    prerequisites: Annotated[
        tuple[CheckName, ...], pydantic.BeforeValidator(_validate_array), pydantic.AfterValidator(_validate_unique)
    ] = ()
    files: FilesetName | None = None
    policy: PairSelectionPolicy = PairSelectionPolicy.either

    @pydantic.field_validator("statuses")
    @classmethod
    def validate_statuses(
        cls, statuses: Mapping[CheckStatus, StatusDescription]
    ) -> Mapping[CheckStatus, StatusDescription]:
        if PENDING not in statuses or len(statuses) < 2:
            raise ValueError(f"check statuses must include {PENDING!r} and at least one result status")
        return statuses

    @pydantic.model_validator(mode="after")
    def validate_processor_statuses(self) -> Self:
        owners: dict[CheckStatus, ProcessorName] = {}
        for name, processor in self.processors.items():
            for status in processor.input:
                if status not in self.statuses:
                    raise ValueError(f"processor {name!r} has unknown input status {status!r}")
                if status in owners:
                    raise ValueError(f"processors {owners[status]!r} and {name!r} both accept status {status!r}")
                owners[status] = name
            for status in processor.output:
                if status not in self.statuses:
                    raise ValueError(f"processor {name!r} has unknown output status {status!r}")
        if PENDING not in owners:
            raise ValueError(f"a processor must accept status {PENDING!r}")
        return self

    def processor_for(self, status: CheckStatus) -> ProcessorDefinition | None:
        """Return the sole processor accepting this status, if any."""
        return next((processor for processor in self.processors.values() if status in processor.input), None)


CheckDefinitions = Mapping[CheckName, CheckDefinition]
