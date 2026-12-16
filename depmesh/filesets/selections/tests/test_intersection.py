from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.filesets import Bindings, FilesetDiscovery, FilesetMatcher, SelectionMatches, SelectionPartition, errors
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
from depmesh.filesets.selections import IntersectionSelection, SelectionExpression
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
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
class TestIntersectionSelection:
    def test_discover_matches__keeps_only_members_shared_by_all_operands(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/a.py", "src/b.py", "other.py")
        discovery = FilesetDiscovery()
        selection = intersection(glob("@/src/*.py"), union(exact("@/src/b.py"), exact("@/other.py")))

        assert selection.discover_matches(discovery, frozenset()).unwrap().partitions == (
            make_selection_partition("@/src/b.py"),
        )

    @pytest.mark.parametrize("reverse", [False, True])
    def test_discover_matches__matches_missing_path_from_either_operand(self, tmp_path: Path, reverse: bool) -> None:
        make_files(tmp_path, "existing.py")
        catalog = make_valid_catalog(
            explicit=define(exact("@/future.py"), module="future"),
            python=define(glob("@/{*module}.py"), module="{module}"),
        )
        explicit = select("explicit", module=variable("M"))
        python = select("python", module=variable("M"))
        selection = intersection(python, explicit) if reverse else intersection(explicit, python)

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            assert selection.discover_matches(discovery, frozenset({BindingName("M")})).unwrap().partitions == (
                make_selection_partition(missing_filenames=("@/future.py",), M="future"),
            )

    @pytest.mark.parametrize(
        ("relevant", "expected"),
        [
            (("M",), (make_selection_partition("@/src/a/a.py", M="a"),)),
            ((), (make_selection_partition("@/src/a/a.py"),)),
        ],
    )
    def test_discover_matches__compares_shared_bindings_before_projection(
        self, tmp_path: Path, relevant: tuple[str, ...], expected: tuple[SelectionPartition, ...]
    ) -> None:
        make_files(tmp_path, "src/a/a.py", "src/a/b.py", "src/b/c.py")
        discovery = FilesetDiscovery()
        selection = intersection(glob("@/src/{*M}/*.py"), glob("@/src/a/{*M}.py"))

        assert (
            selection.discover_matches(discovery, frozenset(BindingName(name) for name in relevant))
            .unwrap()
            .partitions
            == expected
        )

    def test_discover_matches__empty_first_operand(self, tmp_path: Path) -> None:
        make_files(tmp_path, "a.py")
        discovery = FilesetDiscovery()

        assert (
            intersection(union(), glob("@/*.py")).discover_matches(discovery, frozenset()).unwrap()
            == SelectionMatches()
        )

    def test_discover_matches__propagates_first_operand_error(self, tmp_path: Path) -> None:
        (tmp_path / "linked").symlink_to(tmp_path)
        discovery = FilesetDiscovery()

        assert (
            intersection(glob("@/linked/*.py"), union())
            .discover_matches(discovery, frozenset())
            .is_err(InvalidProjectPath)
        )

    @pytest.mark.parametrize("first", [union(), exact("@/a.py")])
    def test_discover_matches__discovers_later_operand_even_if_first_is_empty(
        self, tmp_path: Path, first: SelectionExpression
    ) -> None:
        make_files(tmp_path, "a.py")
        (tmp_path / "linked").symlink_to(tmp_path)
        discovery = FilesetDiscovery()

        assert (
            intersection(first, glob("@/linked/*.py"))
            .discover_matches(discovery, frozenset())
            .is_err(InvalidProjectPath)
        )

    def test_discover_matches__shared_bindings_make_nested_union_ambiguity_relevant(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        discovery = FilesetDiscovery()
        selection = intersection(ambiguous_selection(), glob("@/src/{*module}/**/*.py"))

        assert selection.discover_matches(discovery, frozenset()).is_err(errors.AmbiguousSelection)

    @pytest.mark.parametrize(
        ("selection", "expected"),
        [
            (intersection(glob("@/{*A}.py"), glob("@/src/{*B}.py")), frozenset()),
            (
                intersection(
                    union(glob("@/{*A}/{*unused}.py"), exact("@/README.md")),
                    glob("@/{*A}/{*B}.py"),
                    glob("@/{*B}/other.py"),
                ),
                frozenset({BindingName("A"), BindingName("B")}),
            ),
        ],
    )
    def test_shared_binding_names__includes_possible_names_supplied_by_multiple_operands(
        self, selection: IntersectionSelection, expected: frozenset[BindingName]
    ) -> None:
        assert selection.shared_binding_names() == expected

    @pytest.mark.parametrize(
        ("identity", "relevant", "expected"),
        [
            ("@/src/a/a.py", ("M",), make_bindings(M="a")),
            ("@/src/a/a.py", (), Bindings()),
            ("@/src/a/b.py", ("M",), None),
            ("@/src/a/b.py", (), None),
        ],
    )
    def test_match__compares_shared_bindings_before_projection(
        self, identity: str, relevant: tuple[str, ...], expected: Bindings | None
    ) -> None:
        path = ProjectPathId(identity)
        selection = intersection(glob("@/src/{*M}/*.py"), glob("@/src/*/{*M}.py"))

        result = selection.match(FilesetMatcher(), path, frozenset(BindingName(name) for name in relevant))

        assert result.unwrap() == expected

    def test_match__merges_bindings_from_all_matching_operands(self) -> None:
        path = ProjectPathId("@/src/a/b.py")
        selection = intersection(glob("@/src/{*M}/*.py"), glob("@/src/*/{*N}.py"))

        assert selection.match(
            FilesetMatcher(), path, frozenset({BindingName("M"), BindingName("N")})
        ).unwrap() == make_bindings(M="a", N="b")

    def test_match__unbound_name_in_one_operand_does_not_constrain_intersection(self) -> None:
        path = ProjectPathId("@/src/api.py")
        selection = intersection(union(glob("@/other/{*M}.py"), exact("@/src/api.py")), glob("@/src/{*M}.py"))

        assert selection.match(FilesetMatcher(), path, frozenset({BindingName("M")})).unwrap() == make_bindings(
            M="api"
        )

    @pytest.mark.parametrize(
        ("other_value", "expected"), [("", make_bindings(M=MISSING)), ("module", None), ("MISSING", None)]
    )
    def test_match__missing_binding_is_equal_only_to_missing(
        self, other_value: str, expected: Bindings | None
    ) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module=""), second=define(reference("first"), module=other_value)
        )
        path = ProjectPathId("@/a.py")
        selection = intersection(
            select("first", module=variable("M", optional=True)), select("second", module=variable("M", optional=True))
        )

        with workspace_scope(catalog):
            assert selection.match(FilesetMatcher(), path, frozenset({BindingName("M")})).unwrap() == expected

    def test_match__missing_binding_is_not_equal_to_empty_capture(self) -> None:
        catalog = make_valid_catalog(metadata=define(exact("@/src/api.py"), module=""))
        path = ProjectPathId("@/src/api.py")
        selection = intersection(glob("@/src/{**M}/api.py"), select("metadata", module=variable("M", optional=True)))

        with workspace_scope(catalog):
            assert selection.match(FilesetMatcher(), path, frozenset()).unwrap() is None

    def test_match__nested_union_ambiguity_is_relevant_to_intersection(self) -> None:
        path = ProjectPathId("@/src/library/storage/operations.py")
        selection = intersection(ambiguous_selection(), glob("@/src/{*module}/**/*.py"))

        assert selection.match(FilesetMatcher(), path, frozenset()).is_err(errors.AmbiguousSelection)

    def test_match__one_nonmatching_operand_prevents_match(self) -> None:
        path = ProjectPathId("@/a.py")
        selection = intersection(exact("@/a.py"), exact("@/b.py"))

        assert selection.match(FilesetMatcher(), path, frozenset()).unwrap() is None

    @pytest.mark.parametrize(
        "operands",
        [
            (exact("@/other.py"),),
            (glob("@/src/{*M}/*.py"), glob("@/src/*/{*M}.py")),
        ],
    )
    def test_match__later_error_is_not_hidden_by_nonmatch_or_conflict(
        self, operands: tuple[SelectionExpression, ...]
    ) -> None:
        path = ProjectPathId("@/src/a/b.py")
        catalog = make_valid_catalog(source=define(exact(path), target="@/../outside.py"))
        selection = intersection(*operands, select("source", target=literal("ignored")))

        with workspace_scope(catalog):
            assert selection.match(FilesetMatcher(), path, frozenset()).is_err(InvalidProjectPath)

    @pytest.mark.parametrize(
        ("selection", "expected"),
        [
            (
                intersection(union(glob("@/{*A}.py"), exact("@/README.md")), glob("@/{*B}.py")),
                {BindingName("A"): BindingGuarantee.possible, BindingName("B"): BindingGuarantee.guaranteed},
            ),
            (
                intersection(union(glob("@/{*A}.py"), exact("@/README.md")), glob("@/{*A}.py")),
                {BindingName("A"): BindingGuarantee.guaranteed},
            ),
            (
                intersection(glob("@/{*A}.py"), union(glob("@/{*A}.py"), exact("@/README.md"))),
                {BindingName("A"): BindingGuarantee.guaranteed},
            ),
            (
                intersection(
                    union(glob("@/{*A}.py"), exact("@/README.md")),
                    union(glob("@/src/{*A}.py"), exact("@/README.md")),
                ),
                {BindingName("A"): BindingGuarantee.possible},
            ),
        ],
    )
    def test_binding_availability__combines_operand_guarantees(
        self, selection: IntersectionSelection, expected: BindingAvailability
    ) -> None:
        assert selection.binding_availability() == expected

    def test_children__returns_operands_in_order(self) -> None:
        operands = (reference("source"), glob("@/*.py"))

        assert intersection(*operands).children() == operands

    def test_comparison_key__ignores_operand_order(self) -> None:
        source = reference("source")
        tests = reference("tests")

        assert intersection(source, tests).comparison_key() == intersection(tests, source).comparison_key()

    def test_comparison_key__preserves_operand_counts(self) -> None:
        source = reference("source")

        assert intersection(source).comparison_key() != intersection(source, source).comparison_key()

    def test_physical_selectors__locates_operands(self) -> None:
        selection = intersection(glob("@/src/*.py"), exact("@/src/a.py"))
        fileset = FilesetName("source")
        location = SelectionLocation(fileset_owner(fileset))

        assert [occurrence.location for occurrence in selection.physical_selectors(location)] == [
            SelectionLocation(location.owner, (OperandStep("intersection", 0), SelectorStep("glob", "@/src/*.py"))),
            SelectionLocation(
                location.owner, (OperandStep("intersection", 1), SelectorStep("exact path", "@/src/a.py"))
            ),
        ]

    def test_validate_in_context__allows_valid_nested_operands(self) -> None:
        context = make_selection_validation_context(filesets=("source",), in_fileset=True)
        selection = intersection(reference("source"), union(exact("@/a.py"), glob("@/src/*.py")))

        assert selection.validate_in_context(context).is_ok()

    def test_model_validate__empty_intersection_is_invalid(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            IntersectionSelection.model_validate({"operands": []})
