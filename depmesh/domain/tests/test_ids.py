from __future__ import annotations

import json

import pydantic
import pytest
from llm_tool_cli.core.entities import BaseEntity

from depmesh.domain import Identifier, errors
from depmesh.domain.entities import RelationId


class TestIdentifier:
    class Model(BaseEntity):
        identifier: Identifier

    @pytest.mark.parametrize("value", ["a", "Z", "_", "_2", "Tests.By-2", "a..", "b-"])
    def test_validate__accepts_valid_identifiers(self, value: str) -> None:
        assert Identifier.validate(value)

    @pytest.mark.parametrize(
        "value", ["", "0", "2_tests", ".a", "-a", "é", "a٣", "a:b", " a", "a ", "a\n", 0, b"a", None]
    )
    def test_validate__rejects_invalid_values(self, value: object) -> None:
        assert not Identifier.validate(value)

    def test_new__preserves_valid_text(self) -> None:
        value = Identifier("Audit.Check-2")

        assert isinstance(value, Identifier)
        assert value == "Audit.Check-2"

    def test_new__raises_internal_error_for_invalid_text(self) -> None:
        with pytest.raises(errors.InvalidIdentifier) as caught:
            Identifier("2_checks")

        assert caught.value.details == {"value": "2_checks"}

    @pytest.mark.parametrize("identifier", [Identifier, RelationId])
    def test_parse__returns_requested_type(self, identifier: type[Identifier]) -> None:
        value = identifier.parse("Tests.By-2").unwrap()

        assert isinstance(value, identifier)
        assert value == "Tests.By-2"

    @pytest.mark.parametrize(("identifier", "label"), [(Identifier, "identifier"), (RelationId, "relation ID")])
    def test_parse__keeps_invalid_input_and_type(self, identifier: type[Identifier], label: str) -> None:
        assert identifier.parse(" bad ").unwrap_err() == [
            errors.InvalidIdentifierFormat(id_type=label, value=" bad "),
        ]

    def test_model_validate__accepts_an_existing_identifier(self) -> None:
        value = Identifier("Audit.Check-2")

        assert self.Model.model_validate({"identifier": value}).identifier == value

    def test_model_validate_json__restores_identifier_from_string(self) -> None:
        model = self.Model.model_validate_json('{"identifier":"Audit.Check-2"}')

        assert isinstance(model.identifier, Identifier)
        assert model.identifier == "Audit.Check-2"
        assert model.model_dump(mode="json") == {"identifier": "Audit.Check-2"}

    @pytest.mark.parametrize("value", ["id ", "2_checks", 1, None])
    def test_model_validate_json__rejects_invalid_input(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate_json(json.dumps({"identifier": value}))
