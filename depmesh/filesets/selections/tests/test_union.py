from __future__ import annotations

from pathlib import Path

import pytest
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.filesets import Bindings, SelectionMatches, errors
from depmesh.filesets.entities import (
    MISSING,
    BindingAvailability,
    BindingGuarantee,
    BindingName,
    FilesetName,
)
from depmesh.filesets.selections import SelectionExpression, UnionSelection
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    difference,
    exact,
    glob,
    make_bindings,
    make_files,
    make_selection_context,
    make_selection_partition,
    make_selection_validation_context,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
)


class TestUnionSelection:
    def test_discover_matches__combines_nested_matches_without_duplicates(self, tmp_path: Path) -> None:
        make_files(tmp_path, "a.py", "b.py", "other.txt")
        context = make_selection_context(tmp_path)
        selection = union(exact("@/a.py"), difference(glob("@/*.py"), exact("@/b.py")), union(exact("@/future.py")))

        assert selection.discover_matches(context, frozenset()).unwrap().partitions == (
            make_selection_partition("@/a.py"),
        )

    def test_discover_matches__coalesces_alternatives_with_equal_relevant_values(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/library/foo.py", "src/library/bar.py", "src/storage/foo.py")
        context = make_selection_context(tmp_path)
        selection = union(glob("@/src/{*M}/*.py"), glob("@/src/{*M}/foo.py"))

        assert selection.discover_matches(context, frozenset({BindingName("M")})).unwrap().partitions == (
            make_selection_partition("@/src/library/bar.py", "@/src/library/foo.py", M="library"),
            make_selection_partition("@/src/storage/foo.py", M="storage"),
        )

    def test_discover_matches__conflicting_assignments_are_ambiguous_only_when_relevant(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/api.py")
        catalog = make_valid_catalog(metadata=define(exact("@/src/api.py"), module=""))
        context = make_selection_context(tmp_path, catalog)
        selection = union(glob("@/src/{**M}/api.py"), select("metadata", module=variable("M", optional=True)))

        assert selection.discover_matches(context, frozenset({BindingName("M")})).is_err(errors.AmbiguousSelection)
        assert selection.discover_matches(context, frozenset()).unwrap().partitions == (
            make_selection_partition("@/src/api.py"),
        )

    def test_discover_matches__empty_union(self, tmp_path: Path) -> None:
        make_files(tmp_path, "a.py")
        context = make_selection_context(tmp_path)

        assert union().discover_matches(context, frozenset()).unwrap() == SelectionMatches()

    def test_discover_matches__later_alternative_error_precedes_agreement(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        context = make_selection_context(tmp_path)
        selection = union(*ambiguous_selection().alternatives, glob("@/../*.py"))

        assert selection.discover_matches(context, frozenset({BindingName("module")})).is_err(InvalidProjectPath)

    @pytest.mark.parametrize("selection", [union(), union(exact("@/b.py"), glob("@/other/*.py"))])
    def test_match__no_matching_alternative(self, tmp_path: Path, selection: UnionSelection) -> None:
        path = ProjectPathId("@/a.py")
        context = make_selection_context(tmp_path)

        assert selection.match(context, path, frozenset()).unwrap() is None

    def test_match__alternatives_agree_on_relevant_bindings(self, tmp_path: Path) -> None:
        path = ProjectPathId("@/src/library/storage/operations.py")
        context = make_selection_context(tmp_path)
        selection = union(
            glob("@/src/{*module}/{*unused}/*.py"), glob("@/src/{*module}/*/{*unused}.py"), exact("@/other.py")
        )

        result = selection.match(context, path, frozenset({BindingName("module")}))

        assert result.unwrap() == make_bindings(module="library")

    @pytest.mark.parametrize("reverse_order", [False, True])
    def test_match__conflict_is_not_resolved_by_operand_order(self, tmp_path: Path, reverse_order: bool) -> None:
        selection = ambiguous_selection()
        if reverse_order:
            selection = union(*reversed(selection.alternatives))
        catalog = make_valid_catalog(subject=define(selection, module="{module}"))
        path = ProjectPathId("@/src/library/storage/operations.py")
        context = make_selection_context(tmp_path, catalog, scope=FilesetName("subject"))

        (failure,) = selection.match(context, path, frozenset({BindingName("module")})).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity == path
        assert failure.context == "fileset `subject`"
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
    def test_match__relevant_missing_empty_and_unbound_alternatives_conflict(
        self, tmp_path: Path, selection: UnionSelection
    ) -> None:
        catalog = make_valid_catalog(metadata=define(exact("@/src/api.py"), module=""))
        path = ProjectPathId("@/src/api.py")
        context = make_selection_context(tmp_path, catalog)

        assert selection.match(context, path, frozenset({BindingName("M")})).is_err(errors.AmbiguousSelection)
        assert selection.match(context, path, frozenset()).unwrap() == Bindings()

    def test_match__agrees_when_both_alternatives_bind_missing(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(first=define(exact("@/a.py"), module=""), second=define(exact("@/a.py")))
        path = ProjectPathId("@/a.py")
        context = make_selection_context(tmp_path, catalog)
        selection = union(
            select("first", module=variable("M", optional=True)), select("second", module=variable("M", optional=True))
        )

        assert selection.match(context, path, frozenset({BindingName("M")})).unwrap() == make_bindings(M=MISSING)

    def test_match__later_evaluation_error_precedes_agreement(self, tmp_path: Path) -> None:
        path = ProjectPathId("@/src/library/storage/operations.py")
        context = make_selection_context(tmp_path)
        selection = union(*ambiguous_selection().alternatives, glob("@/../*.py"))

        assert selection.match(context, path, frozenset({BindingName("module")})).is_err(InvalidProjectPath)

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

    def test_validate_in_context__empty_union_is_valid(self) -> None:
        assert union().validate_in_context(make_selection_validation_context()).is_ok()

    def test_validate_in_context__does_not_require_rule_wide_binding_guarantee(self) -> None:
        context = make_selection_validation_context(filesets=("source",), properties=("module",))
        selection = union(reference("source"), select("source", module=variable("M")))

        assert selection.validate_in_context(context).is_ok()

    def test_model_validate__empty_union(self) -> None:
        assert UnionSelection.model_validate({"alternatives": []}).alternatives == ()
