from __future__ import annotations

from datetime import timedelta

import pytest
import typer
from llm_tool_cli.core.entities import Identifier

from depmesh.checks.entities import CheckName, ModeName
from depmesh.cli.entities import _parse_artifact, _parse_duration, _parse_identifier, _parse_status
from depmesh.domain.entities import ArtifactId, RelationId


class TestParseArtifact:
    def test_success(self) -> None:
        assert _parse_artifact("./src/a.py") == ArtifactId("./src/a.py")


class TestParseStatus:
    @pytest.mark.parametrize("status", ["pending", "Pending", " needs review ", " "])
    def test_preserves_nonempty_text(self, status: str) -> None:
        assert _parse_status(status) == status

    def test_rejects_empty_text(self) -> None:
        with pytest.raises(typer.BadParameter):
            _parse_status("")


class TestParseDuration:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("1d", timedelta(days=1)),
            ("2w", timedelta(days=14)),
            ("3y", timedelta(days=1095)),
            ("1d12h", timedelta(hours=36)),
            ("1.5h", timedelta(minutes=90)),
            ("1m", timedelta(minutes=1)),
            ("1mm", timedelta(days=30)),
            ("1us", timedelta(microseconds=1)),
        ],
    )
    def test_parses_fixed_durations(self, value: str, expected: timedelta) -> None:
        assert _parse_duration(value) == expected

    @pytest.mark.parametrize("value", ["", "30", "1bad", "1000000000d", "0s", "-1d", "1ns", "P1D", "12:00:00"])
    def test_rejects_invalid_or_nonpositive_durations(self, value: str) -> None:
        with pytest.raises(typer.BadParameter):
            _parse_duration(value)


@pytest.mark.parametrize("kind", [RelationId, CheckName, ModeName])
class TestParseIdentifier:
    def test_returns_the_requested_identifier(self, kind: type[Identifier]) -> None:
        value = _parse_identifier(kind, "Tests_By2")

        assert isinstance(value, kind)
        assert value == "Tests_By2"

    @pytest.mark.parametrize("value", ["2_tests", " \ttested_by\n ", "tests.by", "tests-by"])
    def test_reports_validation_message_for_malformed_id(self, kind: type[Identifier], value: str) -> None:
        with pytest.raises(typer.BadParameter) as failure:
            _parse_identifier(kind, value)

        assert f"Invalid {kind.__name__} {value!r}" in failure.value.message
        assert "Start with an ASCII letter or underscore" in failure.value.message
        assert "`_`" in failure.value.message
