from __future__ import annotations

import pytest

from depmesh.filesets import errors
from depmesh.filesets.entities import (
    BindingName,
    FilesetName,
    OperandStep,
    PropertyName,
    SelectionLocation,
    SelectorStep,
)
from depmesh.filesets.selections import SelectionExpression
from depmesh.filesets.selections.base import Selection
from depmesh.filesets.tests.make import (
    difference,
    exact,
    glob,
    intersection,
    literal,
    make_selection_validation_context,
    reference,
    select,
    union,
    variable,
)


class TestSelection:
    @pytest.mark.parametrize(
        ("first", "second"),
        [(("name:2", "value"), ("name", "2:value")), ((), ("",))],
        ids=["separator_in_part", "empty_part"],
    )
    def test__encode_key_parts__distinguishes_part_boundaries(
        self, first: tuple[str, ...], second: tuple[str, ...]
    ) -> None:
        assert Selection._encode_key_parts(*first) != Selection._encode_key_parts(*second)

    def test__structural_key__includes_selection_form(self) -> None:
        path = exact("@/source")
        fileset = reference("source")

        assert path._structural_key("source") != fileset._structural_key("source")

    @pytest.mark.parametrize(
        "selection",
        [exact("@/a.py"), glob("@/*.py"), reference("source"), select("source", kind=literal("code"))],
    )
    def test_children__leaf_selections_have_no_children(self, selection: SelectionExpression) -> None:
        assert selection.children() == ()

    @pytest.mark.parametrize("selection", [exact("@/a.py"), reference("source"), union()])
    def test_binding_sources__empty_child_list_has_no_sources(self, selection: SelectionExpression) -> None:
        assert list(selection.binding_sources()) == []

    def test_binding_sources__collects_output_sources_from_nested_children(self) -> None:
        selection = union(
            select("source", module=variable("M")),
            intersection(
                glob("@/src/{*M}.py"),
                difference(select("other", module_name=variable("M")), select("excluded", module_label=variable("M"))),
            ),
        )

        assert set(selection.binding_sources()) == {
            (BindingName("M"), PropertyName("module")),
            (BindingName("M"), None),
            (BindingName("M"), PropertyName("module_name")),
        }

    @pytest.mark.parametrize("selection", [reference("source"), select("source", kind=literal("code"))])
    def test_physical_selectors__references_supply_no_occurrences(self, selection: SelectionExpression) -> None:
        location = SelectionLocation(FilesetName("source"))

        assert list(selection.physical_selectors(location)) == []

    def test__physical_selectors_in_children__preserves_declared_operand_positions(self) -> None:
        fileset = FilesetName("source")
        parent_step = OperandStep("intersection", 0)
        location = SelectionLocation(fileset, (parent_step,))
        selection = union(reference("source"), exact("@/a.py"))

        (occurrence,) = selection._physical_selectors_in_children(location, field="members")

        assert occurrence.location == SelectionLocation(
            fileset, (parent_step, OperandStep("members", 1), SelectorStep("exact path", "@/a.py"))
        )

    @pytest.mark.parametrize("selection", [exact("@/a.py"), glob("@/*.py"), union()])
    def test_referenced_filesets__no_references(self, selection: SelectionExpression) -> None:
        assert selection.referenced_filesets() == frozenset()

    def test_referenced_filesets__collects_nested_references_including_exclusion(self) -> None:
        selection = union(
            reference("source"),
            intersection(
                exact("@/a.py"),
                difference(
                    select("unknown", kind=literal("code")),
                    union(reference("excluded"), reference("source"), select(None, kind=literal("test"))),
                ),
            ),
        )

        assert selection.referenced_filesets() == frozenset(
            {FilesetName("source"), FilesetName("unknown"), FilesetName("excluded")}
        )

    def test_validate_in_context__returns_first_child_failure(self) -> None:
        context = make_selection_validation_context(filesets=("source",), properties=("module",))
        selection = union(
            reference("outer_missing"),
            intersection(
                reference("source"),
                difference(
                    exact("@/physical.py"),
                    select("absent", module=variable("M"), unknown=literal("code")),
                ),
                glob("@/*.py"),
            ),
        )

        assert selection.validate_in_context(context).unwrap_err() == [
            errors.UnknownFileset(fileset=FilesetName("outer_missing")),
        ]

    def test_validate_in_context__parent_failure_precedes_child_failures(self) -> None:
        context = make_selection_validation_context(filesets=("source",), properties=("module",))
        selection = difference(exact("@/physical.py"), select("absent", module=variable("M")))

        assert selection.validate_in_context(context).unwrap_err() == [
            errors.InvalidExclusionBindings(bindings=(BindingName("M"),)),
        ]

    def test_validate_in_context__returns_first_failing_descendant_after_successful_children(self) -> None:
        context = make_selection_validation_context(filesets=("source",), properties=("module",))
        selection = union(
            reference("source"),
            intersection(
                select("source", module=literal("code")),
                reference("nested_missing"),
                exact("@/physical.py"),
            ),
            reference("later_missing"),
        )

        assert selection.validate_in_context(context).unwrap_err() == [
            errors.UnknownFileset(fileset=FilesetName("nested_missing")),
        ]
