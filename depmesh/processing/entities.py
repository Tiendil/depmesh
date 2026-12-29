from typing import Annotated, ClassVar, NewType, Self

import pydantic
from llm_tool_cli.core.entities import BaseEntity

from depmesh.checks.entities import (
    PENDING,
    ActionRequestId,
    CheckReport,
    CheckStatus,
    PositiveDuration,
    RecordCount,
    RecordId,
    RecordLimit,
    RecordUpdate,
)

DispatchCount = NewType("DispatchCount", int)
BatchCount = NewType("BatchCount", int)
JobCount = NewType("JobCount", int)
type BatchDecisions = dict[RecordId, RecordUpdate]


class ProcessingLimits(BaseEntity):
    """Bounds for one invocation. With no bounds, the whole selection can advance."""

    at_most: Annotated[RecordLimit, pydantic.Field(gt=0)] | None
    max_dispatches: Annotated[DispatchCount, pydantic.Field(gt=0)] | None
    launch_window: PositiveDuration | None
    frontier: bool
    jobs: Annotated[JobCount, pydantic.Field(strict=True, gt=0)]


class ActionRequest(BaseEntity):
    """A caller decision derived from a record and its current processor."""

    action_request_id: ActionRequestId
    text: str
    transitions: tuple[CheckStatus, ...]


class ProcessingResult(BaseEntity):
    """Committed work and the first request on the remaining frontier."""

    records_processed: RecordCount
    dispatches: DispatchCount
    batches: BatchCount
    frontier_size: RecordCount
    action_request: ActionRequest | None


class ProcessorDecision(BaseEntity):
    """One decision returned by a processor module."""

    model_config = pydantic.ConfigDict(revalidate_instances="always")
    unit: ClassVar[str] = "decision"
    record_id: Annotated[RecordId, pydantic.Field(strict=True, gt=0)]
    status: CheckStatus
    report: CheckReport | None

    @pydantic.model_validator(mode="after")
    def validate_pending(self) -> Self:
        if self.status == PENDING and self.report is not None:
            raise ValueError("a pending record cannot carry a report")
        return self

    @pydantic.field_validator("report")
    @classmethod
    def validate_report_text(cls, value: CheckReport | None) -> CheckReport | None:
        if value is not None:
            # Escaped unpaired surrogates survive JSON decoding but cannot be stored as UTF-8.
            value.encode("utf-8")
        return value
