from __future__ import annotations

from collections import Counter

import pytest
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.paths import ProjectPathId
from pytest_mock import MockerFixture

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches, SelectionPartition, agree_matches
from depmesh.filesets.entities import MISSING, BindingName, BindingText, MissingValue
from depmesh.filesets.tests.make import make_bindings, make_selection_partition


@pytest.fixture
def comparison_counts(mocker: MockerFixture) -> Counter[str]:
    # Count without keeping a mock call record for every pair of partitions.
    counts: Counter[str] = Counter()
    merge = Bindings.merge
    is_compatible = Bindings.is_compatible

    def count_merge(left: Bindings, *others: Bindings) -> Bindings | None:
        counts["merge"] += 1
        return merge(left, *others)

    def count_compatible(left: Bindings, right: Bindings) -> bool:
        counts["is_compatible"] += 1
        return is_compatible(left, right)

    mocker.patch.object(Bindings, "merge", count_merge)
    mocker.patch.object(Bindings, "is_compatible", count_compatible)
    return counts


def separate_partitions(side: str) -> tuple[SelectionPartition, ...]:
    return tuple(make_selection_partition(f"@/{side}/{i:03}.py", N=str(i)) for i in range(300))


@pytest.fixture
def sparse_matches() -> tuple[SelectionMatches, SelectionMatches]:
    left = SelectionMatches(
        partitions=(
            make_selection_partition("@/a.py", "@/conflict.py", "@/b.py", M=MISSING),
            make_selection_partition("@/c.py", "@/keep.py", E=""),
            *separate_partitions("left"),
        )
    )
    right = SelectionMatches(
        partitions=(
            make_selection_partition("@/a.py", "@/b.py", E=""),
            make_selection_partition("@/c.py", M=MISSING),
            make_selection_partition("@/conflict.py", M=""),
            *separate_partitions("right"),
        )
    )
    return left, right


class TestBindings:
    def test_get__empty_assignment_leaves_names_unbound(self) -> None:
        assert Bindings({}).get(BindingName("M")) is None

    def test_setattr__values_are_read_only(self) -> None:
        bindings = Bindings({})

        with pytest.raises(AttributeError):
            setattr(bindings, "values", make_bindings(M="changed").values)

    def test_init__takes_snapshot_of_input_mapping(self) -> None:
        source = {BindingName("M"): BindingText("original")}
        bindings = Bindings(source)
        source[BindingName("M")] = BindingText("changed")

        assert bindings.values == {"M": "original"}

    def test_init__missing_empty_and_unbound_are_distinct(self) -> None:
        bindings = make_bindings(M=MISSING, E="")

        assert bindings.values == {"M": MISSING, "E": ""}
        assert "U" not in bindings.values

    def test_init__binding_text_is_literal(self) -> None:
        bindings = make_bindings(_Missing0="MISSING", Unbound="UNBOUND", _="  x*{other}$name  ")

        assert bindings.values == {"_Missing0": "MISSING", "Unbound": "UNBOUND", "_": "  x*{other}$name  "}

    def test_get__distinguishes_unbound_missing_empty_and_literal_values(self) -> None:
        bindings = make_bindings(M=MISSING, E="", T="MISSING")

        assert bindings.get(BindingName("U")) is None
        assert bindings.get(BindingName("M")) == MISSING
        assert bindings.get(BindingName("E")) == ""
        assert bindings.get(BindingName("T")) == "MISSING"

    def test_eq__compares_complete_assignment_by_value(self) -> None:
        bindings = make_bindings(M=MISSING, E="")

        assert bindings == make_bindings(E="", M=MISSING)
        assert bindings != make_bindings(E="", M="")
        assert bindings != make_bindings(E="")

    def test_project__keeps_selected_values_including_missing_and_empty(self) -> None:
        bindings = make_bindings(M=MISSING, E="", A="text", other="unused")

        projected = bindings.project(
            frozenset({BindingName("M"), BindingName("E"), BindingName("A"), BindingName("U")})
        )

        assert projected == make_bindings(M=MISSING, E="", A="text")

    def test_project__no_relevant_names(self) -> None:
        assert make_bindings(M="value").project(frozenset()) == Bindings({})

    @pytest.mark.parametrize(
        ("first", "second", "expected"),
        [
            (Bindings({}), Bindings({}), True),
            (make_bindings(M=MISSING, E=""), Bindings({}), True),
            (make_bindings(A="text"), make_bindings(B="other"), True),
            (
                make_bindings(T="same", M=MISSING, E="", A="text"),
                make_bindings(E="", T="same", M=MissingValue(), B="other"),
                True,
            ),
            (make_bindings(M="left", T="same"), make_bindings(T="same", M="right"), False),
            (make_bindings(M=MISSING), make_bindings(M=""), False),
            (make_bindings(M=MISSING), make_bindings(M="MISSING"), False),
        ],
    )
    def test_is_compatible__shared_names_must_agree(self, first: Bindings, second: Bindings, expected: bool) -> None:
        assert first.is_compatible(second) is expected
        assert second.is_compatible(first) is expected

    @pytest.mark.parametrize(
        ("matches", "expected"),
        [
            ((), Bindings({})),
            ((make_bindings(A="text"), make_bindings(B="other")), make_bindings(A="text", B="other")),
            ((make_bindings(M=MISSING), Bindings({}), make_bindings(M=MISSING)), make_bindings(M=MISSING)),
            ((make_bindings(E=""), make_bindings(E="")), make_bindings(E="")),
            ((make_bindings(M="left"), make_bindings(M="right")), None),
            ((make_bindings(M=MISSING), make_bindings(M="")), None),
            ((make_bindings(M=MISSING), make_bindings(M="MISSING")), None),
        ],
    )
    def test_merge__compatible_values_merge_and_incompatible_values_do_not_match(
        self, matches: tuple[Bindings, ...], expected: Bindings | None
    ) -> None:
        first, *others = matches or (Bindings({}),)

        assert first.merge(*others) == expected

    def test_merge__without_other_assignments_keeps_receiver(self) -> None:
        bindings = make_bindings(M=MISSING, E="")

        assert bindings.merge() == bindings

    def test_hash__equal_assignments_are_keys_independent_of_binding_order(self) -> None:
        first = make_bindings(B="", A=MISSING)
        second = make_bindings(A=MissingValue(), B="")

        assert first == second
        assert hash(first) == hash(second)
        assert {first: "match"}[second] == "match"
        assert len({first, second}) == 1

    def test_hash__distinct_binding_states_remain_distinct_keys(self) -> None:
        assignments = {
            make_bindings(M=MISSING): "missing",
            make_bindings(M=""): "empty",
            Bindings({}): "unbound",
            make_bindings(M="MISSING"): "literal",
        }

        assert len(assignments) == 4
        assert assignments[make_bindings(M=MissingValue())] == "missing"
        assert assignments[make_bindings(M="")] == "empty"
        assert assignments[Bindings({})] == "unbound"
        assert assignments[make_bindings(M="MISSING")] == "literal"


class TestSelectionPartition:
    def test_init__requires_nonempty_filenames(self) -> None:
        bindings = make_bindings(M=MISSING, E="")

        with pytest.raises(errors.EmptySelectionPartition) as failure:
            SelectionPartition(bindings=bindings, files=frozenset())

        assert failure.value.details == {"bindings": {"M": MISSING, "E": ""}}

    def test_eq__compares_bindings_and_filenames_by_value(self) -> None:
        partition = make_selection_partition("@/a.py", "@/b.py", M=MISSING, E="")

        assert partition == make_selection_partition("@/b.py", "@/a.py", E="", M=MISSING)
        assert partition != make_selection_partition("@/a.py", "@/b.py", M="", E="")
        assert partition != make_selection_partition("@/a.py", M=MISSING, E="")

    def test_setattr__fields_are_read_only(self) -> None:
        partition = make_selection_partition("@/a.py", M="original")

        with pytest.raises(AttributeError):
            setattr(partition, "bindings", Bindings({}))
        with pytest.raises(AttributeError):
            setattr(partition, "files", frozenset({ProjectPathId("@/b.py")}))


class TestSelectionMatches:
    def test_init__rejects_uncoalesced_equal_assignments(self) -> None:
        partitions = (make_selection_partition("@/a.py", M="x"), make_selection_partition("@/b.py", M="x"))

        with pytest.raises(errors.UncoalescedSelectionPartitions) as failure:
            SelectionMatches(partitions=partitions)

        assert failure.value.details == {"bindings": {"M": "x"}}

    def test_init__rejects_overlapping_filenames(self) -> None:
        partitions = (
            make_selection_partition("@/a.py", "@/b.py", "@/z.py", M="x"),
            make_selection_partition("@/z.py", "@/b.py", "@/c.py", M="y"),
        )

        with pytest.raises(errors.OverlappingSelectionPartitions) as failure:
            SelectionMatches(partitions=partitions)

        assert failure.value.details == {"filename": "@/b.py"}

    def test_eq__compares_partition_values(self) -> None:
        matches = SelectionMatches(
            partitions=(make_selection_partition("@/a.py", M=MISSING, E=""), make_selection_partition("@/b.py"))
        )

        assert matches == SelectionMatches(
            partitions=(make_selection_partition("@/a.py", E="", M=MISSING), make_selection_partition("@/b.py"))
        )
        assert matches != SelectionMatches(
            partitions=(make_selection_partition("@/a.py", E="", M=""), make_selection_partition("@/b.py"))
        )
        assert matches != SelectionMatches(())

    def test_setattr__partitions_are_read_only(self) -> None:
        matches = SelectionMatches(partitions=(make_selection_partition("@/a.py"),))

        with pytest.raises(AttributeError):
            setattr(matches, "partitions", ())

    def test_paths__combines_files_across_bindings(self) -> None:
        matches = SelectionMatches(
            (make_selection_partition("@/a", "@/b", M="first"), make_selection_partition("@/c", M="second"))
        )

        assert matches.paths == frozenset({ProjectPathId("@/a"), ProjectPathId("@/b"), ProjectPathId("@/c")})
        assert matches.project(frozenset()).paths is matches.paths

    def test_from_paths__empty_set_has_no_partitions(self) -> None:
        assert SelectionMatches.from_paths(frozenset()) == SelectionMatches(())

    def test_from_paths__shares_one_unbound_partition(self) -> None:
        paths = frozenset({ProjectPathId("@/a"), ProjectPathId("@/b")})

        matches = SelectionMatches.from_paths(paths)

        assert matches.partitions == (make_selection_partition("@/a", "@/b"),)
        assert matches.paths is paths

    def test_from_partitions__empty_input(self) -> None:
        assert SelectionMatches.from_partitions(()) == SelectionMatches(())

    def test_from_partitions__coalesces_equal_bindings_and_orders_by_smallest_filename(self) -> None:
        partitions = (
            make_selection_partition("@/z.py", M=MISSING, E=""),
            make_selection_partition("@/d.py", M="MISSING"),
            make_selection_partition("@/c.py"),
            make_selection_partition("@/b.py", M=""),
            make_selection_partition("@/a.py", "@/z.py", E="", M=MISSING),
        )

        matches = SelectionMatches.from_partitions(iter(partitions))

        assert matches.partitions == (
            make_selection_partition("@/a.py", "@/z.py", M=MISSING, E=""),
            make_selection_partition("@/b.py", M=""),
            make_selection_partition("@/c.py"),
            make_selection_partition("@/d.py", M="MISSING"),
        )

    def test_from_partitions__rejects_conflicting_overlaps(self) -> None:
        partitions = (make_selection_partition("@/a.py", M="x"), make_selection_partition("@/a.py", M="y"))

        with pytest.raises(errors.OverlappingSelectionPartitions) as failure:
            SelectionMatches.from_partitions(partitions)

        assert failure.value.details == {"filename": "@/a.py"}

    @pytest.mark.parametrize("matches", [(), (SelectionMatches(()),)])
    def test_union__empty_matches(self, matches: tuple[SelectionMatches, ...]) -> None:
        assert SelectionMatches.union(matches).unwrap() == SelectionMatches(())

    def test_union__coalesces_equal_overlaps_and_preserves_disjoint_assignments(self) -> None:
        matches = (
            SelectionMatches(
                partitions=(
                    make_selection_partition("@/b.py", "@/c.py", M=MISSING),
                    make_selection_partition("@/d.py", M=""),
                )
            ),
            SelectionMatches(()),
            SelectionMatches(
                partitions=(
                    make_selection_partition("@/a.py", "@/b.py", M=MISSING),
                    make_selection_partition("@/e.py"),
                )
            ),
        )

        assert SelectionMatches.union(iter(matches)).unwrap().partitions == (
            make_selection_partition("@/a.py", "@/b.py", "@/c.py", M=MISSING),
            make_selection_partition("@/d.py", M=""),
            make_selection_partition("@/e.py"),
        )

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            (Bindings({}), make_bindings(M=MISSING)),
            (Bindings({}), make_bindings(M="")),
            (make_bindings(M=MISSING), make_bindings(M="")),
            (make_bindings(M=MISSING), make_bindings(M="MISSING")),
        ],
    )
    def test_union__distinct_binding_states_conflict_on_overlap(self, first: Bindings, second: Bindings) -> None:
        identity = ProjectPathId("@/a.py")
        files = frozenset({identity})
        matches = tuple(
            SelectionMatches(partitions=(SelectionPartition(bindings=bindings, files=files),))
            for bindings in (first, second)
        )

        with error_scope("fileset `subject`", environment=True):
            result = SelectionMatches.union(matches)

        assert result.unwrap_err() == [
            errors.AmbiguousSelection(
                identity=identity, scope=("fileset `subject`",), first=first.values, second=second.values
            )
        ]

    def test_union__reports_smallest_conflict_in_first_conflicting_partition(self) -> None:
        matches = (
            SelectionMatches(
                partitions=(
                    make_selection_partition("@/b.py", "@/z.py", M="other"),
                    make_selection_partition("@/m.py", M="first"),
                )
            ),
            SelectionMatches(
                partitions=(
                    make_selection_partition("@/a.py", "@/b.py", M="other"),
                    make_selection_partition("@/c.py", "@/z.py", "@/m.py", M="second"),
                )
            ),
            SelectionMatches(partitions=(make_selection_partition("@/0.py", "@/b.py", M="third"),)),
        )

        (failure,) = SelectionMatches.union(iter(matches)).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity == "@/m.py"
        assert failure.first == {"M": "first"}
        assert failure.second == {"M": "second"}

    def test_project__projects_bindings_and_regroups_equal_assignments(self) -> None:
        matches = SelectionMatches(
            partitions=(
                make_selection_partition("@/a.py", M=MISSING, unused="first"),
                make_selection_partition("@/b.py", M=MISSING, unused="second"),
                make_selection_partition("@/c.py", M=""),
                make_selection_partition("@/d.py"),
            )
        )

        assert matches.project(frozenset({BindingName("M")})).partitions == (
            make_selection_partition("@/a.py", "@/b.py", M=MISSING),
            make_selection_partition("@/c.py", M=""),
            make_selection_partition("@/d.py"),
        )
        assert matches.project(frozenset()).partitions == (
            make_selection_partition("@/a.py", "@/c.py", "@/d.py", "@/b.py"),
        )

    def test_project__empty_matches(self) -> None:
        assert SelectionMatches(()).project(frozenset({BindingName("M")})) == SelectionMatches(())

    def test__overlaps__yields_each_pair_once_and_keeps_unmatched_left_partitions(self) -> None:
        shared = make_selection_partition("@/a.py", "@/b.py", M="shared")
        separate = make_selection_partition("@/c.py", M="separate")
        hit = make_selection_partition("@/a.py", "@/b.py", M="different")
        left = SelectionMatches((shared, separate))
        right = SelectionMatches((hit, make_selection_partition("@/d.py")))

        assert [(part, tuple(hits)) for part, hits in left._overlaps(right)] == [(shared, (hit,)), (separate, ())]

    def test_intersect__skips_disjoint_partitions(self, comparison_counts: Counter[str]) -> None:
        left = SelectionMatches(separate_partitions("left"))
        right = SelectionMatches(separate_partitions("right"))

        assert left.intersect(right) == SelectionMatches(())
        assert not comparison_counts

    def test_intersect__compares_only_sparse_overlaps_and_regroups_assignments(
        self, sparse_matches: tuple[SelectionMatches, SelectionMatches], comparison_counts: Counter[str]
    ) -> None:
        left, right = sparse_matches

        assert left.intersect(right).partitions == (
            make_selection_partition("@/a.py", "@/b.py", "@/c.py", M=MISSING, E=""),
        )
        assert comparison_counts.total() <= 4

    def test_intersect__joins_compatible_overlaps_without_merging_conflicting_values(self) -> None:
        left = SelectionMatches(
            partitions=(
                make_selection_partition("@/b.py", "@/a.py", M="alpha"),
                make_selection_partition("@/c.py", "@/d.py", M=MISSING),
                make_selection_partition("@/e.py", "@/f.py", M=""),
                make_selection_partition("@/g.py"),
                make_selection_partition("@/only_left.py", M="left"),
            )
        )
        right = SelectionMatches(
            partitions=(
                make_selection_partition("@/a.py", "@/c.py", M="alpha"),
                make_selection_partition("@/b.py", "@/e.py", A="x"),
                make_selection_partition("@/d.py", "@/f.py", M=MISSING),
                make_selection_partition("@/g.py", M="other"),
                make_selection_partition("@/only_right.py", M="right"),
            )
        )
        expected = SelectionMatches(
            partitions=(
                make_selection_partition("@/a.py", M="alpha"),
                make_selection_partition("@/b.py", A="x", M="alpha"),
                make_selection_partition("@/d.py", M=MISSING),
                make_selection_partition("@/e.py", A="x", M=""),
                make_selection_partition("@/g.py", M="other"),
            )
        )

        assert left.intersect(right) == expected
        assert right.intersect(left) == expected

    def test_intersect__coalesces_equal_merged_groups(self) -> None:
        left = SelectionMatches(
            partitions=(make_selection_partition("@/a.py", M="x"), make_selection_partition("@/b.py"))
        )
        right = SelectionMatches(
            partitions=(make_selection_partition("@/a.py"), make_selection_partition("@/b.py", M="x"))
        )

        assert left.intersect(right).partitions == (make_selection_partition("@/a.py", "@/b.py", M="x"),)

    @pytest.mark.parametrize(
        ("left", "right"),
        [((), ()), ((), (make_selection_partition("@/a.py"),)), ((make_selection_partition("@/a.py"),), ())],
    )
    def test_intersect__empty_operand(
        self, left: tuple[SelectionPartition, ...], right: tuple[SelectionPartition, ...]
    ) -> None:
        assert SelectionMatches(partitions=left).intersect(SelectionMatches(partitions=right)) == SelectionMatches(())

    def test_subtract__skips_disjoint_partitions(self, comparison_counts: Counter[str]) -> None:
        left = SelectionMatches(separate_partitions("left"))
        right = SelectionMatches(separate_partitions("right"))

        assert left.subtract(right) == left
        assert not comparison_counts

    def test_subtract__compares_only_sparse_overlaps_and_preserves_inclusion_bindings(
        self, sparse_matches: tuple[SelectionMatches, SelectionMatches], comparison_counts: Counter[str]
    ) -> None:
        left, right = sparse_matches

        assert left.subtract(right).partitions == (
            make_selection_partition("@/conflict.py", M=MISSING),
            make_selection_partition("@/keep.py", E=""),
            *separate_partitions("left"),
        )
        assert comparison_counts.total() <= 4

    def test_subtract__removes_only_compatible_overlaps_and_keeps_inclusion_bindings(self) -> None:
        inclusion = SelectionMatches(
            partitions=(
                make_selection_partition("@/b.py", "@/c.py", "@/e.py", "@/a.py", "@/d.py", M="x"),
                make_selection_partition("@/f.py", "@/g.py", M=MISSING),
                make_selection_partition("@/h.py", M=""),
            )
        )
        exclusion = SelectionMatches(
            partitions=(
                make_selection_partition("@/a.py", "@/other.py", M="x"),
                make_selection_partition("@/b.py", M="y"),
                make_selection_partition("@/c.py"),
                make_selection_partition("@/d.py", "@/f.py", M=MISSING),
                make_selection_partition("@/g.py", "@/h.py", M=""),
            )
        )

        assert inclusion.subtract(exclusion).partitions == (
            make_selection_partition("@/b.py", "@/e.py", "@/d.py", M="x"),
            make_selection_partition("@/g.py", M=MISSING),
        )

    def test_subtract__empty_operands(self) -> None:
        matches = SelectionMatches(partitions=(make_selection_partition("@/a.py", M="x"),))

        assert SelectionMatches(()).subtract(matches) == SelectionMatches(())
        assert matches.subtract(SelectionMatches(())) == matches

    def test_subtract__omits_partitions_when_all_filenames_are_excluded(self) -> None:
        inclusion = SelectionMatches(partitions=(make_selection_partition("@/a.py", "@/b.py", M="x"),))
        exclusion = SelectionMatches(partitions=(make_selection_partition("@/a.py", "@/b.py"),))

        assert inclusion.subtract(exclusion) == SelectionMatches(())


class TestAgreeMatches:
    @pytest.mark.parametrize(
        ("matches", "expected"),
        [
            ((), None),
            ((None, None), None),
            ((None, Bindings({}), None), Bindings({})),
            (
                (None, make_bindings(M=MISSING, E=""), None, make_bindings(E="", M=MISSING)),
                make_bindings(M=MISSING, E=""),
            ),
        ],
    )
    def test_successful_matches_must_agree(
        self, matches: tuple[Bindings | None, ...], expected: Bindings | None
    ) -> None:
        assert agree_matches(ProjectPathId("@/a.py"), iter(matches)).unwrap() == expected

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            (make_bindings(M="left"), make_bindings(M="right")),
            (Bindings({}), make_bindings(M=MISSING)),
            (Bindings({}), make_bindings(M="")),
            (make_bindings(M=MISSING), make_bindings(M="")),
            (make_bindings(M=MISSING), make_bindings(M="MISSING")),
        ],
    )
    def test_conflict_reports_first_conflicting_successes_and_active_scope(
        self, first: Bindings, second: Bindings
    ) -> None:
        path = ProjectPathId("@/a.py")
        with error_scope("fileset `source`", environment=True):
            result = agree_matches(path, (None, first, first, None, second))

        assert result.unwrap_err() == [
            errors.AmbiguousSelection(
                identity=path, scope=("fileset `source`",), first=first.values, second=second.values
            )
        ]
