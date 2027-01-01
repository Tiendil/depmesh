from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import Bindings, SelectionMatches, errors
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    DeclaredPropertyName,
    FilesetName,
)
from depmesh.filesets.properties import PropertyDefinitions, PropertyTemplate, group_members, resolve_property_map
from depmesh.filesets.tests.make import make_bindings, make_selection_partition


class TestPropertyTemplate:
    @pytest.mark.parametrize("value", ["", "  {module?}  "])
    def test_model_validate__preserves_literal_template(self, value: str) -> None:
        template = PropertyTemplate.model_validate(value)

        assert template.root == value
        assert str(template) == value

    @pytest.mark.parametrize("value", [b"template", 1, None])
    def test_model_validate__rejects_nonstring_values(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            PropertyTemplate.model_validate(value)

    def test_model_dump__plain_string_representation(self) -> None:
        template = PropertyTemplate("  {M?}  ")

        assert template.model_dump(mode="json") == "  {M?}  "
        assert PropertyTemplate.model_validate_json(template.model_dump_json()) == template

    def test_setattr__root_is_immutable(self) -> None:
        template = PropertyTemplate("literal")

        with pytest.raises(pydantic.ValidationError):
            setattr(template, "root", "changed")

    def test_references__constant_has_no_references(self) -> None:
        assert PropertyTemplate("  literal  ").references() == ()

    def test_references__preserves_required_and_optional_occurrences(self) -> None:
        assert PropertyTemplate("{_name1?}-{Name2}-{_name1}").references() == (
            (BindingName("_name1"), True),
            (BindingName("Name2"), False),
            (BindingName("_name1"), False),
        )

    @pytest.mark.parametrize(("template", "optional"), [("{_M1}", False), ("{_M1?}", True)])
    def test_direct_reference__returns_binding_and_form(self, template: str, optional: bool) -> None:
        assert PropertyTemplate(template).direct_reference() == (BindingName("_M1"), optional)

    @pytest.mark.parametrize("template", ["", "literal", " {_M1}", "{_M1?}\n", "Module {_M1}", "{_M1}{_M1}"])
    def test_direct_reference__requires_the_reference_to_fill_the_template(self, template: str) -> None:
        assert PropertyTemplate(template).direct_reference() is None

    def test_render__required_failures_are_sorted_and_unique_before_optional_omission(self) -> None:
        template = PropertyTemplate("  {optional?}{B}{C}{A}{B?}{B}  ")
        bindings = make_bindings(A=MISSING, B="")

        result = template.render(bindings)

        assert result.unwrap_err() == [
            errors.RequiredPropertyBinding(
                binding=BindingName(name),
                template=str(template),
            )
            for name in ("A", "B", "C")
        ]

    @pytest.mark.parametrize(
        ("bindings", "expected"),
        [
            (make_bindings(space=" ", literal="MISSING", optional=MISSING), None),
            (make_bindings(space=" ", literal="MISSING", optional=""), " MISSING"),
        ],
    )
    def test_render__whitespace_and_literal_spellings_are_nonempty(
        self, bindings: Bindings, expected: str | None
    ) -> None:
        template = PropertyTemplate("{space}{literal}{optional?}")

        result = template.render(bindings)

        assert result.unwrap() == expected

    @pytest.mark.parametrize("value", ["", "  literal  "])
    def test_render__constant_text(self, value: str) -> None:
        result = PropertyTemplate(value).render(Bindings({}))

        assert result.unwrap() == value

    @pytest.mark.parametrize("bindings", [make_bindings(R="value"), make_bindings(R="value", M=MISSING)])
    def test_render__omits_property_for_missing_or_unbound_optional_reference(self, bindings: Bindings) -> None:
        result = PropertyTemplate("{R}before{M?}after").render(bindings)

        assert result.unwrap() is None

    @pytest.mark.parametrize(("template", "expected"), [("{E?}", ""), ("before{E?}after", "beforeafter")])
    def test_render__substitutes_empty_binding(self, template: str, expected: str) -> None:
        result = PropertyTemplate(template).render(make_bindings(E=""))

        assert result.unwrap() == expected

    def test_render__substituted_text_is_literal_and_not_interpreted_again(self) -> None:
        template = PropertyTemplate("{M}-{M?}")
        value = "  {other?}$[*]  "

        result = template.render(make_bindings(M=value))

        assert result.unwrap() == value + "-" + value


class TestPropertyDefinitions:
    class Model(BaseEntity):
        definitions: PropertyDefinitions

    def test_model_validate__empty_and_literal_templates(self) -> None:
        definitions = {"kind": "", "module_1": "  ffun.{module?}  ", "File_path2": "@/src/{name}.py"}

        model = self.Model.model_validate({"definitions": definitions})

        expected = {DeclaredPropertyName(name): PropertyTemplate(value) for name, value in definitions.items()}
        assert model.definitions == expected
        assert model.model_dump(mode="json") == {"definitions": definitions}

    @pytest.mark.parametrize("name", ["", "2_kind", "-kind", ".kind", "kind name", "módulo", "kind\nname", "identity"])
    def test_model_validate__invalid_declared_property_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"definitions": {name: "value"}})

    def test_model_validate__does_not_coerce_bytes_to_template(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"definitions": {"kind": b"text"}})


class TestResolvePropertyMap:
    def test_normalizes_rendered_paths_without_a_project(self) -> None:
        definitions = {DeclaredPropertyName("source"): PropertyTemplate("@/src/{directory}/../{module}.py")}

        assert resolve_property_map(definitions, make_bindings(directory="nested", module="api")).unwrap() == {
            "source": "@/src/api.py"
        }

    def test_checks_all_required_names_before_optional_omission(self) -> None:
        template = PropertyTemplate("  {optional?}{B}{C}{A}{B?}  ")
        definitions = {DeclaredPropertyName("value"): template}
        bindings = make_bindings(A=MISSING, B="")

        result = resolve_property_map(definitions, bindings)

        assert result.unwrap_err() == [
            errors.RequiredPropertyBinding(
                scope=("property `value`",),
                binding=BindingName(name),
                template=str(template),
            )
            for name in ("A", "B", "C")
        ]

    def test_renders_literal_values_and_omits_missing_properties(self) -> None:
        definitions = {
            DeclaredPropertyName("missing"): PropertyTemplate("prefix{M?}"),
            DeclaredPropertyName("unbound"): PropertyTemplate("prefix{U?}"),
            DeclaredPropertyName("empty"): PropertyTemplate("{E?}"),
            DeclaredPropertyName("joined"): PropertyTemplate("before{E?}after"),
            DeclaredPropertyName("literal"): PropertyTemplate("{L}"),
        }
        bindings = make_bindings(M=MISSING, E="", L="{E?}$")

        result = resolve_property_map(definitions, bindings)

        assert result.unwrap() == {"joined": "beforeafter", "literal": "{E?}$"}


class TestGroupMembers:
    def test_empty_matches_produce_no_partitions(self) -> None:
        definitions = {DeclaredPropertyName("topic"): PropertyTemplate("{topic}")}

        assert group_members(FilesetName("docs"), definitions, SelectionMatches(())).unwrap() == ()

    def test_groups_missing_and_unbound_optional_values_under_the_same_property_map(self) -> None:
        fileset = FilesetName("docs")
        definitions = {DeclaredPropertyName("topic"): PropertyTemplate("{topic?}")}
        matches = SelectionMatches(
            (
                make_selection_partition("@/a", topic="guide"),
                make_selection_partition("@/b", topic=MISSING),
                make_selection_partition("@/c"),
            )
        )

        empty, guide = group_members(fileset, definitions, matches).unwrap()

        assert empty.fileset == guide.fileset == fileset
        assert empty.properties == {}
        assert empty.files == frozenset({ProjectPathId("@/b"), ProjectPathId("@/c")})
        assert guide.properties == {"topic": "guide"}
        assert guide.files == frozenset({ProjectPathId("@/a")})

    def test_reports_failed_group_after_successful_group(self) -> None:
        definitions = {DeclaredPropertyName("topic"): PropertyTemplate("{topic}")}
        matches = SelectionMatches(
            (make_selection_partition("@/a", topic="guide"), make_selection_partition("@/b", topic=MISSING))
        )

        result = group_members(FilesetName("docs"), definitions, matches)

        assert result.unwrap_err() == [
            errors.RequiredPropertyBinding(
                scope=("fileset `docs`", "file `@/b`", "property `topic`"),
                binding=BindingName("topic"),
                template="{topic}",
            )
        ]
