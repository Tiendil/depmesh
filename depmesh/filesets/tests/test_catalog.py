from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths import FileGlobPattern, ProjectPathId

from depmesh.filesets import (
    Bindings,
    DifferenceSelection,
    ExactPathSelection,
    FilesetCatalog,
    FilesetDefinition,
    FilesetSelection,
    GlobSelection,
    IntersectionSelection,
    PropertySelection,
    PropertyTemplate,
    SelectionMatches,
    UnionSelection,
)
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    FilesetName,
    LiteralConstraint,
    PropertyName,
    PropertyValue,
    VariableConstraint,
)
from depmesh.filesets.tests.make import (
    define,
    glob,
    make_bindings,
    make_files,
    make_selection_context,
    make_selection_partition,
    make_valid_catalog,
)


class TestFilesetDefinition:
    def test_relevant_binding_names__collects_unique_required_and_optional_references(self) -> None:
        definition = FilesetDefinition(
            selection=GlobSelection(pattern=FileGlobPattern("@/{*A}/{*B}/{*unused}.py")),
            properties={
                PropertyName("first"): PropertyTemplate("{A}{B?}{A?}"),
                PropertyName("second"): PropertyTemplate("{B}"),
                PropertyName("constant"): PropertyTemplate("literal"),
            },
        )

        assert definition.relevant_binding_names() == frozenset({BindingName("A"), BindingName("B")})

    def test_relevant_binding_names__no_referenced_names(self) -> None:
        definition = FilesetDefinition(selection=GlobSelection(pattern=FileGlobPattern("@/{*unused}.py")))

        assert definition.relevant_binding_names() == frozenset()

    @pytest.mark.parametrize(
        ("properties", "expected"),
        [({"package": "{package}"}, make_bindings(package="")), ({}, Bindings())],
    )
    def test_match__projects_property_bindings_without_rendering(
        self, tmp_path: Path, properties: dict[str, str], expected: Bindings
    ) -> None:
        definition = define(glob("@/src/{**package}/{*module}.py"), **properties)
        catalog = make_valid_catalog(subject=definition)
        context = make_selection_context(tmp_path, catalog)

        assert definition.match(context, ProjectPathId("@/src/api.py")).unwrap() == expected
        assert definition.match(context, ProjectPathId("@/other.py")).unwrap() is None

    def test_discover_matches__groups_property_bindings_without_rendering(self, tmp_path: Path) -> None:
        definition = define(glob("@/src/{**package}/{*module}.py"), package="{package}")
        context = make_selection_context(tmp_path, make_valid_catalog(subject=definition))

        assert definition.discover_matches(context).unwrap() == SelectionMatches()

        make_files(tmp_path, "src/api.py", "src/core/one.py", "src/core/two.py", "other.py")

        assert definition.discover_matches(context).unwrap().partitions == (
            make_selection_partition("@/src/api.py", package=""),
            make_selection_partition("@/src/core/one.py", "@/src/core/two.py", package="core"),
        )

    def test_model_validate__empty_property_definitions_by_default(self) -> None:
        selection = ExactPathSelection(path=ProjectPathId("@/future.py"))

        assert FilesetDefinition.model_validate({"selection": selection}).properties == {}

    def test_model_validate__template_text_is_not_trimmed(self) -> None:
        definition = FilesetDefinition.model_validate(
            {"selection": {"path": "@/future.py"}, "properties": {"kind": "  literal  "}}
        )

        assert definition.properties == {PropertyName("kind"): PropertyTemplate("  literal  ")}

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
                                PropertyName("module"): VariableConstraint(name=BindingName("M")),
                            },
                        ),
                    )
                ),
                exclude=GlobSelection(pattern=FileGlobPattern("@/src/tests/**/*.py")),
            ),
            properties={PropertyName("module"): PropertyTemplate("  {M?}  ")},
        )

        assert FilesetDefinition.from_json(definition.to_json()) == definition


class TestFilesetCatalog:
    def test_model_validate__empty_catalog_by_default(self) -> None:
        assert FilesetCatalog.model_validate({}).definitions == {}

    def test_model_validate__names_are_distinct_without_case_or_whitespace_normalization(self) -> None:
        definition = FilesetDefinition(selection=ExactPathSelection(path=ProjectPathId("@/README.md")))
        definitions = {
            FilesetName("spec.Readme"): definition,
            FilesetName("spec.readme"): definition,
            FilesetName(" spec.Readme "): definition,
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
            FilesetCatalog.model_validate({"definitions": {name: {"selection": {"path": "@/README.md"}}}})
