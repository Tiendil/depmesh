from datetime import timedelta

import pytest
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.protocol.logic_cells.journal import JournalCell

from depmesh.domain.entities import FileState
from depmesh.lib.processors.constant import Config as ConstantConfig
from depmesh.policies.entities import (
    PENDING,
    ActionRequest,
    ActionRequestId,
    BatchPolicy,
    CheckedTaskId,
    DispatchCount,
    JobCount,
    PolicyName,
    ProcessingLimits,
    ProcessorKind,
    ProcessorName,
    TaskCount,
    TaskDetails,
    TaskId,
    TaskStatus,
)
from depmesh.processing import ProcessingProgress
from depmesh.processing.entities import StopReason
from depmesh.tasks.entities import FileCount, FrontierListing, ScanResult

LIMITS = ProcessingLimits(jobs=JobCount(2), max_dispatches=None, soft_stop_after=None)
NAME = ProcessorName("assess")
PROCESSOR = ConstantConfig(
    kind=ProcessorKind("constant"), input=(PENDING,), output=(TaskStatus("passed"),), batch_by=BatchPolicy.frontier
)
TASK = TaskDetails(
    task_id=TaskId(17),
    policy=PolicyName("audit"),
    source=ProjectPathId("@/src"),
    source_state=FileState.present,
    target=ProjectPathId("@/doc"),
    target_state=FileState.present,
    status=PENDING,
    report=None,
)


def listing(unresolved: int) -> FrontierListing:
    return FrontierListing(
        selected=TaskCount(10), unresolved=TaskCount(unresolved), ready=[(TASK, PROCESSOR)] if unresolved else []
    )


def messages(emitter: CollectingEmitter) -> list[str]:
    return [cell.content for cell in emitter.cells if isinstance(cell, JournalCell)]


class TestProcessingProgress:
    def test_started__identifies_policies_and_bounds(self, collected_output: CollectingEmitter) -> None:
        limits = LIMITS.replace(max_dispatches=DispatchCount(4), soft_stop_after=timedelta(minutes=1))

        ProcessingProgress().started((TASK.policy, PolicyName("review")), limits, scan=True)

        assert messages(collected_output) == [
            "Processing audit, review (jobs=2, scan=True, max_dispatches=4, soft_stop_after=0:01:00)"
        ]

    def test_scan_completed__reports_files_and_task_changes(self, collected_output: CollectingEmitter) -> None:
        stats = ScanResult(statuses_by_policy={}, files_examined=FileCount(7), tasks_created=3, tasks_removed=2)

        ProcessingProgress().scan_completed(stats)

        assert messages(collected_output) == ["Scan complete (files_examined=7, tasks_created=3, tasks_removed=2)"]

    def test_batch_started__reports_each_policy_processor_once(self, collected_output: CollectingEmitter) -> None:
        progress = ProcessingProgress()
        other = TASK.replace(task_id=TaskId(18), policy=PolicyName("review"))

        for task in (TASK, TASK, other):
            progress.batch_started(NAME, PROCESSOR, [task])
            progress.batch_processed()

        assert messages(collected_output) == ["Started audit.assess (constant)", "Started review.assess (constant)"]

    def test_dispatches__counts_each_task_when_its_batch_starts(self) -> None:
        progress = ProcessingProgress()
        assert progress.dispatches == 0

        progress.batch_started(NAME, PROCESSOR, [TASK, TASK.replace(task_id=TaskId(18))])

        assert progress.dispatches == 2

    def test_result__distinguishes_unique_tasks_dispatches_batches_and_blocked_tasks(self) -> None:
        progress = ProcessingProgress()
        second = TASK.replace(task_id=TaskId(18), source=ProjectPathId("@/src2"))
        progress.batch_started(NAME, PROCESSOR, [TASK, second])
        progress.batch_processed()
        progress.batch_started(NAME, PROCESSOR, [second])
        progress.batch_processed()

        result = progress.result(listing(4), None)

        assert progress.dispatches == 3
        assert (result.tasks_processed, result.dispatches, result.batches) == (2, 3, 2)
        assert (result.unresolved, result.frontier_size) == (4, 1)
        assert result.action_request is None

    def test_frontier_updated__reports_powers_of_two_and_the_first_drop_to_the_job_count(
        self, collected_output: CollectingEmitter
    ) -> None:
        progress = ProcessingProgress()
        progress.frontier_updated(listing(5), jobs=LIMITS.jobs, stopping=False)
        for remaining in (4, 3, 2, 1, 0):
            task = TASK.replace(task_id=TaskId(remaining + 1))
            progress.batch_started(NAME, PROCESSOR, [task])
            progress.batch_processed()
            progress.frontier_updated(listing(remaining), jobs=LIMITS.jobs, stopping=False)

        assert messages(collected_output) == [
            "Selection (selected=10, unresolved=5, frontier=1)",
            "Started audit.assess (constant)",
            "Progress (completed_batches=1, active_batches=0, unresolved=4)",
            "Progress (completed_batches=2, active_batches=0, unresolved=3)",
            "Progress (completed_batches=3, active_batches=0, unresolved=2)",
            "Progress (completed_batches=4, active_batches=0, unresolved=1)",
        ]

    def test__counts__distinguishes_finished_batches_from_active_batches(self) -> None:
        progress = ProcessingProgress()
        for number in range(3):
            progress.batch_started(NAME, PROCESSOR, [TASK.replace(task_id=TaskId(number + 1))])
        progress.batch_processed()

        assert progress._counts(TaskCount(7)) == "completed_batches=1, active_batches=2, unresolved=7"

    def test_waiting__combines_the_stop_and_milestone_once(self, collected_output: CollectingEmitter) -> None:
        progress = ProcessingProgress()
        progress.frontier_updated(listing(8), jobs=LIMITS.jobs, stopping=False)
        progress.batch_started(NAME, PROCESSOR, [TASK])
        progress.batch_started(NAME, PROCESSOR, [TASK.replace(task_id=TaskId(18))])
        progress.batch_processed()
        progress.frontier_updated(listing(7), jobs=LIMITS.jobs, stopping=True)

        progress.waiting(StopReason.soft_stop, TaskCount(7))
        progress.waiting(StopReason.soft_stop, TaskCount(7))

        assert messages(collected_output)[2:] == [
            "Waiting for active batches (completed_batches=1, active_batches=1, unresolved=7, soft stop reached)"
        ]

    def test_batch_processed__clears_the_last_active_batch(self, collected_output: CollectingEmitter) -> None:
        progress = ProcessingProgress()
        progress.batch_started(NAME, PROCESSOR, [TASK])

        progress.batch_processed()
        progress.waiting_after_failure()

        assert messages(collected_output) == ["Started audit.assess (constant)"]

    def test_waiting_after_failure__reports_outstanding_work(self, collected_output: CollectingEmitter) -> None:
        progress = ProcessingProgress()
        progress.batch_started(NAME, PROCESSOR, [TASK])
        progress.waiting_after_failure()

        assert messages(collected_output)[1:] == ["Waiting for active batches (active_batches=1, processing failed)"]

    def test__totals__only_includes_the_final_frontier_after_scheduling(self) -> None:
        progress = ProcessingProgress()
        progress.batch_started(NAME, PROCESSOR, [TASK])
        progress.batch_processed()
        result = progress.result(listing(4), None)

        assert progress._totals(None) == "tasks_dispatched=1, dispatches=1, batches=1"
        assert progress._totals(result) == "tasks_processed=1, dispatches=1, batches=1, frontier=1, unresolved=4"

    def test_failed__reports_dispatched_work(self, collected_output: CollectingEmitter) -> None:
        progress = ProcessingProgress()
        progress.batch_started(NAME, PROCESSOR, [TASK])
        progress.batch_processed()

        progress.failed()

        assert messages(collected_output)[1:] == ["Processing failed (tasks_dispatched=1, dispatches=1, batches=1)"]

    @pytest.mark.parametrize(
        ("remaining", "limits", "outcome"),
        [
            (0, LIMITS, "finished"),
            (3, LIMITS.replace(max_dispatches=DispatchCount(1)), "paused at the dispatch limit"),
            (2, LIMITS.replace(soft_stop_after=timedelta(seconds=1)), "paused at the soft stop"),
        ],
    )
    def test_finished__gives_the_reason_and_final_counts(
        self, collected_output: CollectingEmitter, remaining: int, limits: ProcessingLimits, outcome: str
    ) -> None:
        progress = ProcessingProgress()
        progress.batch_started(NAME, PROCESSOR, [TASK])
        progress.batch_processed()
        result = progress.result(listing(remaining), None)

        progress.finished(result, request_id=None, limits=limits)

        assert messages(collected_output)[1:] == [
            f"Processing {outcome} (tasks_processed=1, dispatches=1, batches=1, "
            f"frontier={int(remaining > 0)}, unresolved={remaining})"
        ]

    def test_finished__only_identifies_the_issued_request(self, collected_output: CollectingEmitter) -> None:
        progress = ProcessingProgress()
        request = ActionRequest(
            task_id=TASK.task_id, policy=TASK.policy, transitions=(TaskStatus("passed"),), text="Private instructions"
        )
        result = progress.result(listing(4), request)
        request_id = ActionRequestId.build(42)

        progress.finished(result, request_id=request_id, limits=LIMITS)

        assert messages(collected_output) == [
            f"Processing paused for action request {request_id} on audit task {CheckedTaskId.build(TASK.task_id)} "
            "(tasks_processed=0, dispatches=0, batches=0, frontier=1, unresolved=4)"
        ]

    def test_action_request_completed__quotes_the_status(self, collected_output: CollectingEmitter) -> None:
        request_id = ActionRequestId.build(42)

        ProcessingProgress.action_request_completed(request_id, TaskStatus("needs\nreview"))

        assert messages(collected_output) == [f"Completed action request {request_id} with status 'needs\\nreview'"]
