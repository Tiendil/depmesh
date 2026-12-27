"""Schedule concurrent batches on the current processing frontier."""

from collections.abc import Iterable, Sequence, Set
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from typing import assert_never

from llm_tool_cli.core.errors import EnvironmentErrors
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

type _Decisions = dict[RecordId, RecordUpdate]
type _ActiveBatches = dict[Future[Result[_Decisions]], tuple[ProcessorDefinition, list[RecordDetails]]]


@unwrap_to_error
def process(
    *,
    limits: ProcessingLimits,
    selection: RecordSelection | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    stop_on: Set[CheckStatus] = frozenset(),
) -> Result[ProcessingResult]:
    """Keep record selection, work limits and commits on the coordinating thread."""
    admitted: set[RecordId] = set()
    initial_ids: set[RecordId] | None = None
    dispatches = batches = 0
    active: _ActiveBatches = {}
    with ThreadPoolExecutor(max_workers=limits.jobs) as pool:
        while True:
            listing = processing_frontier(
                selection=selection, check_names=check_names, relation_filters=relation_filters, stop_on=stop_on
            )
            if listing.is_err():
                drained = _finish_batches(active, drain=True)
                return Err([*(drained.err() or []), *listing.unwrap_err()])

            frontier = listing.unwrap()
            attention = tuple(record.record_id for record, action in frontier if action == FrontierAction.stop)
            if not frontier:
                outcome = ProcessingOutcome.completed
                break
            if attention:
                if active:
                    _finish_batches(active, drain=True).unwrap()
                    continue  # Report every stop on the frontier after the last commit.
                outcome = ProcessingOutcome.stopped
                break
            ready = [record for record, action in frontier if action == FrontierAction.process]
            if not ready:
                outcome = ProcessingOutcome.blocked
                attention = tuple(record.record_id for record, _ in frontier)
                break

            if limits.frontier and initial_ids is None:
                initial_ids = {record.record_id for record, _ in frontier}
            # Active records still block their dependents. Exclude them only when forming batches.
            busy = {record.record_id for _, batch in active.values() for record in batch}
            while len(active) < limits.jobs:
                available = (record for record in ready if record.record_id not in busy)
                selected = _next_batch(available, initial_ids, admitted, dispatches, limits)
                if selected is None or any(future.done() for future in active):
                    break
                processor, batch = selected
                future = pool.submit(copy_context().run, _dispatch, processor, batch)
                active[future] = selected
                busy.update(record.record_id for record in batch)
                admitted.update(record.record_id for record in batch)
                dispatches += len(batch)
                batches += 1

            if not active:
                outcome = ProcessingOutcome.limited
                break
            _finish_batches(active, drain=False).unwrap()

    return Ok(
        ProcessingResult(
            outcome=outcome,
            records_processed=RecordCount(len(admitted)),
            dispatches=DispatchCount(dispatches),
            batches=BatchCount(batches),
            record_ids=attention,
        )
    )


def _finish_batches(active: _ActiveBatches, *, drain: bool) -> Result[None]:
    """Commit available decisions independently. On failure, finish all active batches in the same call."""
    dispatch_order = tuple(active)
    failures: dict[int, EnvironmentErrors] = {}
    while active:
        finished, _ = wait(active, return_when=FIRST_COMPLETED)
        for index, future in enumerate(dispatch_order):
            if future not in finished:
                continue
            processor, batch = active.pop(future)
            decisions = future.result()
            if decisions.is_err():
                failures[index] = decisions.unwrap_err()
                continue
            saved = apply_decisions(batch, decisions.unwrap(), verify_files=isinstance(processor, CommandProcessor))
            if saved.is_err():
                failures[index] = saved.unwrap_err()
        if not drain and not failures:
            break

    if failures:
        return Err([error for index in sorted(failures) for error in failures[index]])
    return Ok(None)


def _next_batch(
    ready: Iterable[RecordDetails],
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


def _dispatch(processor: ProcessorDefinition, batch: Sequence[RecordDetails]) -> Result[_Decisions]:
    """Run the processor using the invocation's workspace and project settings without accessing storage."""
    if isinstance(processor, ConstantProcessor):
        return Ok({record.record_id: (processor.output[0], None) for record in batch})

    first = batch[0]
    check = workspace.get().checks[first.check]
    name = next(name for name, definition in check.processors.items() if definition == processor)
    if isinstance(processor, CommandProcessor):
        return run_command(name, processor, batch)

    return Err(
        [
            UnsupportedProcessor(
                check=first.check, processor=name, processor_kind=processor.kind, record_id=first.record_id
            )
        ]
    )
