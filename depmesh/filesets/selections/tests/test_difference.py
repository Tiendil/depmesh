from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.filesets import errors
from depmesh.filesets.entities import BindingGuarantee, BindingName, Bindings
from depmesh.filesets.selections import DifferenceSelection
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    difference,
    exact,
    glob,
    make_match_context,
    make_selection_context,
    reference,
    union,
)


class TestDifferenceSelection:
    @pytest.mark.parametrize(
        ("identity", "relevant", "expected"),
        [
            ("@/src/minus-minus.py", ("M",), None),
            ("@/src/minus-minus.py", (), None),
            ("@/src/minus-plus.py", ("M",), {"M": "minus"}),
            ("@/src/minus-plus.py", (), {}),
        ],
    )
    def test_match__excludes_only_compatible_binding_assignments(
        self, tmp_path: Path, identity: str, relevant: tuple[str, ...], expected: Bindings | None
    ) -> None:
        context = make_match_context(tmp_path, identity)
        selection = difference(glob("@/src/{*M}-*.py"), glob("@/src/*-{*M}.py"))

        result = selection.match(context, frozenset(BindingName(name) for name in relevant))

        assert result.unwrap() == expected

    @pytest.mark.parametrize(("identity", "expected"), [("@/src/api.py", {"M": "api"}), ("@/tests/api.py", None)])
    def test_match__requires_inclusion_and_keeps_it_when_exclusion_does_not_match(
        self, tmp_path: Path, identity: str, expected: Bindings | None
    ) -> None:
        context = make_match_context(tmp_path, identity)
        selection = difference(glob("@/src/{*M}.py"), glob("@/tests/{*M}.py"))

        assert selection.match(context, frozenset({BindingName("M")})).unwrap() == expected

    @pytest.mark.parametrize("ambiguous_inclusion", [False, True])
    def test_match__nested_union_ambiguity_is_relevant_to_difference_comparison(
        self, tmp_path: Path, ambiguous_inclusion: bool
    ) -> None:
        context = make_match_context(tmp_path, "@/src/library/storage/operations.py")
        consistent = glob("@/src/{*module}/**/*.py")
        ambiguous = ambiguous_selection()
        selection = difference(ambiguous, consistent) if ambiguous_inclusion else difference(consistent, ambiguous)

        assert selection.match(context, frozenset()).is_err(errors.AmbiguousSelection)

    def test_match__exclusion_error_is_not_hidden_by_nonmatching_inclusion(self, tmp_path: Path) -> None:
        context = make_match_context(tmp_path, "@/a.py")
        selection = difference(exact("@/b.py"), glob("@/../*.py"))

        assert selection.match(context, frozenset()).is_err(InvalidProjectPath)

    def test_binding_availability__only_inclusion_supplies_bindings(self) -> None:
        selection = difference(glob("@/{*A}.py"), glob("@/{*B}.py"))

        assert selection.binding_availability() == {BindingName("A"): BindingGuarantee.guaranteed}

    def test_children__returns_inclusion_then_exclusion(self) -> None:
        include = reference("source")
        exclude = glob("@/tests/*.py")

        assert difference(include, exclude).children() == (include, exclude)

    def test_validate_in_context__accepts_guaranteed_exclusion_bindings(self) -> None:
        context = make_selection_context(in_fileset=True)
        selection = difference(glob("@/{*M}.py"), glob("@/tests/{*M}.py"))

        assert selection.validate_in_context(context).is_ok()

    def test_validate_in_context__rejects_possible_or_absent_exclusion_bindings(self) -> None:
        context = make_selection_context(in_fileset=True)
        inclusion = union(glob("@/{*A}.py"), exact("@/README.md"))
        selection = difference(inclusion, glob("@/{*Z}/{*A}.py"))

        assert selection.validate_in_context(context).unwrap_err() == [
            errors.InvalidExclusionBindings(context=context.location, bindings=(BindingName("A"), BindingName("Z")))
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
