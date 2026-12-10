from __future__ import annotations

import json

import pytest

from depmesh.filesets import FilesetCatalog, SelectionExpression, errors, validate_catalog, validate_rule_selection
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    FilesetName,
    PropertyName,
)
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    difference,
    exact,
    glob,
    intersection,
    literal,
    make_catalog,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
)
from depmesh.filesets.validation import rule_selection_context


class TestRuleSelectionContext:
    def test_equivalent_property_maps_and_literal_choices_have_stable_description(self) -> None:
        first = select(None, module=literal("zeta", MISSING, "alpha"), kind=literal("test", "code"))
        second = select(None, kind=literal("code", "test"), module=literal("alpha", "zeta", MISSING))

        context = rule_selection_context(first)

        assert context == rule_selection_context(second)
        description = json.loads(context.removeprefix("rule selection "))
        assert description["properties"]["module"]["values"] == ["alpha", "zeta", []]
        assert description["properties"]["kind"]["values"] == ["code", "test"]


class TestValidateCatalog:
    def test_empty_catalog_is_valid(self) -> None:
        assert validate_catalog(make_catalog()).is_ok()

    def test_forward_references_include_scoped_property_selections(self) -> None:
        catalog = make_catalog(
            alias=define(reference("derived")),
            derived=define(select("later", module=variable("M")), module="{M}"),
            later=define(glob("@/src/{*module}.py"), module="{module}"),
        )

        assert validate_catalog(catalog).is_ok()

    @pytest.mark.parametrize(
        "selection",
        [reference("absent"), union(exact("@/README.md"), select("absent", identity=variable("P")))],
    )
    def test_unknown_fileset_reference_fails(self, selection: SelectionExpression) -> None:
        assert validate_catalog(make_catalog(subject=define(selection))).unwrap_err() == [
            errors.UnknownFileset(context="fileset `subject`", fileset=FilesetName("absent"))
        ]

    @pytest.mark.parametrize(
        ("catalog", "cycle"),
        [
            (make_catalog(subject=define(reference("subject"))), ("subject", "subject")),
            (make_catalog(subject=define(select("subject", identity=variable("P")))), ("subject", "subject")),
            (
                make_catalog(
                    subject=define(union(exact("@/README.md"), reference("middle"))),
                    middle=define(select("last", identity=variable("P"))),
                    last=define(reference("subject")),
                ),
                ("subject", "middle", "last", "subject"),
            ),
        ],
    )
    def test_circular_references_fail(self, catalog: FilesetCatalog, cycle: tuple[str, ...]) -> None:
        assert validate_catalog(catalog).unwrap_err() == [
            errors.CircularFilesetReference(cycle=tuple(FilesetName(name) for name in cycle))
        ]

    def test_unknown_property_fails_even_for_optional_variable(self) -> None:
        catalog = make_catalog(
            source=define(exact("@/a.py")),
            subject=define(select("source", module=variable("M", optional=True))),
        )

        assert validate_catalog(catalog).unwrap_err() == [
            errors.UnknownProperty(context="fileset `subject`", property_name=PropertyName("module"))
        ]

    def test_property_can_be_declared_in_another_fileset(self) -> None:
        catalog = make_catalog(
            source=define(exact("@/a.py")),
            other=define(exact("@/b.py"), module="other"),
            subject=define(select("source", module=literal(MISSING))),
        )

        assert validate_catalog(catalog).is_ok()

    def test_nested_catalog_wide_selector_is_prohibited_in_fileset(self) -> None:
        catalog = make_catalog(
            subject=define(intersection(exact("@/a.py"), select(None, kind=literal("code"))), kind="code"),
        )

        assert validate_catalog(catalog).is_err(errors.InvalidSelection)

    @pytest.mark.parametrize("template", ["{unknown}", "{unknown?}"])
    def test_unknown_template_binding_fails(self, template: str) -> None:
        catalog = make_catalog(subject=define(glob("@/src/{*module}.py"), module=template))

        (failure,) = validate_catalog(catalog).unwrap_err()
        assert isinstance(failure, errors.InvalidTemplateBinding)
        assert failure.fileset == "subject"
        assert failure.property_name == "module"
        assert failure.binding == "unknown"

    def test_bare_reference_does_not_supply_referenced_capture(self) -> None:
        catalog = make_catalog(
            source=define(glob("@/src/{*module}.py"), module="{module}"),
            subject=define(reference("source"), module="{module?}"),
        )

        assert validate_catalog(catalog).is_err(errors.InvalidTemplateBinding)

    def test_required_template_binding_must_be_guaranteed(self) -> None:
        catalog = make_catalog(
            subject=define(union(glob("@/src/{*module}.py"), exact("@/README.md")), module="{module}"),
        )

        assert validate_catalog(catalog).is_err(errors.InvalidTemplateBinding)

    def test_optional_template_binding_may_be_supplied_by_some_alternatives(self) -> None:
        catalog = make_catalog(
            subject=define(union(glob("@/src/{*module}.py"), exact("@/README.md")), module="{module?}"),
        )

        assert validate_catalog(catalog).is_ok()

    def test_intersection_can_guarantee_binding_from_one_operand(self) -> None:
        catalog = make_catalog(
            subject=define(
                intersection(union(exact("@/a.py"), glob("@/{*M}.py")), glob("@/{*M}.py")),
                module="{M}",
            )
        )

        assert validate_catalog(catalog).is_ok()

    def test_exclusion_binding_must_be_guaranteed_by_inclusion(self) -> None:
        catalog = make_catalog(
            subject=define(
                difference(union(exact("@/a.py"), glob("@/{*M}.py")), glob("@/{*M}.py")),
            )
        )

        assert validate_catalog(catalog).unwrap_err() == [
            errors.InvalidExclusionBindings(context="fileset `subject`", bindings=(BindingName("M"),))
        ]

    def test_potential_ambiguity_does_not_require_enumeration_during_validation(self) -> None:
        catalog = make_catalog(subject=define(ambiguous_selection(), module="{module}"))

        assert validate_catalog(catalog).is_ok()


class TestValidateRuleSelection:
    @pytest.mark.parametrize(
        "selection",
        [
            reference("source"),
            select(None, module=variable("M", optional=True), identity=variable("P")),
            select("source", module=variable("M", optional=True)),
        ],
    )
    def test_semantic_selections_are_allowed(self, selection: SelectionExpression) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), module=""))

        assert validate_rule_selection(catalog, selection).is_ok()

    @pytest.mark.parametrize(
        "selection",
        [
            union(reference("source"), exact("@/a.py")),
            intersection(reference("source"), glob("@/*.py")),
            difference(reference("source"), exact("@/a.py")),
        ],
    )
    def test_nested_physical_selection_is_prohibited(self, selection: SelectionExpression) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")))

        assert validate_rule_selection(catalog, selection).is_err(errors.InvalidSelection)

    def test_literal_path_constraint_is_prohibited(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), target="@/test.py"))
        selection = union(reference("source"), select(None, target=literal("other", "@/test.py")))

        assert validate_rule_selection(catalog, selection).is_err(errors.InvalidSelection)

    @pytest.mark.parametrize(
        ("selection", "failure_type"),
        [
            (reference("absent"), errors.UnknownFileset),
            (select("absent", identity=variable("P")), errors.UnknownFileset),
            (select(None, unknown=literal(MISSING)), errors.UnknownProperty),
        ],
    )
    def test_unknown_reference_or_property_fails(
        self, selection: SelectionExpression, failure_type: type[errors.EnvironmentError]
    ) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")))

        assert validate_rule_selection(catalog, selection).is_err(failure_type)

    def test_validation_error_uses_stable_rule_selection_context(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), kind="code"))
        selection = select(None, unknown=literal("zeta", MISSING, "alpha"), kind=literal("code"))

        (failure,) = validate_rule_selection(catalog, selection).unwrap_err()

        assert isinstance(failure, errors.UnknownProperty)
        assert failure.context == rule_selection_context(selection)

    def test_each_variable_must_be_guaranteed_by_endpoint(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), module="code"))
        selection = union(reference("source"), select("source", module=variable("M", optional=True)))

        (failure,) = validate_rule_selection(catalog, selection).unwrap_err()
        assert isinstance(failure, errors.UnguaranteedSelectionBindings)
        assert failure.bindings == ("M",)

    def test_intersection_can_guarantee_variable_not_supplied_by_every_union_branch(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), module="code"))
        binding = select("source", module=variable("M", optional=True))
        selection = intersection(union(reference("source"), binding), binding)

        assert validate_rule_selection(catalog, selection).is_ok()

    def test_exclusion_variable_must_be_guaranteed_by_inclusion(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), module="code"))
        selection = difference(reference("source"), select("source", module=variable("M")))

        assert validate_rule_selection(catalog, selection).is_err(errors.InvalidExclusionBindings)
