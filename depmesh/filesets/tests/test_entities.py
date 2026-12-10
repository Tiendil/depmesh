from __future__ import annotations

import pydantic
import pytest

from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    Bindings,
    BindingText,
    DeclaredPropertyName,
    FilesetName,
    FilesetPartition,
    LiteralConstraint,
    MissingValue,
    PropertyName,
    PropertyValue,
    ResolvedProperties,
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


class TestPropertyValue:
    @pytest.mark.parametrize("value", ["  literal  ", "@/prospective dir/file.py "])
    def test_validate_python__preserves_nonempty_literal_value(self, value: str) -> None:
        assert pydantic.TypeAdapter(PropertyValue).validate_python(value) == value

    @pytest.mark.parametrize("value", ["", "@/src/../file.py"])
    def test_validate_python__invalid_value(self, value: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(PropertyValue).validate_python(value)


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

    def test_model_validate__filenames_trim_outer_whitespace(self) -> None:
        partition = FilesetPartition.model_validate(
            {
                "fileset": "backend",
                "properties": {},
                "filenames": [" @/src/a.py ", "@/src/a.py", "@/src/ nested /b.py "],
            }
        )

        assert partition.filenames == frozenset({"@/src/a.py", "@/src/ nested /b.py"})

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
