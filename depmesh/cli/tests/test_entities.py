from __future__ import annotations

import pytest
import typer

from depmesh.checks.entities import CheckName, ModeName
from depmesh.cli.entities import _parse_artifact, _parse_identifier
from depmesh.domain import Identifier
from depmesh.domain.entities import ArtifactId, RelationId


class TestParseArtifact:
    def test_success(self) -> None:
        assert _parse_artifact("./src/a.py") == ArtifactId("./src/a.py")


@pytest.mark.parametrize("kind", [RelationId, CheckName, ModeName])
class TestParseIdentifier:
    def test_returns_the_requested_identifier(self, kind: type[Identifier]) -> None:
        value = _parse_identifier(kind, "Tests.By-2")

        assert isinstance(value, kind)
        assert value == "Tests.By-2"

    @pytest.mark.parametrize("value", ["2_tests", " \ttested_by\n "])
    def test_reports_validation_message_for_malformed_id(self, kind: type[Identifier], value: str) -> None:
        with pytest.raises(typer.BadParameter) as failure:
            _parse_identifier(kind, value)

        assert f"Invalid {kind.label} {value!r}" in failure.value.message
        assert "Start with an ASCII letter or underscore" in failure.value.message
