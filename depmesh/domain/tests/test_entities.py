from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.core.entities import BaseEntity

from depmesh.domain.entities import (
    Dependency,
    FileDigest,
    FilesetName,
    RelationDescription,
    RelationDirection,
    RelationId,
)


class TestFileDigest:
    class Model(BaseEntity):
        digest: FileDigest

    def test_model_validate__preserves_all_32_bytes(self) -> None:
        digest = b"\x00\xff" * 16

        assert self.Model.model_validate({"digest": digest}).digest == digest

    @pytest.mark.parametrize("digest", [b"", bytes(31), bytes(33), "a" * 32, bytearray(32)])
    def test_model_validate__requires_exactly_32_bytes(self, digest: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"digest": digest})


class TestFilesetName:
    class Model(BaseEntity):
        value: FilesetName

    @pytest.mark.parametrize("name", ["_", "_1", "spec.Readme", "source-2", "A..--", "_-."])
    def test_model_validate__preserves_name(self, name: str) -> None:
        assert self.Model.model_validate({"value": name}).value == name

    @pytest.mark.parametrize(
        "name",
        [
            "",
            " a",
            "a ",
            "a b",
            "a\nb",
            "2_files",
            "-docs",
            ".docs",
            "ñ",
            "aΔ",
            "a٢",
            "a:b",
            "@/README.md",
            42,
            True,
            b"a",
        ],
    )
    def test_model_validate__invalid_name(self, name: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": name})


class TestRelationId:
    class Model(BaseEntity):
        value: RelationId

    @pytest.mark.parametrize("value", ["tested_by", "tested_by_2", "Tests_By2", "_"])
    def test_model_validate__valid_id(self, value: str) -> None:
        assert self.Model.model_validate({"value": value}).value == value

    @pytest.mark.parametrize(
        "value",
        ["", " \n ", " tested_by", "tested_by ", "2_tests", "-id", "a.b", "a-b", "a b", "ñ", 42, True, b"id"],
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


class TestRelationDirection:
    def test_model_validate__rejects_empty_description(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            RelationDirection.model_validate({"id": "tested_by", "description": ""})


class TestDependency:
    def test_model_validate__requires_state(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="state"):
            Dependency.model_validate({"relation": "tested_by", "artifact": "@/tests/test_api.py"})
