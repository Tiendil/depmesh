from enum import StrEnum
from typing import Annotated, NewType

import pydantic
from llm_tool_cli.core.entities import BaseEntity

from depmesh.checks.entities import RecordCount, RecordId, RecordLimit

DispatchCount = NewType("DispatchCount", int)
BatchCount = NewType("BatchCount", int)


class ProcessingLimits(BaseEntity):
    """Bounds for one invocation. With no bounds, the whole selection can advance."""

    at_most: Annotated[RecordLimit, pydantic.Field(gt=0)] | None
    max_dispatches: Annotated[DispatchCount, pydantic.Field(gt=0)] | None
    frontier: bool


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
