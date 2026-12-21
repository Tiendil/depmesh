from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath
from pytest_mock import MockerFixture

from depmesh.filesets import (
    Bindings,
    FilesetDiscovery,
    FilesetMatcher,
    SelectionExpression,
    SelectionMatches,
    SelectionPartition,
    errors,
)
from depmesh.filesets.entities import (
    MISSING,
    BindingGuarantee,
    BindingName,
    DeclaredPropertyName,
    FilesetName,
    FilesetPartition,
    FileStates,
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
    variable,
    workspace_scope,
)


@pytest.mark.usefixtures("project_settings")
class TestPropertySelection:
    @pytest.mark.parametrize(
        ("selection", "expected"),
        [
            (select("plain", module=variable("M")), ("plain",)),
            (select("both", kind=literal("code")), ("both",)),
            (select(None, module=variable("M")), ("module", "both", "empty")),
            (select(None, kind=literal("code"), module=variable("M")), ()),
            (select(None, kind=literal("test"), module=literal("api")), ("both",)),
            (select(None, kind=literal("test"), module=literal("other")), ()),
            (select(None, kind=literal("code", "test"), module=variable("M")), ("both",)),
            (select(None, kind=literal("code", MISSING), module=variable("M")), ("module", "empty")),
            (
                select(None, kind=literal(MISSING), module=variable("M", optional=True), identity=variable("P")),
                ("plain", "module", "empty"),
            ),
        ],
    )
    def test__candidate_filesets__filters_catalog_by_required_properties_and_constant_values(
        self, selection: PropertySelection, expected: tuple[str, ...]
    ) -> None:
        catalog = make_valid_catalog(
            plain=define(exact("@/plain.py")),
            module=define(exact("@/module.py"), module="api"),
            kind=define(exact("@/kind.py"), kind="code"),
            both=define(exact("@/both.py"), module="api", kind="test"),
            empty=define(exact("@/empty.py"), module="", kind=""),
        )

        with workspace_scope(catalog):
            assert tuple(selection._candidate_filesets()) == expected

    @pytest.mark.parametrize(
        ("fileset", "expected"),
        [
            ("source", (make_selection_partition("@/src/library/api.py"),)),
            (None, (make_selection_partition("@/src/library/api.py", "@/other.py"),)),
        ],
    )
    def test_discover_matches__resolves_and_filters_selected_filesets(
        self, tmp_path: Path, fileset: str | None, expected: tuple[SelectionPartition, ...]
    ) -> None:
        make_files(
            tmp_path, "src/api.py", "src/library/api.py", "src/excluded/api.py", "other.py", "plain.py", "unrelated.py"
        )
        catalog = make_valid_catalog(
            source=define(
                difference(glob("@/src/{**package}/api.py"), exact("@/src/excluded/api.py")), module="{package?}"
            ),
            alias=define(reference("source")),
            other=define(exact("@/other.py"), module="other"),
            plain=define(exact("@/plain.py")),
        )
        selection = select(fileset, module=literal("library", "other"))

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            assert selection.discover_matches(discovery, frozenset()).unwrap().partitions == expected

    def test_discover_matches__empty_catalog(self, tmp_path: Path) -> None:
        make_files(tmp_path, "unclassified.py")

        with workspace_scope():
            discovery = FilesetDiscovery()
            assert (
                select(None, identity=variable("P"))
                .discover_matches(discovery, frozenset({BindingName("P")}))
                .unwrap()
                == SelectionMatches()
            )

    def test_discover_matches__does_not_enumerate_unselected_fileset(self, tmp_path: Path) -> None:
        make_files(tmp_path, "a.py")
        (tmp_path / "linked").symlink_to(tmp_path)
        catalog = make_valid_catalog(
            source=define(exact("@/a.py"), module="code", kind="source"),
            bad=define(glob("@/linked/*.py"), module="other"),
        )
        scoped = select("source", module=literal("code"))
        required_kind = select(None, kind=literal("source"))
        required_module = select(None, module=literal("code"))
        includes_bad = select(None, module=literal("code", "other"))

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            expected = (make_selection_partition("@/a.py"),)
            assert scoped.discover_matches(discovery, frozenset()).unwrap().partitions == expected
            assert required_kind.discover_matches(discovery, frozenset()).unwrap().partitions == expected
            assert required_module.discover_matches(discovery, frozenset()).unwrap().partitions == expected
            assert includes_bad.discover_matches(discovery, frozenset()).is_err(InvalidProjectPath)

    def test_discover_matches__evaluates_constraints_once_per_complete_property_partition(
        self, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        make_files(tmp_path, "tests/first/test_api.py", "tests/second/test_api.py", "tests/third/test_other.py")
        catalog = make_valid_catalog(
            source=define(glob("@/tests/{*case}/test_{*module}.py"), target="@/src/{case}/../{module}.py")
        )
        selection = select("source", target=variable("P"))
        constraint_spy = mocker.spy(PropertySelection, "_match_constraints")

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            assert selection.discover_matches(discovery, frozenset({BindingName("P")})).unwrap().partitions == (
                make_selection_partition("@/tests/first/test_api.py", "@/tests/second/test_api.py", P="@/src/api.py"),
                make_selection_partition("@/tests/third/test_other.py", P="@/src/other.py"),
            )
        assert constraint_spy.call_count == 2

    @pytest.mark.parametrize("optional", [False, True])
    def test_discover_matches__identity_bindings_split_common_property_partition(
        self, tmp_path: Path, optional: bool
    ) -> None:
        make_files(tmp_path, "a.py", "b.py")
        catalog = make_valid_catalog(source=define(glob("@/*.py"), kind="code"))
        selection = select("source", kind=literal("code"), identity=variable("P", optional=optional))

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            assert selection.discover_matches(discovery, frozenset({BindingName("P")})).unwrap().partitions == (
                make_selection_partition("@/a.py", P="@/a.py"),
                make_selection_partition("@/b.py", P="@/b.py"),
            )

    def test__match_partition__identity_constraint_is_evaluated_before_projection(self) -> None:
        partition = FilesetPartition(
            fileset=FilesetName("source"),
            properties={DeclaredPropertyName("target"): PropertyValue("@/a.py")},
            files=FileStates(
                present_filenames=(ProjectPathId("@/b.py"),),
                missing_filenames=(ProjectPathId("@/a.py"),),
            ),
        )
        selection = select("source", identity=variable("P"), target=variable("P"))

        assert list(selection._match_partition(partition, frozenset())) == [
            make_selection_partition(missing_filenames=("@/a.py",)),
        ]

    def test_discover_matches__catalog_wide_selector_can_bind_missing_undeclared_property(
        self, tmp_path: Path
    ) -> None:
        make_files(tmp_path, "a.py", "b.py")
        catalog = make_valid_catalog(plain=define(exact("@/a.py")), other=define(exact("@/b.py"), module="other"))
        selection = select(None, module=variable("M", optional=True))

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            assert selection.discover_matches(discovery, frozenset({BindingName("M")})).unwrap().partitions == (
                make_selection_partition("@/a.py", M=MISSING),
                make_selection_partition("@/b.py", M="other"),
            )

    def test_discover_matches__catalog_wide_agreement_uses_only_relevant_bindings(self, tmp_path: Path) -> None:
        make_files(tmp_path, "a.py", "b.py")
        catalog = make_valid_catalog(
            first=define(glob("@/*.py"), module="library", kind="code"),
            second=define(exact("@/a.py"), module="library", kind="test"),
        )
        selection = select(None, module=variable("M"), kind=variable("K"))

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            assert selection.discover_matches(discovery, frozenset({BindingName("M")})).unwrap().partitions == (
                make_selection_partition("@/a.py", "@/b.py", M="library"),
            )
            (failure,) = selection.discover_matches(
                discovery, frozenset({BindingName("M"), BindingName("K")})
            ).unwrap_err()
        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity == "@/a.py"
        assert failure.scope == ("property selection",)

    def test_discover_matches__catalog_wide_ambiguity_for_missing_path(self, tmp_path: Path) -> None:
        make_files(tmp_path, "existing.py")
        catalog = make_valid_catalog(
            explicit=define(exact("@/future.py"), module="library"),
            python=define(glob("@/{*module}.py"), module="{module}"),
        )
        selection = select(None, module=variable("M"))

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            (failure,) = selection.discover_matches(discovery, frozenset({BindingName("M")})).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity == "@/future.py"
        assert failure.scope == ("property selection",)
        assert {failure.first[BindingName("M")], failure.second[BindingName("M")]} == {"library", "future"}

    def test_discover_matches__later_property_error_precedes_agreement(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/api.py")
        catalog = make_valid_catalog(
            first=define(exact("@/src/api.py"), module="library"),
            second=define(reference("first"), module="storage"),
            last=define(glob("@/src/{**package}/api.py"), module="{package}"),
        )
        selection = select(None, module=variable("M"))

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            (failure,) = selection.discover_matches(discovery, frozenset({BindingName("M")})).unwrap_err()

        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.scope == ("property selection", "fileset `last`", "file `@/src/api.py`", "property `module`")

    @pytest.mark.parametrize("optional", [False, True])
    def test__match_constraints__identity_is_always_present(self, optional: bool) -> None:
        selection = select("source", identity=variable("P", optional=optional))

        assert selection._match_constraints(ProjectPathId("@/a.py"), {}) == make_bindings(P="@/a.py")

    @pytest.mark.parametrize(("target", "expected"), [("@/a.py", make_bindings(P="@/a.py")), ("@/other.py", None)])
    def test__match_constraints__identity_and_path_property_can_share_a_variable(
        self, target: str, expected: Bindings | None
    ) -> None:
        selection = select("source", identity=variable("P"), target=variable("P"))
        properties = {DeclaredPropertyName("target"): PropertyValue(target)}

        assert selection._match_constraints(ProjectPathId("@/a.py"), properties) == expected

    def test__match_constraints__literal_dollar_value_is_not_a_variable(self) -> None:
        selection = select("source", module=literal("$M"))
        properties = {DeclaredPropertyName("module"): PropertyValue("$M")}

        assert selection._match_constraints(ProjectPathId("@/a.py"), properties) == Bindings()

    @pytest.mark.parametrize(
        ("constraint", "value", "expected"),
        [
            (literal("code"), "code", Bindings()),
            (literal("other", "code"), "code", Bindings()),
            (literal("code"), "  code  ", None),
            (literal("*"), "code", None),
            (literal(MISSING), "code", None),
            (variable("M"), "  code  ", make_bindings(M="  code  ")),
            (variable("M", optional=True), "  code  ", make_bindings(M="  code  ")),
        ],
    )
    def test__match_constraints__present_property(
        self, constraint: PropertyConstraint, value: str, expected: Bindings | None
    ) -> None:
        selection = select("source", module=constraint)
        properties = {DeclaredPropertyName("module"): PropertyValue(value)}

        assert selection._match_constraints(ProjectPathId("@/a.py"), properties) == expected

    @pytest.mark.parametrize(
        ("constraint", "expected"),
        [
            (literal("other"), None),
            (literal(MISSING), Bindings()),
            (literal("other", MISSING), Bindings()),
            (variable("M"), None),
            (variable("M", optional=True), make_bindings(M=MISSING)),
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
            ("same", "same", make_bindings(M="same")),
            ("left", "right", None),
            ("", "", make_bindings(M=MISSING)),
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

    @pytest.mark.parametrize(
        ("second", "expected"), [(reference("first"), make_bindings(M="storage")), (exact("@/b.py"), None)]
    )
    def test_match__scoped_selector_uses_only_named_fileset(
        self, second: SelectionExpression, expected: Bindings | None
    ) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module="library"), second=define(second, module="storage")
        )
        path = ProjectPathId("@/a.py")
        selection = select("second", module=variable("M"))

        with workspace_scope(catalog):
            assert selection.match(FilesetMatcher(), path, frozenset({BindingName("M")})).unwrap() == expected

    @pytest.mark.parametrize(
        "selection",
        [
            select(None, target=variable("P")),
            select(None, kind=literal("code"), target=variable("P", optional=True)),
        ],
    )
    def test_match__skips_impossible_filesets_before_rendering(self, selection: PropertySelection) -> None:
        catalog = make_valid_catalog(
            unrelated=define(glob("@/src/{**package}/api.py"), package="{package}", kind="test"),
            source=define(exact("@/src/api.py"), target="@/tests/./api.py", kind="code"),
        )

        with workspace_scope(catalog):
            result = selection.match(FilesetMatcher(), ProjectPathId("@/src/api.py"), frozenset({BindingName("P")}))

        assert result.unwrap() == make_bindings(P="@/tests/api.py")

    def test_match__catalog_wide_missing_selector_accepts_undeclared_property_in_member(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")), other=define(exact("@/b.py"), module="other"))
        path = ProjectPathId("@/a.py")
        selection = select(None, module=variable("M", optional=True))

        with workspace_scope(catalog):
            assert selection.match(FilesetMatcher(), path, frozenset({BindingName("M")})).unwrap() == make_bindings(
                M=MISSING
            )

    def test_match__catalog_wide_selector_does_not_merge_property_maps(self) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), kind="code"), second=define(reference("first"), module="library")
        )
        path = ProjectPathId("@/a.py")
        selection = select(None, kind=literal("code"), module=variable("M"))

        with workspace_scope(catalog):
            assert selection.match(FilesetMatcher(), path, frozenset({BindingName("M")})).unwrap() is None

    def test_match__catalog_wide_matches_ignore_irrelevant_binding_differences(self) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module="library", kind="code"),
            second=define(reference("first"), module="library", kind="test"),
        )
        selection = select(None, module=variable("M"), kind=variable("K"))
        path = ProjectPathId("@/a.py")

        with workspace_scope(catalog):
            matcher = FilesetMatcher()
            assert selection.match(matcher, path, frozenset({BindingName("M")})).unwrap() == make_bindings(M="library")
            (failure,) = selection.match(matcher, path, frozenset({BindingName("M"), BindingName("K")})).unwrap_err()
        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.scope == ("property selection",)

    def test_match__irrelevant_repeated_variables_still_constrain_match(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), first="left", second="right"))
        path = ProjectPathId("@/a.py")
        selection = select("source", first=variable("M"), second=variable("M"))

        with workspace_scope(catalog):
            assert selection.match(FilesetMatcher(), path, frozenset()).unwrap() is None

    @pytest.mark.parametrize(
        "selection",
        [
            select("source", module=literal("library")),
            select("source", kind=literal("code")),
            select(None, module=literal("library")),
            select(None, kind=literal("code")),
        ],
    )
    def test_match__constraints_cannot_choose_or_hide_ambiguous_referenced_assignment(
        self, selection: PropertySelection
    ) -> None:
        catalog = make_valid_catalog(source=define(ambiguous_selection(), module="{module}", kind="code"))
        path = ProjectPathId("@/src/library/storage/operations.py")

        with workspace_scope(catalog):
            assert selection.match(FilesetMatcher(), path, frozenset()).is_err(errors.AmbiguousSelection)

    def test_match__later_property_error_precedes_agreement(self) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/src/api.py"), module="library"),
            second=define(reference("first"), module="storage"),
            last=define(glob("@/src/{**package}/api.py"), module="{package}"),
        )
        path = ProjectPathId("@/src/api.py")
        selection = select(None, module=variable("M"))

        with workspace_scope(catalog):
            (failure,) = selection.match(FilesetMatcher(), path, frozenset({BindingName("M")})).unwrap_err()

        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.scope == ("property selection", "fileset `last`", "file `@/src/api.py`", "property `module`")

    def test_binding_availability__variables_are_guaranteed(self) -> None:
        selection = select(None, module=variable("M", optional=True), kind=literal("code"), identity=variable("I"))

        assert selection.binding_availability() == {
            BindingName("M"): BindingGuarantee.guaranteed,
            BindingName("I"): BindingGuarantee.guaranteed,
        }

    def test_binding_sources__yields_sources_for_each_scoped_variable_constraint(self) -> None:
        selection = select(
            "source",
            module=variable("M", optional=True),
            module_name=variable("M"),
            kind=literal("code"),
            identity=variable("I"),
        )

        assert set(selection.binding_sources()) == {
            (BindingName("M"), PropertyName("module")),
            (BindingName("M"), PropertyName("module_name")),
            (BindingName("I"), None),
        }

    def test_binding_sources__catalog_wide_binding_has_no_scoped_property_name(self) -> None:
        selection = select(None, module=variable("M"))

        assert list(selection.binding_sources()) == [(BindingName("M"), None)]

    @pytest.mark.parametrize("fileset", ["source", None])
    def test_is_fixed_operand__excludes_even_literal_constraints(self, fileset: str | None) -> None:
        assert not select(fileset, kind=literal("code")).is_fixed_operand()

    def test_comparison_key__ignores_constraint_order(self) -> None:
        first = select("source", kind=literal("code", MISSING), module=literal("library"))
        second = select("source", module=literal("library"), kind=literal(MISSING, "code"))

        assert first.comparison_key() == second.comparison_key()

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            (literal("left:middle", "right"), literal("left", "middle:right")),
            (literal(MISSING, "code"), literal("MISSING", "code")),
            (literal(MISSING, "code"), literal("code")),
        ],
        ids=["separator_in_literal", "missing_and_literal_text", "missing_choice"],
    )
    def test_comparison_key__distinguishes_literal_choices(
        self, first: LiteralConstraint, second: LiteralConstraint
    ) -> None:
        assert select("source", kind=first).comparison_key() != select("source", kind=second).comparison_key()

    @pytest.mark.parametrize("fileset", ["source", None])
    def test_comparison_key__ignores_identity_optionality(self, fileset: str | None) -> None:
        required = select(fileset, identity=variable("P"))
        optional = select(fileset, identity=variable("P", optional=True))

        assert required.comparison_key() == optional.comparison_key()

    @pytest.mark.parametrize(
        ("selector", "other"),
        [
            (select("source", module=variable("M")), select(None, module=variable("M"))),
            (select("source", module=variable("M")), select("source", module=variable("M", optional=True))),
            (select("source", identity=variable("P")), select(None, identity=variable("P"))),
            (select("source", identity=variable("P")), select("other", identity=variable("P"))),
            (select("source", identity=variable("P")), select("source", identity=variable("Q"))),
        ],
        ids=["scope", "binding_form", "identity_scope", "identity_fileset", "identity_variable"],
    )
    def test_comparison_key__retains_scope_and_bindings(
        self, selector: PropertySelection, other: PropertySelection
    ) -> None:
        assert selector.comparison_key() != other.comparison_key()

    @pytest.mark.parametrize(
        ("fileset", "expected"), [(None, frozenset()), ("unknown", frozenset({FilesetName("unknown")}))]
    )
    def test_referenced_filesets__named_scope_only(
        self, fileset: str | None, expected: frozenset[FilesetName]
    ) -> None:
        assert select(fileset, kind=literal("code")).referenced_filesets() == expected

    def test_validate_in_context__allows_scoped_identity_and_path_constraint_in_fileset(self) -> None:
        context = make_selection_validation_context(filesets=("source",), properties=("target",), in_fileset=True)
        selection = select("source", identity=variable("P"), target=literal("@/test.py"))

        assert selection.validate_in_context(context).is_ok()

    @pytest.mark.parametrize("fileset", [None, "source"])
    def test_validate_in_context__allows_scoped_and_catalog_wide_rule_selections(self, fileset: str | None) -> None:
        context = make_selection_validation_context(filesets=("source",), properties=("kind",))

        assert select(fileset, kind=literal("code")).validate_in_context(context).is_ok()

    def test_validate_in_context__requires_named_scope_in_fileset(self) -> None:
        context = make_selection_validation_context(properties=("kind",), in_fileset=True)

        assert select(None, kind=literal("code")).validate_in_context(context).unwrap_err() == [
            errors.InvalidSelection(reason="property selections in filesets must name a fileset")
        ]

    def test_validate_in_context__reports_unknown_scope_before_property(self) -> None:
        context = make_selection_validation_context(filesets=("source",))
        selection = select("absent", unknown=variable("M", optional=True))

        assert selection.validate_in_context(context).unwrap_err() == [
            errors.UnknownFileset(fileset=FilesetName("absent")),
        ]

    def test_validate_in_context__reports_unknown_property_before_invalid_literal(self) -> None:
        context = make_selection_validation_context(filesets=("source",))
        selection = select("source", unknown=literal("@/test.py"))

        assert selection.validate_in_context(context).unwrap_err() == [
            errors.UnknownProperty(property_name=PropertyName("unknown")),
        ]

    def test_validate_in_context__rejects_literal_file_identity_in_rule_constraint(self) -> None:
        context = make_selection_validation_context(properties=("target",))
        selection = select(None, target=literal("other", "@/test.py"))

        assert selection.validate_in_context(context).unwrap_err() == [
            errors.InvalidSelection(reason="literal file identities are not allowed in rule property constraints")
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

    @pytest.mark.parametrize("name", ["", "2_kind", "mod ule"])
    def test_model_validate__invalid_property_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            PropertySelection.model_validate({"properties": {name: {"values": ["value"]}}})

    @pytest.mark.parametrize("name", ["", "@/src"])
    def test_model_validate__invalid_scope_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            PropertySelection.model_validate({"fileset": name, "properties": {"kind": {"values": ["value"]}}})
