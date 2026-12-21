from __future__ import annotations

import pytest
import typer

from depmesh.cli.entities import _parse_artifact, _parse_relation_id
from depmesh.domain.entities import ArtifactId, RelationId


class TestParseArtifact:
    def test_success(self) -> None:
        assert _parse_artifact("./src/a.py") == ArtifactId("./src/a.py")


class TestParseRelationId:
    def test_returns_valid_relation_id(self) -> None:
        relation = _parse_relation_id("Tests.By-2")

        assert isinstance(relation, RelationId)
        assert relation == "Tests.By-2"

    @pytest.mark.parametrize("value", ["2_tests", " \ttested_by\n "])
    def test_reports_validation_message_for_malformed_id(self, value: str) -> None:
        with pytest.raises(typer.BadParameter) as failure:
            _parse_relation_id(value)

        assert f"Invalid relation ID {value!r}" in failure.value.message
        assert "Start with an ASCII letter or underscore" in failure.value.message
