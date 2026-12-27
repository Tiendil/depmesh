import sys
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Err
from llm_tool_cli.paths import PathInput, ProjectPathId
from pytest_mock import MockerFixture

from depmesh import storage
from depmesh.check_records import processing_frontier
from depmesh.check_records.tests.helpers import queue
from depmesh.checks.entities import (
    BatchPolicy,
    CheckDefinition,
    CheckName,
    CheckStatus,
    ProcessorKind,
    ProcessorName,
    RecordDetails,
    RecordId,
    RecordLimit,
)
from depmesh.domain.entities import FileState
from depmesh.processing import process
from depmesh.processing.application import _dispatch, _next_batch, _same_group
from depmesh.processing.entities import DispatchCount, ProcessingLimits, ProcessingOutcome
from depmesh.processing.errors import InvalidProcessorResponse, ProcessorFailed, UnsupportedProcessor
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.tests.helpers import read_records, seed_completed_result, storage_scope
from depmesh.workspace import workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "runtime_settings", "storage_scope", "workspace_scope"]

ALL = ProcessingLimits(at_most=None, max_dispatches=None, frontier=False)
FINISH = {"kind": "constant", "input": ["pending"], "output": ["passed"], "batch_by": "frontier"}
REVIEW = {**FINISH, "output": ["review"]}
DECIDE = {**FINISH, "input": ["review"]}


@contextmanager
def processors(**definitions: object) -> Iterator[None]:
    active = workspace.get()
    checks = dict(active.checks)
    for name in (CheckName("documentation"), CheckName("review")):
        checks[name] = CheckDefinition.model_validate(
            {
                "relation": checks[name].relation,
                "statuses": {
                    "pending": "No result.",
                    "review": "Needs review.",
                    "manual": "Needs a decision.",
                    "passed": "OK.",
                },
                "final_statuses": ["passed"],
                "processors": definitions,
            }
        )
    with workspace.scope(active.replace(checks=checks)):
        yield


def statuses() -> dict[int, str]:
    return {row.id: row.status for row in read_records()}


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestProcess:
    def test_record_budget_allows_admitted_records_to_finish(self) -> None:
        first, second = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))

        with processors(review=REVIEW, decide=DECIDE):
            result = process(limits=ALL.replace(at_most=RecordLimit(1))).unwrap()

        assert result.outcome == ProcessingOutcome.limited
        assert (result.records_processed, result.dispatches, result.batches) == (1, 2, 2)
        assert not result.record_ids
        assert statuses() == {first.id: "passed", second.id: "pending"}

    def test_frontier_bound_allows_several_steps_but_excludes_newly_unblocked_records(self) -> None:
        downstream, upstream = queue(("documentation", "@/b", "@/c"), ("documentation", "@/a", "@/b"))

        with processors(review=REVIEW, decide=DECIDE):
            result = process(limits=ALL.replace(frontier=True)).unwrap()

        assert result.outcome == ProcessingOutcome.limited
        assert (result.records_processed, result.dispatches, result.batches) == (1, 2, 2)
        assert statuses() == {upstream.id: "passed", downstream.id: "pending"}

    def test_unbounded_run_advances_the_frontier_after_each_batch(self) -> None:
        downstream, upstream = queue(("documentation", "@/b", "@/c"), ("documentation", "@/a", "@/b"))

        with processors(finish=FINISH):
            result = process(limits=ALL).unwrap()

        assert result.outcome == ProcessingOutcome.completed
        assert (result.records_processed, result.dispatches, result.batches) == (2, 2, 2)
        assert not result.record_ids
        assert statuses() == {upstream.id: "passed", downstream.id: "passed"}

    def test_all_stops_preempt_ready_work_and_manual_records_in_frontier_order(self) -> None:
        removed, _, final, manual = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/c", "@/d"),
            ("documentation", "@/e", "@/f"),
            ("documentation", "@/g", "@/h"),
        )
        seed_completed_result(removed.id, "old", "Historical.")
        seed_completed_result(final.id, "passed", None)
        seed_completed_result(manual.id, "manual", None)
        before = read_records()
        with processors(finish=FINISH):
            result = process(limits=ALL, stop_on={CheckStatus("passed"), CheckStatus("old")}).unwrap()

        assert result.outcome == ProcessingOutcome.stopped
        assert (result.records_processed, result.dispatches, result.batches) == (0, 0, 0)
        assert result.record_ids == (final.id, removed.id)
        assert read_records() == before

    def test_new_stop_outside_initial_frontier_preempts_exhausted_limits(self) -> None:
        first, blocked = queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        seed_completed_result(blocked.id, "review", "Stop here.")
        limits = ProcessingLimits(at_most=RecordLimit(1), max_dispatches=DispatchCount(1), frontier=True)

        with processors(finish=FINISH, decide=DECIDE):
            result = process(limits=limits, stop_on={CheckStatus("review")}).unwrap()

        assert result.outcome == ProcessingOutcome.stopped
        assert (result.records_processed, result.dispatches, result.batches) == (1, 1, 1)
        assert result.record_ids == (blocked.id,)
        assert statuses() == {first.id: "passed", blocked.id: "review"}

    def test_manual_predecessors_block_dependents_after_independent_work_exhausts_budget(self) -> None:
        manual, blocked, other, ready = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/b", "@/c"),
            ("documentation", "@/d", "@/e"),
            ("documentation", "@/x", "@/y"),
        )
        seed_completed_result(manual.id, "manual", "Review this.")
        seed_completed_result(other.id, "removed", None)

        with processors(finish=FINISH):
            result = process(limits=ALL.replace(max_dispatches=DispatchCount(1))).unwrap()

        assert result.outcome == ProcessingOutcome.blocked
        assert result.record_ids == (manual.id, other.id)
        assert (result.records_processed, result.dispatches, result.batches) == (1, 1, 1)
        assert statuses() == {manual.id: "manual", blocked.id: "pending", other.id: "removed", ready.id: "passed"}

    def test_one_processor_accepts_multiple_input_statuses_in_a_batch(self) -> None:
        first, second, third = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/c", "@/d"),
            ("documentation", "@/e", "@/f"),
        )
        seed_completed_result(first.id, "review", " Evidence.\n")
        seed_completed_result(second.id, "review", "")
        with processors(finish={**FINISH, "input": ["pending", "review"]}):
            result = process(limits=ALL).unwrap()

        assert result.outcome == ProcessingOutcome.completed
        assert (result.records_processed, result.dispatches, result.batches) == (3, 3, 1)
        assert {row.id: (row.status, row.report, row.queued_at) for row in read_records()} == {
            first.id: ("passed", " Evidence.\n", None),
            second.id: ("passed", "", None),
            third.id: ("passed", None, None),
        }

    def test_constant_pending_withdraws_result_and_requeues_for_manual_work(self) -> None:
        (record,) = queue(("documentation", "@/a", "@/b"))
        seed_completed_result(record.id, "review", "Withdraw.")
        with processors(retry={**DECIDE, "output": ["pending"]}):
            result = process(limits=ALL).unwrap()

        assert result.outcome == ProcessingOutcome.blocked
        assert result.record_ids == (record.id,)
        assert result.dispatches == 1
        (stored,) = read_records()
        assert (stored.id, stored.status, stored.report) == (record.id, "pending", None)
        assert stored.queued_at is not None

    def test_unsupported_processor_fails_only_when_selected_and_keeps_earlier_batches(self) -> None:
        first, second = queue(("documentation", "@/a", "@/b"), ("documentation", "@/x", "@/y"))
        with processors(review=REVIEW, decide={**DECIDE, "kind": "codex", "prompt": "Review."}):
            result = process(limits=ALL.replace(max_dispatches=DispatchCount(2))).unwrap()
            assert result.outcome == ProcessingOutcome.limited
            assert statuses() == {first.id: "review", second.id: "review"}
            before = read_records()

            failure = process(limits=ALL)

        assert failure.unwrap_err() == [
            UnsupportedProcessor(
                check=CheckName("documentation"),
                processor=ProcessorName("decide"),
                processor_kind=ProcessorKind.codex,
                record_id=RecordId(first.id),
            )
        ]
        assert read_records() == before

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

        with processors(decide=decide):
            result = process(limits=ALL).unwrap()

        assert result.outcome == ProcessingOutcome.blocked
        assert result.record_ids == (retry.id,)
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
            result = process(limits=ALL)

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
            assert process(limits=ALL).unwrap_err() == [failure]
        assert read_records() == before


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
            ready = [record for record, _ in processing_frontier().unwrap()]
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
            ready = [record for record, _ in processing_frontier().unwrap()]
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


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestDispatch:
    def test_constant_changes_only_the_supplied_records(self) -> None:
        first, other, last = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/c", "@/d"),
            ("documentation", "@/e", "@/f"),
        )
        with processors(finish=FINISH):
            ready = [record for record, _ in processing_frontier().unwrap()]
            finish = workspace.get().checks[CheckName("documentation")].processors[ProcessorName("finish")]

            _dispatch(finish, [ready[0], ready[2]]).unwrap()

        assert statuses() == {first.id: "passed", other.id: "pending", last.id: "passed"}
        assert other in read_records()
