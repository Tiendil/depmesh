"""Schedule concurrent batches on the current processing frontier."""

from collections.abc import Iterable, Set
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from time import monotonic
from typing import assert_never

from llm_tool_cli.core.errors import EnvironmentErrors
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh.check_records import apply_decisions, processing_frontier
from depmesh.check_records.entities import ResolvedRecordSelection
from depmesh.checks import BUILTIN_PROCESSORS, processor_module_name
from depmesh.checks.entities import (
    ActionRequestConfig,
    ActionRequestId,
    BatchPolicy,
    ProcessorConfig,
    ProcessorDefinition,
    RecordCount,
    RecordDetails,
    RecordId,
)
from depmesh.processing.entities import (
    ActionRequest,
    BatchCount,
    BatchDecisions,
    DispatchCount,
    ProcessingLimits,
    ProcessingResult,
)
from depmesh.processing.processors import dispatch

type _ActiveBatches = dict[Future[Result[BatchDecisions]], tuple[ProcessorConfig, list[RecordDetails]]]


@unwrap_to_error
def process(
    *,
    limits: ProcessingLimits,
    selection: ResolvedRecordSelection,
) -> Result[ProcessingResult]:
    """Keep record selection, work limits and commits on the coordinating thread."""
    admitted: set[RecordId] = set()
    initial_ids: set[RecordId] | None = None
    deadline: float | None = None
    dispatches = batches = 0
    active: _ActiveBatches = {}
    with ThreadPoolExecutor(max_workers=limits.jobs) as pool:
        while True:
            listing = processing_frontier(selection=selection)
            if listing.is_err():
                drained = _finish_batches(active, drain=True)
                return Err([*(drained.err() or []), *listing.unwrap_err()])

            frontier = listing.unwrap()
            request = next(
                ((record, processor) for record, processor in frontier if isinstance(processor, ActionRequestConfig)),
                None,
            )
            if request is not None:
                if active:
                    _finish_batches(active, drain=True).unwrap()
                    continue  # Choose the first request in frontier order after the last commit.
                break

            if limits.frontier and initial_ids is None:
                initial_ids = {record.record_id for record, _ in frontier}
            # Active records still block their dependents. Exclude them only when forming batches.
            busy = {record.record_id for _, batch in active.values() for record in batch}
            while len(active) < limits.jobs:
                available = (entry for entry in frontier if entry[0].record_id not in busy)
                selected = _next_batch(available, initial_ids, admitted, dispatches, limits)
                if selected is None or any(future.done() for future in active):
                    break
                if limits.launch_window is not None:
                    if deadline is None:
                        deadline = monotonic() + limits.launch_window.total_seconds()
                    elif monotonic() >= deadline:
                        break
                processor, batch = selected
                future = pool.submit(copy_context().run, dispatch, processor, batch)
                active[future] = selected
                busy.update(record.record_id for record in batch)
                admitted.update(record.record_id for record in batch)
                dispatches += len(batch)
                batches += 1

            if not active:
                break
            _finish_batches(active, drain=False).unwrap()

    action_request = None
    if request is not None:
        record, config = request
        action_request = ActionRequest(
            action_request_id=ActionRequestId.build(record.record_id),
            text=config.render(record),
            transitions=config.output,
        )
    return Ok(
        ProcessingResult(
            records_processed=RecordCount(len(admitted)),
            dispatches=DispatchCount(dispatches),
            batches=BatchCount(batches),
            frontier_size=RecordCount(len(frontier)),
            action_request=action_request,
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
            saved = apply_decisions(
                batch,
                decisions.unwrap(),
                verify_files=processor_module_name(processor.kind) != f"{BUILTIN_PROCESSORS}.constant",
            )
            if saved.is_err():
                failures[index] = saved.unwrap_err()
        if not drain and not failures:
            break

    if failures:
        return Err([error for index in sorted(failures) for error in failures[index]])
    return Ok(None)


def _next_batch(
    ready: Iterable[tuple[RecordDetails, ProcessorDefinition]],
    initial_ids: Set[RecordId] | None,
    admitted: Set[RecordId],
    dispatches: int,
    limits: ProcessingLimits,
) -> tuple[ProcessorConfig, list[RecordDetails]] | None:
    """The first eligible record determines the check, processor and grouping for this batch."""
    processor = None
    batch: list[RecordDetails] = []
    distinct = len(admitted)
    for record, candidate in ready:
        if limits.max_dispatches is not None and dispatches + len(batch) >= limits.max_dispatches:
            break
        if initial_ids is not None and record.record_id not in initial_ids:
            continue
        is_new = record.record_id not in admitted
        if is_new and limits.at_most is not None and distinct >= limits.at_most:
            continue
        if processor is None:
            assert isinstance(candidate, ProcessorConfig)  # Requests pause scheduling before batch selection.
            processor = candidate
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
