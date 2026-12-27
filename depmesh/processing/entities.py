from enum import StrEnum
from typing import Annotated, ClassVar, NewType, Self

import pydantic
from llm_tool_cli.core.entities import BaseEntity

from depmesh.checks.entities import (
    PENDING,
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


class ProcessingOutcome(StrEnum):
    completed = "completed"
    stopped = "stopped"
    limited = "limited"
    blocked = "blocked"


class ProcessingResult(BaseEntity):
    """Committed work and any frontier IDs needing the caller's attention."""

    outcome: ProcessingOutcome
    records_processed: RecordCount
    dispatches: DispatchCount
    batches: BatchCount
    record_ids: tuple[RecordId, ...]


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
