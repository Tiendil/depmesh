from __future__ import annotations

from datetime import timedelta

import click
import pytest
import typer
from click.testing import CliRunner
from llm_tool_cli.core.entities import Identifier

from depmesh.checks.entities import ActionRequestId, CheckName
from depmesh.cli.entities import (
    _parse_action_request_id,
    _parse_artifact,
    _parse_duration,
    _parse_identifier,
    _parse_record_id,
    _parse_status,
    fileset_name,
)
from depmesh.domain.entities import ArtifactId, FilesetName, RelationId


class TestParseArtifact:
    def test_success(self) -> None:
        assert _parse_artifact("./src/a.py") == ArtifactId("./src/a.py")


class TestParseActionRequestId:
    def test_returns_a_checked_request_id(self) -> None:
        value = _parse_action_request_id("AR-42-Q")

        assert isinstance(value, ActionRequestId)
        assert value.number == 42

    @pytest.mark.parametrize("value", ["", "42", "AR-42", "AR-42-A", "XX-42-Q"])
    def test_rejects_malformed_or_mistyped_ids(self, value: str) -> None:
        with pytest.raises(typer.BadParameter, match="current action request"):
            _parse_action_request_id(value)


class TestParseRecordId:
    @pytest.mark.parametrize(("value", "number"), [("CR-1-b", 1), ("CR-999-qh", 999)])
    def test_returns_the_record_number(self, value: str, number: int) -> None:
        assert _parse_record_id(value) == number

    @pytest.mark.parametrize("value", ["", "42", "CR-42", "CR-42-q", "CR-042-Q", "AR-42-Q", "CR-0-a", "CR-42-Q\n\x1b"])
    def test_rejects_malformed_or_nonpositive_ids(self, value: str) -> None:
        with pytest.raises(typer.BadParameter, match="checks query") as failure:
            _parse_record_id(value)

        assert f"Invalid record ID {value!r}" in failure.value.message
        assert "\x1b" not in failure.value.message
        assert "CR-42-Q" in failure.value.message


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


class TestParseIdentifier:
    @pytest.mark.parametrize("kind", [RelationId, CheckName])
    def test_returns_the_requested_identifier(self, kind: type[Identifier]) -> None:
        value = _parse_identifier(kind, "Tests_By2")

        assert isinstance(value, kind)
        assert value == "Tests_By2"

    @pytest.mark.parametrize("kind", [RelationId, CheckName])
    @pytest.mark.parametrize("value", ["2_tests", " \ttested_by\n ", "tests.by", "tests-by"])
    def test_reports_validation_message_for_malformed_id(self, kind: type[Identifier], value: str) -> None:
        with pytest.raises(typer.BadParameter) as failure:
            _parse_identifier(kind, value)

        assert f"Invalid {kind.__name__} {value!r}" in failure.value.message
        assert "Start with an ASCII letter or underscore" in failure.value.message
        assert "`_`" in failure.value.message


class TestFilesetName:
    def test_preserves_case_dots_and_hyphens(self) -> None:
        name = fileset_name("Tests.v-2")

        assert isinstance(name, FilesetName)
        assert name == "Tests.v-2"

    @pytest.mark.parametrize("value", ["", "2.tests", " name ", "Δ", "@/source"])
    def test_rejects_malformed_fileset_names(self, value: str) -> None:
        with pytest.raises(typer.BadParameter) as failure:
            fileset_name(value)

        assert f"Invalid FilesetName {value!r}" in failure.value.message

    def test_members_help_identifies_the_argument_type(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["filesets", "members", "--help"])

        assert result.exit_code == 0
        assert "FILESET_NAME" in result.stdout
