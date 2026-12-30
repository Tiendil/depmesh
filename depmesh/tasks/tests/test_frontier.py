import sys
from collections.abc import Iterator
from itertools import pairwise

import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.discovery.entities import RelationPair
from depmesh.policies.entities import PolicyName, TaskId
from depmesh.policies.tests.make import STATUS_DEFINITIONS, STATUS_FIELDS
from depmesh.tasks.frontier import _finish_order, _Node, _source_nodes, frontier_ids
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace


def pair(source: str, target: str) -> RelationPair:
    return RelationPair(ProjectPathId(f"@/{source}"), ProjectPathId(f"@/{target}"))


class TestFinishOrder:
    def test_finishes_each_reachable_node_once_even_with_back_edges_and_overlapping_roots(self) -> None:
        a, b, c, other = map(TaskId, range(1, 5))
        edges: dict[_Node, list[_Node]] = {a: [b, c], b: [c], c: [a], other: [a]}

        assert _finish_order(edges, [a, c]) == [c, b, a]


class TestSourceNodes:
    def test_returns_reachable_source_components_including_non_root_members(self) -> None:
        a, b, c, d, outside, isolated = map(TaskId, range(1, 7))
        edges: dict[_Node, list[_Node]] = {a: [b], b: [a, c], c: [d], d: [c], outside: [a]}

        assert _source_nodes(edges, [a, d, isolated]) == {a, b, isolated}
        assert _source_nodes(edges, [a, d, outside]) == {outside}

    def test_deep_path_through_nonmatching_nodes(self) -> None:
        nodes = [TaskId(i) for i in range(1, max(1500, sys.getrecursionlimit()) + 2)]
        edges: dict[_Node, list[_Node]] = {a: [b] for a, b in pairwise(nodes)}

        assert _source_nodes(edges, [nodes[0], nodes[-1]]) == {nodes[0]}


class TestFrontierIds:
    @pytest.fixture(autouse=True)
    def precedence(self) -> Iterator[None]:
        config = Config.model_validate(
            {
                "version": 3,
                "relations": {"links": {"reverse_id": "linked_by"}},
                "statuses": STATUS_DEFINITIONS,
                "policies": {
                    "forward": {"relation": "links", **STATUS_FIELDS},
                    "reverse": {"relation": "linked_by", **STATUS_FIELDS},
                    "dependent": {"relation": "linked_by", "prerequisites": ["forward"], **STATUS_FIELDS},
                    "review": {"relation": "links", "prerequisites": ["audit"], **STATUS_FIELDS},
                    "audit": {"relation": "links", "prerequisites": ["review"], **STATUS_FIELDS},
                },
            }
        )
        validate_declarations(config).unwrap()
        with workspace.scope(construct_workspace(config)):
            yield

    def test_empty_graph(self) -> None:
        assert frontier_ids({}, set()) == set()

    @pytest.mark.parametrize(("policy", "expected"), [("forward", {1, 3}), ("reverse", {2, 3})])
    def test_direction_orders_tasks_with_shared_targets(self, policy: str, expected: set[int]) -> None:
        tasks = {TaskId(1): pair("a", "b"), TaskId(2): pair("b", "c"), TaskId(3): pair("x", "c")}

        assert frontier_ids({PolicyName(policy): tasks}, set(tasks)) == expected

    @pytest.mark.parametrize(("source", "target"), [("a", "x"), ("x", "a"), ("b", "x"), ("x", "b")])
    def test_prerequisite_blocks_only_related_policies_that_share_an_endpoint(self, source: str, target: str) -> None:
        before, blocked, independent, unrelated = map(TaskId, range(1, 5))
        tasks = {
            PolicyName("dependent"): {blocked: pair(source, target), independent: pair("c", "d")},
            PolicyName("forward"): {before: pair("a", "b")},
            PolicyName("reverse"): {unrelated: pair("b", "x")},
        }

        assert frontier_ids(tasks, {before, blocked, independent, unrelated}) == {before, independent, unrelated}

    def test_prerequisite_cycle_releases_both_tasks_together(self) -> None:
        review, audit = TaskId(1), TaskId(2)
        tasks = {PolicyName("review"): {review: pair("a", "b")}, PolicyName("audit"): {audit: pair("x", "b")}}

        assert frontier_ids(tasks, {review, audit}) == {review, audit}

    @pytest.mark.parametrize(
        ("matches", "expected"),
        [([], set()), ([1, 2, 3, 4, 5], {4}), ([1, 3, 5], {1, 3}), ([5], {5})],
    )
    def test_only_matching_tasks_inside_and_outside_a_cycle_block_successors(
        self, matches: list[int], expected: set[int]
    ) -> None:
        tasks = {
            TaskId(1): pair("a", "b"),
            TaskId(2): pair("b", "c"),
            TaskId(3): pair("c", "a"),
            TaskId(4): pair("x", "a"),
            TaskId(5): pair("c", "d"),
        }

        assert frontier_ids({PolicyName("forward"): tasks}, set(map(TaskId, matches))) == expected

    def test_self_relation_never_blocks_itself(self) -> None:
        loop, after = TaskId(1), TaskId(2)
        tasks = {loop: pair("a", "a"), after: pair("a", "b")}

        assert frontier_ids({PolicyName("forward"): tasks}, {loop, after}) == {loop}
