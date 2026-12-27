"""Advance the processing frontier one batch at a time."""

from collections.abc import Sequence, Set
from typing import assert_never

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh.check_records import apply_decisions, processing_frontier
from depmesh.check_records.entities import FrontierAction
from depmesh.checks.entities import (
    BatchPolicy,
    CheckName,
    CheckStatus,
    CommandProcessor,
    ConstantProcessor,
    ProcessorDefinition,
    RecordCount,
    RecordDetails,
    RecordId,
    RecordSelection,
    RecordUpdate,
)
from depmesh.domain.entities import RelationId
from depmesh.processing.command import run_command
from depmesh.processing.entities import (
    BatchCount,
    DispatchCount,
    ProcessingLimits,
    ProcessingOutcome,
    ProcessingResult,
)
from depmesh.processing.errors import UnsupportedProcessor
from depmesh.workspace import workspace


@unwrap_to_error
def process(
    *,
    limits: ProcessingLimits,
    selection: RecordSelection | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    stop_on: Set[CheckStatus] = frozenset(),
) -> Result[ProcessingResult]:
    """Run selected processors against stored current records, committing each batch before selecting again."""
    admitted: set[RecordId] = set()
    initial_ids: set[RecordId] | None = None
    dispatches = batches = 0
    while True:
        frontier = processing_frontier(
            selection=selection, check_names=check_names, relation_filters=relation_filters, stop_on=stop_on
        ).unwrap()
        attention = tuple(record.record_id for record, action in frontier if action == FrontierAction.stop)
        if not frontier:
            outcome = ProcessingOutcome.completed
            break
        if attention:
            outcome = ProcessingOutcome.stopped
            break
        ready = [record for record, action in frontier if action == FrontierAction.process]
        if not ready:
            outcome = ProcessingOutcome.blocked
            attention = tuple(record.record_id for record, _ in frontier)
            break

        if limits.frontier and initial_ids is None:
            initial_ids = {record.record_id for record, _ in frontier}
        selected = _next_batch(ready, initial_ids, admitted, dispatches, limits)
        if selected is None:
            outcome = ProcessingOutcome.limited
            break
        processor, batch = selected
        _dispatch(processor, batch).unwrap()
        admitted.update(record.record_id for record in batch)
        dispatches += len(batch)
        batches += 1

    return Ok(
        ProcessingResult(
            outcome=outcome,
            records_processed=RecordCount(len(admitted)),
            dispatches=DispatchCount(dispatches),
            batches=BatchCount(batches),
            record_ids=attention,
        )
    )


def _next_batch(
    ready: Sequence[RecordDetails],
    initial_ids: Set[RecordId] | None,
    admitted: Set[RecordId],
    dispatches: int,
    limits: ProcessingLimits,
) -> tuple[ProcessorDefinition, list[RecordDetails]] | None:
    """The first eligible record determines the check, processor and grouping for this batch."""
    processor = None
    batch: list[RecordDetails] = []
    distinct = len(admitted)
    for record in ready:
        if limits.max_dispatches is not None and dispatches + len(batch) >= limits.max_dispatches:
            break
        if initial_ids is not None and record.record_id not in initial_ids:
            continue
        is_new = record.record_id not in admitted
        if is_new and limits.at_most is not None and distinct >= limits.at_most:
            continue
        if processor is None:
            processor = workspace.get().checks[record.check].processor_for(record.status)
            assert processor is not None  # The frontier classified this record as processable.
        elif record.check != batch[0].check or record.status not in processor.input:
            continue
        elif not _same_group(processor.batch_by, batch[0], record):
            continue
        batch.append(record)
        distinct += is_new
        if processor.batch_by == BatchPolicy.pair or len(batch) == processor.max_batch_size:
            break
    return None if processor is None else (processor, batch)


def _same_group(policy: BatchPolicy, first: RecordDetails, record: RecordDetails) -> bool:
    """Use canonical endpoints even for a check declared with the reverse relation ID."""
    match policy:
        case BatchPolicy.pair:
            return first.record_id == record.record_id
        case BatchPolicy.source:
            return first.source == record.source
        case BatchPolicy.target:
            return first.target == record.target
        case BatchPolicy.frontier:
            return True
    assert_never(policy)


@unwrap_to_error
def _dispatch(processor: ProcessorDefinition, batch: Sequence[RecordDetails]) -> Result[None]:
    """Validate the entire response before applying any decisions."""
    if isinstance(processor, ConstantProcessor):
        decisions: dict[RecordId, RecordUpdate] = {record.record_id: (processor.output[0], None) for record in batch}
        return apply_decisions(batch, decisions, verify_files=False)

    first = batch[0]
    check = workspace.get().checks[first.check]
    name = next(name for name, definition in check.processors.items() if definition == processor)
    if isinstance(processor, CommandProcessor):
        decisions = run_command(name, processor, batch).unwrap()
        return apply_decisions(batch, decisions, verify_files=True)

    return Err(
        [
            UnsupportedProcessor(
                check=first.check, processor=name, processor_kind=processor.kind, record_id=first.record_id
            )
        ]
    )
