from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.core.entities import BaseEntity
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
    class Model(BaseEntity):
        value: FilesetName

    def test_model_validate__preserves_case(self) -> None:
        name = "spec.Readme"

        assert self.Model.model_validate({"value": name}).value == name

    @pytest.mark.parametrize("name", ["", "@/README.md"])
    def test_model_validate__invalid_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": name})


class TestPropertyName:
    class Model(BaseEntity):
        value: PropertyName

    def test_model_validate__identity_is_allowed(self) -> None:
        assert self.Model.model_validate({"value": "identity"}).value == "identity"

    def test_model_validate__invalid_name(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": "Kind"})


class TestDeclaredPropertyName:
    class Model(BaseEntity):
        value: DeclaredPropertyName

    def test_model_validate__valid_name(self) -> None:
        assert self.Model.model_validate({"value": "module_1"}).value == "module_1"

    @pytest.mark.parametrize("name", ["identity", "Kind"])
    def test_model_validate__invalid_or_reserved_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": name})


class TestBindingName:
    class Model(BaseEntity):
        value: BindingName

    def test_model_validate__valid_name(self) -> None:
        assert self.Model.model_validate({"value": "_Module1"}).value == "_Module1"

    def test_model_validate__invalid_name(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": "1Module"})


class TestBindingText:
    class Model(BaseEntity):
        value: BindingText

    @pytest.mark.parametrize("value", ["", "MISSING"])
    def test_model_validate__preserves_literal_text(self, value: str) -> None:
        assert self.Model.model_validate({"value": value}).value == value

    def test_model_validate__rejects_bytes(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": b"text"})


class TestPropertyValue:
    class Model(BaseEntity):
        value: PropertyValue

    @pytest.mark.parametrize("value", ["literal", "@/prospective dir/file.py"])
    def test_model_validate__preserves_nonempty_literal_value(self, value: str) -> None:
        assert self.Model.model_validate({"value": value}).value == value

    @pytest.mark.parametrize("value", ["", "@/src/../file.py"])
    def test_model_validate__invalid_value(self, value: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": value})


class TestResolvedProperties:
    class Model(BaseEntity):
        properties: ResolvedProperties

    def test_model_validate__empty_map(self) -> None:
        assert self.Model.model_validate({"properties": {}}).properties == {}

    def test_model_validate__preserves_nonempty_literal_values(self) -> None:
        properties = {
            "module": "ffun.library",
            "label": "two words",
            "path": "@/src name/file with space",
            "relative": "a/../b",
        }

        assert self.Model.model_validate({"properties": properties}).properties == properties

    @pytest.mark.parametrize("value", ["", None, MISSING])
    def test_model_validate__missing_property_must_be_omitted(self, value: str | MissingValue | None) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"properties": {"module": value}})

    @pytest.mark.parametrize("value", ["@/src//a.py", "@/src/./a.py", "@/src/../a.py", "@/../a.py", "@/src/"])
    def test_model_validate__path_property_requires_canonical_identity(self, value: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"properties": {"path": value}})

    @pytest.mark.parametrize("name", ["identity", "Module"])
    def test_model_validate__invalid_resolved_property_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"properties": {name: "value"}})


class TestLiteralConstraint:
    def test_model_validate__missing_and_nonempty_literal_values(self) -> None:
        constraint = LiteralConstraint.model_validate({"values": [MISSING, "MISSING", "UNBOUND", "$M", "@/src/a.py"]})

        assert constraint.values == frozenset({MISSING, "MISSING", "UNBOUND", "$M", "@/src/a.py"})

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

    @pytest.mark.parametrize("name", ["", "1name", "a-b", "a.b", "in valid", "ñame", "a\nb"])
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
