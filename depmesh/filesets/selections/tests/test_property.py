from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.entities import (
    MISSING,
    BindingGuarantee,
    BindingName,
    Bindings,
    DeclaredPropertyName,
    FilesetName,
    LiteralConstraint,
    MissingValue,
    PropertyConstraint,
    PropertyName,
    PropertyValue,
    VariableConstraint,
)
from depmesh.filesets.selections import PropertySelection
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    exact,
    glob,
    literal,
    make_match_context,
    make_selection_context,
    make_valid_catalog,
    select,
    variable,
)
from depmesh.filesets.validation import rule_selection_context


class TestPropertySelection:
    @pytest.mark.parametrize("optional", [False, True])
    def test__match_constraints__identity_is_always_present(self, optional: bool) -> None:
        selection = select("source", identity=variable("P", optional=optional))

        assert selection._match_constraints(ProjectPathId("@/a.py"), {}) == {"P": "@/a.py"}

    @pytest.mark.parametrize(("target", "expected"), [("@/a.py", {"P": "@/a.py"}), ("@/other.py", None)])
    def test__match_constraints__identity_and_path_property_can_share_a_variable(
        self, target: str, expected: Bindings | None
    ) -> None:
        selection = select("source", identity=variable("P"), target=variable("P"))
        properties = {DeclaredPropertyName("target"): PropertyValue(target)}

        assert selection._match_constraints(ProjectPathId("@/a.py"), properties) == expected

    def test__match_constraints__literal_dollar_value_is_not_a_variable(self) -> None:
        selection = select("source", module=literal("$M"))
        properties = {DeclaredPropertyName("module"): PropertyValue("$M")}

        assert selection._match_constraints(ProjectPathId("@/a.py"), properties) == {}

    @pytest.mark.parametrize(
        ("constraint", "expected"),
        [
            (literal("  code  "), {}),
            (literal("other", "  code  "), {}),
            (literal("code"), None),
            (literal("*"), None),
            (literal(MISSING), None),
            (variable("M"), {"M": "  code  "}),
            (variable("M", optional=True), {"M": "  code  "}),
        ],
    )
    def test__match_constraints__present_property(
        self, constraint: PropertyConstraint, expected: Bindings | None
    ) -> None:
        selection = select("source", module=constraint)
        properties = {DeclaredPropertyName("module"): PropertyValue("  code  ")}

        assert selection._match_constraints(ProjectPathId("@/a.py"), properties) == expected

    @pytest.mark.parametrize(
        ("constraint", "expected"),
        [
            (literal("other"), None),
            (literal(MISSING), {}),
            (literal("other", MISSING), {}),
            (variable("M"), None),
            (variable("M", optional=True), {"M": MISSING}),
        ],
    )
    def test__match_constraints__missing_property(
        self, constraint: PropertyConstraint, expected: Bindings | None
    ) -> None:
        selection = select("source", module=constraint)

        assert selection._match_constraints(ProjectPathId("@/a.py"), {}) == expected

    @pytest.mark.parametrize(
        ("first", "second", "expected"),
        [
            ("same", "same", {"M": "same"}),
            ("left", "right", None),
            ("", "", {"M": MISSING}),
            ("", "present", None),
        ],
    )
    def test__match_constraints__repeated_variables_require_equal_values(
        self, first: str, second: str, expected: Bindings | None
    ) -> None:
        selection = select("source", first=variable("M", optional=True), second=variable("M", optional=True))
        properties = {
            DeclaredPropertyName(name): PropertyValue(value)
            for name, value in (("first", first), ("second", second))
            if value
        }

        assert selection._match_constraints(ProjectPathId("@/a.py"), properties) == expected

    @pytest.mark.parametrize(("second_path", "expected"), [("@/a.py", {"M": "storage"}), ("@/b.py", None)])
    def test_match__scoped_selector_uses_only_named_fileset(
        self, tmp_path: Path, second_path: str, expected: Bindings | None
    ) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module="library"), second=define(exact(second_path), module="storage")
        )
        context = make_match_context(tmp_path, "@/a.py", catalog)
        selection = select("second", module=variable("M"))

        assert selection.match(context, frozenset({BindingName("M")})).unwrap() == expected

    def test_match__catalog_wide_missing_selector_accepts_undeclared_property_in_member(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")), other=define(exact("@/b.py"), module="other"))
        context = make_match_context(tmp_path, "@/a.py", catalog)
        selection = select(None, module=variable("M", optional=True))

        assert selection.match(context, frozenset({BindingName("M")})).unwrap() == {"M": MISSING}

    def test_match__catalog_wide_selector_does_not_merge_property_maps(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), kind="code"), second=define(exact("@/a.py"), module="library")
        )
        context = make_match_context(tmp_path, "@/a.py", catalog)
        selection = select(None, kind=literal("code"), module=variable("M"))

        assert selection.match(context, frozenset({BindingName("M")})).unwrap() is None

    def test_match__catalog_wide_matches_ignore_irrelevant_binding_differences(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module="library", kind="code"),
            second=define(exact("@/a.py"), module="library", kind="test"),
        )
        selection = select(None, module=variable("M"), kind=variable("K"))
        context = make_match_context(tmp_path, "@/a.py", catalog, scope=selection)

        assert selection.match(context, frozenset({BindingName("M")})).unwrap() == {"M": "library"}
        (failure,) = selection.match(context, frozenset({BindingName("M"), BindingName("K")})).unwrap_err()
        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.context == rule_selection_context(selection)

    def test_match__irrelevant_repeated_variables_still_constrain_match(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), first="left", second="right"))
        context = make_match_context(tmp_path, "@/a.py", catalog)
        selection = select("source", first=variable("M"), second=variable("M"))

        assert selection.match(context, frozenset()).unwrap() is None

    @pytest.mark.parametrize(
        "selection", [select("source", module=literal("library")), select("source", kind=literal("code"))]
    )
    def test_match__constraints_cannot_choose_or_hide_ambiguous_referenced_assignment(
        self, tmp_path: Path, selection: PropertySelection
    ) -> None:
        catalog = make_valid_catalog(source=define(ambiguous_selection(), module="{module}", kind="code"))
        context = make_match_context(tmp_path, "@/src/library/storage/operations.py", catalog)

        assert selection.match(context, frozenset()).is_err(errors.AmbiguousSelection)

    def test_match__later_property_error_precedes_agreement(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/src/api.py"), module="library"),
            second=define(exact("@/src/api.py"), module="storage"),
            last=define(glob("@/src/{**package}/api.py"), module="{package}"),
        )
        context = make_match_context(tmp_path, "@/src/api.py", catalog)
        selection = select(None, module=variable("M"))

        (failure,) = selection.match(context, frozenset({BindingName("M")})).unwrap_err()

        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.fileset == "last"

    def test_binding_availability__variables_are_guaranteed(self) -> None:
        selection = select(None, module=variable("M", optional=True), kind=literal("code"), identity=variable("I"))

        assert selection.binding_availability() == {
            BindingName("M"): BindingGuarantee.guaranteed,
            BindingName("I"): BindingGuarantee.guaranteed,
        }

    @pytest.mark.parametrize(
        ("fileset", "expected"), [(None, frozenset()), ("unknown", frozenset({FilesetName("unknown")}))]
    )
    def test_referenced_filesets__named_scope_only(
        self, fileset: str | None, expected: frozenset[FilesetName]
    ) -> None:
        assert select(fileset, kind=literal("code")).referenced_filesets() == expected

    def test_validate_in_context__allows_scoped_identity_and_path_constraint_in_fileset(self) -> None:
        context = make_selection_context(filesets=("source",), properties=("target",), in_fileset=True)
        selection = select("source", identity=variable("P"), target=literal("@/test.py"))

        assert selection.validate_in_context(context).is_ok()

    @pytest.mark.parametrize("fileset", [None, "source"])
    def test_validate_in_context__allows_scoped_and_catalog_wide_rule_selections(self, fileset: str | None) -> None:
        context = make_selection_context(filesets=("source",), properties=("kind",))

        assert select(fileset, kind=literal("code")).validate_in_context(context).is_ok()

    def test_validate_in_context__requires_named_scope_in_fileset(self) -> None:
        context = make_selection_context(properties=("kind",), in_fileset=True)

        assert select(None, kind=literal("code")).validate_in_context(context).unwrap_err() == [
            errors.InvalidSelection(
                context=context.location, reason="property selections in filesets must name a fileset"
            )
        ]

    def test_validate_in_context__reports_unknown_scope_before_property(self) -> None:
        context = make_selection_context(filesets=("source",))
        selection = select("absent", unknown=variable("M", optional=True))

        assert selection.validate_in_context(context).unwrap_err() == [
            errors.UnknownFileset(context=context.location, fileset=FilesetName("absent")),
        ]

    def test_validate_in_context__reports_unknown_property_before_invalid_literal(self) -> None:
        context = make_selection_context(filesets=("source",))
        selection = select("source", unknown=literal("@/test.py"))

        assert selection.validate_in_context(context).unwrap_err() == [
            errors.UnknownProperty(context=context.location, property_name=PropertyName("unknown")),
        ]

    def test_validate_in_context__rejects_literal_file_identity_in_rule_constraint(self) -> None:
        context = make_selection_context(properties=("target",))
        selection = select(None, target=literal("other", "@/test.py"))

        assert selection.validate_in_context(context).unwrap_err() == [
            errors.InvalidSelection(
                context=context.location, reason="literal file identities are not allowed in rule property constraints"
            )
        ]

    def test_model_validate__empty_constraints_are_invalid(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            PropertySelection.model_validate({"properties": {}})

    def test_model_validate__catalog_wide_scope_by_default(self) -> None:
        selector = PropertySelection.model_validate({"properties": {"kind": {"values": ["source"]}}})

        assert selector.fileset is None

    @pytest.mark.parametrize("optional", [False, True])
    def test_model_validate__identity_accepts_variable_constraint(self, optional: bool) -> None:
        constraint = VariableConstraint(name=BindingName("P"), optional=optional)
        selector = PropertySelection.model_validate({"properties": {"identity": constraint}})

        assert selector.properties == {"identity": constraint}

    @pytest.mark.parametrize("values", [[MISSING], ["value"], ["@/file.py", "value"]])
    def test_model_validate__identity_rejects_literal_constraints(self, values: list[str | MissingValue]) -> None:
        constraint = LiteralConstraint.model_validate({"values": values})

        with pytest.raises(pydantic.ValidationError):
            PropertySelection.model_validate({"properties": {"identity": constraint}})

    @pytest.mark.parametrize("name", ["", "Kind", " module"])
    def test_model_validate__invalid_property_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            PropertySelection.model_validate({"properties": {name: {"values": ["value"]}}})

    @pytest.mark.parametrize("name", ["", "@/src"])
    def test_model_validate__invalid_scope_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            PropertySelection.model_validate({"fileset": name, "properties": {"kind": {"values": ["value"]}}})
