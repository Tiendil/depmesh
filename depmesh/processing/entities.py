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


class ProcessorDecision(BaseEntity):
    """One decision from an external assessment."""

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


class CommandDecision(ProcessorDecision):
    """Only omission can request preservation of a report in JSON Lines."""

    report: CheckReport | None = None

    @pydantic.model_validator(mode="after")
    def validate_report(self) -> Self:
        if "report" in self.model_fields_set and self.report is None:
            raise ValueError("supply report as text or omit it")
        return self


class CodexResponse(BaseEntity):
    decisions: list[ProcessorDecision]
    error: str | None

    @pydantic.model_validator(mode="after")
    def validate_failure(self) -> Self:
        if self.error is not None:
            if not self.error.strip() or self.decisions:
                raise ValueError("an assessment failure requires a reason and no decisions")
            self.error.encode("utf-8")
        return self
