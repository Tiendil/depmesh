from __future__ import annotations

import pytest

from depmesh.filesets import errors
from depmesh.filesets.entities import (
    BindingName,
    FilesetName,
    FixedGroupOccurrence,
    OperandStep,
    PropertyName,
    SelectionLocation,
    SelectorStep,
    fileset_owner,
)
from depmesh.filesets.selections import SelectionExpression
from depmesh.filesets.selections.base import Evaluation, Selection, evaluate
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


class TestEvaluate:
    def test_finishes_nested_requests_in_order_and_returns_the_root_result(self) -> None:
        completed: list[FilesetName] = []

        def resolve(name: FilesetName) -> Evaluation[FilesetName]:
            if name == "root":
                yield FilesetName("first")
                yield FilesetName("second")
            elif name == "first":
                yield FilesetName("leaf")
            completed.append(name)
            return name

        assert evaluate(resolve(FilesetName("root")), resolve).unwrap() == "root"
        assert completed == ["leaf", "first", "second", "root"]

    def test_closes_suspended_parents_in_reverse_order_and_propagates_unexpected_failure(self) -> None:
        closed: list[FilesetName] = []
        failure = RuntimeError("unexpected failure")

        def resolve(name: FilesetName) -> Evaluation[None]:
            if name == "leaf":
                raise failure
            try:
                yield FilesetName("child" if name == "root" else "leaf")
            finally:
                closed.append(name)

        with pytest.raises(RuntimeError) as caught:
            evaluate(resolve(FilesetName("root")), resolve)

        assert caught.value is failure
        assert closed == ["child", "root"]


class TestSelectionValidationContext:
    def test_validate_physical_selection__allows_fileset_definition(self) -> None:
        context = make_selection_validation_context(in_fileset=True)

        assert context.validate_physical_selection().unwrap() is None

    def test_validate_physical_selection__rejects_rule_endpoint(self) -> None:
        context = make_selection_validation_context(in_fileset=False)

        assert context.validate_physical_selection().unwrap_err() == [
            errors.InvalidSelection(reason="physical selections are not allowed in rules")
        ]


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

    def test_fixed_groups__leaf_supplies_no_groups(self) -> None:
        location = SelectionLocation(fileset_owner(FilesetName("docs")))

        assert list(reference("source").fixed_groups(location)) == []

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
        location = SelectionLocation(fileset_owner(FilesetName("source")))

        assert list(selection.physical_selectors(location)) == []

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


class TestSetOperation:
    def test_is_fixed_operand__empty_union(self) -> None:
        assert union().is_fixed_operand()

    def test_is_fixed_operand__all_descendants_are_fixed(self) -> None:
        selection = difference(union(reference("docs"), exact("@/guide.md")), glob("@/drafts/*.md"))

        assert selection.is_fixed_operand()

    def test_is_fixed_operand__nested_property_in_exclusion(self) -> None:
        exclusion = union(reference("drafts"), select("all", kind=literal("private")))

        assert not difference(reference("docs"), exclusion).is_fixed_operand()

    def test_fixed_groups__visits_children_in_declaration_order_before_parent(self) -> None:
        location = SelectionLocation(fileset_owner(FilesetName("docs")))
        first = union(reference("z"))
        second = union(reference("a"))
        selection = intersection(first, second)

        assert list(selection.fixed_groups(location)) == [
            FixedGroupOccurrence(first.comparison_key(), location.add(OperandStep("intersection", 0))),
            FixedGroupOccurrence(second.comparison_key(), location.add(OperandStep("intersection", 1))),
            FixedGroupOccurrence(selection.comparison_key(), location),
        ]

    def test_fixed_groups__empty_union_contributes_only_to_enclosing_group(self) -> None:
        location = SelectionLocation(fileset_owner(FilesetName("docs")))
        selection = difference(reference("all"), union())

        assert list(selection.fixed_groups(location)) == [FixedGroupOccurrence(selection.comparison_key(), location)]

    def test_fixed_groups__visits_sibling_after_property_and_omits_ancestors(self) -> None:
        location = SelectionLocation(fileset_owner(FilesetName("docs")))
        group = intersection(reference("guides"), reference("drafts"))
        exclusion = union(select("all", kind=literal("private")), group)
        selection = difference(reference("all"), exclusion)

        assert list(selection.fixed_groups(location)) == [
            FixedGroupOccurrence(
                group.comparison_key(),
                location.add(OperandStep("difference", 1)).add(OperandStep("union", 1)),
            )
        ]

    def test_located_children__preserves_declared_order_and_parent_location(self) -> None:
        location = SelectionLocation(fileset_owner(FilesetName("source")), (OperandStep("difference", 0),))
        first = reference("z")
        second = reference("a")

        assert list(union(first, second).located_children(location)) == [
            (first, location.add(OperandStep("union", 0))),
            (second, location.add(OperandStep("union", 1))),
        ]

    def test_located_children__empty_union(self) -> None:
        assert list(union().located_children(SelectionLocation(fileset_owner(FilesetName("empty"))))) == []

    def test_physical_selectors__preserves_declared_operand_positions(self) -> None:
        owner = fileset_owner(FilesetName("source"))
        parent_step = OperandStep("intersection", 0)
        location = SelectionLocation(owner, (parent_step,))
        selection = union(reference("source"), exact("@/a.py"))

        (occurrence,) = selection.physical_selectors(location)

        assert occurrence.location == SelectionLocation(
            owner, (parent_step, OperandStep("union", 1), SelectorStep("exact path", "@/a.py"))
        )
