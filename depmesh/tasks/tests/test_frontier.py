import sys
from itertools import pairwise

import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileState, RelationId
from depmesh.policies.entities import PENDING, PolicyDefinitions, PolicyName, TaskDetails, TaskId, TaskStatus
from depmesh.policies.tests.make import make_policy
from depmesh.tasks.frontier import PrecedenceGraph, order_tasks

REVERSE = RelationId("linked_by")


def pair(source: str, target: str) -> RelationPair:
    return RelationPair(ProjectPathId(f"@/{source}"), ProjectPathId(f"@/{target}"))


class TestOrderTasks:
    @pytest.mark.parametrize(
        ("assessments", "order"),
        [
            pytest.param([], [], id="empty"),
            pytest.param([("review", "pending"), ("audit", "pending")], [0, 1], id="queue-order"),
            pytest.param(
                [
                    ("review", "old"),
                    ("review", "failed"),
                    ("audit", "pending"),
                    ("review", "passed"),
                    ("audit", "failed"),
                ],
                [2, 3, 1, 4, 0],
                id="status-rank-then-storage-order",
            ),
        ],
    )
    def test_ranks_statuses_and_preserves_input_order_for_ties_or_pending_only(
        self, assessments: list[tuple[str, str]], order: list[int]
    ) -> None:
        review = make_policy(relation=REVERSE)
        audit = review.replace(statuses=(PENDING, TaskStatus("failed"), TaskStatus("passed")))
        original = [
            TaskDetails(
                task_id=TaskId(len(assessments) - index),
                policy=PolicyName(name),
                source=ProjectPathId(f"@/{index}"),
                target=ProjectPathId("@/doc"),
                source_state=FileState.missing,
                target_state=FileState.missing,
                status=TaskStatus(status),
                report=None,
            )
            for index, (name, status) in enumerate(assessments)
        ]
        tasks = original.copy()

        order_tasks(tasks, {PolicyName("review"): review, PolicyName("audit"): audit})

        assert tasks == [original[index] for index in order]


class TestPrecedenceGraph:
    @pytest.fixture
    def policies(self) -> PolicyDefinitions:
        forward = make_policy(relation=RelationId("links"))
        reverse = make_policy(relation=REVERSE)
        return {
            PolicyName("forward"): forward,
            PolicyName("reverse"): reverse,
            PolicyName("dependent"): reverse.replace(prerequisites=(PolicyName("forward"),)),
            PolicyName("review"): forward.replace(prerequisites=(PolicyName("audit"),)),
            PolicyName("audit"): forward.replace(prerequisites=(PolicyName("review"),)),
        }

    def test__finish_order__visits_each_node_once_with_back_edges_and_overlapping_roots(self) -> None:
        a, b, c, other = map(TaskId, range(1, 5))
        graph = PrecedenceGraph({a: [b, c], b: [c], c: [a], other: [a]})

        assert graph._finish_order([a, c]) == [c, b, a]

    def test__source_nodes__returns_reachable_source_components_including_non_root_members(self) -> None:
        a, b, c, d, outside, isolated = map(TaskId, range(1, 7))
        graph = PrecedenceGraph({a: [b], b: [a, c], c: [d], d: [c], outside: [a]})

        assert graph._source_nodes([a, d, isolated]) == {a, b, isolated}
        assert graph._source_nodes([a, d, outside]) == {outside}

    def test__source_nodes__follows_a_deep_path_through_nonmatching_nodes(self) -> None:
        nodes = [TaskId(i) for i in range(1, max(1500, sys.getrecursionlimit()) + 2)]
        graph = PrecedenceGraph({a: [b] for a, b in pairwise(nodes)})

        assert graph._source_nodes([nodes[0], nodes[-1]]) == {nodes[0]}

    def test_frontier_ids__reuses_paths_through_completed_tasks_as_the_matches_shrink(self) -> None:
        first, bridge, last = map(TaskId, range(1, 4))
        graph = PrecedenceGraph({first: [bridge], bridge: [last]})

        assert graph.frontier_ids({first, bridge, last}) == {first}
        assert graph.frontier_ids({first, last}) == {first}
        assert graph.frontier_ids({last}) == {last}
        assert graph.frontier_ids(set()) == set()

    def test_from_pairs__empty_graph(self) -> None:
        graph = PrecedenceGraph.from_pairs({}, policies={}, reverse_relations=set())

        assert graph.frontier_ids(set()) == set()

    @pytest.mark.parametrize(("policy", "expected"), [("forward", {1, 3}), ("reverse", {2, 3})])
    def test_from_pairs__direction_orders_tasks_with_shared_targets(
        self, policies: PolicyDefinitions, policy: str, expected: set[int]
    ) -> None:
        tasks = {TaskId(1): pair("a", "b"), TaskId(2): pair("b", "c"), TaskId(3): pair("x", "c")}

        graph = PrecedenceGraph.from_pairs({PolicyName(policy): tasks}, policies=policies, reverse_relations={REVERSE})

        assert graph.frontier_ids(set(tasks)) == expected

    @pytest.mark.parametrize(("source", "target"), [("a", "x"), ("x", "a"), ("b", "x"), ("x", "b")])
    def test_from_pairs__prerequisite_blocks_only_related_policies_that_share_an_endpoint(
        self, policies: PolicyDefinitions, source: str, target: str
    ) -> None:
        before, blocked, independent, unrelated = map(TaskId, range(1, 5))
        tasks = {
            PolicyName("dependent"): {blocked: pair(source, target), independent: pair("c", "d")},
            PolicyName("forward"): {before: pair("a", "b")},
            PolicyName("reverse"): {unrelated: pair("b", "x")},
        }

        graph = PrecedenceGraph.from_pairs(tasks, policies=policies, reverse_relations={REVERSE})

        assert graph.frontier_ids({before, blocked, independent, unrelated}) == {before, independent, unrelated}

    def test_from_pairs__prerequisite_cycle_releases_both_tasks_together(self, policies: PolicyDefinitions) -> None:
        review, audit = TaskId(1), TaskId(2)
        tasks = {PolicyName("review"): {review: pair("a", "b")}, PolicyName("audit"): {audit: pair("x", "b")}}

        graph = PrecedenceGraph.from_pairs(tasks, policies=policies, reverse_relations={REVERSE})

        assert graph.frontier_ids({review, audit}) == {review, audit}

    @pytest.mark.parametrize(
        ("matches", "expected"),
        [([], set()), ([1, 2, 3, 4, 5], {4}), ([1, 3, 5], {1, 3}), ([5], {5})],
    )
    def test_frontier_ids__only_matching_tasks_inside_and_outside_a_cycle_block_successors(
        self, policies: PolicyDefinitions, matches: list[int], expected: set[int]
    ) -> None:
        tasks = {
            TaskId(1): pair("a", "b"),
            TaskId(2): pair("b", "c"),
            TaskId(3): pair("c", "a"),
            TaskId(4): pair("x", "a"),
            TaskId(5): pair("c", "d"),
        }

        graph = PrecedenceGraph.from_pairs(
            {PolicyName("forward"): tasks}, policies=policies, reverse_relations={REVERSE}
        )

        assert graph.frontier_ids(set(map(TaskId, matches))) == expected

    def test_from_pairs__self_relation_never_blocks_itself(self, policies: PolicyDefinitions) -> None:
        loop, after = TaskId(1), TaskId(2)
        tasks = {loop: pair("a", "a"), after: pair("a", "b")}

        graph = PrecedenceGraph.from_pairs(
            {PolicyName("forward"): tasks}, policies=policies, reverse_relations={REVERSE}
        )

        assert graph.frontier_ids({loop, after}) == {loop}
