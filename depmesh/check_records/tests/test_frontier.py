import sys
from collections.abc import Iterator
from itertools import pairwise

import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.check_records.frontier import _finish_order, _Node, _source_nodes, frontier_ids
from depmesh.checks.entities import CheckName, RecordId
from depmesh.checks.tests.make import STATUS_FIELDS
from depmesh.discovery.entities import RelationPair
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace


def pair(source: str, target: str) -> RelationPair:
    return RelationPair(ProjectPathId(f"@/{source}"), ProjectPathId(f"@/{target}"))


class TestFinishOrder:
    def test_finishes_each_reachable_node_once_even_with_back_edges_and_overlapping_roots(self) -> None:
        a, b, c, other = map(RecordId, range(1, 5))
        edges: dict[_Node, list[_Node]] = {a: [b, c], b: [c], c: [a], other: [a]}

        assert _finish_order(edges, [a, c]) == [c, b, a]


class TestSourceNodes:
    def test_returns_reachable_source_components_including_non_root_members(self) -> None:
        a, b, c, d, outside, isolated = map(RecordId, range(1, 7))
        edges: dict[_Node, list[_Node]] = {a: [b], b: [a, c], c: [d], d: [c], outside: [a]}

        assert _source_nodes(edges, [a, d, isolated]) == {a, b, isolated}
        assert _source_nodes(edges, [a, d, outside]) == {outside}

    def test_deep_path_through_nonmatching_nodes(self) -> None:
        nodes = [RecordId(i) for i in range(1, max(1500, sys.getrecursionlimit()) + 2)]
        edges: dict[_Node, list[_Node]] = {a: [b] for a, b in pairwise(nodes)}

        assert _source_nodes(edges, [nodes[0], nodes[-1]]) == {nodes[0]}


class TestFrontierIds:
    @pytest.fixture(autouse=True)
    def precedence(self) -> Iterator[None]:
        config = Config.model_validate(
            {
                "version": 3,
                "relations": {"links": {"reverse_id": "linked_by"}},
                "checks": {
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

    @pytest.mark.parametrize(("check", "expected"), [("forward", {1, 3}), ("reverse", {2, 3})])
    def test_direction_orders_records_with_shared_targets(self, check: str, expected: set[int]) -> None:
        records = {RecordId(1): pair("a", "b"), RecordId(2): pair("b", "c"), RecordId(3): pair("x", "c")}

        assert frontier_ids({CheckName(check): records}, set(records)) == expected

    @pytest.mark.parametrize(("source", "target"), [("a", "x"), ("x", "a"), ("b", "x"), ("x", "b")])
    def test_prerequisite_blocks_only_related_checks_that_share_an_endpoint(self, source: str, target: str) -> None:
        before, blocked, independent, unrelated = map(RecordId, range(1, 5))
        records = {
            CheckName("dependent"): {blocked: pair(source, target), independent: pair("c", "d")},
            CheckName("forward"): {before: pair("a", "b")},
            CheckName("reverse"): {unrelated: pair("b", "x")},
        }

        assert frontier_ids(records, {before, blocked, independent, unrelated}) == {before, independent, unrelated}

    def test_prerequisite_cycle_releases_both_records_together(self) -> None:
        review, audit = RecordId(1), RecordId(2)
        records = {CheckName("review"): {review: pair("a", "b")}, CheckName("audit"): {audit: pair("x", "b")}}

        assert frontier_ids(records, {review, audit}) == {review, audit}

    @pytest.mark.parametrize(
        ("matches", "expected"),
        [([], set()), ([1, 2, 3, 4, 5], {4}), ([1, 3, 5], {1, 3}), ([5], {5})],
    )
    def test_only_matching_records_inside_and_outside_a_cycle_block_successors(
        self, matches: list[int], expected: set[int]
    ) -> None:
        records = {
            RecordId(1): pair("a", "b"),
            RecordId(2): pair("b", "c"),
            RecordId(3): pair("c", "a"),
            RecordId(4): pair("x", "a"),
            RecordId(5): pair("c", "d"),
        }

        assert frontier_ids({CheckName("forward"): records}, set(map(RecordId, matches))) == expected

    def test_self_relation_never_blocks_itself(self) -> None:
        loop, after = RecordId(1), RecordId(2)
        records = {loop: pair("a", "a"), after: pair("a", "b")}

        assert frontier_ids({CheckName("forward"): records}, {loop, after}) == {loop}
