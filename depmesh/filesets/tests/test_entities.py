from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.paths import FileGlobPattern, ProjectPathId

from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    Bindings,
    BindingText,
    CanonicalIdentity,
    DeclaredPropertyName,
    DifferenceSelection,
    ExactPathSelection,
    FilesetCatalog,
    FilesetDefinition,
    FilesetName,
    FilesetPartition,
    FilesetSelection,
    GlobSelection,
    IntersectionSelection,
    LiteralConstraint,
    MissingValue,
    PropertyDefinitions,
    PropertyName,
    PropertySelection,
    PropertyTemplate,
    PropertyValue,
    ResolvedProperties,
    UnionSelection,
    VariableConstraint,
)


class TestFilesetName:
    def test_validate_python__preserves_whitespace_and_case(self) -> None:
        name = " spec.Readme "

        assert pydantic.TypeAdapter(FilesetName).validate_python(name) == name

    @pytest.mark.parametrize("name", ["", "@/README.md"])
    def test_validate_python__invalid_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(FilesetName).validate_python(name)


class TestPropertyName:
    def test_validate_python__identity_is_allowed(self) -> None:
        assert pydantic.TypeAdapter(PropertyName).validate_python("identity") == "identity"

    def test_validate_python__invalid_name(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(PropertyName).validate_python("Kind")


class TestDeclaredPropertyName:
    def test_validate_python__valid_name(self) -> None:
        assert pydantic.TypeAdapter(DeclaredPropertyName).validate_python("module_1") == "module_1"

    @pytest.mark.parametrize("name", ["identity", "Kind"])
    def test_validate_python__invalid_or_reserved_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(DeclaredPropertyName).validate_python(name)


class TestBindingName:
    def test_validate_python__valid_name(self) -> None:
        assert pydantic.TypeAdapter(BindingName).validate_python("_Module1") == "_Module1"

    def test_validate_python__invalid_name(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(BindingName).validate_python("1Module")


class TestBindingText:
    @pytest.mark.parametrize("value", ["", "  MISSING  "])
    def test_validate_python__preserves_literal_text(self, value: str) -> None:
        assert pydantic.TypeAdapter(BindingText).validate_python(value) == value

    def test_validate_python__rejects_bytes(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(BindingText).validate_python(b"text")


class TestPropertyTemplate:
    @pytest.mark.parametrize("value", ["", "  {module?}  "])
    def test_validate_python__preserves_literal_template(self, value: str) -> None:
        assert pydantic.TypeAdapter(PropertyTemplate).validate_python(value) == value

    def test_validate_python__rejects_bytes(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(PropertyTemplate).validate_python(b"template")


class TestPropertyValue:
    @pytest.mark.parametrize("value", ["  literal  ", "@/prospective dir/file.py "])
    def test_validate_python__preserves_nonempty_literal_value(self, value: str) -> None:
        assert pydantic.TypeAdapter(PropertyValue).validate_python(value) == value

    @pytest.mark.parametrize("value", ["", "@/src/../file.py"])
    def test_validate_python__invalid_value(self, value: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(PropertyValue).validate_python(value)


class TestCanonicalIdentity:
    def test_validate_python__preserves_canonical_identity(self) -> None:
        path = "@/prospective dir/file.py "

        assert pydantic.TypeAdapter(CanonicalIdentity).validate_python(path) == path

    @pytest.mark.parametrize("path", ["src/file.py", "@/src/../file.py"])
    def test_validate_python__invalid_or_noncanonical_identity(self, path: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(CanonicalIdentity).validate_python(path)


class TestBindings:
    def test_validate_python__missing_empty_and_unbound_are_distinct(self) -> None:
        bindings = pydantic.TypeAdapter(Bindings).validate_python({"M": MISSING, "E": ""})

        assert bindings == {"M": MISSING, "E": ""}
        assert "U" not in bindings

    def test_validate_python__binding_text_is_literal(self) -> None:
        source = {"_Missing0": "MISSING", "Unbound": "UNBOUND", "_": "  x*{other}$name  "}

        assert pydantic.TypeAdapter(Bindings).validate_python(source) == source

    @pytest.mark.parametrize("name", ["", "1name", "a-b", "a.b", " name", "ñame", "a\n"])
    def test_validate_python__invalid_binding_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(Bindings).validate_python({name: "value"})

    def test_validate_python__does_not_coerce_bytes_to_binding_text(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(Bindings).validate_python({"M": b"text"})

    def test_validate_python__none_is_not_a_binding_value(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(Bindings).validate_python({"M": None})

    def test_validate_json__preserves_missing_empty_and_literal_text(self) -> None:
        adapter: pydantic.TypeAdapter[Bindings] = pydantic.TypeAdapter(Bindings)
        bindings = adapter.validate_python({"M": MISSING, "E": "", "text": "MISSING", "other": "UNBOUND"})

        restored = adapter.validate_json(adapter.dump_json(bindings))

        assert restored == bindings
        assert isinstance(restored[BindingName("M")], MissingValue)


class TestPropertyDefinitions:
    def test_validate_python__empty_and_literal_templates(self) -> None:
        definitions = {"kind": "", "module_1": "  ffun.{module?}  ", "2": "@/src/{name}.py"}

        assert pydantic.TypeAdapter(PropertyDefinitions).validate_python(definitions) == definitions

    @pytest.mark.parametrize("name", ["", "Kind", "kind-name", "kind.name", " kind", "módulo", "kind\n", "identity"])
    def test_validate_python__invalid_declared_property_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(PropertyDefinitions).validate_python({name: "value"})

    def test_validate_python__does_not_coerce_bytes_to_template(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(PropertyDefinitions).validate_python({"kind": b"text"})


class TestResolvedProperties:
    def test_validate_python__empty_map(self) -> None:
        assert pydantic.TypeAdapter(ResolvedProperties).validate_python({}) == {}

    def test_validate_python__preserves_nonempty_literal_values(self) -> None:
        properties = {
            "module": "  ffun.library  ",
            "space": " ",
            "path": "@/src name/file with space ",
            "relative": "a/../b",
        }

        assert pydantic.TypeAdapter(ResolvedProperties).validate_python(properties) == properties

    @pytest.mark.parametrize("value", ["", None, MISSING])
    def test_validate_python__missing_property_must_be_omitted(self, value: str | MissingValue | None) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(ResolvedProperties).validate_python({"module": value})

    @pytest.mark.parametrize("value", ["@/src//a.py", "@/src/./a.py", "@/src/../a.py", "@/../a.py", "@/src/"])
    def test_validate_python__path_property_requires_canonical_identity(self, value: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(ResolvedProperties).validate_python({"path": value})

    @pytest.mark.parametrize("name", ["identity", "Module"])
    def test_validate_python__invalid_resolved_property_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(ResolvedProperties).validate_python({name: "value"})


class TestLiteralConstraint:
    def test_model_validate__missing_and_nonempty_literal_values(self) -> None:
        constraint = LiteralConstraint.model_validate(
            {"values": [MISSING, "MISSING", "UNBOUND", "  $M  ", "@/src/a.py"]}
        )

        assert constraint.values == frozenset({MISSING, "MISSING", "UNBOUND", "  $M  ", "@/src/a.py"})

    def test_model_validate__equal_missing_values_form_one_choice(self) -> None:
        constraint = LiteralConstraint.model_validate({"values": [MISSING, MissingValue()]})

        assert constraint.values == frozenset({MISSING})

    def test_model_validate__empty_choices_are_invalid(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            LiteralConstraint.model_validate({"values": []})

    @pytest.mark.parametrize("value", ["", None])
    def test_model_validate__missing_literal_requires_marker(self, value: str | None) -> None:
        with pytest.raises(pydantic.ValidationError):
            LiteralConstraint.model_validate({"values": [value]})

    def test_model_validate__path_literal_requires_canonical_identity(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            LiteralConstraint.model_validate({"values": ["@/src/../a.py"]})

    def test_model_copy__preserves_missing_marker(self) -> None:
        constraint = LiteralConstraint(values=frozenset({MISSING, PropertyValue("MISSING")}))

        copied = constraint.model_copy(deep=True)

        assert copied == constraint
        assert any(isinstance(value, MissingValue) for value in copied.values)

    def test_from_json__preserves_missing_marker(self) -> None:
        constraint = LiteralConstraint(values=frozenset({MISSING, PropertyValue("MISSING")}))

        restored = LiteralConstraint.from_json(constraint.to_json())

        assert restored == constraint
        assert any(isinstance(value, MissingValue) for value in restored.values)


class TestVariableConstraint:
    def test_model_validate__required_binding_by_default(self) -> None:
        constraint = VariableConstraint.model_validate({"name": "_Module0"})

        assert not constraint.optional

    @pytest.mark.parametrize("name", ["", "1name", "a-b", "a.b", " name", "ñame", "a\n"])
    def test_model_validate__invalid_binding_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            VariableConstraint.model_validate({"name": name})


class TestPropertySelection:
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


class TestExactPathSelection:
    def test_model_validate__canonical_path_retains_literal_text(self) -> None:
        path = "@/prospective dir/a{*name}?.py "

        assert ExactPathSelection.model_validate({"path": path}).path == path

    @pytest.mark.parametrize(
        "path", ["src/a.py", "@/src//a.py", "@/src/./a.py", "@/src/../a.py", "@/../a.py", "@/src/"]
    )
    def test_model_validate__invalid_or_noncanonical_path(self, path: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            ExactPathSelection.model_validate({"path": path})


class TestGlobSelection:
    def test_model_validate__preserves_literal_text_in_capture_glob(self) -> None:
        pattern = "@/src dir/{**package}/test_{*module}.py "

        assert GlobSelection.model_validate({"pattern": pattern}).pattern == pattern

    @pytest.mark.parametrize("pattern", ["", "@/src/{*name", "@/src/{*1name}.py", "@/src/{*name}/{**name}.py"])
    def test_model_validate__invalid_glob(self, pattern: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            GlobSelection.model_validate({"pattern": pattern})


class TestFilesetSelection:
    @pytest.mark.parametrize("name", [" spec.documentation.Readme ", " ", "@file"])
    def test_model_validate__preserves_exact_case_sensitive_name(self, name: str) -> None:
        assert FilesetSelection.model_validate({"fileset": name}).fileset == name

    @pytest.mark.parametrize("name", ["", "@/", "@/src"])
    def test_model_validate__invalid_fileset_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            FilesetSelection.model_validate({"fileset": name})


class TestUnionSelection:
    def test_model_validate__empty_union(self) -> None:
        assert UnionSelection.model_validate({"alternatives": []}).alternatives == ()


class TestIntersectionSelection:
    def test_model_validate__empty_intersection_is_invalid(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            IntersectionSelection.model_validate({"operands": []})


class TestDifferenceSelection:
    @pytest.mark.parametrize("definition", [{"include": {"path": "@/a.py"}}, {"exclude": {"path": "@/b.py"}}])
    def test_model_validate__requires_both_operands(self, definition: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError):
            DifferenceSelection.model_validate(definition)

    def test_model_validate__rejects_extra_operand(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            DifferenceSelection.model_validate(
                {"include": {"path": "@/a.py"}, "exclude": {"path": "@/b.py"}, "extra": {"path": "@/c.py"}}
            )


class TestFilesetDefinition:
    def test_model_validate__empty_property_definitions_by_default(self) -> None:
        selection = ExactPathSelection(path=ProjectPathId("@/future.py"))

        assert FilesetDefinition.model_validate({"selection": selection}).properties == {}

    def test_model_validate__template_text_is_not_trimmed(self) -> None:
        definition = FilesetDefinition.model_validate(
            {"selection": {"path": "@/future.py"}, "properties": {"kind": "  literal  "}}
        )

        assert definition.properties == {"kind": "  literal  "}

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

    @pytest.mark.parametrize("name", ["", "@/README.md"])
    def test_model_validate__invalid_definition_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            FilesetCatalog.model_validate({"definitions": {name: {"selection": {"path": "@/README.md"}}}})


class TestFilesetPartition:
    def test_model_validate__single_file_with_empty_property_map(self) -> None:
        partition = FilesetPartition.model_validate(
            {"fileset": "readme", "properties": {}, "filenames": ["@/README.md"]}
        )

        assert partition.properties == {}
        assert partition.filenames == frozenset({"@/README.md"})

    def test_model_validate__property_values_preserve_whitespace(self) -> None:
        partition = FilesetPartition.model_validate(
            {
                "fileset": "backend",
                "properties": {"kind": "  code  "},
                "filenames": ["@/src/a.py", "@/src/b.py"],
            }
        )

        assert partition.properties == {"kind": "  code  "}

    def test_model_validate__empty_partition_is_invalid(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            FilesetPartition.model_validate({"fileset": "readme", "properties": {}, "filenames": []})

    def test_model_validate__filename_requires_canonical_identity(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            FilesetPartition.model_validate(
                {"fileset": "readme", "properties": {}, "filenames": ["@/docs/../README.md"]}
            )

    @pytest.mark.parametrize("value", ["", MISSING])
    def test_model_validate__partition_uses_resolved_properties(self, value: str | MissingValue) -> None:
        with pytest.raises(pydantic.ValidationError):
            FilesetPartition.model_validate(
                {"fileset": "readme", "properties": {"kind": value}, "filenames": ["@/README.md"]}
            )
