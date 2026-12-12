from __future__ import annotations

import pytest
import typer

from depmesh.cli.entities import _parse_artifact, _parse_relation_id
from depmesh.domain.entities import ArtifactId, RelationId


class TestParseArtifact:
    def test_success(self) -> None:
        assert _parse_artifact("./src/a.py") == ArtifactId("./src/a.py")


class TestParseRelationId:
    @pytest.mark.parametrize("value", ["tested_by", " \ttested_by\n "])
    def test_returns_normalized_relation_id(self, value: str) -> None:
        assert _parse_relation_id(value) == RelationId("tested_by")

    def test_reports_validation_message_for_malformed_id(self) -> None:
        with pytest.raises(typer.BadParameter) as failure:
            _parse_relation_id("invalid-id")

        assert failure.value.message == "String should match pattern '^[a-z0-9_]+$'"
