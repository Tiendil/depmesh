from enum import StrEnum
from typing import Annotated, NewType, Self

import pydantic
from llm_tool_cli.core.entities import BaseEntity

from depmesh.checks.entities import PENDING, CheckReport, CheckStatus, RecordCount, RecordId, RecordLimit

DispatchCount = NewType("DispatchCount", int)
BatchCount = NewType("BatchCount", int)
JobCount = NewType("JobCount", int)


class ProcessingLimits(BaseEntity):
    """Bounds for one invocation. With no bounds, the whole selection can advance."""

    at_most: Annotated[RecordLimit, pydantic.Field(gt=0)] | None
    max_dispatches: Annotated[DispatchCount, pydantic.Field(gt=0)] | None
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


class CommandDecision(BaseEntity):
    """One external decision. Only omission can request preservation of a report."""

    record_id: Annotated[RecordId, pydantic.Field(strict=True, gt=0)]
    status: CheckStatus
    report: CheckReport | None = None

    @pydantic.model_validator(mode="after")
    def validate_report(self) -> Self:
        if "report" in self.model_fields_set:
            if self.report is None:
                raise ValueError("supply report as text or omit it")
            if self.status == PENDING:
                raise ValueError("omit report when returning to pending")
        return self
