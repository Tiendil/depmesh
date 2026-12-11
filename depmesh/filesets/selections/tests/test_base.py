from __future__ import annotations

import pytest

from depmesh.filesets import errors
from depmesh.filesets.entities import BindingName, FilesetName
from depmesh.filesets.selections import SelectionExpression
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
        "selection",
        [exact("@/a.py"), glob("@/*.py"), reference("source"), select("source", kind=literal("code"))],
    )
    def test_children__leaf_selections_have_no_children(self, selection: SelectionExpression) -> None:
        assert selection.children() == ()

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
        context = make_selection_validation_context(
            filesets=("source",), properties=("module",), location="rule endpoint"
        )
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
            errors.UnknownFileset(context=context.location, fileset=FilesetName("outer_missing")),
        ]

    def test_validate_in_context__parent_failure_precedes_child_failures(self) -> None:
        context = make_selection_validation_context(
            filesets=("source",), properties=("module",), location="rule endpoint"
        )
        selection = difference(exact("@/physical.py"), select("absent", module=variable("M")))

        assert selection.validate_in_context(context).unwrap_err() == [
            errors.InvalidExclusionBindings(context=context.location, bindings=(BindingName("M"),)),
        ]

    def test_validate_in_context__returns_first_failing_descendant_after_successful_children(self) -> None:
        context = make_selection_validation_context(
            filesets=("source",), properties=("module",), location="rule endpoint"
        )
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
            errors.UnknownFileset(context=context.location, fileset=FilesetName("nested_missing")),
        ]
