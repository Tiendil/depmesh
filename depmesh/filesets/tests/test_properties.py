from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId, ProjectRootPath

from depmesh.filesets import Bindings, errors
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    DeclaredPropertyName,
    FilesetName,
)
from depmesh.filesets.properties import PropertyDefinitions, PropertyTemplate, resolve_property_map
from depmesh.filesets.tests.make import make_bindings


class TestPropertyTemplate:
    identity = ProjectPathId("@/a.py")
    fileset = FilesetName("subject")
    property_name = DeclaredPropertyName("value")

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

    def test_render__required_failures_are_sorted_and_unique_before_optional_omission(self) -> None:
        template = PropertyTemplate("  {optional?}{B}{C}{A}{B?}{B}  ")
        bindings = make_bindings(A=MISSING, B="")

        result = template.render(
            bindings, identity=self.identity, fileset=self.fileset, property_name=self.property_name
        )

        assert result.unwrap_err() == [
            errors.RequiredPropertyBinding(
                identity=self.identity,
                fileset=self.fileset,
                property_name=self.property_name,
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

        result = template.render(
            bindings, identity=self.identity, fileset=self.fileset, property_name=self.property_name
        )

        assert result.unwrap() == expected

    @pytest.mark.parametrize("value", ["", "  literal  "])
    def test_render__constant_text(self, value: str) -> None:
        result = PropertyTemplate(value).render(
            Bindings(), identity=self.identity, fileset=self.fileset, property_name=self.property_name
        )

        assert result.unwrap() == value

    @pytest.mark.parametrize("bindings", [make_bindings(R="value"), make_bindings(R="value", M=MISSING)])
    def test_render__omits_property_for_missing_or_unbound_optional_reference(self, bindings: Bindings) -> None:
        result = PropertyTemplate("{R}before{M?}after").render(
            bindings, identity=self.identity, fileset=self.fileset, property_name=self.property_name
        )

        assert result.unwrap() is None

    @pytest.mark.parametrize(("template", "expected"), [("{E?}", ""), ("before{E?}after", "beforeafter")])
    def test_render__substitutes_empty_binding(self, template: str, expected: str) -> None:
        result = PropertyTemplate(template).render(
            make_bindings(E=""), identity=self.identity, fileset=self.fileset, property_name=self.property_name
        )

        assert result.unwrap() == expected

    def test_render__substituted_text_is_literal_and_not_interpreted_again(self) -> None:
        template = PropertyTemplate("{M}-{M?}")
        value = "  {other?}$[*]  "

        result = template.render(
            make_bindings(M=value), identity=self.identity, fileset=self.fileset, property_name=self.property_name
        )

        assert result.unwrap() == value + "-" + value


class TestPropertyDefinitions:
    def test_validate_python__empty_and_literal_templates(self) -> None:
        definitions = {"kind": "", "module_1": "  ffun.{module?}  ", "2": "@/src/{name}.py"}
        adapter: pydantic.TypeAdapter[PropertyDefinitions] = pydantic.TypeAdapter(PropertyDefinitions)

        parsed = adapter.validate_python(definitions)

        assert parsed == {DeclaredPropertyName(name): PropertyTemplate(value) for name, value in definitions.items()}
        assert adapter.dump_python(parsed, mode="json") == definitions

    @pytest.mark.parametrize("name", ["", "Kind", "kind-name", "kind.name", " kind", "módulo", "kind\n", "identity"])
    def test_validate_python__invalid_declared_property_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(PropertyDefinitions).validate_python({name: "value"})

    def test_validate_python__does_not_coerce_bytes_to_template(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(PropertyDefinitions).validate_python({"kind": b"text"})


class TestResolvePropertyMap:
    def test_checks_all_required_names_before_optional_omission(self, tmp_path: Path) -> None:
        template = PropertyTemplate("  {optional?}{B}{C}{A}{B?}  ")
        definitions = {DeclaredPropertyName("value"): template}
        bindings = make_bindings(A=MISSING, B="")
        identity = ProjectPathId("@/a.py")
        fileset = FilesetName("subject")

        result = resolve_property_map(ProjectRootPath(tmp_path), identity, fileset, definitions, bindings)

        assert result.unwrap_err() == [
            errors.RequiredPropertyBinding(
                identity=identity,
                fileset=fileset,
                property_name=DeclaredPropertyName("value"),
                binding=BindingName(name),
                template=str(template),
            )
            for name in ("A", "B", "C")
        ]

    def test_renders_literal_values_and_omits_missing_properties(self, tmp_path: Path) -> None:
        definitions = {
            DeclaredPropertyName("missing"): PropertyTemplate("prefix{M?}"),
            DeclaredPropertyName("unbound"): PropertyTemplate("prefix{U?}"),
            DeclaredPropertyName("empty"): PropertyTemplate("{E?}"),
            DeclaredPropertyName("joined"): PropertyTemplate("before{E?}after"),
            DeclaredPropertyName("literal"): PropertyTemplate("{L}"),
        }
        bindings = make_bindings(M=MISSING, E="", L="{E?}$")

        result = resolve_property_map(
            ProjectRootPath(tmp_path), ProjectPathId("@/a.py"), FilesetName("subject"), definitions, bindings
        )

        assert result.unwrap() == {"joined": "beforeafter", "literal": "{E?}$"}
