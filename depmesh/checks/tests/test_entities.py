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


class TestCheckDefinition:
    def test_model_validate__allows_omitted_description(self) -> None:
        assert CheckDefinition.model_validate({"relation": "governs"}).description is None

    @pytest.mark.parametrize("definition", [{}, {"relation": ""}, {"relation": "2_links"}, {"relation": ["governs"]}])
    def test_model_validate__requires_one_relation_id(self, definition: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckDefinition.model_validate(definition)

    def test_model_validate__rejects_unknown_fields(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckDefinition.model_validate({"relation": "governs", "unknown": True})
