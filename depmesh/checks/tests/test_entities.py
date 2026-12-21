from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.core.entities import BaseEntity

from depmesh.checks.entities import CheckDefinition, CheckName


class TestCheckName:
    class Model(BaseEntity):
        value: CheckName

    @pytest.mark.parametrize("value", ["_", "Audit.Check-2", "check_2"])
    def test_model_validate__accepts_relation_id_characters(self, value: str) -> None:
        assert self.Model.model_validate({"value": value}).value == value

    @pytest.mark.parametrize("value", ["", "2", "-a", ".a", "ñ", " a", "a ", 2, b"a"])
    def test_model_validate__rejects_invalid_names(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": value})


class TestCheckDescription:
    @pytest.mark.parametrize("description", ["  Check changed lines.  ", " \n "])
    def test_model_validate__preserves_nonempty_text(self, description: str) -> None:
        check = CheckDefinition.model_validate({"relation": "governs", "description": description})

        assert check.description == description

    @pytest.mark.parametrize("description", ["", 42, b"description"])
    def test_model_validate__requires_nonempty_text(self, description: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckDefinition.model_validate({"relation": "governs", "description": description})


class TestCheckStatus:
    def test_model_validate__preserves_case_and_whitespace(self) -> None:
        check = CheckDefinition.model_validate(
            {"relation": "governs", "statuses": ["pending", "Pending", " pending ", " "]}
        )

        assert check.statuses == ("pending", "Pending", " pending ", " ")

    @pytest.mark.parametrize("status", ["", 42, b"passed"])
    def test_model_validate__requires_nonempty_strings(self, status: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({"relation": "governs", "statuses": ["pending", status]})

        (error,) = caught.value.errors()
        assert error["loc"] == ("statuses", 1)


class TestCheckDefinition:
    def test_model_validate__allows_omitted_description(self) -> None:
        assert CheckDefinition.model_validate({"relation": "governs"}).description is None

    def test_model_validate__uses_default_status_order(self) -> None:
        check = CheckDefinition.model_validate({"relation": "governs"})

        assert check.statuses == ("passed", "failed", "pending")

    @pytest.mark.parametrize("statuses", ["pending", {"pending": "passed"}, {"pending", "passed"}, None])
    def test_validate_status_array__rejects_non_arrays(self, statuses: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({"relation": "governs", "statuses": statuses})

        (error,) = caught.value.errors()
        assert error["loc"] == ("statuses",)
        assert "array of strings" in error["msg"]

    @pytest.mark.parametrize(
        "statuses", [("pending", "done"), ("inconsistent", "pending", "consistent"), ("done", "pending")]
    )
    def test_validate_statuses__replaces_defaults_in_declared_order(self, statuses: tuple[str, ...]) -> None:
        check = CheckDefinition.model_validate({"relation": "governs", "statuses": list(statuses)})

        assert check.statuses == statuses

    @pytest.mark.parametrize(
        "statuses",
        [
            [],
            ["pending"],
            ["passed", "failed"],
            ["Pending", "done"],
            ["pending", "done", "pending"],
            ["done", "pending", "done"],
        ],
    )
    def test_validate_statuses__rejects_invalid_status_lists(self, statuses: list[str]) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckDefinition.model_validate({"relation": "governs", "statuses": statuses})

    @pytest.mark.parametrize("definition", [{}, {"relation": ""}, {"relation": "2_links"}, {"relation": ["governs"]}])
    def test_model_validate__requires_one_relation_id(self, definition: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckDefinition.model_validate(definition)

    def test_model_validate__rejects_unknown_fields(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckDefinition.model_validate({"relation": "governs", "unknown": True})
