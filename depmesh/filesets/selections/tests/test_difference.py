from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.filesets import Bindings, FilesetDiscovery, FilesetMatcher, SelectionMatches, SelectionPartition, errors
from depmesh.filesets.entities import (
    BindingGuarantee,
    BindingName,
    FilesetName,
    OperandStep,
    PropertyName,
    SelectionLocation,
    SelectorStep,
    fileset_owner,
)
from depmesh.filesets.selections import DifferenceSelection, SelectionExpression
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    difference,
    exact,
    glob,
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
class TestDifferenceSelection:
    def test_discover_matches__keeps_included_members_not_selected_by_exclusion(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/a.py", "src/b.py", "other.py")
        discovery = FilesetDiscovery()
        selection = difference(glob("@/src/*.py"), union(exact("@/src/b.py"), exact("@/other.py")))

        assert selection.discover_matches(discovery, frozenset()).unwrap().partitions == (
            make_selection_partition("@/src/a.py"),
        )

    @pytest.mark.parametrize(
        ("relevant", "expected"),
        [
            (("M",), (make_selection_partition("@/src/minus-plus.py", M="minus"),)),
            ((), (make_selection_partition("@/src/minus-plus.py"),)),
        ],
    )
    def test_discover_matches__excludes_compatible_bindings_before_projection(
        self, tmp_path: Path, relevant: tuple[str, ...], expected: tuple[SelectionPartition, ...]
    ) -> None:
        make_files(tmp_path, "src/minus-minus.py", "src/minus-plus.py")
        discovery = FilesetDiscovery()
        selection = difference(glob("@/src/{*M}-*.py"), glob("@/src/*-{*M}.py"))

        assert (
            selection.discover_matches(discovery, frozenset(BindingName(name) for name in relevant))
            .unwrap()
            .partitions
            == expected
        )

    def test_discover_matches__empty_inclusion(self, tmp_path: Path) -> None:
        make_files(tmp_path, "a.py")
        discovery = FilesetDiscovery()

        assert (
            difference(union(), glob("@/*.py")).discover_matches(discovery, frozenset()).unwrap() == SelectionMatches()
        )

    def test_discover_matches__does_not_take_missing_candidates_from_exclusion(self) -> None:
        catalog = make_valid_catalog(excluded=define(exact("@/future.py"), module="other"))
        selection = difference(glob("@/{*M}.py"), select("excluded", module=variable("M")))
        relevant = frozenset({BindingName("M")})

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            path = ProjectPathId("@/future.py")
            assert selection.match(discovery.matcher, path, relevant).unwrap() == make_bindings(M="future")
            assert selection.discover_matches(discovery, relevant).unwrap() == SelectionMatches()

    def test_discover_matches__propagates_inclusion_error(self, tmp_path: Path) -> None:
        (tmp_path / "linked").symlink_to(tmp_path)
        discovery = FilesetDiscovery()

        assert (
            difference(glob("@/linked/*.py"), union())
            .discover_matches(discovery, frozenset())
            .is_err(InvalidProjectPath)
        )

    @pytest.mark.parametrize("include", [union(), exact("@/a.py")])
    def test_discover_matches__discovers_exclusion_even_if_inclusion_is_empty(
        self, tmp_path: Path, include: SelectionExpression
    ) -> None:
        make_files(tmp_path, "a.py")
        (tmp_path / "linked").symlink_to(tmp_path)
        discovery = FilesetDiscovery()

        assert (
            difference(include, glob("@/linked/*.py"))
            .discover_matches(discovery, frozenset())
            .is_err(InvalidProjectPath)
        )

    @pytest.mark.parametrize("ambiguous_inclusion", [False, True])
    def test_discover_matches__comparison_makes_nested_union_ambiguity_relevant(
        self, tmp_path: Path, ambiguous_inclusion: bool
    ) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        discovery = FilesetDiscovery()
        consistent = glob("@/src/{*module}/**/*.py")
        ambiguous = ambiguous_selection()
        selection = difference(ambiguous, consistent) if ambiguous_inclusion else difference(consistent, ambiguous)

        assert selection.discover_matches(discovery, frozenset()).is_err(errors.AmbiguousSelection)

    @pytest.mark.parametrize(
        ("identity", "relevant", "expected"),
        [
            ("@/src/minus-minus.py", ("M",), None),
            ("@/src/minus-minus.py", (), None),
            ("@/src/minus-plus.py", ("M",), make_bindings(M="minus")),
            ("@/src/minus-plus.py", (), Bindings()),
        ],
    )
    def test_match__excludes_only_compatible_binding_assignments(
        self, identity: str, relevant: tuple[str, ...], expected: Bindings | None
    ) -> None:
        path = ProjectPathId(identity)
        selection = difference(glob("@/src/{*M}-*.py"), glob("@/src/*-{*M}.py"))

        result = selection.match(FilesetMatcher(), path, frozenset(BindingName(name) for name in relevant))

        assert result.unwrap() == expected

    @pytest.mark.parametrize(
        ("identity", "expected"), [("@/src/api.py", make_bindings(M="api")), ("@/tests/api.py", None)]
    )
    def test_match__requires_inclusion_and_keeps_it_when_exclusion_does_not_match(
        self, identity: str, expected: Bindings | None
    ) -> None:
        path = ProjectPathId(identity)
        selection = difference(glob("@/src/{*M}.py"), glob("@/tests/{*M}.py"))

        assert selection.match(FilesetMatcher(), path, frozenset({BindingName("M")})).unwrap() == expected

    @pytest.mark.parametrize("ambiguous_inclusion", [False, True])
    def test_match__nested_union_ambiguity_is_relevant_to_difference_comparison(
        self, ambiguous_inclusion: bool
    ) -> None:
        path = ProjectPathId("@/src/library/storage/operations.py")
        consistent = glob("@/src/{*module}/**/*.py")
        ambiguous = ambiguous_selection()
        selection = difference(ambiguous, consistent) if ambiguous_inclusion else difference(consistent, ambiguous)

        assert selection.match(FilesetMatcher(), path, frozenset()).is_err(errors.AmbiguousSelection)

    def test_match__exclusion_error_is_not_hidden_by_nonmatching_inclusion(self) -> None:
        path = ProjectPathId("@/a.py")
        catalog = make_valid_catalog(source=define(exact(path), target="@/../outside.py"))
        selection = difference(exact("@/b.py"), select("source", target=literal("ignored")))

        with workspace_scope(catalog):
            assert selection.match(FilesetMatcher(), path, frozenset()).is_err(InvalidProjectPath)

    def test_binding_availability__only_inclusion_supplies_bindings(self) -> None:
        selection = difference(glob("@/{*A}.py"), glob("@/{*B}.py"))

        assert selection.binding_availability() == {BindingName("A"): BindingGuarantee.guaranteed}

    def test_binding_sources__only_inclusion_supplies_sources(self) -> None:
        selection = difference(
            select("source", module=variable("M")),
            select("other", module_name=variable("M")),
        )

        assert list(selection.binding_sources()) == [(BindingName("M"), PropertyName("module"))]

    def test_children__returns_inclusion_then_exclusion(self) -> None:
        include = reference("source")
        exclude = glob("@/tests/*.py")

        assert difference(include, exclude).children() == (include, exclude)

    def test_comparison_key__preserves_inclusion_and_exclusion_order(self) -> None:
        source = reference("source")
        tests = reference("tests")

        assert difference(source, tests).comparison_key() != difference(tests, source).comparison_key()

    def test_physical_selectors__locates_inclusion_and_exclusion(self) -> None:
        selection = difference(glob("@/src/*.py"), exact("@/src/a.py"))
        fileset = FilesetName("source")
        location = SelectionLocation(fileset_owner(fileset))

        assert [occurrence.location for occurrence in selection.physical_selectors(location)] == [
            SelectionLocation(location.owner, (OperandStep("difference", 0), SelectorStep("glob", "@/src/*.py"))),
            SelectionLocation(
                location.owner, (OperandStep("difference", 1), SelectorStep("exact path", "@/src/a.py"))
            ),
        ]

    def test_validate_in_context__accepts_guaranteed_exclusion_bindings(self) -> None:
        context = make_selection_validation_context(in_fileset=True)
        selection = difference(glob("@/{*M}.py"), glob("@/tests/{*M}.py"))

        assert selection.validate_in_context(context).is_ok()

    def test_validate_in_context__rejects_possible_or_absent_exclusion_bindings(self) -> None:
        context = make_selection_validation_context(in_fileset=True)
        inclusion = union(glob("@/{*A}.py"), exact("@/README.md"))
        selection = difference(inclusion, glob("@/{*Z}/{*A}.py"))

        assert selection.validate_in_context(context).unwrap_err() == [
            errors.InvalidExclusionBindings(bindings=(BindingName("A"), BindingName("Z")))
        ]

    @pytest.mark.parametrize("definition", [{"include": {"path": "@/a.py"}}, {"exclude": {"path": "@/b.py"}}])
    def test_model_validate__requires_both_operands(self, definition: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError):
            DifferenceSelection.model_validate(definition)

    def test_model_validate__rejects_extra_operand(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            DifferenceSelection.model_validate(
                {"include": {"path": "@/a.py"}, "exclude": {"path": "@/b.py"}, "extra": {"path": "@/c.py"}}
            )
