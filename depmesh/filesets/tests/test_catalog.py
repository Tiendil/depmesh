from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import (
    CommandSelection,
    DifferenceSelection,
    ExactPathSelection,
    FilesetCatalog,
    FilesetDefinition,
    FilesetSelection,
    FilesetSource,
    GitSelection,
    IntersectionSelection,
    PropertySelection,
    PropertyTemplate,
    UnionSelection,
)
from depmesh.filesets.entities import (
    IDENTITY_SELECTOR,
    MISSING,
    BindingName,
    FilesetName,
    GitRevision,
    LiteralConstraint,
    PropertyName,
    PropertyValue,
    VariableConstraint,
)
from depmesh.filesets.tests.make import define, exact, glob, literal, make_catalog, select, variable


class TestFilesetDefinition:
    def test_relevant_binding_names__collects_unique_required_and_optional_references(self) -> None:
        definition = FilesetDefinition(
            selection=glob("@/{*A}/{*B}/{*unused}.py"),
            properties={
                PropertyName("first"): PropertyTemplate("{A}{B?}{A?}"),
                PropertyName("second"): PropertyTemplate("{B}"),
                PropertyName("constant"): PropertyTemplate("literal"),
            },
        )

        assert definition.relevant_binding_names() == frozenset({BindingName("A"), BindingName("B")})

    def test_relevant_binding_names__no_referenced_names(self) -> None:
        definition = FilesetDefinition(selection=glob("@/{*unused}.py"), properties={})

        assert definition.relevant_binding_names() == frozenset()

    def test_model_validate__template_text_is_not_trimmed(self) -> None:
        definition = FilesetDefinition.model_validate(
            {"selection": {"path": "@/future.py"}, "properties": {"kind": "  literal  "}}
        )

        assert definition.properties == {PropertyName("kind"): PropertyTemplate("  literal  ")}

    @pytest.mark.parametrize(
        "selection",
        [
            CommandSelection(command=("list-files",)),
            GitSelection.diff(GitRevision("HEAD"), staged=False),
            GitSelection.diff(GitRevision("HEAD"), staged=True),
            GitSelection.untracked(),
            FilesetSelection(fileset=FilesetName("changes")),
        ],
    )
    def test_model_validate__preserves_sources_and_references_after_dump(
        self, selection: FilesetSource | FilesetSelection
    ) -> None:
        definition = FilesetDefinition(selection=selection, properties={})

        assert FilesetDefinition.model_validate(definition.model_dump()) == definition
        assert FilesetDefinition.from_json(definition.to_json()) == definition

    def test_model_validate__rejects_external_sources_inside_expressions(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            FilesetDefinition.model_validate(
                {"selection": {"alternatives": [{"command": ["list-files"]}]}, "properties": {}}
            )

    def test_from_json__preserves_recursive_selection_variants(self) -> None:
        definition = FilesetDefinition(
            selection=DifferenceSelection(
                include=IntersectionSelection(
                    operands=(
                        UnionSelection(
                            alternatives=(
                                ExactPathSelection(path=ProjectPathId("@/src/api.py")),
                                FilesetSelection(fileset=FilesetName("backend")),
                            )
                        ),
                        PropertySelection(
                            fileset=FilesetName("modules"),
                            properties={
                                PropertyName("kind"): LiteralConstraint(
                                    values=frozenset({MISSING, PropertyValue("code")})
                                ),
                                PropertyName("module"): VariableConstraint(name=BindingName("M"), optional=False),
                            },
                        ),
                    )
                ),
                exclude=glob("@/src/tests/**/*.py"),
            ),
            properties={PropertyName("module"): PropertyTemplate("  {M?}  ")},
        )

        assert FilesetDefinition.from_json(definition.to_json()) == definition


class TestFilesetCatalog:
    def test_validation_context__shares_catalog_names_between_fileset_and_rule_contexts(self) -> None:
        catalog = make_catalog(
            code=define(exact("@/api.py"), kind="code"),
            docs=define(exact("@/guide.md"), kind="guide", topic="api"),
        )

        fileset = catalog.validation_context(in_fileset=True)
        rule = catalog.validation_context(in_fileset=False)

        assert fileset.in_fileset
        assert not rule.in_fileset
        assert fileset.fileset_names is rule.fileset_names is catalog.fileset_names
        assert fileset.property_names is rule.property_names is catalog.property_names
        assert catalog.fileset_names == frozenset({FilesetName("code"), FilesetName("docs")})
        assert catalog.property_names == frozenset({IDENTITY_SELECTOR, PropertyName("kind"), PropertyName("topic")})

    @pytest.mark.parametrize("deep", [False, True])
    def test_model_copy__preserves_names_without_changing_definitions(self, deep: bool) -> None:
        catalog = make_catalog(code=define(exact("@/api.py"), kind="code"))
        original = catalog.validation_context(in_fileset=True)

        copied = catalog.model_copy(deep=deep)

        assert copied.validation_context(in_fileset=True) == original

    def test_replace__rebuilds_cached_names_after_changing_definitions(self) -> None:
        catalog = make_catalog(code=define(exact("@/api.py"), kind="code"))
        original = catalog.validation_context(in_fileset=True)

        empty = catalog.replace(definitions={})

        assert empty.fileset_names == frozenset()
        assert empty.property_names == frozenset({IDENTITY_SELECTOR})
        assert catalog.validation_context(in_fileset=True) == original

    @pytest.mark.parametrize(
        ("selection", "expected"),
        [
            (select(None, identity=variable("P")), ("plain", "module", "kind", "both", "empty")),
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
    def test_candidates_for_properties__filters_by_required_properties_and_constant_values(
        self, selection: PropertySelection, expected: tuple[str, ...]
    ) -> None:
        catalog = make_catalog(
            plain=define(exact("@/plain.py")),
            module=define(exact("@/module.py"), module="api"),
            kind=define(exact("@/kind.py"), kind="code"),
            both=define(exact("@/both.py"), module="api", kind="test"),
            empty=define(exact("@/empty.py"), module="", kind=""),
        )

        assert tuple(catalog.candidates_for_properties(selection.properties)) == expected

    def test_model_validate__names_are_case_sensitive(self) -> None:
        definition = FilesetDefinition(selection=ExactPathSelection(path=ProjectPathId("@/README.md")), properties={})
        definitions = {
            FilesetName("spec.Readme"): definition,
            FilesetName("spec.readme"): definition,
        }

        assert FilesetCatalog.model_validate({"definitions": definitions}).definitions == definitions

    def test_model_dump__property_templates_are_plain_strings(self) -> None:
        raw = {
            "definitions": {
                "source": {"selection": {"path": "@/a.py"}, "properties": {"kind": "  literal  "}},
            }
        }
        catalog = FilesetCatalog.model_validate(raw)

        assert catalog.model_dump(mode="json") == raw
        assert FilesetCatalog.from_json(catalog.to_json()) == catalog

    @pytest.mark.parametrize("name", ["", "@/README.md"])
    def test_model_validate__invalid_definition_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            FilesetCatalog.model_validate(
                {"definitions": {name: {"selection": {"path": "@/README.md"}, "properties": {}}}}
            )
