from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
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
    def test_init__single_file_with_empty_property_map(self) -> None:
        partition = FilesetPartition(
            fileset=FilesetName("readme"), properties={}, filenames=frozenset({ProjectPathId("@/README.md")})
        )

        assert partition.properties == {}
        assert partition.filenames == frozenset({"@/README.md"})

    def test_init__property_values_preserve_whitespace(self) -> None:
        partition = FilesetPartition(
            fileset=FilesetName("backend"),
            properties={DeclaredPropertyName("kind"): PropertyValue("  code  ")},
            filenames=frozenset({ProjectPathId("@/src/a.py"), ProjectPathId("@/src/b.py")}),
        )

        assert partition.properties == {"kind": "  code  "}

    def test_init__empty_partition_is_invalid(self) -> None:
        with pytest.raises(errors.EmptyFilesetPartition) as failure:
            FilesetPartition(fileset=FilesetName("readme"), properties={}, filenames=frozenset())

        assert failure.value.details == {"fileset": "readme"}

    def test_init__takes_snapshot_of_property_map(self) -> None:
        properties = {DeclaredPropertyName("kind"): PropertyValue("original")}
        partition = FilesetPartition(FilesetName("source"), properties, frozenset({ProjectPathId("@/a.py")}))
        properties[DeclaredPropertyName("kind")] = PropertyValue("changed")

        assert partition.properties == {"kind": "original"}

    def test_eq__compares_fileset_complete_property_map_and_members_by_value(self) -> None:
        fileset = FilesetName("source")
        properties = {DeclaredPropertyName("kind"): PropertyValue("code")}
        filenames = frozenset({ProjectPathId("@/a.py"), ProjectPathId("@/b.py")})
        partition = FilesetPartition(fileset, properties, filenames)

        assert partition == FilesetPartition(fileset, dict(properties), frozenset(reversed(sorted(filenames))))
        assert partition != FilesetPartition(FilesetName("other"), properties, filenames)
        assert partition != FilesetPartition(fileset, {}, filenames)
        assert partition != FilesetPartition(fileset, properties, frozenset({ProjectPathId("@/a.py")}))

    def test_setattr__fields_are_read_only(self) -> None:
        partition = FilesetPartition(FilesetName("source"), {}, frozenset({ProjectPathId("@/a.py")}))

        with pytest.raises(AttributeError):
            setattr(partition, "fileset", FilesetName("other"))
        with pytest.raises(AttributeError):
            setattr(partition, "properties", {DeclaredPropertyName("kind"): PropertyValue("code")})
        with pytest.raises(AttributeError):
            setattr(partition, "filenames", frozenset({ProjectPathId("@/b.py")}))
