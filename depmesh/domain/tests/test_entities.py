from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.core.entities import BaseEntity

from depmesh.domain.entities import Dependency, Relation, RelationDescription, RelationId, RelationPair


class TestRelationId:
    class Model(BaseEntity):
        value: RelationId

    @pytest.mark.parametrize("value", ["tested_by", "tested_by_2", "2_tests", "_"])
    def test_model_validate__valid_id(self, value: str) -> None:
        assert self.Model.model_validate({"value": value}).value == value

    @pytest.mark.parametrize(
        "value",
        ["", " \n ", " tested_by", "tested_by ", "Upper", "dash-id", "a b", "ñ", 42, True, b"id"],
    )
    def test_model_validate__invalid_id(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": value})


class TestRelationDescription:
    class Model(BaseEntity):
        value: RelationDescription

    @pytest.mark.parametrize("value", ["  Tests that verify the artifact.  ", " \n "])
    def test_model_validate__preserves_nonempty_description(self, value: str) -> None:
        assert self.Model.model_validate({"value": value}).value == value

    @pytest.mark.parametrize("value", ["", 42, True, b"description"])
    def test_model_validate__invalid_description(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": value})


class TestRelation:
    def test_model_validate__rejects_empty_description(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            Relation.model_validate({"id": "tested_by", "description": ""})


class TestRelationPair:
    def test_validate_distinct_ids__accepts_lowercase_ascii_ids(self) -> None:
        relation = RelationPair(id=RelationId("tested_by_2"), reverse_id=RelationId("2_tests"))

        assert relation.id == "tested_by_2"
        assert relation.reverse_id == "2_tests"

    def test_validate_distinct_ids__rejects_identical_ids(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="canonical and reverse relation ids must differ"):
            RelationPair(id=RelationId("same"), reverse_id=RelationId("same"))

    @pytest.mark.parametrize("field", ["id", "reverse_id"])
    def test_model_validate__rejects_padded_direction_id(self, field: str) -> None:
        data = {"id": "tested_by", "reverse_id": "tests"}
        data[field] = f" {data[field]} "

        with pytest.raises(pydantic.ValidationError):
            RelationPair.model_validate(data)

    def test_requires_both_direction_ids(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            RelationPair.model_validate({"id": "tested_by"})

    def test_descriptions_are_optional(self) -> None:
        relation = RelationPair(id=RelationId("tested_by"), reverse_id=RelationId("tests"))

        assert relation.description is None
        assert relation.reverse_description is None

    def test_accepts_independent_nonempty_descriptions(self) -> None:
        relation = RelationPair.model_validate(
            {
                "id": "tested_by",
                "reverse_id": "tests",
                "description": " Tests that verify the artifact.",
                "reverse_description": "Artifacts verified by the test. ",
            }
        )

        assert relation.description == " Tests that verify the artifact."
        assert relation.reverse_description == "Artifacts verified by the test. "

    @pytest.mark.parametrize("field", ["description", "reverse_description"])
    def test_model_validate__rejects_empty_description(self, field: str) -> None:
        data = {"id": "tested_by", "reverse_id": "tests"}
        data[field] = ""

        with pytest.raises(pydantic.ValidationError):
            RelationPair.model_validate(data)


class TestDependency:
    def test_model_validate__requires_state(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="state"):
            Dependency.model_validate({"relation": "tested_by", "dependency": "@/tests/test_api.py"})
