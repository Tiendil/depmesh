"""Schedule concurrent batches on the current processing frontier."""

from collections.abc import Iterable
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
    ProcessingLimits,
    ProcessorConfig,
    ProcessorDefinition,
    TaskDetails,
)
from depmesh.processing.entities import BatchDecisions, ProcessingResult, StopReason
from depmesh.processing.processors import dispatch
from depmesh.processing.progress import ProcessingProgress
from depmesh.tasks import apply_decisions, load_processing_state, processing_frontier
from depmesh.tasks import scan as scan_tasks
from depmesh.tasks.entities import ProcessingState, ResolvedTaskSelection
from depmesh.workspace import workspace

type _ActiveBatches = dict[Future[Result[BatchDecisions]], tuple[ProcessorConfig, list[TaskDetails]]]


@unwrap_to_error
def process(
    *,
    limits: ProcessingLimits,
    selection: ResolvedTaskSelection,
    progress: ProcessingProgress,
    scan: bool = False,
) -> Result[ProcessingResult]:
    """Advance stored tasks, counting any requested scan toward the soft stop.

    Save valid results from active batches before returning an expected error.
    Unexpected exceptions propagate without that guarantee.
    The caller supplies a fresh progress tracker and calls failed() on an expected error
    or finished() on success after issuing any action request.
    """
    deadline = monotonic() + limits.soft_stop_after.total_seconds() if limits.soft_stop_after is not None else None
    _, policies = selection
    progress.started(policies.keys(), limits, scan=scan)
    if scan:
        progress.scan_completed(scan_tasks(selection=selection).unwrap())

    state = load_processing_state(selection=selection).unwrap()
    active: _ActiveBatches = {}
    stop_reason = None
    with ThreadPoolExecutor(max_workers=limits.jobs) as pool:
        while True:
            frontier = processing_frontier(state)
            if frontier.is_err():
                progress.waiting_after_failure()
                drained = _finish_batches(active, state=state, progress=progress, drain=True)
                return Err([*(drained.err() or []), *frontier.unwrap_err()])

            listing = frontier.unwrap()
            # Choose the first request again after the last active batch commits.
            request = next(
                ((task, proc) for task, proc in listing.ready if isinstance(proc, ActionRequestConfig)),
                None,
            )
            if request is not None:
                stop_reason = StopReason.action_request
            elif deadline is not None and monotonic() >= deadline:
                stop_reason = StopReason.soft_stop
            progress.frontier_updated(listing, jobs=limits.jobs, stopping=stop_reason is not None)
            if not listing.ready or (stop_reason is not None and not active):
                break

            # Active tasks still block their dependents. Exclude them only when forming batches.
            busy = {task.task_id for _, batch in active.values() for task in batch}
            while stop_reason is None and len(active) < limits.jobs:
                available = (entry for entry in listing.ready if entry[0].task_id not in busy)
                selected = _next_batch(available, progress.dispatches, limits)
                if selected is None or any(future.done() for future in active):
                    break
                processor, batch = selected
                processors = workspace.get().policies[batch[0].policy].processors
                name = next(key for key, definition in processors.items() if definition == processor)
                # Forwarding a progress event can itself take us past the deadline.
                if deadline is not None and monotonic() >= deadline:
                    stop_reason = StopReason.soft_stop
                    break
                future = pool.submit(copy_context().run, dispatch, name, processor, batch)
                active[future] = selected
                busy.update(task.task_id for task in batch)
                progress.batch_started(name, processor, batch)
                if progress.dispatches == limits.max_dispatches:
                    stop_reason = StopReason.dispatch_limit

            if not active:
                break
            if stop_reason is not None:
                progress.waiting(stop_reason, listing.unresolved)
            _finish_batches(active, state=state, progress=progress, drain=False).unwrap()

    action_request = ActionRequest.from_task(*request).unwrap() if request is not None else None
    return Ok(progress.result(listing, action_request))


def _finish_batches(
    active: _ActiveBatches, *, state: ProcessingState, progress: ProcessingProgress, drain: bool
) -> Result[None]:
    """Commit available decisions and finish all active batches on an expected error."""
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
            else:
                saved = apply_decisions(
                    batch,
                    decisions.unwrap(),
                    state=state,
                    verify_files=processor_module_name(processor.kind) != f"{BUILTIN_PROCESSORS}.constant",
                )
                if saved.is_err():
                    failures[index] = saved.unwrap_err()
            progress.batch_processed()
        if not drain:
            if not failures:
                break
            progress.waiting_after_failure()
            drain = True

    if failures:
        return Err([error for index in sorted(failures) for error in failures[index]])
    return Ok(None)


def _next_batch(
    ready: Iterable[tuple[TaskDetails, ProcessorDefinition]],
    dispatches: int,
    limits: ProcessingLimits,
) -> tuple[ProcessorConfig, list[TaskDetails]] | None:
    """The first eligible task determines the policy, processor and grouping for this batch."""
    processor = None
    batch: list[TaskDetails] = []
    for task, candidate in ready:
        if limits.max_dispatches is not None and dispatches + len(batch) >= limits.max_dispatches:
            break
        if processor is None:
            assert isinstance(candidate, ProcessorConfig)  # Requests pause scheduling before batch selection.
            processor = candidate
        elif task.policy != batch[0].policy or task.status not in processor.input:
            continue
        elif not _same_group(processor.batch_by, batch[0], task):
            continue
        batch.append(task)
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
