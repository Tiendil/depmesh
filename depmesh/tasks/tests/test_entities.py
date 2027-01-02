import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest, FileState
from depmesh.policies.entities import (
    PENDING,
    PolicyDefinition,
    PolicyName,
    ProcessorName,
    TaskCount,
    TaskDetails,
    TaskId,
    TaskIdentity,
    TaskReport,
    TaskStatus,
)
from depmesh.storage.entities import TaskOrderTime
from depmesh.tasks.entities import ProcessingState, ScanObservations
from depmesh.tasks.frontier import PrecedenceGraph

UPSTREAM, INDEPENDENT, DOWNSTREAM = map(TaskId, range(1, 4))


class TestProcessingState:
    @pytest.fixture
    def state(self) -> ProcessingState:
        policy = PolicyDefinition.model_validate(
            {
                "relation": "docs",
                "statuses": ["failed", "pending", "passed"],
                "processors": {
                    "assess": {
                        "kind": "command",
                        "command": ["./assess"],
                        "input": ["pending"],
                        "output": ["failed"],
                    },
                    "review": {"kind": "constant", "input": ["failed"], "output": ["passed"]},
                },
            }
        )
        failed = TaskDetails(
            task_id=UPSTREAM,
            policy=PolicyName("documentation"),
            source=ProjectPathId("@/a"),
            target=ProjectPathId("@/b"),
            source_state=FileState.missing,
            target_state=FileState.missing,
            status=TaskStatus("failed"),
            report=None,
        )
        pending = failed.replace(
            task_id=INDEPENDENT, source=ProjectPathId("@/x"), target=ProjectPathId("@/y"), status=PENDING
        )
        blocked = failed.replace(task_id=DOWNSTREAM, source=failed.target, target=ProjectPathId("@/c"))
        review = policy.processors[ProcessorName("review")]
        return ProcessingState(
            selected=TaskCount(4),
            unresolved={
                UPSTREAM: (failed, review),
                INDEPENDENT: (pending, policy.processors[ProcessorName("assess")]),
                DOWNSTREAM: (blocked, review),
            },
            graph=PrecedenceGraph({UPSTREAM: [DOWNSTREAM]}),
            policies={failed.policy: policy},
        )

    @pytest.fixture
    def ready_state(self, state: ProcessingState) -> ProcessingState:
        ids = state.frontier_ids()
        state.set_reports(state.tasks_with_unread_reports(ids))
        state.set_order_times({INDEPENDENT: TaskOrderTime(1), UPSTREAM: TaskOrderTime(2)})
        return state

    def test_frontier_ids__excludes_blocked_tasks(self, state: ProcessingState) -> None:
        assert state.frontier_ids() == {UPSTREAM, INDEPENDENT}

    def test_tasks_with_unread_reports__only_requests_results_on_the_frontier(self, state: ProcessingState) -> None:
        tasks = state.tasks_with_unread_reports(state.frontier_ids())

        assert [task.task_id for task in tasks] == [UPSTREAM]

    @pytest.mark.parametrize("report", [None, TaskReport(""), TaskReport("Details.")])
    def test_set_reports__remembers_even_absent_reports(
        self, state: ProcessingState, report: TaskReport | None
    ) -> None:
        ids = state.frontier_ids()
        (task,) = state.tasks_with_unread_reports(ids)
        state.set_order_times({UPSTREAM: TaskOrderTime(2), INDEPENDENT: TaskOrderTime(1)})

        state.set_reports([task.replace(report=report)])

        assert not state.tasks_with_unread_reports(ids)
        (loaded, _), _ = state.frontier_listing(ids).ready
        assert (loaded.task_id, loaded.report) == (UPSTREAM, report)

    @pytest.mark.parametrize("ids", [set(), {UPSTREAM}])
    def test_missing_order_times__skips_timestamps_without_competing_tasks(
        self, state: ProcessingState, ids: set[TaskId]
    ) -> None:
        assert not state.missing_order_times(ids)

    def test_missing_order_times__only_requests_uncached_times(self, state: ProcessingState) -> None:
        state.set_order_times({INDEPENDENT: TaskOrderTime(1)})

        assert state.missing_order_times(state.frontier_ids()) == {UPSTREAM}

    def test_set_order_times__retains_times_supplied_in_previous_batches(self, state: ProcessingState) -> None:
        state.set_order_times({INDEPENDENT: TaskOrderTime(1)})
        state.set_order_times({UPSTREAM: TaskOrderTime(2)})

        assert not state.missing_order_times(state.frontier_ids())

    def test_frontier_listing__ranks_ready_results_and_counts_all_selected_tasks(
        self, ready_state: ProcessingState
    ) -> None:
        listing = ready_state.frontier_listing(ready_state.frontier_ids())

        assert (listing.selected, listing.unresolved) == (4, 3)
        assert [(row.task_id, processor.kind) for row, processor in listing.ready] == [
            (UPSTREAM, "constant"),
            (INDEPENDENT, "command"),
        ]

    def test_apply_committed_changes__retiring_a_task_releases_its_successor(
        self, ready_state: ProcessingState
    ) -> None:
        ready_state.apply_committed_changes({UPSTREAM: (TaskStatus("passed"), None)})

        ready = ready_state.frontier_ids()
        assert ready == {INDEPENDENT, DOWNSTREAM}
        assert [row.task_id for row in ready_state.tasks_with_unread_reports(ready)] == [DOWNSTREAM]
        assert ready_state.missing_order_times(ready) == {DOWNSTREAM}

    def test_apply_committed_changes__updates_only_the_changed_task_and_its_processor(
        self, ready_state: ProcessingState
    ) -> None:
        ready_state.apply_committed_changes({INDEPENDENT: (TaskStatus("failed"), TaskReport("New."))})

        ids = ready_state.frontier_ids()
        assert ready_state.missing_order_times(ids) == {INDEPENDENT}
        assert not ready_state.tasks_with_unread_reports(ids)
        ready_state.set_order_times({INDEPENDENT: TaskOrderTime(3)})
        listing = ready_state.frontier_listing(ids)
        assert [(task.task_id, task.status, task.report, processor.kind) for task, processor in listing.ready] == [
            (UPSTREAM, "failed", None, "constant"),
            (INDEPENDENT, "failed", "New.", "constant"),
        ]


class TestScanObservations:
    @pytest.mark.parametrize("endpoint", ["source", "target"])
    def test_has_changed__compares_only_observed_versions_and_distinguishes_ineligible_paths(
        self, endpoint: str
    ) -> None:
        source, target = ProjectPathId("@/source"), ProjectPathId("@/target")
        selected = source if endpoint == "source" else target
        digest = FileDigest(b"x" * 32)
        missing = TaskIdentity(
            policy=PolicyName("review"), source=source, source_digest=None, target=target, target_digest=None
        )
        present = missing.replace(source_digest=digest, target_digest=digest)

        assert not ScanObservations(pairs_by_policy={}, digests={}, ineligible=frozenset()).has_changed(present)
        unchanged = ScanObservations(pairs_by_policy={}, digests={selected: digest}, ineligible=frozenset())
        assert not unchanged.has_changed(present)
        assert unchanged.has_changed(missing)
        deleted = ScanObservations(pairs_by_policy={}, digests={selected: None}, ineligible=frozenset())
        assert deleted.has_changed(present)
        assert not deleted.has_changed(missing)
        directory = ScanObservations(pairs_by_policy={}, digests={}, ineligible=frozenset({selected}))
        assert directory.has_changed(missing)
        assert directory.has_changed(present)

    def test_identities_by_policy__preserves_order_and_uses_only_paired_digests(self) -> None:
        pair = RelationPair(ProjectPathId("@/source"), ProjectPathId("@/target"))
        digest = FileDigest(b"x" * 32)
        review, audit = PolicyName("review"), PolicyName("audit")
        result = ScanObservations(
            pairs_by_policy={review: frozenset({pair}), audit: frozenset()},
            digests={pair.source: digest, pair.target: None, ProjectPathId("@/other"): None},
            ineligible=frozenset(),
        )

        identities = result.identities_by_policy
        assert list(identities) == [review, audit]
        assert identities == {
            review: {
                TaskIdentity(
                    policy=review, source=pair.source, source_digest=digest, target=pair.target, target_digest=None
                )
            },
            audit: set(),
        }

    def test_files_examined__includes_paths_that_did_not_yield_a_pair(self) -> None:
        result = ScanObservations(
            pairs_by_policy={},
            digests={ProjectPathId("@/changed"): None},
            ineligible=frozenset({ProjectPathId("@/dir")}),
        )

        assert result.files_examined == 2
