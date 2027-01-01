from enum import StrEnum
from typing import Annotated, ClassVar, NewType, Self

import pydantic
from llm_tool_cli.core.entities import BaseEntity

from depmesh.policies.entities import (
    PENDING,
    ActionRequest,
    DispatchCount,
    TaskCount,
    TaskId,
    TaskReport,
    TaskStatus,
    TaskUpdate,
)

BatchCount = NewType("BatchCount", int)
type BatchDecisions = dict[TaskId, TaskUpdate]


class StopReason(StrEnum):
    """Why the scheduler stopped dispatching while batches were active."""

    action_request = "action request ready"
    dispatch_limit = "dispatch limit reached"
    soft_stop = "soft stop reached"


class ProcessingResult(BaseEntity):
    """Committed work and the first request on the remaining frontier."""

    tasks_processed: TaskCount
    dispatches: DispatchCount
    batches: BatchCount
    frontier_size: TaskCount
    unresolved: TaskCount
    action_request: ActionRequest | None


class ProcessorDecision(BaseEntity):
    """One decision returned by a processor module."""

    model_config = pydantic.ConfigDict(revalidate_instances="always")
    unit: ClassVar[str] = "decision"
    task_id: Annotated[TaskId, pydantic.Field(strict=True, gt=0)]
    status: TaskStatus
    report: TaskReport | None

    @pydantic.model_validator(mode="after")
    def validate_pending(self) -> Self:
        if self.status == PENDING and self.report is not None:
            raise ValueError("a pending task cannot carry a report")
        return self

    @pydantic.field_validator("report")
    @classmethod
    def validate_report_text(cls, value: TaskReport | None) -> TaskReport | None:
        if value is not None:
            # Escaped unpaired surrogates survive JSON decoding but cannot be stored as UTF-8.
            value.encode("utf-8")
        return value
