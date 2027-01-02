import sys
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, wait
from datetime import timedelta
from pathlib import Path
from threading import Barrier, Event

import pytest
from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Err, Ok, Result
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectPathId
from llm_tool_cli.protocol.logic_cells.journal import JournalCell
from llm_tool_cli.runtime import runtime_config
from pytest_mock import MockerFixture

from depmesh import storage
from depmesh.domain.entities import FileState
from depmesh.filesets import FilesetCache, fileset_cache
from depmesh.policies.entities import (
    ActionRequest,
    BatchPolicy,
    CheckedTaskId,
    DispatchCount,
    FilesetExpression,
    JobCount,
    PolicyName,
    ProcessingLimits,
    ProcessorConfig,
    ProcessorName,
    TaskDetails,
    TaskId,
    TaskReport,
    TaskSelection,
    TaskStatus,
    TaskUpdate,
)
from depmesh.policies.errors import ActionRequestTextFailed
from depmesh.policies.tests.fixtures import custom_processor
from depmesh.policies.tests.make import make_processing_options
from depmesh.processing import ProcessingProgress, process
from depmesh.processing.application import (
    _ActiveBatches,
    _finish_batches,
    _next_batch,
    _same_group,
)
from depmesh.processing.entities import BatchDecisions, ProcessorDecision
from depmesh.processing.errors import InvalidProcessorResponse, ProcessorFailed
from depmesh.processing.tests.helpers import fake_codex, processors
from depmesh.storage.errors import TaskDatabaseError
from depmesh.storage.tests.helpers import read_tasks, seed_completed_result, storage_scope
from depmesh.tasks import (
    apply_decisions,
    complete_action_request,
    issue_action_request,
    load_processing_state,
    processing_frontier,
    resolve_task_selection,
    scan,
)
from depmesh.tasks.entities import FrontierListing, ProcessingState
from depmesh.tasks.errors import StaleTask
from depmesh.tasks.tests.helpers import queue, resolve_policies, unrestricted_selection
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["custom_processor", "project", "runtime_settings", "storage_scope", "workspace_scope"]

ALL = ProcessingLimits(max_dispatches=None, jobs=JobCount(1), soft_stop_after=None)
PARALLEL = ALL.replace(jobs=JobCount(2))
FINISH = {"kind": "constant", "input": ["pending"], "output": ["passed"], "batch_by": "frontier"}
COMMAND = {**FINISH, "kind": "command", "command": ["./assess"], "batch_by": "pair"}
CUSTOM = {**FINISH, "kind": "depmesh_test_processors.review", "reason": "Evidence"}
REVIEW = {**FINISH, "output": ["review"]}
DECIDE = {**FINISH, "input": ["review"]}
REQUEST = {
    "kind": "action_request",
    "input": ["manual"],
    "output": ["passed", "pending"],
    "text": "Assess {policy} #{task_id} ({status}) {source} -> {target} {{evidence}} [{report}]",
}
ASSESS = {**REQUEST, "input": ["pending"], "output": ["passed"]}


def statuses() -> dict[int, str]:
    return {row.id: row.status for row in read_tasks()}


def journal_messages(emitter: CollectingEmitter, prefix: str) -> list[str]:
    return [
        cell.content for cell in emitter.cells if isinstance(cell, JournalCell) and cell.content.startswith(prefix)
    ]


def active_progress(active: _ActiveBatches) -> ProcessingProgress:
    progress = ProcessingProgress()
    for processor, batch in active.values():
        progress.batch_started(ProcessorName("finish"), processor, batch)
    return progress


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestProcess:
    @pytest.mark.parametrize("scan", [False, True])
    def test_journals_scope_then_optional_scan_then_selection(
        self, project: PathInput, collected_output: CollectingEmitter, scan: bool
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        limits = PARALLEL.replace(max_dispatches=DispatchCount(4), soft_stop_after=timedelta(minutes=1))
        selection = resolve_policies(PolicyName("documentation"))

        result = process(limits=limits, selection=selection, scan=scan, progress=ProcessingProgress()).unwrap()

        expected = [f"Processing documentation (jobs=2, scan={scan}, max_dispatches=4, soft_stop_after=0:01:00)"]
        if scan:
            expected.append("Scan complete (files_examined=2, tasks_created=1, tasks_removed=0)")
        count = int(scan)
        expected.append(f"Selection (selected={count}, unresolved={count}, frontier={count})")
        assert result.frontier_size == count
        assert (result.action_request is not None) == scan
        assert journal_messages(collected_output, "") == expected

    @pytest.mark.parametrize(("size", "milestones"), [(1, []), (9, [1, 2, 4, 8]), (10, [1, 2, 4, 8, 9])])
    def test_journals_completed_batches_and_one_approach_to_completion(
        self, collected_output: CollectingEmitter, size: int, milestones: list[int]
    ) -> None:
        rows = queue(*(("documentation", f"@/src{i}", f"@/doc{i}") for i in range(size)))

        with processors(finish={**FINISH, "batch_by": "pair"}):
            process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        assert statuses() == {row.id: "passed" for row in rows}
        assert len(journal_messages(collected_output, "Started documentation.finish")) == 1
        progress = journal_messages(collected_output, "Progress")
        assert len(progress) == len(milestones)
        for message, completed in zip(progress, milestones, strict=True):
            assert f"completed_batches={completed}" in message
            assert "active_batches=0" in message
            assert f"unresolved={size - completed}" in message

    def test_coalesces_thresholds_crossed_by_batches_finishing_together(
        self, collected_output: CollectingEmitter, mocker: MockerFixture
    ) -> None:
        rows = queue(*(("documentation", f"@/src{i}", f"@/doc{i}") for i in range(6)))
        pair = Barrier(2, timeout=5)

        def finish(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[TaskDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            pair.wait()
            return Ok([ProcessorDecision(task_id=batch[0].task_id, status=TaskStatus("passed"), report=None)])

        mocker.patch("depmesh.lib.processors.command.run", side_effect=finish)
        # Return both completions at each scheduler checkpoint regardless of thread order.
        mocker.patch("depmesh.processing.application.wait", side_effect=lambda active, **kwargs: wait(active))
        with processors(finish=COMMAND):
            process(limits=PARALLEL, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        first, second = journal_messages(collected_output, "Progress")
        assert "completed_batches=2" in first and "unresolved=4" in first
        assert "completed_batches=4" in second and "unresolved=2" in second
        assert statuses() == {row.id: "passed" for row in rows}

    def test_journals_first_use_of_each_policy_processor_per_invocation(
        self, collected_output: CollectingEmitter
    ) -> None:
        rows = queue(("documentation", "@/a", "@/b"), ("review", "@/x", "@/y"))
        with processors(finish={**FINISH, "batch_by": "pair"}):
            process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        started = journal_messages(collected_output, "Started ")
        assert len(started) == 2
        assert "documentation.finish" in started[0]
        assert "review.finish" in started[1]
        assert statuses() == {row.id: "passed" for row in rows}

    def test_empty_fileset_completes_without_opening_storage(self, project: PathInput) -> None:
        (project / "changes.py").touch()
        selection = resolve_policies(PolicyName("review"))

        result = process(limits=ALL, selection=selection, progress=ProcessingProgress()).unwrap()

        assert result.frontier_size == 0
        assert (result.tasks_processed, result.dispatches, result.batches) == (0, 0, 0)
        assert result.action_request is None
        assert not runtime_config.get().cache.root.exists()

    def test_keeps_the_initial_fileset_until_the_next_invocation(self, project: PathInput) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        restored = project / "src/b.py"
        restored.touch()
        scan(selection=resolve_policies(PolicyName("documentation"))).unwrap()
        restored.unlink()
        selection = TaskSelection(files=FilesetExpression("@/src/**/*.py"), match=None)
        script = """import json
import sys
from pathlib import Path
row = json.load(sys.stdin)
Path("src/b.py").touch()
print(json.dumps({"task_id": row["task_id"], "status": "passed"}))
"""
        with processors(finish={**COMMAND, "command": [sys.executable, "-c", script]}):
            with fileset_cache.scope(FilesetCache()):
                first = process(
                    limits=ALL,
                    selection=resolve_task_selection(selection=selection, policy_names=()).unwrap(),
                    progress=ProcessingProgress(),
                ).unwrap()

            assert first.frontier_size == 0
            assert first.tasks_processed == 1
            assert restored.is_file()
            assert {row.source: row.status for row in read_tasks()} == {
                "@/src/a.py": "passed",
                "@/src/b.py": "pending",
            }

            with fileset_cache.scope(FilesetCache()):
                second = process(
                    limits=ALL,
                    selection=resolve_task_selection(selection=selection, policy_names=()).unwrap(),
                    progress=ProcessingProgress(),
                ).unwrap()

        assert second.frontier_size == 0
        assert second.tasks_processed == 1
        assert {row.source: row.status for row in read_tasks()} == {"@/src/a.py": "passed", "@/src/b.py": "passed"}

    def test_two_dispatches_for_one_task_leave_its_dependent_pending_at_the_limit(self) -> None:
        first, second = queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))

        with processors(review=REVIEW, decide=DECIDE):
            result = process(
                limits=PARALLEL.replace(max_dispatches=DispatchCount(2)),
                selection=unrestricted_selection(),
                progress=ProcessingProgress(),
            ).unwrap()

        assert result.frontier_size == 1
        assert (result.tasks_processed, result.dispatches, result.batches) == (1, 2, 2)
        assert result.action_request is None
        assert statuses() == {first.id: "passed", second.id: "pending"}

    def test_soft_stop_can_expire_during_the_first_frontier_read(self, mocker: MockerFixture) -> None:
        before = queue(("documentation", "@/a", "@/b"))
        clock = mocker.patch("depmesh.processing.application.monotonic", return_value=0.0)

        def read_frontier(state: ProcessingState) -> Result[FrontierListing]:
            clock.return_value = 0.5
            return processing_frontier(state)

        mocker.patch("depmesh.processing.application.processing_frontier", side_effect=read_frontier)
        limits = ALL.replace(soft_stop_after=timedelta(milliseconds=500))
        with processors(finish=FINISH):
            result = process(limits=limits, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        assert result.frontier_size == 1
        assert (result.tasks_processed, result.dispatches, result.batches) == (0, 0, 0)
        assert result.action_request is None
        assert read_tasks() == before

    @pytest.mark.parametrize(
        ("elapsed", "expected_counts", "status"),
        [(0.25, (0, 2, 1), "passed"), (0.5, (1, 1, 0), "review")],
    )
    def test_soft_stop_allows_review_only_before_the_deadline(
        self,
        mocker: MockerFixture,
        elapsed: float,
        expected_counts: tuple[int, int, int],
        status: str,
        collected_output: CollectingEmitter,
    ) -> None:
        (task,) = queue(("documentation", "@/a", "@/b"))
        clock = mocker.patch("depmesh.processing.application.monotonic", return_value=0.0)

        def assess(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[TaskDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            clock.return_value += elapsed
            return Ok(
                [
                    ProcessorDecision(
                        task_id=batch[0].task_id, status=TaskStatus("review"), report=TaskReport("Evidence.")
                    )
                ]
            )

        mocker.patch("depmesh.lib.processors.command.run", side_effect=assess)
        limits = ALL.replace(soft_stop_after=timedelta(milliseconds=500))
        with processors(assess={**COMMAND, "output": ["review"]}, decide=DECIDE):
            result = process(limits=limits, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        frontier_size, dispatches, progress_messages = expected_counts
        assert result.frontier_size == frontier_size
        assert (result.tasks_processed, result.dispatches, result.batches) == (1, dispatches, dispatches)
        assert len(journal_messages(collected_output, "Progress")) == progress_messages
        assert result.action_request is None
        (stored,) = read_tasks()
        assert (stored.id, stored.status, stored.report) == (task.id, status, "Evidence.")

    @pytest.mark.parametrize(("status", "frontier_size"), [("review", 2), ("manual", 2), ("passed", 0)])
    def test_soft_stop_drains_active_batches_before_reporting_the_frontier(
        self, mocker: MockerFixture, status: str, frontier_size: int
    ) -> None:
        tasks = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))
        clock = mocker.patch("depmesh.processing.application.monotonic", return_value=10.0)
        started = Barrier(2, timeout=5)

        def assess(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[TaskDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            started.wait()
            clock.return_value = 12.0
            return Ok([ProcessorDecision(task_id=batch[0].task_id, status=TaskStatus(status), report=None)])

        mocker.patch("depmesh.lib.processors.command.run", side_effect=assess)
        limits = PARALLEL.replace(soft_stop_after=timedelta(seconds=1))
        with processors(assess={**COMMAND, "output": [status]}, decide=DECIDE, resolve=REQUEST):
            result = process(limits=limits, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()
            assert result.frontier_size == frontier_size
            assert (result.tasks_processed, result.dispatches, result.batches) == (2, 2, 2)
            assert statuses() == {task.id: status for task in tasks}
            assert (result.action_request is not None) == (status == "manual")
            if status == "review":
                resumed = process(
                    limits=limits, selection=unrestricted_selection(), progress=ProcessingProgress()
                ).unwrap()
                assert (resumed.frontier_size, resumed.dispatches) == (0, 2)
                assert statuses() == {task.id: "passed" for task in tasks}

    def test_unbounded_run_advances_the_frontier_after_each_batch(self) -> None:
        downstream, upstream = queue(("documentation", "@/b", "@/c"), ("documentation", "@/a", "@/b"))

        with processors(finish=FINISH):
            result = process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        assert result.frontier_size == 0
        assert (result.tasks_processed, result.dispatches, result.batches) == (2, 2, 2)
        assert result.action_request is None
        assert statuses() == {upstream.id: "passed", downstream.id: "passed"}

    def test_reads_selected_details_and_all_pairs_once_per_invocation(self, mocker: MockerFixture) -> None:
        details = mocker.spy(storage, "task_details")
        pairs = mocker.spy(storage, "current_task_pairs")
        limits = ALL.replace(max_dispatches=DispatchCount(4))
        with processors(finish=FINISH):
            selection = unrestricted_selection()
            for invocation in (1, 2):
                rows = queue(
                    ("documentation", f"@/c{invocation}", f"@/d{invocation}"),
                    ("documentation", f"@/b{invocation}", f"@/c{invocation}"),
                    ("documentation", f"@/a{invocation}", f"@/b{invocation}"),
                )

                result = process(limits=limits, selection=selection, progress=ProcessingProgress()).unwrap()

                assert (result.tasks_processed, result.batches, result.unresolved) == (3, 3, 0)
                assert statuses() == {row.id: "passed" for row in rows}
                assert details.call_count == pairs.call_count == invocation

    def test_refills_a_free_job_while_an_active_task_still_blocks_its_dependent(self, mocker: MockerFixture) -> None:
        slow, fast, blocked, ready = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/x", "@/y"),
            ("documentation", "@/b", "@/c"),
            ("documentation", "@/y", "@/z"),
        )
        started = Barrier(2, timeout=5)
        refilled = Event()

        def finish(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[TaskDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            (row,) = batch
            if row.task_id in (slow.id, fast.id):
                started.wait()
            if row.task_id == slow.id:
                assert refilled.wait(5)
            elif row.task_id == ready.id:
                refilled.set()
            elif row.task_id == blocked.id:
                assert refilled.is_set()
            return Ok([ProcessorDecision(task_id=row.task_id, status=TaskStatus("passed"), report=None)])

        mocker.patch("depmesh.lib.processors.command.run", side_effect=finish)
        with processors(finish=COMMAND):
            result = process(
                limits=PARALLEL, selection=unrestricted_selection(), progress=ProcessingProgress()
            ).unwrap()

        assert result.frontier_size == 0
        assert (result.tasks_processed, result.dispatches, result.batches) == (4, 4, 4)
        assert statuses() == {row.id: "passed" for row in (slow, fast, blocked, ready)}

    def test_dispatch_limit_splits_the_second_concurrent_batch(
        self, mocker: MockerFixture, collected_output: CollectingEmitter
    ) -> None:
        rows = queue(*(("documentation", f"@/src{i}", f"@/doc{i}") for i in range(4)))
        started = Barrier(2, timeout=5)

        def assess(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[TaskDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            started.wait()
            return Ok(
                [
                    ProcessorDecision(task_id=row.task_id, status=TaskStatus("review"), report=TaskReport(row.source))
                    for row in batch
                ]
            )

        mocker.patch("depmesh.lib.processors.command.run", side_effect=assess)
        mocker.patch("depmesh.processing.application.wait", side_effect=lambda active, **kwargs: wait(active))
        assess_batch = {**COMMAND, "batch_by": "frontier", "max_batch_size": 2, "output": ["review"]}
        limits = PARALLEL.replace(max_dispatches=DispatchCount(3))
        with processors(assess=assess_batch, decide=DECIDE):
            result = process(limits=limits, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        assert result.frontier_size == 4
        assert (result.tasks_processed, result.dispatches, result.batches) == (3, 3, 2)
        (waiting,) = journal_messages(collected_output, "Waiting for ")
        assert "dispatch limit" in waiting
        assert "active_batches=2" in waiting
        assert not journal_messages(collected_output, "Progress")
        stored = read_tasks()
        assert rows[-1] in stored
        assert {row.id: row.report for row in stored if row.status == "review"} == {
            row.id: row.source for row in rows[:3]
        }

    @pytest.mark.parametrize("request_ready", [False, True], ids=["dispatch-limit", "action-request"])
    def test_reports_later_milestones_while_waiting_for_active_batches(
        self, mocker: MockerFixture, collected_output: CollectingEmitter, request_ready: bool
    ) -> None:
        first, second, third, pending = queue(*(("documentation", f"@/src{i}", f"@/doc{i}") for i in range(4)))
        started = Barrier(3, timeout=5)
        first_saved, second_saved = Event(), Event()
        first_status = "manual" if request_ready else "passed"

        def assess(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[TaskDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            (row,) = batch
            started.wait()
            if row.task_id == second.id:
                assert first_saved.wait(5)
            elif row.task_id == third.id:
                assert second_saved.wait(5)
            status = TaskStatus(first_status if row.task_id == first.id else "passed")
            return Ok([ProcessorDecision(task_id=row.task_id, status=status, report=None)])

        def commit(
            batch: Sequence[TaskDetails],
            decisions: Mapping[TaskId, TaskUpdate],
            *,
            state: ProcessingState,
            verify_files: bool,
        ) -> Result[None]:
            saved = apply_decisions(batch, decisions, state=state, verify_files=verify_files)
            if batch[0].task_id == first.id:
                first_saved.set()
            elif batch[0].task_id == second.id:
                second_saved.set()
            return saved

        mocker.patch("depmesh.lib.processors.command.run", side_effect=assess)
        mocker.patch("depmesh.processing.application.apply_decisions", side_effect=commit)
        limits = ALL.replace(jobs=JobCount(3), max_dispatches=None if request_ready else DispatchCount(3))
        with processors(assess={**COMMAND, "output": ["manual", "passed"]}, resolve=REQUEST):
            result = process(limits=limits, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        assert statuses() == {first.id: first_status, second.id: "passed", third.id: "passed", pending.id: "pending"}
        (waiting,) = journal_messages(collected_output, "Waiting for ")
        assert "unresolved=4" in waiting
        progress = journal_messages(collected_output, "Progress")
        if request_ready:
            assert result.action_request is not None
            assert result.action_request.task_id == first.id
            assert result.unresolved == 2
            assert "action request" in waiting
            assert "completed_batches=1, active_batches=2" in waiting
            assert progress == ["Progress (completed_batches=2, active_batches=1, unresolved=3)"]
        else:
            assert result.action_request is None
            assert result.unresolved == 1
            assert "dispatch limit" in waiting
            assert "completed_batches=0, active_batches=3" in waiting
            assert progress == [
                "Progress (completed_batches=1, active_batches=2, unresolved=3)",
                "Progress (completed_batches=2, active_batches=1, unresolved=2)",
            ]

    @pytest.mark.parametrize("stale", [False, True], ids=["action-request", "stale"])
    def test_drains_in_reverse_completion_order_and_reports_errors_in_dispatch_order(
        self, project: PathInput, mocker: MockerFixture, stale: bool, collected_output: CollectingEmitter
    ) -> None:
        rows = queue(*(("documentation", f"@/src{i}", f"@/doc{i}") for i in range(7)))
        first_error = ProcessorFailed(
            policy=PolicyName("documentation"),
            processor=ProcessorName("finish"),
            task_id=TaskId(rows[0].id),
            returncode=7,
            stderr="failed",
        )
        stale_ids = [rows[3].id, rows[5].id] if stale else []
        status = TaskStatus("passed" if stale else "manual")
        if stale:
            (project / "src3").touch()
            (project / "doc5").touch()
        second_applied = Event()

        def finish(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[TaskDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            if batch[0].task_id == rows[0].id:
                assert second_applied.wait(5)
                return Err([first_error])
            assert [row.task_id for row in batch] == [row.id for row in rows[3:6]]
            return Ok([ProcessorDecision(task_id=row.task_id, status=status, report=None) for row in batch])

        def commit(
            batch: Sequence[TaskDetails],
            decisions: Mapping[TaskId, TaskUpdate],
            *,
            state: ProcessingState,
            verify_files: bool,
        ) -> Result[None]:
            result = apply_decisions(batch, decisions, state=state, verify_files=verify_files)
            second_applied.set()
            return result

        mocker.patch("depmesh.lib.processors.command.run", side_effect=finish)
        mocker.patch("depmesh.processing.application.apply_decisions", side_effect=commit)
        with processors(
            finish={**COMMAND, "batch_by": "frontier", "max_batch_size": 3, "output": ["passed", "manual"]},
            resolve=REQUEST,
        ):
            result = process(
                limits=PARALLEL,
                selection=unrestricted_selection(),
                progress=ProcessingProgress(),
            )

        assert result.unwrap_err() == [first_error, *(StaleTask(task_id=TaskId(i)) for i in stale_ids)]
        (waiting,) = journal_messages(collected_output, "Waiting for ")
        assert ("processing failed" if stale else "action request") in waiting
        assert not journal_messages(collected_output, "Processing failed")
        assert not journal_messages(collected_output, "Progress")
        stored = read_tasks()
        assert [row for row in stored if row.status == "pending"] == [
            row for row in rows if row not in rows[3:6] or row.id in stale_ids
        ]
        assert {row.id for row in stored if row.status == status} == {row.id for row in rows[3:6]} - set(stale_ids)

    def test_processor_failures_stop_refilling_and_return_both_errors(self, mocker: MockerFixture) -> None:
        before = queue(
            ("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"), ("documentation", "@/e", "@/f")
        )
        started = Barrier(2, timeout=5)

        def fail(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[TaskDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            (row,) = batch
            started.wait()
            return Err(
                [ProcessorFailed(policy=row.policy, processor=name, task_id=row.task_id, returncode=7, stderr="")]
            )

        mocker.patch("depmesh.lib.processors.command.run", side_effect=fail)
        with processors(finish=COMMAND):
            errors = process(
                limits=PARALLEL, selection=unrestricted_selection(), progress=ProcessingProgress()
            ).unwrap_err()

        assert [error.task_id for error in errors if isinstance(error, ProcessorFailed)] == [
            row.id for row in before[:2]
        ]
        assert len(errors) == 2
        assert read_tasks() == before

    @pytest.mark.parametrize("stale", [False, True])
    def test_frontier_read_failure_still_saves_decisions_from_active_jobs(
        self, project: PathInput, mocker: MockerFixture, collected_output: CollectingEmitter, stale: bool
    ) -> None:
        active, other, finished, waiting = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/a", "@/z"),
            ("documentation", "@/c", "@/d"),
            ("documentation", "@/e", "@/f"),
        )
        if stale:
            (project / "z").touch()
        failure = TaskDatabaseError(path=project / "db.sqlite3", reason="read failed")
        refreshed = Event()

        def read_frontier(state: ProcessingState) -> Result[FrontierListing]:
            if statuses()[finished.id] == "pending":
                return processing_frontier(state)
            refreshed.set()
            return Err([failure])

        def finish(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[TaskDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            if batch[0].task_id == active.id:
                assert refreshed.wait(5)
            return Ok(
                [ProcessorDecision(task_id=row.task_id, status=TaskStatus("passed"), report=None) for row in batch]
            )

        mocker.patch("depmesh.processing.application.processing_frontier", side_effect=read_frontier)
        mocker.patch("depmesh.lib.processors.command.run", side_effect=finish)
        with processors(finish={**COMMAND, "batch_by": "source"}):
            errors = process(
                limits=PARALLEL, selection=unrestricted_selection(), progress=ProcessingProgress()
            ).unwrap_err()

        assert errors == ([StaleTask(task_id=TaskId(other.id)), failure] if stale else [failure])
        assert statuses() == {
            active.id: "passed",
            other.id: "pending" if stale else "passed",
            finished.id: "passed",
            waiting.id: "pending",
        }
        assert journal_messages(collected_output, "Waiting for ") == [
            "Waiting for active batches (active_batches=1, processing failed)"
        ]
        assert not journal_messages(collected_output, "Processing failed")

    def test_cached_requests_preempt_earlier_automatic_work_and_repeat_without_a_dispatch(self) -> None:
        _, later, first = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/c", "@/d"),
            ("documentation", "@/e", "@/f"),
        )
        seed_completed_result(later.id, "manual", "Other.")
        seed_completed_result(first.id, "review", " {target}\nEvidence. ")
        before = read_tasks()
        with processors(finish=FINISH, resolve={**REQUEST, "input": ["review", "manual"]}):
            for _ in range(2):
                result = process(
                    limits=PARALLEL, selection=unrestricted_selection(), progress=ProcessingProgress()
                ).unwrap()

                assert (result.tasks_processed, result.dispatches, result.batches) == (0, 0, 0)
                assert result.frontier_size == 3
                assert result.action_request == ActionRequest(
                    policy=PolicyName("documentation"),
                    task_id=TaskId(first.id),
                    text=(
                        f"Assess documentation #{CheckedTaskId.build(first.id)} (review) @/e -> @/f "
                        "{evidence} [ {target}\nEvidence. ]"
                    ),
                    transitions=(TaskStatus("passed"), TaskStatus("pending")),
                )
                assert read_tasks() == before

    def test_action_request_formatting_failure_leaves_the_task_unchanged(self) -> None:
        before = queue(("documentation", "@/a", "@/b"))

        with processors(assess={**ASSESS, "text": "Assess {report[0]}"}):
            result = process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress())

        assert result.is_err(ActionRequestTextFailed)
        assert read_tasks() == before

    def test_completing_one_request_reveals_the_next_for_the_same_frontier(self) -> None:
        first, next_task = queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        options = make_processing_options(
            project_config.get().config_path, policy_names=(PolicyName("documentation"),)
        )
        with processors(assess=ASSESS):
            for expected, size in [(first.id, 2), (next_task.id, 1)]:
                result = process(
                    limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress()
                ).unwrap()

                assert result.frontier_size == size
                assert result.dispatches == 0
                assert result.action_request is not None
                assert result.action_request.task_id == expected
                request_id = issue_action_request(result.action_request, options).unwrap()
                completed = complete_action_request(
                    request_id, TaskStatus("passed"), report=None, config_path=options.config_path
                ).unwrap()
                assert completed.tasks_changed == 1

            done = process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()
            assert done.frontier_size == 0
            assert done.action_request is None
            assert statuses() == {first.id: "passed", next_task.id: "passed"}

    def test_newly_unblocked_request_preempts_the_dispatch_limit(self) -> None:
        first, blocked = queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        seed_completed_result(blocked.id, "manual", "Decide.")
        limits = ALL.replace(max_dispatches=DispatchCount(1))

        with processors(finish=FINISH, resolve=REQUEST):
            result = process(limits=limits, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        assert result.frontier_size == 1
        assert (result.tasks_processed, result.dispatches, result.batches) == (1, 1, 1)
        assert result.action_request is not None
        assert result.action_request.task_id == blocked.id
        assert statuses() == {first.id: "passed", blocked.id: "manual"}

    def test_first_request_prevents_refill_and_the_last_commit_can_change_which_request_is_first(
        self, mocker: MockerFixture
    ) -> None:
        slow, fast, waiting = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/c", "@/d"),
            ("documentation", "@/e", "@/f"),
        )
        fast_committed = Event()

        def assess(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[TaskDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            (row,) = batch
            if row.task_id == slow.id:
                assert fast_committed.wait(5)
                status = TaskStatus("review")
            else:
                assert row.task_id == fast.id
                status = TaskStatus("manual")
            return Ok([ProcessorDecision(task_id=row.task_id, status=status, report=TaskReport(row.source))])

        def commit(
            batch: Sequence[TaskDetails],
            decisions: Mapping[TaskId, TaskUpdate],
            *,
            state: ProcessingState,
            verify_files: bool,
        ) -> Result[None]:
            saved = apply_decisions(batch, decisions, state=state, verify_files=verify_files)
            fast_committed.set()
            return saved

        mocker.patch("depmesh.lib.processors.command.run", side_effect=assess)
        mocker.patch("depmesh.processing.application.apply_decisions", side_effect=commit)
        with processors(
            assess={**COMMAND, "output": ["manual", "review"]},
            resolve={**REQUEST, "input": ["manual", "review"]},
        ):
            result = process(
                limits=PARALLEL, selection=unrestricted_selection(), progress=ProcessingProgress()
            ).unwrap()

        assert (result.tasks_processed, result.dispatches, result.batches) == (2, 2, 2)
        assert result.frontier_size == 3
        assert result.action_request is not None
        assert result.action_request.task_id == slow.id
        assert result.action_request.text.endswith("[@/a]")
        assert {row.id: (row.status, row.report) for row in read_tasks()} == {
            slow.id: ("review", "@/a"),
            fast.id: ("manual", "@/c"),
            waiting.id: ("pending", None),
        }

    @pytest.mark.parametrize(
        ("processors_for_cycle", "status"),
        [
            ({"retry": {**FINISH, "output": ["pending"]}}, "pending"),
            ({"review": REVIEW, "retry": {**DECIDE, "output": ["pending"]}}, "review"),
        ],
    )
    def test_dispatch_budget_counts_every_step_of_an_automatic_cycle(
        self, processors_for_cycle: dict[str, object], status: str
    ) -> None:
        (task,) = queue(("documentation", "@/a", "@/b"))
        limits = ALL.replace(max_dispatches=DispatchCount(3))

        with processors(**processors_for_cycle):
            result = process(limits=limits, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        assert (result.tasks_processed, result.dispatches, result.batches) == (1, 3, 3)
        assert result.frontier_size == 1
        assert result.action_request is None
        assert statuses() == {task.id: status}

    def test_one_processor_accepts_multiple_input_statuses_in_a_batch(self) -> None:
        first, second, third = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/c", "@/d"),
            ("documentation", "@/e", "@/f"),
        )
        seed_completed_result(first.id, "review", " Evidence.\n")
        seed_completed_result(second.id, "review", "")
        with processors(finish={**FINISH, "input": ["pending", "review"]}):
            result = process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        assert result.frontier_size == 0
        assert (result.tasks_processed, result.dispatches, result.batches) == (3, 3, 1)
        assert {row.id: (row.status, row.report, row.queued_at) for row in read_tasks()} == {
            first.id: ("passed", " Evidence.\n", None),
            second.id: ("passed", "", None),
            third.id: ("passed", None, None),
        }

    def test_constant_pending_withdraws_result_and_requeues_for_manual_work(self) -> None:
        (task,) = queue(("documentation", "@/a", "@/b"))
        seed_completed_result(task.id, "review", "Withdraw.")
        with processors(retry={**DECIDE, "output": ["pending"]}, assess=ASSESS):
            result = process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        assert result.frontier_size == 1
        assert result.action_request == ActionRequest(
            policy=PolicyName("documentation"),
            task_id=TaskId(task.id),
            text=f"Assess documentation #{CheckedTaskId.build(task.id)} (pending) @/a -> @/b {{evidence}} []",
            transitions=(TaskStatus("passed"),),
        )
        assert result.dispatches == 1
        (stored,) = read_tasks()
        assert (stored.id, stored.status, stored.report) == (task.id, "pending", None)
        assert stored.queued_at is not None

    @pytest.mark.usefixtures("custom_processor")
    def test_runs_a_dotted_processor_with_custom_settings_and_keeps_reports_across_transitions(self) -> None:
        first, second = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))

        with processors(assess={**CUSTOM, "output": ["review"]}, decide=DECIDE):
            result = process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        assert result.frontier_size == 0
        assert (result.tasks_processed, result.dispatches, result.batches) == (2, 4, 2)
        assert {row.id: (row.status, row.report) for row in read_tasks()} == {
            first.id: ("passed", "assess Evidence @/a"),
            second.id: ("passed", "assess Evidence @/x"),
        }

    @pytest.mark.usefixtures("custom_processor")
    def test_verifies_files_before_saving_custom_processor_decisions(self, project: PathInput) -> None:
        stale, fresh = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))
        (project / "b").touch()

        with processors(assess=CUSTOM):
            result = process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress())

        assert result.unwrap_err() == [StaleTask(task_id=TaskId(stale.id))]
        assert stale in read_tasks()
        assert statuses()[fresh.id] == "passed"

    @pytest.mark.parametrize("kind", ["constant", "depmesh.lib.processors.constant"])
    def test_builtin_constant_skips_file_verification_under_either_name(self, project: PathInput, kind: str) -> None:
        (task,) = queue(("documentation", "@/a", "@/b"))
        (project / "b").touch()

        with processors(finish={**FINISH, "kind": kind}):
            result = process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        assert result.frontier_size == 0
        assert statuses() == {task.id: "passed"}

    def test_one_custom_decision_outside_output_rejects_the_whole_batch(self, custom_processor: Path) -> None:
        before = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))
        custom_processor.write_text(custom_processor.read_text() + """
def run(name, processor, batch):
    return Ok([
        ProcessorDecision(task_id=batch[0].task_id, status="passed", report=None),
        ProcessorDecision(task_id=batch[1].task_id, status="review", report=None),
    ])
""")

        with processors(assess=CUSTOM):
            (error,) = process(
                limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress()
            ).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert "decision 2" in error.reason
        assert "review" in error.reason
        assert read_tasks() == before

    def test_invalid_codex_cli_review_preserves_all_earlier_decisions_and_reports(
        self, project: PathInput, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first, second = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))
        fake_codex(
            project,
            monkeypatch,
            """import json
first, second = json.loads(prompt.splitlines()[-1])["tasks"]
decision = dict(task_id=first["task_id"], status="passed", report="Replace.")
write_text(response, json.dumps(dict(decisions=[decision], error=None)))
""",
        )
        with processors(review=REVIEW, decide={**DECIDE, "kind": "codex_cli", "prompt": "Review."}):
            result = process(
                limits=ALL.replace(max_dispatches=DispatchCount(2)),
                selection=unrestricted_selection(),
                progress=ProcessingProgress(),
            ).unwrap()
            assert result.frontier_size == 2
            assert statuses() == {first.id: "review", second.id: "review"}
            seed_completed_result(first.id, "review", "Original.")
            seed_completed_result(second.id, "review", "Second.")
            before = read_tasks()

            failure = process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress())

        assert failure.is_err(InvalidProcessorResponse)
        assert read_tasks() == before

    def test_codex_cli_verifies_live_files_before_saving_only_fresh_decisions(
        self, project: PathInput, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stale, fresh = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))
        fake_codex(
            project,
            monkeypatch,
            """import json
tasks = json.loads(prompt.splitlines()[-1])["tasks"]
decisions = [dict(task_id=row["task_id"], status="passed", report=None) for row in tasks]
write_text(response, json.dumps(dict(decisions=decisions, error=None)))
write_text("b", "")
""",
        )
        with processors(assess={**FINISH, "kind": "codex_cli", "prompt": "Assess."}):
            result = process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress())

        assert result.unwrap_err() == [StaleTask(task_id=TaskId(stale.id))]
        assert stale in read_tasks()
        assert statuses()[fresh.id] == "passed"

    def test_command_can_requeue_and_complete_tasks_in_one_batch(self) -> None:
        retry, finish = queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        seed_completed_result(retry.id, "review", "withdraw")
        seed_completed_result(finish.id, "review", "keep")
        script = """import json
import sys
for line in sys.stdin:
    task = json.loads(line)
    status = "pending" if task["source"] == "a" else "passed"
    print(json.dumps({"task_id": task["task_id"], "status": status}))
"""
        decide = {
            **DECIDE,
            "kind": "command",
            "command": [sys.executable, "-c", script],
            "output": ["passed", "pending"],
        }

        with processors(decide=decide, assess=ASSESS):
            result = process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress()).unwrap()

        assert result.frontier_size == 1
        assert result.action_request is not None
        assert result.action_request.task_id == retry.id
        assert (result.batches, result.dispatches) == (1, 2)
        assert {row.id: (row.status, row.report, row.queued_at is not None) for row in read_tasks()} == {
            retry.id: ("pending", None, True),
            finish.id: ("passed", "keep", False),
        }

    @pytest.mark.parametrize(
        ("failure", "error"),
        [
            ("print('unexpected output')", InvalidProcessorResponse),
            ("raise SystemExit(7)", ProcessorFailed),
        ],
    )
    def test_command_failure_rejects_all_decisions_and_keeps_the_earlier_batch_committed(
        self, failure: str, error: type[InvalidProcessorResponse | ProcessorFailed]
    ) -> None:
        first, second = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))
        script = """import json
import sys
for line in sys.stdin:
    print(json.dumps({"task_id": json.loads(line)["task_id"], "status": "passed"}), flush=True)
"""
        decide = {**DECIDE, "kind": "command", "command": [sys.executable, "-c", script + failure]}

        with processors(review=REVIEW, decide=decide):
            result = process(limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress())

        assert result.is_err(error)
        assert statuses() == {first.id: "review", second.id: "review"}

    @pytest.mark.parametrize("operation", ["task_details", "update_results"])
    def test_storage_failure_leaves_the_batch_unchanged(
        self, operation: str, project: PathInput, mocker: MockerFixture
    ) -> None:
        before = queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        failure = TaskDatabaseError(path=project / "db.sqlite3", reason="unavailable")
        mocker.patch.object(storage, operation, return_value=Err([failure]))

        with processors(finish=FINISH):
            assert process(
                limits=ALL, selection=unrestricted_selection(), progress=ProcessingProgress()
            ).unwrap_err() == [failure]
        assert read_tasks() == before


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestFinishBatches:
    def test_commits_batches_ready_together_in_dispatch_order(self, mocker: MockerFixture) -> None:
        queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        with processors(finish=COMMAND):
            state = load_processing_state(selection=unrestricted_selection()).unwrap()
            (first, processor), (second, _) = processing_frontier(state).unwrap().ready
            assert isinstance(processor, ProcessorConfig)
            one: Future[Result[BatchDecisions]] = Future()
            two: Future[Result[BatchDecisions]] = Future()
            finished = {one, two}
            # Choose dispatch order opposite to the iteration order of this set.
            later, earlier = finished
            active: _ActiveBatches = {earlier: (processor, [first]), later: (processor, [second])}
            later.set_result(Ok({second.task_id: (TaskStatus("passed"), None)}))
            earlier.set_result(Ok({first.task_id: (TaskStatus("passed"), None)}))
            mocker.patch("depmesh.processing.application.wait", return_value=(finished, set()))
            commit = mocker.patch("depmesh.processing.application.apply_decisions", wraps=apply_decisions)

            _finish_batches(active, state=state, progress=active_progress(active), drain=False).unwrap()

        assert [call.args[0] for call in commit.call_args_list] == [[first], [second]]
        assert statuses() == {first.task_id: "passed", second.task_id: "passed"}

    def test_commits_the_successful_batch_when_both_are_ready_and_one_failed(self) -> None:
        failed, saved = queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        with processors(finish=COMMAND):
            state = load_processing_state(selection=unrestricted_selection()).unwrap()
            (first, processor), (second, _) = processing_frontier(state).unwrap().ready
            assert isinstance(processor, ProcessorConfig)
            error = ProcessorFailed(
                policy=first.policy,
                processor=ProcessorName("finish"),
                task_id=first.task_id,
                returncode=1,
                stderr="",
            )
            failure: Future[Result[BatchDecisions]] = Future()
            success: Future[Result[BatchDecisions]] = Future()
            active: _ActiveBatches = {failure: (processor, [first]), success: (processor, [second])}
            failure.set_result(Err([error]))
            success.set_result(Ok({second.task_id: (TaskStatus("passed"), None)}))

            result = _finish_batches(active, state=state, progress=active_progress(active), drain=False)

        assert result.unwrap_err() == [error]
        assert not active
        assert failed in read_tasks()
        assert statuses()[saved.id] == "passed"


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestNextBatch:
    @pytest.mark.parametrize(
        ("batch_by", "size", "indices"),
        [
            ("pair", None, (0,)),
            ("source", None, (0, 2)),
            ("target", None, (0, 3)),
            ("frontier", None, (0, 1, 2, 3)),
            ("frontier", 2, (0, 1)),
        ],
    )
    def test_batch_uses_canonical_endpoints_and_maximum_size_in_frontier_order(
        self, batch_by: str, size: int | None, indices: tuple[int, ...]
    ) -> None:
        tasks = queue(
            ("review", "@/a", "@/x"),
            ("review", "@/b", "@/y"),
            ("review", "@/a", "@/z"),
            ("review", "@/c", "@/x"),
        )
        with processors(finish={**FINISH, "batch_by": batch_by, "max_batch_size": size}):
            state = load_processing_state(selection=unrestricted_selection()).unwrap()
            ready = processing_frontier(state).unwrap().ready
            selected = _next_batch(ready, 0, ALL)

        assert selected is not None
        processor, batch = selected
        assert processor.batch_by == batch_by
        assert [row.task_id for row in batch] == [tasks[index].id for index in indices]
        assert read_tasks() == tasks

    def test_whole_frontier_batch_skips_other_policies_and_processors(self) -> None:
        first, _, last, review = queue(
            ("documentation", "@/a", "@/x"),
            ("review", "@/a", "@/x"),
            ("documentation", "@/c", "@/z"),
            ("documentation", "@/e", "@/f"),
        )
        seed_completed_result(review.id, "review", "Keep.")
        with processors(start=REVIEW, finish=DECIDE):
            state = load_processing_state(selection=unrestricted_selection()).unwrap()
            ready = processing_frontier(state).unwrap().ready
            selected = _next_batch(ready, 0, ALL)

        assert selected is not None
        processor, batch = selected
        assert processor.output == ("review",)
        assert [row.task_id for row in batch] == [first.id, last.id]


class TestSameGroup:
    @pytest.mark.parametrize(
        ("batch_by", "matches"),
        [
            (BatchPolicy.pair, (True, False, False)),
            (BatchPolicy.source, (True, True, False)),
            (BatchPolicy.target, (True, False, True)),
            (BatchPolicy.frontier, (True, True, True)),
        ],
    )
    def test_groups_by_the_selected_canonical_endpoint(
        self, batch_by: BatchPolicy, matches: tuple[bool, bool, bool]
    ) -> None:
        first = TaskDetails(
            task_id=TaskId(1),
            policy=PolicyName("review"),
            source=ProjectPathId("@/a"),
            source_state=FileState.present,
            target=ProjectPathId("@/x"),
            target_state=FileState.present,
            status=TaskStatus("pending"),
            report=None,
        )
        same_source = first.replace(task_id=TaskId(2), target=ProjectPathId("@/y"))
        same_target = first.replace(task_id=TaskId(3), source=ProjectPathId("@/b"))

        assert tuple(_same_group(batch_by, first, row) for row in (first, same_source, same_target)) == matches
