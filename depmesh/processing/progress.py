"""Count work and report events for one processing invocation."""

from collections.abc import Collection, Sequence

from llm_tool_cli.output import output

from depmesh.policies.entities import (
    ActionRequest,
    ActionRequestId,
    CheckedTaskId,
    DispatchCount,
    JobCount,
    PolicyName,
    ProcessingLimits,
    ProcessorConfig,
    ProcessorName,
    TaskCount,
    TaskDetails,
    TaskId,
    TaskStatus,
)
from depmesh.processing.entities import BatchCount, ProcessingResult, StopReason
from depmesh.tasks.entities import FrontierListing, ScanResult


class ProcessingProgress:
    """Track one run on the coordinator thread, through issuance of any action request."""

    __slots__ = (
        "_task_ids",
        "_processors",
        "_dispatches",
        "_batches",
        "_completed",
        "_next_report",
        "_above_jobs",
        "_waiting",
    )

    def __init__(self) -> None:
        self._task_ids: set[TaskId] = set()
        self._processors: set[tuple[PolicyName, ProcessorName]] = set()
        self._dispatches = 0
        self._batches = 0
        self._completed = 0
        self._next_report = 1
        self._above_jobs: bool | None = None
        self._waiting = False

    @property
    def dispatches(self) -> DispatchCount:
        """Each task counts toward the dispatch limit as soon as its batch starts."""
        return DispatchCount(self._dispatches)

    def started(self, policies: Collection[PolicyName], limits: ProcessingLimits, *, scan: bool) -> None:
        settings = [f"jobs={limits.jobs}", f"scan={scan}"]
        if limits.max_dispatches is not None:
            settings.append(f"max_dispatches={limits.max_dispatches}")
        if limits.soft_stop_after is not None:
            settings.append(f"soft_stop_after={limits.soft_stop_after}")
        output.get().journal(f"Processing {', '.join(policies)} ({', '.join(settings)})", actor_id="depmesh")

    def scan_completed(self, stats: ScanResult) -> None:
        output.get().journal(
            f"Scan complete (files_examined={stats.files_examined}, tasks_created={stats.tasks_created}, "
            f"tasks_removed={stats.tasks_removed})",
            actor_id="depmesh",
        )

    def batch_started(self, name: ProcessorName, processor: ProcessorConfig, batch: Sequence[TaskDetails]) -> None:
        """Record a submitted batch before forwarding its processor's first announcement."""
        self._task_ids.update(task.task_id for task in batch)
        self._dispatches += len(batch)
        self._batches += 1
        policy = batch[0].policy
        if (policy, name) in self._processors:
            return
        self._processors.add((policy, name))
        output.get().journal(f"Started {policy}.{name} ({processor.kind})", actor_id="depmesh")

    def batch_processed(self) -> None:
        """Count each handled result. The next frontier supplies the updated unresolved count."""
        self._completed += 1

    def frontier_updated(self, listing: FrontierListing, *, jobs: JobCount, stopping: bool) -> None:
        """Combine milestones crossed together, including while waiting for active batches."""
        if self._above_jobs is None:
            self._above_jobs = listing.unresolved > jobs
            output.get().journal(
                f"Selection (selected={listing.selected}, unresolved={listing.unresolved}, "
                f"frontier={len(listing.ready)})",
                actor_id="depmesh",
            )
            return

        approaching_end = self._above_jobs and listing.unresolved <= jobs
        if self._completed < self._next_report and not approaching_end:
            return

        # A single frontier update can cover several powers of two.
        self._next_report = 1 << self._completed.bit_length()
        if approaching_end:
            self._above_jobs = False

        # The first wait and the final outcome already include these counts.
        if not listing.ready or (stopping and (not self._waiting or self._completed == self._batches)):
            return
        output.get().journal(f"Progress ({self._counts(listing.unresolved)})", actor_id="depmesh")

    def waiting(self, reason: StopReason, unresolved: TaskCount) -> None:
        if self._waiting:
            return
        self._waiting = True
        output.get().journal(f"Waiting for active batches ({self._counts(unresolved)}, {reason})", actor_id="depmesh")

    def _counts(self, unresolved: TaskCount) -> str:
        active = self._batches - self._completed
        return f"completed_batches={self._completed}, active_batches={active}, unresolved={unresolved}"

    def waiting_after_failure(self) -> None:
        active = self._batches - self._completed
        if not active:
            return
        output.get().journal(
            f"Waiting for active batches (active_batches={active}, processing failed)", actor_id="depmesh"
        )

    def result(self, listing: FrontierListing, action_request: ActionRequest | None) -> ProcessingResult:
        """Snapshot the work counts and final frontier before issuing any request."""
        return ProcessingResult(
            tasks_processed=TaskCount(len(self._task_ids)),
            dispatches=self.dispatches,
            batches=BatchCount(self._batches),
            frontier_size=TaskCount(len(listing.ready)),
            unresolved=listing.unresolved,
            action_request=action_request,
        )

    def _totals(self, result: ProcessingResult | None) -> str:
        work = f"dispatches={self._dispatches}, batches={self._batches}"
        if result is None:
            return f"tasks_dispatched={len(self._task_ids)}, {work}"
        return (
            f"tasks_processed={result.tasks_processed}, {work}, "
            f"frontier={result.frontier_size}, unresolved={result.unresolved}"
        )

    def failed(self, result: ProcessingResult | None = None) -> None:
        """Only failures after scheduling have a final frontier."""
        output.get().journal(f"Processing failed ({self._totals(result)})", actor_id="depmesh")

    def finished(
        self, result: ProcessingResult, *, request_id: ActionRequestId | None, limits: ProcessingLimits
    ) -> None:
        """The runtime supplies the issued ID whenever the result contains a request."""
        if (request := result.action_request) is not None:
            outcome = (
                f"Processing paused for action request {request_id} "
                f"on {request.policy} task {CheckedTaskId.build(request.task_id)}"
            )
        elif not result.frontier_size:
            outcome = "Processing finished"
        elif result.dispatches == limits.max_dispatches:
            outcome = "Processing paused at the dispatch limit"
        else:
            outcome = "Processing paused at the soft stop"
        output.get().journal(f"{outcome} ({self._totals(result)})", actor_id="depmesh")

    @staticmethod
    def action_request_completed(request_id: ActionRequestId, status: TaskStatus) -> None:
        """Report a committed decision even when there is no continuation."""
        output.get().journal(f"Completed action request {request_id} with status {status!r}", actor_id="depmesh")
