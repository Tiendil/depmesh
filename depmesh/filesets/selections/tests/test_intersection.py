from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.filesets import errors
from depmesh.filesets.entities import MISSING, BindingAvailability, BindingGuarantee, BindingName, Bindings
from depmesh.filesets.selections import IntersectionSelection, SelectionExpression
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    exact,
    glob,
    intersection,
    make_match_context,
    make_selection_context,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
)


class TestIntersectionSelection:
    @pytest.mark.parametrize(
        ("identity", "relevant", "expected"),
        [
            ("@/src/a/a.py", ("M",), {"M": "a"}),
            ("@/src/a/a.py", (), {}),
            ("@/src/a/b.py", ("M",), None),
            ("@/src/a/b.py", (), None),
        ],
    )
    def test_match__compares_shared_bindings_before_projection(
        self, tmp_path: Path, identity: str, relevant: tuple[str, ...], expected: Bindings | None
    ) -> None:
        context = make_match_context(tmp_path, identity)
        selection = intersection(glob("@/src/{*M}/*.py"), glob("@/src/*/{*M}.py"))

        result = selection.match(context, frozenset(BindingName(name) for name in relevant))

        assert result.unwrap() == expected

    def test_match__merges_bindings_from_all_matching_operands(self, tmp_path: Path) -> None:
        context = make_match_context(tmp_path, "@/src/a/b.py")
        selection = intersection(glob("@/src/{*M}/*.py"), glob("@/src/*/{*N}.py"))

        assert selection.match(context, frozenset({BindingName("M"), BindingName("N")})).unwrap() == {
            "M": "a",
            "N": "b",
        }

    def test_match__unbound_name_in_one_operand_does_not_constrain_intersection(self, tmp_path: Path) -> None:
        context = make_match_context(tmp_path, "@/src/api.py")
        selection = intersection(union(glob("@/other/{*M}.py"), exact("@/src/api.py")), glob("@/src/{*M}.py"))

        assert selection.match(context, frozenset({BindingName("M")})).unwrap() == {"M": "api"}

    @pytest.mark.parametrize(("other_value", "expected"), [("", {"M": MISSING}), ("module", None), ("MISSING", None)])
    def test_match__missing_binding_is_equal_only_to_missing(
        self, tmp_path: Path, other_value: str, expected: Bindings | None
    ) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module=""), second=define(exact("@/a.py"), module=other_value)
        )
        context = make_match_context(tmp_path, "@/a.py", catalog)
        selection = intersection(
            select("first", module=variable("M", optional=True)), select("second", module=variable("M", optional=True))
        )

        assert selection.match(context, frozenset({BindingName("M")})).unwrap() == expected

    def test_match__missing_binding_is_not_equal_to_empty_capture(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(metadata=define(exact("@/src/api.py"), module=""))
        context = make_match_context(tmp_path, "@/src/api.py", catalog)
        selection = intersection(glob("@/src/{**M}/api.py"), select("metadata", module=variable("M", optional=True)))

        assert selection.match(context, frozenset()).unwrap() is None

    def test_match__nested_union_ambiguity_is_relevant_to_intersection(self, tmp_path: Path) -> None:
        context = make_match_context(tmp_path, "@/src/library/storage/operations.py")
        selection = intersection(ambiguous_selection(), glob("@/src/{*module}/**/*.py"))

        assert selection.match(context, frozenset()).is_err(errors.AmbiguousSelection)

    def test_match__one_nonmatching_operand_prevents_match(self, tmp_path: Path) -> None:
        context = make_match_context(tmp_path, "@/a.py")
        selection = intersection(exact("@/a.py"), exact("@/b.py"))

        assert selection.match(context, frozenset()).unwrap() is None

    @pytest.mark.parametrize(
        "operands",
        [
            (exact("@/other.py"),),
            (glob("@/src/{*M}/*.py"), glob("@/src/*/{*M}.py")),
        ],
    )
    def test_match__later_error_is_not_hidden_by_nonmatch_or_conflict(
        self, tmp_path: Path, operands: tuple[SelectionExpression, ...]
    ) -> None:
        context = make_match_context(tmp_path, "@/src/a/b.py")
        selection = intersection(*operands, glob("@/../*.py"))

        assert selection.match(context, frozenset()).is_err(InvalidProjectPath)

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

    def test_validate_in_context__allows_valid_nested_operands(self) -> None:
        context = make_selection_context(filesets=("source",), in_fileset=True)
        selection = intersection(reference("source"), union(exact("@/a.py"), glob("@/src/*.py")))

        assert selection.validate_in_context(context).is_ok()

    def test_model_validate__empty_intersection_is_invalid(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            IntersectionSelection.model_validate({"operands": []})
