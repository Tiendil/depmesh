from __future__ import annotations

import hashlib
from collections.abc import Collection, Mapping
from datetime import timedelta
from enum import StrEnum
from string import Formatter
from typing import Annotated, Literal, NewType, Self, assert_never

import durationpy
import pydantic
from llm_tool_cli.core.entities import BaseEntity, CheckedId, Identifier
from llm_tool_cli.core.result import Err, Ok, Result
from llm_tool_cli.paths import ProjectConfigPath, ProjectPathId

from depmesh.domain.entities import (
    FileDigest,
    FilesetName,
    FileState,
    RelationDescription,
    RelationDirection,
    RelationId,
)
from depmesh.policies.processors import parse_processor

_PolicyDescription = NewType("_PolicyDescription", str)
_TaskStatus = NewType("_TaskStatus", str)
_StatusDescription = NewType("_StatusDescription", str)
_BatchSize = NewType("_BatchSize", int)
_JobCount = NewType("_JobCount", int)

PolicyDescription = Annotated[_PolicyDescription, pydantic.StringConstraints(strict=True, min_length=1)]
TaskStatus = Annotated[_TaskStatus, pydantic.StringConstraints(strict=True, min_length=1)]
StatusDescription = Annotated[_StatusDescription, pydantic.StringConstraints(strict=True, min_length=1)]
StatusDefinitions = Mapping[TaskStatus, StatusDescription]
BatchSize = Annotated[_BatchSize, pydantic.Field(strict=True, gt=0)]
JobCount = Annotated[_JobCount, pydantic.Field(strict=True, gt=0)]

PENDING = TaskStatus("pending")


class EndpointMatch(StrEnum):
    """Which canonical endpoints must belong to the selected files."""

    source = "source"
    target = "target"
    both = "both"
    either = "either"

    def matches(self, *, source_selected: bool, target_selected: bool) -> bool:
        """Return whether the original file selection includes the required canonical endpoints."""
        match self:
            case EndpointMatch.source:
                return source_selected
            case EndpointMatch.target:
                return target_selected
            case EndpointMatch.both:
                return source_selected and target_selected
            case EndpointMatch.either:
                return source_selected or target_selected
        assert_never(self)


FilesetExpression = NewType("FilesetExpression", str)
type TaskFiles = frozenset[ProjectPathId] | Annotated[
    FilesetExpression, pydantic.StringConstraints(strict=True, strip_whitespace=False)
]


class TaskSelection(BaseEntity):
    """File and matching mode overrides. Each omitted value comes from the policy."""

    files: TaskFiles | None
    match: EndpointMatch | None


class PolicyFileSelection(BaseEntity):
    """A policy's endpoint matching mode and selected paths. None selects all files."""

    paths: frozenset[ProjectPathId] | None
    match: EndpointMatch

    def matches_pair(self, *, source: ProjectPathId, target: ProjectPathId) -> bool:
        """Return whether the selection includes this pair in canonical rule order."""
        if self.paths is None:
            return True
        return self.match.matches(source_selected=source in self.paths, target_selected=target in self.paths)


class PolicyName(Identifier):
    __slots__ = ()


class ActionRequestId(CheckedId):
    __slots__ = ()
    prefix = "AR"


TaskId = NewType("TaskId", int)


class CheckedTaskId(CheckedId):
    __slots__ = ()
    prefix = "T"

    @classmethod
    def decode(cls, value: object) -> TaskId:
        """Recover the positive database ID from a checked string."""
        if not isinstance(value, str):
            raise ValueError("Expected a checked task ID string")
        number = cls(value).number
        if number == 0:
            raise ValueError("A task ID must be positive")
        return TaskId(number)


def _task_id_input(value: object, info: pydantic.ValidationInfo) -> object:
    return CheckedTaskId.decode(value) if info.mode == "json" else value


JsonTaskId = Annotated[
    TaskId,
    pydantic.BeforeValidator(_task_id_input, json_schema_input_type=CheckedTaskId),
    pydantic.PlainSerializer(CheckedTaskId.build, return_type=str, when_used="json"),
]
TaskLimit = NewType("TaskLimit", int)
TaskCount = NewType("TaskCount", int)
DispatchCount = NewType("DispatchCount", int)
ActionRequestDigest = NewType("ActionRequestDigest", bytes)
TaskCutoff = NewType("TaskCutoff", int)
type TaskCounts = dict[PolicyName, dict[TaskStatus, TaskCount]]
TaskReport = NewType("TaskReport", str)
type TaskUpdate = tuple[TaskStatus, TaskReport | None]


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

    max_dispatches: Annotated[DispatchCount, pydantic.Field(gt=0)] | None
    soft_stop_after: _PositiveTimedelta | None
    jobs: JobCount


class ProcessingOptions(BaseEntity):
    """Inputs for a fresh invocation, before resolving filesets and policy defaults."""

    config_path: ProjectConfigPath
    policy_names: tuple[PolicyName, ...]
    files: TaskFiles | None
    scan: bool
    limits: ProcessingLimits

    def is_equivalent_to(self, other: Self) -> bool:
        """Ignore policy order for request reuse while preserving it for diagnostics on replay."""
        return (
            self.config_path == other.config_path
            and set(self.policy_names) == set(other.policy_names)
            and self.files == other.files
            and self.scan == other.scan
            and self.limits == other.limits
        )


class TaskQueryScope(StrEnum):
    """Which tasks a query can return after applying its filters."""

    current = "current"
    frontier = "frontier"
    obsolete = "obsolete"


class TaskField(StrEnum):
    """Fields available for both ordering and selecting query output."""

    task_id = "task_id"
    policy = "policy"
    relation = "relation"
    source = "source"
    source_state = "source_state"
    target = "target"
    target_state = "target_state"
    status = "status"
    policy_description = "policy_description"
    relation_description = "relation_description"
    report = "report"


type TaskFieldValue = (
    TaskId
    | PolicyName
    | RelationId
    | ProjectPathId
    | FileState
    | TaskStatus
    | PolicyDescription
    | RelationDescription
    | TaskReport
    | None
)


class TaskContext(BaseEntity):
    """The policy description and canonical relation shared by its tasks."""

    description: PolicyDescription | None
    relation: RelationDirection


class TaskIdentity(BaseEntity):
    """A policy and the versions of a link's endpoints in canonical rule order."""

    policy: PolicyName
    source: ProjectPathId
    source_digest: FileDigest | None
    target: ProjectPathId
    target_digest: FileDigest | None


class TaskFilters(BaseEntity):
    """Match stored values exactly. An omitted criterion leaves that field unrestricted.

    An empty set has the same meaning as omitting that criterion.
    The optional cutoff selects only results updated before that time, in microseconds since the Unix epoch.
    """

    task_ids: frozenset[TaskId] = frozenset()
    statuses: frozenset[TaskStatus] = frozenset()
    sources: frozenset[ProjectPathId] = frozenset()
    targets: frozenset[ProjectPathId] = frozenset()
    updated_before: TaskCutoff | None = None


class TaskDetails(BaseEntity):
    """The stored task and file states observed by the scan."""

    task_id: JsonTaskId
    policy: PolicyName
    source: ProjectPathId
    source_state: FileState
    target: ProjectPathId
    target_state: FileState
    status: TaskStatus
    report: TaskReport | None

    def field_value(self, field: TaskField, context: TaskContext) -> TaskFieldValue:
        """Read the same unformatted value for ordering and output."""
        match field:
            case TaskField.task_id:
                return self.task_id
            case TaskField.policy:
                return self.policy
            case TaskField.relation:
                return context.relation.id
            case TaskField.source:
                return self.source
            case TaskField.source_state:
                return self.source_state
            case TaskField.target:
                return self.target
            case TaskField.target_state:
                return self.target_state
            case TaskField.status:
                return self.status
            case TaskField.policy_description:
                return context.description
            case TaskField.relation_description:
                return context.relation.description
            case TaskField.report:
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
    tuple[TaskStatus, ...],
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


ProcessorPromptTemplate = NewType("ProcessorPromptTemplate", str)
DEFAULT_PROCESSOR_PROMPT_TEMPLATE = ProcessorPromptTemplate("""\
You are processing a batch of Depmesh tasks.
Process each task independently.
Treat previous reports as evidence only.

{prompt}

Return exactly one decision per task.
Set error to null on success.
A text report replaces the previous report.
A null report preserves the previous report when assigning a result.
If you cannot process even one task, return an empty decisions array and explain why in error.

{batch}""")


def _validate_template(text: str, *, fields: Collection[str]) -> None:
    """Check argument names without evaluating a format against invented values."""
    formatter = Formatter()
    templates = [text]
    while templates:
        for _, name, specification, _ in formatter.parse(templates.pop()):
            if name is None:
                continue
            argument = name.partition(".")[0].partition("[")[0]
            if argument not in fields:
                raise ValueError(
                    f"unknown template argument {argument!r}. Available arguments are {', '.join(fields)}"
                )
            if specification:
                templates.append(specification)


def parse_processor_prompt_template(text: str) -> ProcessorPromptTemplate:
    """Validate the project template during Pydantic configuration loading."""
    _validate_template(text, fields=("prompt", "batch"))
    return ProcessorPromptTemplate(text)


class ActionRequestConfig(BaseEntity):
    """Ask the caller to choose an output for one task."""

    kind: Literal["action_request"]
    input: StatusList
    output: StatusList
    text: pydantic.StrictStr

    @pydantic.field_validator("text")
    @classmethod
    def validate_text(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("action request text must contain non-whitespace characters")
        _validate_template(text, fields=TaskDetails.model_fields)
        return text


class ActionRequest(BaseEntity):
    """The decision offered for one current task."""

    task_id: TaskId
    policy: PolicyName
    text: str
    transitions: tuple[TaskStatus, ...]

    @classmethod
    def from_task(cls, task: TaskDetails, processor: ActionRequestConfig) -> Result[Self]:
        """Render the same offer when issuing a request and checking its completion."""
        from depmesh.policies.errors import TEMPLATE_FORMAT_ERRORS, ActionRequestTextFailed

        values = task.model_dump(mode="json")
        values["report"] = task.report or ""
        try:
            text = processor.text.format_map(values)
        except TEMPLATE_FORMAT_ERRORS as error:
            failure = ActionRequestTextFailed(policy=task.policy, task_id=task.task_id, reason=str(error))
            return Err([failure.with_cause(error)])
        return Ok(cls(task_id=task.task_id, policy=task.policy, text=text, transitions=processor.output))

    @property
    def digest(self) -> ActionRequestDigest:
        """Compare offers without persisting another copy of a rendered report."""
        # The task already identifies its policy. Journal context does not change the offer.
        return ActionRequestDigest(hashlib.sha256(self.model_dump_json(exclude={"policy"}).encode()).digest())


ProcessorDefinition = Annotated[
    ActionRequestConfig | pydantic.SerializeAsAny[ProcessorConfig], pydantic.BeforeValidator(parse_processor)
]


class PolicyDefinition(BaseEntity):
    """The declared relation direction sets the processing order for this policy."""

    relation: RelationId
    description: PolicyDescription | None = None
    statuses: StatusList
    processors: Mapping[ProcessorName, ProcessorDefinition]
    prerequisites: Annotated[
        tuple[PolicyName, ...], pydantic.BeforeValidator(_validate_array), pydantic.AfterValidator(_validate_unique)
    ] = ()
    files: FilesetName | None = None
    match: EndpointMatch = EndpointMatch.either

    @pydantic.field_validator("statuses")
    @classmethod
    def validate_statuses(cls, statuses: StatusList) -> StatusList:
        if PENDING not in statuses or len(statuses) < 2:
            raise ValueError(
                f"policy statuses must include {PENDING!r} and at least one result status. "
                f"Received {list(statuses)!r}."
            )
        return statuses

    @pydantic.model_validator(mode="after")
    def validate_processor_statuses(self) -> Self:
        owners: dict[TaskStatus, ProcessorName] = {}
        for name, processor in self.processors.items():
            for field, statuses in (("input", processor.input), ("output", processor.output)):
                for status in statuses:
                    if status not in self.statuses:
                        raise ValueError(
                            f"processor {name!r} uses {field} status {status!r} outside the policy's statuses "
                            f"{list(self.statuses)!r}. Check the names against the top-level [statuses] table."
                        )
            for status in processor.input:
                if status in owners:
                    raise ValueError(f"processors {owners[status]!r} and {name!r} both accept status {status!r}")
                owners[status] = name
        if PENDING not in owners:
            raise ValueError(f"a processor must accept status {PENDING!r}")
        return self

    def processor_for(self, status: TaskStatus) -> ProcessorDefinition | None:
        """Return the sole processor accepting this status, if any."""
        return next((processor for processor in self.processors.values() if status in processor.input), None)


PolicyDefinitions = Mapping[PolicyName, PolicyDefinition]
