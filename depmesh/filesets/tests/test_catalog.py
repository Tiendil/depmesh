from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.paths import FileGlobPattern, ProjectPathId

from depmesh.filesets import (
    DifferenceSelection,
    ExactPathSelection,
    FilesetCatalog,
    FilesetDefinition,
    FilesetSelection,
    GlobSelection,
    IntersectionSelection,
    PropertySelection,
    PropertyTemplate,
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


class TestFilesetDefinition:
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
