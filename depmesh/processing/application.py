"""Schedule concurrent batches on the current processing frontier."""

from collections.abc import Iterable, Set
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from time import monotonic
from typing import assert_never

from llm_tool_cli.core.errors import EnvironmentErrors
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh.policies import BUILTIN_PROCESSORS, processor_module_name
from depmesh.policies.entities import (
    ActionRequest,
    ActionRequestConfig,
    BatchPolicy,
    DispatchCount,
    ProcessingLimits,
    ProcessorConfig,
    ProcessorDefinition,
    TaskCount,
    TaskDetails,
    TaskId,
)
from depmesh.processing.entities import BatchCount, BatchDecisions, ProcessingResult
from depmesh.processing.processors import dispatch
from depmesh.tasks import apply_decisions, processing_frontier
from depmesh.tasks.entities import ResolvedTaskSelection

type _ActiveBatches = dict[Future[Result[BatchDecisions]], tuple[ProcessorConfig, list[TaskDetails]]]


@unwrap_to_error
def process(
    *,
    limits: ProcessingLimits,
    selection: ResolvedTaskSelection,
) -> Result[ProcessingResult]:
    """Keep task selection, work limits and commits on the coordinating thread."""
    admitted: set[TaskId] = set()
    initial_ids: set[TaskId] | None = None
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
                ((task, processor) for task, processor in frontier if isinstance(processor, ActionRequestConfig)),
                None,
            )
            if request is not None:
                if active:
                    _finish_batches(active, drain=True).unwrap()
                    continue  # Choose the first request in frontier order after the last commit.
                break

            if limits.frontier and initial_ids is None:
                initial_ids = {task.task_id for task, _ in frontier}
            # Active tasks still block their dependents. Exclude them only when forming batches.
            busy = {task.task_id for _, batch in active.values() for task in batch}
            while len(active) < limits.jobs:
                available = (entry for entry in frontier if entry[0].task_id not in busy)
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
                busy.update(task.task_id for task in batch)
                admitted.update(task.task_id for task in batch)
                dispatches += len(batch)
                batches += 1

            if not active:
                break
            _finish_batches(active, drain=False).unwrap()

    return Ok(
        ProcessingResult(
            tasks_processed=TaskCount(len(admitted)),
            dispatches=DispatchCount(dispatches),
            batches=BatchCount(batches),
            frontier_size=TaskCount(len(frontier)),
            action_request=ActionRequest.from_task(*request) if request is not None else None,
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
    ready: Iterable[tuple[TaskDetails, ProcessorDefinition]],
    initial_ids: Set[TaskId] | None,
    admitted: Set[TaskId],
    dispatches: int,
    limits: ProcessingLimits,
) -> tuple[ProcessorConfig, list[TaskDetails]] | None:
    """The first eligible task determines the policy, processor and grouping for this batch."""
    processor = None
    batch: list[TaskDetails] = []
    distinct = len(admitted)
    for task, candidate in ready:
        if limits.max_dispatches is not None and dispatches + len(batch) >= limits.max_dispatches:
            break
        if initial_ids is not None and task.task_id not in initial_ids:
            continue
        is_new = task.task_id not in admitted
        if is_new and limits.at_most is not None and distinct >= limits.at_most:
            continue
        if processor is None:
            assert isinstance(candidate, ProcessorConfig)  # Requests pause scheduling before batch selection.
            processor = candidate
        elif task.policy != batch[0].policy or task.status not in processor.input:
            continue
        elif not _same_group(processor.batch_by, batch[0], task):
            continue
        batch.append(task)
        distinct += is_new
        if processor.batch_by == BatchPolicy.pair or len(batch) == processor.max_batch_size:
            break
    return None if processor is None else (processor, batch)


def _same_group(grouping: BatchPolicy, first: TaskDetails, task: TaskDetails) -> bool:
    """Use canonical endpoints even for a policy declared with the reverse relation ID."""
    match grouping:
        case BatchPolicy.pair:
            return first.task_id == task.task_id
        case BatchPolicy.source:
            return first.source == task.source
        case BatchPolicy.target:
            return first.target == task.target
        case BatchPolicy.frontier:
            return True
    assert_never(grouping)
