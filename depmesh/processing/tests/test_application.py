import sys
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import Future
from datetime import timedelta
from pathlib import Path
from threading import Barrier, Event

import pytest
from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Err, Ok, Result
from llm_tool_cli.paths import PathInput, ProjectPathId
from pytest_mock import MockerFixture

from depmesh import storage
from depmesh.check_records import (
    apply_decisions,
    complete_action_request,
    issue_action_request,
    processing_frontier,
    resolve_record_selection,
    scan,
)
from depmesh.check_records.entities import FrontierListing
from depmesh.check_records.errors import StaleRecord
from depmesh.check_records.tests.helpers import queue, resolve_checks, unrestricted_selection
from depmesh.checks.entities import (
    ActionRequest,
    BatchPolicy,
    CheckedRecordId,
    CheckName,
    CheckReport,
    CheckStatus,
    DispatchCount,
    JobCount,
    PairSelectionPolicy,
    ProcessingLimits,
    ProcessorConfig,
    ProcessorName,
    RecordDetails,
    RecordId,
    RecordLimit,
    RecordSelection,
    RecordUpdate,
)
from depmesh.checks.tests.fixtures import custom_processor
from depmesh.checks.tests.make import make_processing_options
from depmesh.domain.entities import FilesetName, FileState
from depmesh.filesets import FilesetCache, fileset_cache
from depmesh.processing import process
from depmesh.processing.application import (
    _ActiveBatches,
    _finish_batches,
    _next_batch,
    _same_group,
)
from depmesh.processing.entities import BatchDecisions, ProcessorDecision
from depmesh.processing.errors import InvalidProcessorResponse, ProcessorFailed
from depmesh.processing.tests.helpers import fake_codex, processors
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.tests.helpers import read_records, seed_completed_result, storage_scope
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["custom_processor", "project", "runtime_settings", "storage_scope", "workspace_scope"]

ALL = ProcessingLimits(at_most=None, max_dispatches=None, frontier=False, jobs=JobCount(1), launch_window=None)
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
    "text": "Assess {check} #{record_id} ({status}) {source} -> {target} {{evidence}} [{report}]",
}
ASSESS = {**REQUEST, "input": ["pending"], "output": ["passed"]}


def statuses() -> dict[int, str]:
    return {row.id: row.status for row in read_records()}


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestProcess:
    def test_empty_fileset_completes_without_opening_storage(self, project: PathInput) -> None:
        (project / "changes.py").touch()
        selection = resolve_checks(CheckName("review"))

        result = process(limits=ALL, selection=selection).unwrap()

        assert result.frontier_size == 0
        assert (result.records_processed, result.dispatches, result.batches) == (0, 0, 0)
        assert result.action_request is None
        assert not runtime_config.get().cache_dir.exists()

    def test_keeps_the_initial_fileset_until_the_next_invocation(self, project: PathInput) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        restored = project / "src/b.py"
        restored.touch()
        scan(selection=resolve_checks(CheckName("documentation"))).unwrap()
        restored.unlink()
        selection = RecordSelection(files=FilesetName("code"), policy=PairSelectionPolicy.source)
        script = """import json
import sys
from pathlib import Path
row = json.load(sys.stdin)
Path("src/b.py").touch()
print(json.dumps({"record_id": row["record_id"], "status": "passed"}))
"""
        with processors(finish={**COMMAND, "command": [sys.executable, "-c", script]}):
            with fileset_cache.scope(FilesetCache()):
                first = process(
                    limits=ALL,
                    selection=resolve_record_selection(
                        selection=selection, check_names=(), relation_filters=()
                    ).unwrap(),
                ).unwrap()

            assert first.frontier_size == 0
            assert first.records_processed == 1
            assert restored.is_file()
            assert {row.source: row.status for row in read_records()} == {
                "@/src/a.py": "passed",
                "@/src/b.py": "pending",
            }

            with fileset_cache.scope(FilesetCache()):
                second = process(
                    limits=ALL,
                    selection=resolve_record_selection(
                        selection=selection, check_names=(), relation_filters=()
                    ).unwrap(),
                ).unwrap()

        assert second.frontier_size == 0
        assert second.records_processed == 1
        assert {row.source: row.status for row in read_records()} == {"@/src/a.py": "passed", "@/src/b.py": "passed"}

    def test_record_budget_allows_admitted_records_to_finish(self) -> None:
        first, second = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))

        with processors(review=REVIEW, decide=DECIDE):
            result = process(
                limits=PARALLEL.replace(at_most=RecordLimit(1)),
                selection=unrestricted_selection(),
            ).unwrap()

        assert result.frontier_size == 1
        assert (result.records_processed, result.dispatches, result.batches) == (1, 2, 2)
        assert result.action_request is None
        assert statuses() == {first.id: "passed", second.id: "pending"}

    @pytest.mark.parametrize(
        ("elapsed", "frontier_size", "dispatches", "status"),
        [(0.25, 0, 2, "passed"), (0.5, 1, 1, "review")],
    )
    def test_launch_window_starts_at_first_dispatch_and_excludes_review_at_the_deadline(
        self, mocker: MockerFixture, elapsed: float, frontier_size: int, dispatches: int, status: str
    ) -> None:
        (record,) = queue(("documentation", "@/a", "@/b"))
        clock = mocker.patch("depmesh.processing.application.monotonic", return_value=0.0)

        def frontiers() -> Iterator[Result[FrontierListing]]:
            clock.return_value = 10.0  # Initial selection takes longer than the launch window.
            selection = unrestricted_selection()
            while True:
                yield processing_frontier(selection=selection)

        def assess(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[RecordDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            clock.return_value += elapsed
            return Ok(
                [
                    ProcessorDecision(
                        record_id=batch[0].record_id, status=CheckStatus("review"), report=CheckReport("Evidence.")
                    )
                ]
            )

        mocker.patch("depmesh.processing.application.processing_frontier", side_effect=frontiers())
        mocker.patch("depmesh.lib.processors.command.run", side_effect=assess)
        limits = ALL.replace(launch_window=timedelta(milliseconds=500))
        with processors(assess={**COMMAND, "output": ["review"]}, decide=DECIDE):
            result = process(limits=limits, selection=unrestricted_selection()).unwrap()

        assert result.frontier_size == frontier_size
        assert (result.records_processed, result.dispatches, result.batches) == (1, dispatches, dispatches)
        assert result.action_request is None
        (stored,) = read_records()
        assert (stored.id, stored.status, stored.report) == (record.id, status, "Evidence.")

    @pytest.mark.parametrize(("status", "frontier_size"), [("review", 2), ("manual", 2), ("passed", 0)])
    def test_expired_launch_window_drains_active_batches_before_reporting_the_frontier(
        self, mocker: MockerFixture, status: str, frontier_size: int
    ) -> None:
        records = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))
        clock = mocker.patch("depmesh.processing.application.monotonic", return_value=10.0)
        started = Barrier(2, timeout=5)

        def assess(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[RecordDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            started.wait()
            clock.return_value = 12.0
            return Ok([ProcessorDecision(record_id=batch[0].record_id, status=CheckStatus(status), report=None)])

        mocker.patch("depmesh.lib.processors.command.run", side_effect=assess)
        limits = PARALLEL.replace(launch_window=timedelta(seconds=1))
        with processors(assess={**COMMAND, "output": [status]}, decide=DECIDE, resolve=REQUEST):
            result = process(limits=limits, selection=unrestricted_selection()).unwrap()
            assert result.frontier_size == frontier_size
            assert (result.records_processed, result.dispatches, result.batches) == (2, 2, 2)
            assert statuses() == {record.id: status for record in records}
            assert (result.action_request is not None) == (status == "manual")
            if status == "review":
                resumed = process(limits=limits, selection=unrestricted_selection()).unwrap()
                assert (resumed.frontier_size, resumed.dispatches) == (0, 2)
                assert statuses() == {record.id: "passed" for record in records}

    def test_frontier_bound_allows_several_steps_but_excludes_newly_unblocked_records(self) -> None:
        downstream, upstream = queue(("documentation", "@/b", "@/c"), ("documentation", "@/a", "@/b"))

        with processors(review=REVIEW, decide=DECIDE):
            result = process(limits=ALL.replace(frontier=True), selection=unrestricted_selection()).unwrap()

        assert result.frontier_size == 1
        assert (result.records_processed, result.dispatches, result.batches) == (1, 2, 2)
        assert statuses() == {upstream.id: "passed", downstream.id: "pending"}

    def test_unbounded_run_advances_the_frontier_after_each_batch(self) -> None:
        downstream, upstream = queue(("documentation", "@/b", "@/c"), ("documentation", "@/a", "@/b"))

        with processors(finish=FINISH):
            result = process(limits=ALL, selection=unrestricted_selection()).unwrap()

        assert result.frontier_size == 0
        assert (result.records_processed, result.dispatches, result.batches) == (2, 2, 2)
        assert result.action_request is None
        assert statuses() == {upstream.id: "passed", downstream.id: "passed"}

    def test_refills_a_free_job_while_an_active_record_still_blocks_its_dependent(self, mocker: MockerFixture) -> None:
        slow, fast, blocked, ready = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/x", "@/y"),
            ("documentation", "@/b", "@/c"),
            ("documentation", "@/y", "@/z"),
        )
        started = Barrier(2, timeout=5)
        refilled = Event()

        def finish(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[RecordDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            (row,) = batch
            if row.record_id in (slow.id, fast.id):
                started.wait()
            if row.record_id == slow.id:
                assert refilled.wait(5)
            elif row.record_id == ready.id:
                refilled.set()
            elif row.record_id == blocked.id:
                assert refilled.is_set()
            return Ok([ProcessorDecision(record_id=row.record_id, status=CheckStatus("passed"), report=None)])

        mocker.patch("depmesh.lib.processors.command.run", side_effect=finish)
        with processors(finish=COMMAND):
            result = process(limits=PARALLEL, selection=unrestricted_selection()).unwrap()

        assert result.frontier_size == 0
        assert (result.records_processed, result.dispatches, result.batches) == (4, 4, 4)
        assert statuses() == {row.id: "passed" for row in (slow, fast, blocked, ready)}

    def test_charges_concurrent_batches_at_dispatch_and_leaves_one_review_for_later(
        self, mocker: MockerFixture
    ) -> None:
        rows = queue(*(("documentation", f"@/src{i}", f"@/doc{i}") for i in range(11)))
        reviews = {rows[i].id for i in (0, 1, 7)}
        started = Barrier(2, timeout=5)

        def assess(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[RecordDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            assert len(batch) == 5
            started.wait()
            return Ok(
                [
                    ProcessorDecision(
                        record_id=row.record_id,
                        status=CheckStatus("review" if row.record_id in reviews else "passed"),
                        report=CheckReport(row.source) if row.record_id in reviews else None,
                    )
                    for row in batch
                ]
            )

        mocker.patch("depmesh.lib.processors.command.run", side_effect=assess)
        assess_batch = {**COMMAND, "batch_by": "frontier", "max_batch_size": 5, "output": ["passed", "review"]}
        limits = PARALLEL.replace(at_most=RecordLimit(10), max_dispatches=DispatchCount(12))
        with processors(assess=assess_batch, decide={**DECIDE, "batch_by": "pair"}):
            result = process(limits=limits, selection=unrestricted_selection()).unwrap()

        assert result.frontier_size == 2
        assert (result.records_processed, result.dispatches, result.batches) == (10, 12, 4)
        stored = read_records()
        assert rows[-1] in stored
        assert sum(row.status == "passed" for row in stored) == 9
        (remaining,) = [row for row in stored if row.status == "review"]
        assert remaining.id in reviews
        assert remaining.report == remaining.source

    @pytest.mark.parametrize("stale", [False, True], ids=["action-request", "stale"])
    def test_drains_in_reverse_completion_order_and_reports_errors_in_dispatch_order(
        self, project: PathInput, mocker: MockerFixture, stale: bool
    ) -> None:
        rows = queue(*(("documentation", f"@/src{i}", f"@/doc{i}") for i in range(7)))
        first_error = ProcessorFailed(
            check=CheckName("documentation"),
            processor=ProcessorName("finish"),
            record_id=RecordId(rows[0].id),
            returncode=7,
            stderr="failed",
        )
        stale_ids = [rows[3].id, rows[5].id] if stale else []
        status = CheckStatus("passed" if stale else "manual")
        if stale:
            (project / "src3").touch()
            (project / "doc5").touch()
        second_applied = Event()

        def finish(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[RecordDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            if batch[0].record_id == rows[0].id:
                assert second_applied.wait(5)
                return Err([first_error])
            assert [row.record_id for row in batch] == [row.id for row in rows[3:6]]
            return Ok([ProcessorDecision(record_id=row.record_id, status=status, report=None) for row in batch])

        def commit(
            batch: Sequence[RecordDetails], decisions: Mapping[RecordId, RecordUpdate], *, verify_files: bool
        ) -> Result[None]:
            result = apply_decisions(batch, decisions, verify_files=verify_files)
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
            )

        assert result.unwrap_err() == [first_error, *(StaleRecord(record_id=RecordId(i)) for i in stale_ids)]
        stored = read_records()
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
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[RecordDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            (row,) = batch
            started.wait()
            return Err(
                [ProcessorFailed(check=row.check, processor=name, record_id=row.record_id, returncode=7, stderr="")]
            )

        mocker.patch("depmesh.lib.processors.command.run", side_effect=fail)
        with processors(finish=COMMAND):
            errors = process(limits=PARALLEL, selection=unrestricted_selection()).unwrap_err()

        assert [error.record_id for error in errors if isinstance(error, ProcessorFailed)] == [
            row.id for row in before[:2]
        ]
        assert len(errors) == 2
        assert read_records() == before

    def test_frontier_read_failure_still_saves_decisions_from_active_jobs(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        active, finished, waiting = queue(
            ("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"), ("documentation", "@/e", "@/f")
        )
        failure = CheckDatabaseError(path=project / "db.sqlite3", reason="read failed")
        refreshed = Event()

        def frontiers() -> Iterator[Result[FrontierListing]]:
            yield processing_frontier(selection=unrestricted_selection())
            refreshed.set()
            yield Err([failure])

        def finish(
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[RecordDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            (row,) = batch
            if row.record_id == active.id:
                assert refreshed.wait(5)
            return Ok([ProcessorDecision(record_id=row.record_id, status=CheckStatus("passed"), report=None)])

        mocker.patch("depmesh.processing.application.processing_frontier", side_effect=frontiers())
        mocker.patch("depmesh.lib.processors.command.run", side_effect=finish)
        with processors(finish=COMMAND):
            errors = process(limits=PARALLEL, selection=unrestricted_selection()).unwrap_err()

        assert errors == [failure]
        assert statuses() == {active.id: "passed", finished.id: "passed", waiting.id: "pending"}

    def test_cached_requests_preempt_earlier_automatic_work_and_repeat_without_a_dispatch(self) -> None:
        _, later, first = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/c", "@/d"),
            ("documentation", "@/e", "@/f"),
        )
        seed_completed_result(later.id, "manual", "Other.")
        seed_completed_result(first.id, "review", " {target}\nEvidence. ")
        before = read_records()
        with processors(finish=FINISH, resolve={**REQUEST, "input": ["review", "manual"]}):
            for _ in range(2):
                result = process(limits=PARALLEL, selection=unrestricted_selection()).unwrap()

                assert (result.records_processed, result.dispatches, result.batches) == (0, 0, 0)
                assert result.frontier_size == 3
                assert result.action_request == ActionRequest(
                    record_id=RecordId(first.id),
                    text=(
                        f"Assess documentation #{CheckedRecordId.build(first.id)} (review) @/e -> @/f "
                        "{evidence} [ {target}\nEvidence. ]"
                    ),
                    transitions=(CheckStatus("passed"), CheckStatus("pending")),
                )
                assert read_records() == before

    def test_completing_one_request_reveals_the_next_for_the_same_frontier(self) -> None:
        first, next_record = queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        options = make_processing_options(project_config.get().config_path)
        with processors(assess=ASSESS):
            for expected, size in [(first.id, 2), (next_record.id, 1)]:
                result = process(limits=ALL, selection=unrestricted_selection()).unwrap()

                assert result.frontier_size == size
                assert result.dispatches == 0
                assert result.action_request is not None
                assert result.action_request.record_id == expected
                request_id = issue_action_request(result.action_request, options).unwrap()
                completed = complete_action_request(
                    request_id, CheckStatus("passed"), report=None, config_path=options.config_path
                ).unwrap()
                assert completed.records_changed == 1

            done = process(limits=ALL, selection=unrestricted_selection()).unwrap()
            assert done.frontier_size == 0
            assert done.action_request is None
            assert statuses() == {first.id: "passed", next_record.id: "passed"}

    def test_request_outside_initial_frontier_preempts_exhausted_limits(self) -> None:
        first, blocked = queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        seed_completed_result(blocked.id, "manual", "Decide.")
        limits = ALL.replace(at_most=RecordLimit(1), max_dispatches=DispatchCount(1), frontier=True)

        with processors(finish=FINISH, resolve=REQUEST):
            result = process(limits=limits, selection=unrestricted_selection()).unwrap()

        assert result.frontier_size == 1
        assert (result.records_processed, result.dispatches, result.batches) == (1, 1, 1)
        assert result.action_request is not None
        assert result.action_request.record_id == blocked.id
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
            name: ProcessorName, processor: ProcessorConfig, batch: Sequence[RecordDetails]
        ) -> Result[Sequence[ProcessorDecision]]:
            (row,) = batch
            if row.record_id == slow.id:
                assert fast_committed.wait(5)
                status = CheckStatus("review")
            else:
                assert row.record_id == fast.id
                status = CheckStatus("manual")
            return Ok([ProcessorDecision(record_id=row.record_id, status=status, report=CheckReport(row.source))])

        def commit(
            batch: Sequence[RecordDetails], decisions: Mapping[RecordId, RecordUpdate], *, verify_files: bool
        ) -> Result[None]:
            saved = apply_decisions(batch, decisions, verify_files=verify_files)
            fast_committed.set()
            return saved

        mocker.patch("depmesh.lib.processors.command.run", side_effect=assess)
        mocker.patch("depmesh.processing.application.apply_decisions", side_effect=commit)
        with processors(
            assess={**COMMAND, "output": ["manual", "review"]},
            resolve={**REQUEST, "input": ["manual", "review"]},
        ):
            result = process(limits=PARALLEL, selection=unrestricted_selection()).unwrap()

        assert (result.records_processed, result.dispatches, result.batches) == (2, 2, 2)
        assert result.frontier_size == 3
        assert result.action_request is not None
        assert result.action_request.record_id == slow.id
        assert result.action_request.text.endswith("[@/a]")
        assert {row.id: (row.status, row.report) for row in read_records()} == {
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
        (record,) = queue(("documentation", "@/a", "@/b"))
        limits = ALL.replace(at_most=RecordLimit(1), frontier=True, max_dispatches=DispatchCount(3))

        with processors(**processors_for_cycle):
            result = process(limits=limits, selection=unrestricted_selection()).unwrap()

        assert (result.records_processed, result.dispatches, result.batches) == (1, 3, 3)
        assert result.frontier_size == 1
        assert result.action_request is None
        assert statuses() == {record.id: status}

    def test_one_processor_accepts_multiple_input_statuses_in_a_batch(self) -> None:
        first, second, third = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/c", "@/d"),
            ("documentation", "@/e", "@/f"),
        )
        seed_completed_result(first.id, "review", " Evidence.\n")
        seed_completed_result(second.id, "review", "")
        with processors(finish={**FINISH, "input": ["pending", "review"]}):
            result = process(limits=ALL, selection=unrestricted_selection()).unwrap()

        assert result.frontier_size == 0
        assert (result.records_processed, result.dispatches, result.batches) == (3, 3, 1)
        assert {row.id: (row.status, row.report, row.queued_at) for row in read_records()} == {
            first.id: ("passed", " Evidence.\n", None),
            second.id: ("passed", "", None),
            third.id: ("passed", None, None),
        }

    def test_constant_pending_withdraws_result_and_requeues_for_manual_work(self) -> None:
        (record,) = queue(("documentation", "@/a", "@/b"))
        seed_completed_result(record.id, "review", "Withdraw.")
        with processors(retry={**DECIDE, "output": ["pending"]}, assess=ASSESS):
            result = process(limits=ALL, selection=unrestricted_selection()).unwrap()

        assert result.frontier_size == 1
        assert result.action_request == ActionRequest(
            record_id=RecordId(record.id),
            text=f"Assess documentation #{CheckedRecordId.build(record.id)} (pending) @/a -> @/b {{evidence}} []",
            transitions=(CheckStatus("passed"),),
        )
        assert result.dispatches == 1
        (stored,) = read_records()
        assert (stored.id, stored.status, stored.report) == (record.id, "pending", None)
        assert stored.queued_at is not None

    @pytest.mark.usefixtures("custom_processor")
    def test_runs_a_dotted_processor_with_custom_settings_and_keeps_reports_across_transitions(self) -> None:
        first, second = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))

        with processors(assess={**CUSTOM, "output": ["review"]}, decide=DECIDE):
            result = process(limits=ALL, selection=unrestricted_selection()).unwrap()

        assert result.frontier_size == 0
        assert (result.records_processed, result.dispatches, result.batches) == (2, 4, 2)
        assert {row.id: (row.status, row.report) for row in read_records()} == {
            first.id: ("passed", "assess Evidence @/a"),
            second.id: ("passed", "assess Evidence @/x"),
        }

    @pytest.mark.usefixtures("custom_processor")
    def test_verifies_files_before_saving_custom_processor_decisions(self, project: PathInput) -> None:
        stale, fresh = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))
        (project / "b").touch()

        with processors(assess=CUSTOM):
            result = process(limits=ALL, selection=unrestricted_selection())

        assert result.unwrap_err() == [StaleRecord(record_id=RecordId(stale.id))]
        assert stale in read_records()
        assert statuses()[fresh.id] == "passed"

    @pytest.mark.parametrize("kind", ["constant", "depmesh.lib.processors.constant"])
    def test_builtin_constant_skips_file_verification_under_either_name(self, project: PathInput, kind: str) -> None:
        (record,) = queue(("documentation", "@/a", "@/b"))
        (project / "b").touch()

        with processors(finish={**FINISH, "kind": kind}):
            result = process(limits=ALL, selection=unrestricted_selection()).unwrap()

        assert result.frontier_size == 0
        assert statuses() == {record.id: "passed"}

    def test_one_custom_decision_outside_output_rejects_the_whole_batch(self, custom_processor: Path) -> None:
        before = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))
        custom_processor.write_text(custom_processor.read_text() + """
def run(name, processor, batch):
    return Ok([
        ProcessorDecision(record_id=batch[0].record_id, status="passed", report=None),
        ProcessorDecision(record_id=batch[1].record_id, status="review", report=None),
    ])
""")

        with processors(assess=CUSTOM):
            (error,) = process(limits=ALL, selection=unrestricted_selection()).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert "decision 2" in error.reason
        assert "review" in error.reason
        assert read_records() == before

    def test_invalid_codex_cli_review_preserves_all_earlier_decisions_and_reports(
        self, project: PathInput, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first, second = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))
        fake_codex(
            project,
            monkeypatch,
            """import json
first, second = json.loads(prompt.splitlines()[-1])["records"]
decision = dict(record_id=first["record_id"], status="passed", report="Replace.")
write_text(response, json.dumps(dict(decisions=[decision], error=None)))
""",
        )
        with processors(review=REVIEW, decide={**DECIDE, "kind": "codex_cli", "prompt": "Review."}):
            result = process(
                limits=ALL.replace(max_dispatches=DispatchCount(2)),
                selection=unrestricted_selection(),
            ).unwrap()
            assert result.frontier_size == 2
            assert statuses() == {first.id: "review", second.id: "review"}
            seed_completed_result(first.id, "review", "Original.")
            seed_completed_result(second.id, "review", "Second.")
            before = read_records()

            failure = process(limits=ALL, selection=unrestricted_selection())

        assert failure.is_err(InvalidProcessorResponse)
        assert read_records() == before

    def test_codex_cli_verifies_live_files_before_saving_only_fresh_decisions(
        self, project: PathInput, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stale, fresh = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))
        fake_codex(
            project,
            monkeypatch,
            """import json
records = json.loads(prompt.splitlines()[-1])["records"]
decisions = [dict(record_id=row["record_id"], status="passed", report=None) for row in records]
write_text(response, json.dumps(dict(decisions=decisions, error=None)))
write_text("b", "")
""",
        )
        with processors(assess={**FINISH, "kind": "codex_cli", "prompt": "Assess."}):
            result = process(limits=ALL, selection=unrestricted_selection())

        assert result.unwrap_err() == [StaleRecord(record_id=RecordId(stale.id))]
        assert stale in read_records()
        assert statuses()[fresh.id] == "passed"

    def test_command_can_requeue_and_complete_records_in_one_batch(self) -> None:
        retry, finish = queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        seed_completed_result(retry.id, "review", "withdraw")
        seed_completed_result(finish.id, "review", "keep")
        script = """import json
import sys
for line in sys.stdin:
    record = json.loads(line)
    status = "pending" if record["source"] == "@/a" else "passed"
    print(json.dumps({"record_id": record["record_id"], "status": status}))
"""
        decide = {
            **DECIDE,
            "kind": "command",
            "command": [sys.executable, "-c", script],
            "output": ["passed", "pending"],
        }

        with processors(decide=decide, assess=ASSESS):
            result = process(limits=ALL, selection=unrestricted_selection()).unwrap()

        assert result.frontier_size == 1
        assert result.action_request is not None
        assert result.action_request.record_id == retry.id
        assert (result.batches, result.dispatches) == (1, 2)
        assert {row.id: (row.status, row.report, row.queued_at is not None) for row in read_records()} == {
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
    print(json.dumps({"record_id": json.loads(line)["record_id"], "status": "passed"}), flush=True)
"""
        decide = {**DECIDE, "kind": "command", "command": [sys.executable, "-c", script + failure]}

        with processors(review=REVIEW, decide=decide):
            result = process(limits=ALL, selection=unrestricted_selection())

        assert result.is_err(error)
        assert statuses() == {first.id: "review", second.id: "review"}

    @pytest.mark.parametrize("operation", ["record_details", "update_results"])
    def test_storage_failure_leaves_the_batch_unchanged(
        self, operation: str, project: PathInput, mocker: MockerFixture
    ) -> None:
        before = queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        failure = CheckDatabaseError(path=project / "db.sqlite3", reason="unavailable")
        mocker.patch.object(storage, operation, return_value=Err([failure]))

        with processors(finish=FINISH):
            assert process(limits=ALL, selection=unrestricted_selection()).unwrap_err() == [failure]
        assert read_records() == before


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestFinishBatches:
    def test_commits_batches_ready_together_in_dispatch_order(self, mocker: MockerFixture) -> None:
        queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        with processors(finish=COMMAND):
            selection = unrestricted_selection()
            (first, processor), (second, _) = processing_frontier(selection=selection).unwrap()
            assert isinstance(processor, ProcessorConfig)
            one: Future[Result[BatchDecisions]] = Future()
            two: Future[Result[BatchDecisions]] = Future()
            finished = {one, two}
            # Choose dispatch order opposite to the iteration order of this set.
            later, earlier = finished
            active: _ActiveBatches = {earlier: (processor, [first]), later: (processor, [second])}
            later.set_result(Ok({second.record_id: (CheckStatus("passed"), None)}))
            earlier.set_result(Ok({first.record_id: (CheckStatus("passed"), None)}))
            mocker.patch("depmesh.processing.application.wait", return_value=(finished, set()))
            commit = mocker.patch("depmesh.processing.application.apply_decisions", wraps=apply_decisions)

            _finish_batches(active, drain=False).unwrap()

        assert [call.args[0] for call in commit.call_args_list] == [[first], [second]]
        assert statuses() == {first.record_id: "passed", second.record_id: "passed"}

    def test_commits_the_successful_batch_when_both_are_ready_and_one_failed(self) -> None:
        failed, saved = queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        with processors(finish=COMMAND):
            selection = unrestricted_selection()
            (first, processor), (second, _) = processing_frontier(selection=selection).unwrap()
            assert isinstance(processor, ProcessorConfig)
            error = ProcessorFailed(
                check=first.check,
                processor=ProcessorName("finish"),
                record_id=first.record_id,
                returncode=1,
                stderr="",
            )
            failure: Future[Result[BatchDecisions]] = Future()
            success: Future[Result[BatchDecisions]] = Future()
            active: _ActiveBatches = {failure: (processor, [first]), success: (processor, [second])}
            failure.set_result(Err([error]))
            success.set_result(Ok({second.record_id: (CheckStatus("passed"), None)}))

            result = _finish_batches(active, drain=False)

        assert result.unwrap_err() == [error]
        assert not active
        assert failed in read_records()
        assert statuses()[saved.id] == "passed"


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestNextBatch:
    @pytest.mark.parametrize(
        ("policy", "size", "indices"),
        [
            ("pair", None, (0,)),
            ("source", None, (0, 2)),
            ("target", None, (0, 3)),
            ("frontier", None, (0, 1, 2, 3)),
            ("frontier", 2, (0, 1)),
        ],
    )
    def test_batch_uses_canonical_endpoints_and_maximum_size_in_frontier_order(
        self, policy: str, size: int | None, indices: tuple[int, ...]
    ) -> None:
        records = queue(
            ("review", "@/a", "@/x"),
            ("review", "@/b", "@/y"),
            ("review", "@/a", "@/z"),
            ("review", "@/c", "@/x"),
        )
        with processors(finish={**FINISH, "batch_by": policy, "max_batch_size": size}):
            selection = unrestricted_selection()
            ready = processing_frontier(selection=selection).unwrap()
            selected = _next_batch(ready, None, set(), 0, ALL)

        assert selected is not None
        processor, batch = selected
        assert processor.batch_by == policy
        assert [row.record_id for row in batch] == [records[index].id for index in indices]
        assert read_records() == records

    def test_whole_frontier_batch_skips_other_checks_and_processors(self) -> None:
        first, _, last, review = queue(
            ("documentation", "@/a", "@/x"),
            ("review", "@/a", "@/x"),
            ("documentation", "@/c", "@/z"),
            ("documentation", "@/e", "@/f"),
        )
        seed_completed_result(review.id, "review", "Keep.")
        with processors(start=REVIEW, finish=DECIDE):
            selection = unrestricted_selection()
            ready = processing_frontier(selection=selection).unwrap()
            selected = _next_batch(ready, None, set(), 0, ALL)

        assert selected is not None
        processor, batch = selected
        assert processor.output == ("review",)
        assert [row.record_id for row in batch] == [first.id, last.id]


class TestSameGroup:
    @pytest.mark.parametrize(
        ("policy", "matches"),
        [
            (BatchPolicy.pair, (True, False, False)),
            (BatchPolicy.source, (True, True, False)),
            (BatchPolicy.target, (True, False, True)),
            (BatchPolicy.frontier, (True, True, True)),
        ],
    )
    def test_groups_by_the_selected_canonical_endpoint(
        self, policy: BatchPolicy, matches: tuple[bool, bool, bool]
    ) -> None:
        first = RecordDetails(
            record_id=RecordId(1),
            check=CheckName("review"),
            source=ProjectPathId("@/a"),
            source_state=FileState.present,
            target=ProjectPathId("@/x"),
            target_state=FileState.present,
            status=CheckStatus("pending"),
            report=None,
        )
        same_source = first.replace(record_id=RecordId(2), target=ProjectPathId("@/y"))
        same_target = first.replace(record_id=RecordId(3), source=ProjectPathId("@/b"))

        assert tuple(_same_group(policy, first, row) for row in (first, same_source, same_target)) == matches
