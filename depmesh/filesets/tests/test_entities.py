from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.entities import (
    MISSING,
    BindingMap,
    BindingName,
    BindingText,
    DeclaredPropertyName,
    FilesetName,
    FilesetPartition,
    LiteralConstraint,
    MissingValue,
    OperandStep,
    PropertyName,
    PropertyValue,
    ResolvedProperties,
    SelectionLocation,
    SelectionOwner,
    SelectorStep,
    VariableConstraint,
    fileset_owner,
)
from depmesh.filesets.properties import PropertyTemplate
from depmesh.filesets.tests.make import literal, variable


class TestOperandStep:
    def test_format_diagnostic__includes_field_and_index(self) -> None:
        assert OperandStep("union", 1).format_diagnostic() == "union[1]"


class TestSelectorStep:
    def test_format_diagnostic__quotes_selector_text(self) -> None:
        assert SelectorStep("glob", "@/src/*.py").format_diagnostic() == "glob `@/src/*.py`"


class TestFilesetOwner:
    def test_preserves_fileset_name(self) -> None:
        assert fileset_owner(FilesetName("spec.Readme")) == "fileset `spec.Readme`"


class TestSelectionLocation:
    def test_add__returns_extended_copy(self) -> None:
        owner = fileset_owner(FilesetName("source"))
        parent_step = OperandStep("union", 0)
        child_step = SelectorStep("exact path", "@/a.py")
        location = SelectionLocation(owner, (parent_step,))

        extended = location.add(child_step)

        assert location == SelectionLocation(owner, (parent_step,))
        assert extended == SelectionLocation(owner, (parent_step, child_step))

    def test_format_diagnostic__fileset_only(self) -> None:
        location = SelectionLocation(fileset_owner(FilesetName("source")), steps=())

        assert location.format_diagnostic() == "fileset `source`"

    def test_format_diagnostic__preserves_external_label_with_nested_operand(self) -> None:
        location = SelectionLocation(SelectionOwner("external > target"), (OperandStep("difference", 1),))

        assert location.format_diagnostic() == "external > target > difference[1]"

    def test_format_diagnostic__renders_steps_in_order(self) -> None:
        location = SelectionLocation(
            fileset_owner(FilesetName("docs")),
            (OperandStep("union", 1), SelectorStep("glob", "@/src/*.py")),
        )

        assert location.format_diagnostic() == "fileset `docs` > union[1] > glob `@/src/*.py`"


class TestPropertyName:
    class Model(BaseEntity):
        value: PropertyName

    def test_model_validate__identity_is_allowed(self) -> None:
        name = self.Model.model_validate({"value": "identity"}).value

        assert isinstance(name, PropertyName)
        assert name == "identity"

    def test_model_validate__invalid_name(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": "2_kind"})


class TestDeclaredPropertyName:
    class Model(BaseEntity):
        value: DeclaredPropertyName

    @pytest.mark.parametrize("name", ["module_1", "Identity", "Doc_file_kind"])
    def test_model_validate__valid_name(self, name: str) -> None:
        assert self.Model.model_validate({"value": name}).value == name

    @pytest.mark.parametrize("name", ["identity", "2_kind", "doc.kind", "doc-kind"])
    def test_model_validate__invalid_or_reserved_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": name})

    def test_model_validate__rejects_reserved_property_even_when_already_typed(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="reserved"):
            self.Model.model_validate({"value": PropertyName("identity")})


class TestBindingName:
    class Model(BaseEntity):
        value: BindingName

    def test_model_validate__valid_name(self) -> None:
        assert self.Model.model_validate({"value": "_Module1"}).value == "_Module1"

    @pytest.mark.parametrize("name", ["1Module", "Doc.kind", "Doc-kind"])
    def test_model_validate__invalid_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": name})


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

    @pytest.mark.parametrize("name", ["identity", "2_module"])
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

    def test_binding_name__literal_does_not_bind_a_variable(self) -> None:
        assert literal("$M").binding_name is None

    @pytest.mark.parametrize(
        ("constraint", "expected"),
        [(literal(MISSING, "code", "@/a.py"), True), (literal(MISSING, "prefix@/a.py"), False)],
    )
    def test_has_path_literal__checks_each_choice(self, constraint: LiteralConstraint, expected: bool) -> None:
        assert constraint.has_path_literal() == expected

    @pytest.mark.parametrize(
        ("constraint", "template", "expected"),
        [
            (literal("code"), None, False),
            (literal("code", MISSING), None, True),
            (literal("code"), PropertyTemplate(""), False),
            (literal(MISSING), PropertyTemplate(""), True),
            (literal("code"), PropertyTemplate("code"), True),
            (literal("code", MISSING), PropertyTemplate("test"), False),
            (literal("code"), PropertyTemplate("{kind}"), True),
        ],
    )
    def test_may_match_template__filters_only_known_values(
        self, constraint: LiteralConstraint, template: PropertyTemplate | None, expected: bool
    ) -> None:
        assert constraint.may_match_template(template) == expected

    @pytest.mark.parametrize(
        ("value", "expected"),
        [(PropertyValue("code"), {}), (PropertyValue("MISSING"), None), (MISSING, {})],
    )
    def test_match__accepted_choices_supply_no_bindings(
        self, value: PropertyValue | MissingValue, expected: BindingMap | None
    ) -> None:
        assert literal("code", MISSING).match(value) == expected

    def test_match__literal_missing_text_does_not_accept_missing_value(self) -> None:
        assert literal("MISSING").match(MISSING) is None

    def test_comparison_parts__sorts_choices_and_distinguishes_missing_from_text(self) -> None:
        constraint = literal("test", MISSING, "code", "MISSING")

        assert constraint.comparison_parts(PropertyName("kind")) == ("kind", "literal", "", "MISSING", "code", "test")


class TestVariableConstraint:
    @pytest.mark.parametrize("name", ["", "1name", "a-b", "a.b", "in valid", "ñame", "a\nb"])
    def test_model_validate__invalid_binding_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            VariableConstraint.model_validate({"name": name, "optional": False})

    @pytest.mark.parametrize("optional", [False, True])
    def test_binding_name__reports_variable_name(self, optional: bool) -> None:
        assert variable("M", optional=optional).binding_name == BindingName("M")

    def test_has_path_literal__variables_have_no_literals(self) -> None:
        assert not variable("M").has_path_literal()

    @pytest.mark.parametrize(
        ("optional", "template", "expected"),
        [
            (False, None, False),
            (True, None, True),
            (False, PropertyTemplate(""), True),
            (False, PropertyTemplate("{kind}"), True),
        ],
    )
    def test_may_match_template__required_variable_needs_a_declaration(
        self, optional: bool, template: PropertyTemplate | None, expected: bool
    ) -> None:
        assert variable("M", optional=optional).may_match_template(template) == expected

    @pytest.mark.parametrize(
        ("optional", "value", "expected"),
        [
            (False, PropertyValue("  code  "), {BindingName("M"): BindingText("  code  ")}),
            (True, PropertyValue("MISSING"), {BindingName("M"): BindingText("MISSING")}),
            (False, MISSING, None),
            (True, MISSING, {BindingName("M"): MISSING}),
        ],
    )
    def test_match__binds_present_values_and_only_optional_missing_values(
        self, optional: bool, value: PropertyValue | MissingValue, expected: BindingMap | None
    ) -> None:
        assert variable("M", optional=optional).match(value) == expected

    @pytest.mark.parametrize(
        ("name", "optional", "accepts_missing"),
        [
            ("kind", False, "False"),
            ("kind", True, "True"),
            ("identity", False, "False"),
            ("identity", True, "False"),
        ],
    )
    def test_comparison_parts__normalizes_optionality_only_for_identity(
        self, name: str, optional: bool, accepts_missing: str
    ) -> None:
        constraint = variable("M", optional=optional)

        assert constraint.comparison_parts(PropertyName(name)) == (name, "variable", "M", accepts_missing)


class TestFilesetPartition:
    def test_init__single_file_with_empty_property_map(self) -> None:
        files = frozenset({ProjectPathId("@/README.md")})
        partition = FilesetPartition(FilesetName("readme"), {}, files=files)

        assert partition.properties == {}
        assert partition.files == files

    def test_init__property_values_preserve_whitespace(self) -> None:
        partition = FilesetPartition(
            fileset=FilesetName("backend"),
            properties={DeclaredPropertyName("kind"): PropertyValue("  code  ")},
            files=frozenset({ProjectPathId("@/src/a.py"), ProjectPathId("@/src/b.py")}),
        )

        assert partition.properties == {"kind": "  code  "}

    def test_init__empty_partition_is_invalid(self) -> None:
        with pytest.raises(errors.EmptyFilesetPartition) as failure:
            FilesetPartition(FilesetName("readme"), {}, files=frozenset())

        assert failure.value.details == {"fileset": "readme"}

    def test_init__takes_snapshot_of_property_map(self) -> None:
        properties = {DeclaredPropertyName("kind"): PropertyValue("original")}
        partition = FilesetPartition(
            FilesetName("source"),
            properties,
            files=frozenset({ProjectPathId("@/a.py")}),
        )
        properties[DeclaredPropertyName("kind")] = PropertyValue("changed")

        assert partition.properties == {"kind": "original"}

    def test_eq__compares_fileset_complete_property_map_and_members_by_value(self) -> None:
        fileset = FilesetName("source")
        properties = {DeclaredPropertyName("kind"): PropertyValue("code")}
        first, second = ProjectPathId("@/a.py"), ProjectPathId("@/b.py")
        files = frozenset({first, second})
        partition = FilesetPartition(fileset, properties, files=files)

        assert partition == FilesetPartition(fileset, dict(properties), files=frozenset({second, first}))
        assert partition != FilesetPartition(FilesetName("other"), properties, files=files)
        assert partition != FilesetPartition(fileset, {}, files=files)
        assert partition != FilesetPartition(fileset, properties, files=frozenset({first}))

    def test_setattr__fields_are_read_only(self) -> None:
        partition = FilesetPartition(
            FilesetName("source"),
            {},
            files=frozenset({ProjectPathId("@/a.py")}),
        )

        with pytest.raises(AttributeError):
            setattr(partition, "fileset", FilesetName("other"))
        with pytest.raises(AttributeError):
            setattr(partition, "properties", {DeclaredPropertyName("kind"): PropertyValue("code")})
        with pytest.raises(AttributeError):
            setattr(partition, "files", frozenset({ProjectPathId("@/b.py")}))
