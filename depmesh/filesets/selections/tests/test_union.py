from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.filesets import Bindings, FilesetCache, SelectionMatches, errors, fileset_cache
from depmesh.filesets.entities import (
    MISSING,
    BindingAvailability,
    BindingGuarantee,
    BindingName,
    FilesetName,
    OperandStep,
    SelectionLocation,
    SelectorStep,
    fileset_owner,
)
from depmesh.filesets.selections import SelectionExpression, UnionSelection
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    difference,
    exact,
    glob,
    intersection,
    literal,
    make_bindings,
    make_files,
    make_selection_partition,
    make_selection_validation_context,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
    workspace_scope,
)


@pytest.mark.usefixtures("project_settings")
class TestUnionSelection:
    @pytest.mark.parametrize(
        ("first", "second"),
        [
            (reference("source"), reference("source")),
            (glob("src/./{*module}.py"), glob("@/src/{*module}.py")),
            (
                intersection(reference("source"), reference("tests")),
                intersection(reference("tests"), reference("source")),
            ),
            (union(), union()),
        ],
        ids=["reference", "normalized_glob", "reordered_group", "empty_groups"],
    )
    def test_validate_distinct_operands__rejects_equal_immediate_operands(
        self, first: SelectionExpression, second: SelectionExpression
    ) -> None:
        with pytest.raises(pydantic.ValidationError, match=r"duplicate union operands at union\[0\] and union\[2\]"):
            union(first, exact("@/other.py"), second)

    @pytest.mark.parametrize(
        "alternatives",
        [
            (exact("@/src/a.py"), glob("@/src/a.py")),
            (
                union(reference("source"), reference("tests")),
                union(reference("source"), union(reference("tests"))),
            ),
        ],
        ids=["selection_forms", "explicit_nesting"],
    )
    def test_validate_distinct_operands__accepts_distinct_expressions(
        self, alternatives: tuple[SelectionExpression, ...]
    ) -> None:
        assert union(*alternatives).alternatives == alternatives

    def test_discover_matches__combines_nested_matches_without_duplicates(self, tmp_path: Path) -> None:
        make_files(tmp_path, "a.py", "b.py", "other.txt")

        selection = union(exact("@/a.py"), difference(glob("@/*.py"), exact("@/b.py")), union(exact("@/future.py")))

        with fileset_cache.scope(FilesetCache()):
            assert selection.discover_matches(frozenset()).unwrap().partitions == (
                make_selection_partition("@/a.py", "@/future.py"),
            )

    def test_discover_matches__coalesces_alternatives_with_equal_relevant_values(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/library/foo.py", "src/library/bar.py", "src/storage/foo.py")

        selection = union(glob("@/src/{*M}/*.py"), glob("@/src/{*M}/foo.py"))

        with fileset_cache.scope(FilesetCache()):
            assert selection.discover_matches(frozenset({BindingName("M")})).unwrap().partitions == (
                make_selection_partition("@/src/library/bar.py", "@/src/library/foo.py", M="library"),
                make_selection_partition("@/src/storage/foo.py", M="storage"),
            )

    def test_discover_matches__conflicting_assignments_are_ambiguous_only_when_relevant(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/api.py")
        catalog = make_valid_catalog(metadata=define(exact("@/src/api.py"), module=""))
        selection = union(glob("@/src/{**M}/api.py"), select("metadata", module=variable("M", optional=True)))

        with workspace_scope(catalog):

            assert selection.discover_matches(frozenset({BindingName("M")})).is_err(errors.AmbiguousSelection)
            assert selection.discover_matches(frozenset()).unwrap().partitions == (
                make_selection_partition("@/src/api.py"),
            )

    def test_discover_matches__empty_union(self, tmp_path: Path) -> None:
        make_files(tmp_path, "a.py")

        with fileset_cache.scope(FilesetCache()):
            assert union().discover_matches(frozenset()).unwrap() == SelectionMatches(())

    @pytest.mark.parametrize("reverse", [False, True])
    def test_discover_matches__checks_conflicting_captures_for_alias_below_a_cycle(
        self, tmp_path: Path, reverse: bool
    ) -> None:
        make_files(tmp_path, "file.py")
        (tmp_path / "alias").symlink_to(".")
        recursive = glob("@/{**module}.py")
        bounded = glob("@/alias/{*module}.py")
        selection = union(recursive, bounded) if reverse else union(bounded, recursive)

        with fileset_cache.scope(FilesetCache()):
            (failure,) = selection.discover_matches(frozenset({BindingName("module")})).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity == "@/alias/file.py"
        assert {failure.first[BindingName("module")], failure.second[BindingName("module")]} == {"file", "alias/file"}

    def test_discover_matches__later_alternative_error_precedes_agreement(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        catalog = make_valid_catalog(
            source=define(exact("@/src/library/storage/operations.py"), target="@/../outside.py")
        )
        selection = union(*ambiguous_selection().alternatives, select("source", target=literal("ignored")))

        with workspace_scope(catalog):
            assert selection.discover_matches(frozenset({BindingName("module")})).is_err(InvalidProjectPath)

    @pytest.mark.parametrize("selection", [union(), union(exact("@/b.py"), glob("@/other/*.py"))])
    def test_match__no_matching_alternative(self, selection: UnionSelection) -> None:
        path = ProjectPathId("@/a.py")

        assert selection.match(path, frozenset()).unwrap() is None

    def test_match__alternatives_agree_on_relevant_bindings(self) -> None:
        path = ProjectPathId("@/src/library/storage/operations.py")
        selection = union(
            glob("@/src/{*module}/{*unused}/*.py"), glob("@/src/{*module}/*/{*unused}.py"), exact("@/other.py")
        )

        result = selection.match(path, frozenset({BindingName("module")}))

        assert result.unwrap() == make_bindings(module="library")

    @pytest.mark.parametrize("reverse_order", [False, True])
    def test_match__conflict_is_not_resolved_by_operand_order(self, reverse_order: bool) -> None:
        selection = ambiguous_selection()
        if reverse_order:
            selection = union(*reversed(selection.alternatives))
        path = ProjectPathId("@/src/library/storage/operations.py")

        (failure,) = selection.match(path, frozenset({BindingName("module")})).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity == path
        assert failure.scope == ("union",)
        assert {failure.first[BindingName("module")], failure.second[BindingName("module")]} == {
            "library",
            "storage",
        }

    @pytest.mark.parametrize(
        "selection",
        [
            union(select("metadata", module=variable("M", optional=True)), exact("@/src/api.py")),
            union(glob("@/src/{**M}/api.py"), exact("@/src/api.py")),
            union(glob("@/src/{*M}.py"), exact("@/src/api.py")),
            union(glob("@/src/{**M}/api.py"), select("metadata", module=variable("M", optional=True))),
        ],
    )
    def test_match__relevant_missing_empty_and_unbound_alternatives_conflict(self, selection: UnionSelection) -> None:
        catalog = make_valid_catalog(metadata=define(exact("@/src/api.py"), module=""))
        path = ProjectPathId("@/src/api.py")

        with workspace_scope(catalog):

            assert selection.match(path, frozenset({BindingName("M")})).is_err(errors.AmbiguousSelection)
            assert selection.match(path, frozenset()).unwrap() == Bindings({})

    def test_match__agrees_when_both_alternatives_bind_missing(self) -> None:
        catalog = make_valid_catalog(first=define(exact("@/a.py"), module=""), second=define(reference("first")))
        path = ProjectPathId("@/a.py")
        selection = union(
            select("first", module=variable("M", optional=True)), select("second", module=variable("M", optional=True))
        )

        with workspace_scope(catalog):
            assert selection.match(path, frozenset({BindingName("M")})).unwrap() == make_bindings(M=MISSING)

    def test_match__later_evaluation_error_precedes_agreement(self) -> None:
        path = ProjectPathId("@/src/library/storage/operations.py")
        catalog = make_valid_catalog(source=define(exact(path), target="@/../outside.py"))
        selection = union(*ambiguous_selection().alternatives, select("source", target=literal("ignored")))

        with workspace_scope(catalog):
            assert selection.match(path, frozenset({BindingName("module")})).is_err(InvalidProjectPath)

    @pytest.mark.parametrize(
        ("selection", "expected"),
        [
            (union(), {}),
            (union(glob("@/{*A}.py"), exact("@/README.md")), {BindingName("A"): BindingGuarantee.possible}),
            (
                union(glob("@/{*A}/{*B}.py"), glob("@/{*A}/{*C}.py")),
                {
                    BindingName("A"): BindingGuarantee.guaranteed,
                    BindingName("B"): BindingGuarantee.possible,
                    BindingName("C"): BindingGuarantee.possible,
                },
            ),
            (
                union(union(glob("@/{*A}.py"), exact("@/README.md")), glob("@/{*A}.py")),
                {BindingName("A"): BindingGuarantee.possible},
            ),
        ],
    )
    def test_binding_availability__combines_alternative_guarantees(
        self, selection: UnionSelection, expected: BindingAvailability
    ) -> None:
        assert selection.binding_availability() == expected

    @pytest.mark.parametrize("alternatives", [(), (exact("@/a.py"), reference("source"))])
    def test_children__returns_alternatives_in_order(self, alternatives: tuple[SelectionExpression, ...]) -> None:
        assert union(*alternatives).children() == alternatives

    def test_comparison_key__ignores_operand_order(self) -> None:
        source = reference("source")
        tests = reference("tests")

        assert union(source, tests).comparison_key() == union(tests, source).comparison_key()

    def test_physical_selectors__locates_alternatives(self) -> None:
        selection = union(exact("@/a.py"), glob("@/src/*.py"))
        fileset = FilesetName("source")
        location = SelectionLocation(fileset_owner(fileset), steps=())

        assert [occurrence.location for occurrence in selection.physical_selectors(location)] == [
            SelectionLocation(location.owner, (OperandStep("union", 0), SelectorStep("exact path", "@/a.py"))),
            SelectionLocation(location.owner, (OperandStep("union", 1), SelectorStep("glob", "@/src/*.py"))),
        ]

    def test_physical_selectors__empty_union(self) -> None:
        location = SelectionLocation(fileset_owner(FilesetName("source")), steps=())

        assert list(union().physical_selectors(location)) == []

    def test_validate_in_context__empty_union_is_valid(self) -> None:
        assert union().validate_in_context(make_selection_validation_context()).is_ok()

    def test_validate_in_context__does_not_require_rule_wide_binding_guarantee(self) -> None:
        context = make_selection_validation_context(filesets=("source",), properties=("module",))
        selection = union(reference("source"), select("source", module=variable("M")))

        assert selection.validate_in_context(context).is_ok()

    def test_model_validate__empty_union(self) -> None:
        assert UnionSelection.model_validate({"alternatives": []}).alternatives == ()
