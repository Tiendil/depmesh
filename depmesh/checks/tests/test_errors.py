from __future__ import annotations

from llm_tool_cli.core.entities import ExitCode

from depmesh.checks import errors
from depmesh.checks.entities import CheckName, ModeName
from depmesh.domain.entities import FilesetName, RelationId


class TestUnknownRelation:
    def test_as_record__identifies_check_and_undeclared_relation(self) -> None:
        error = errors.UnknownRelation(scope=("check `coverage`",), relation=RelationId("tests"))

        assert error.cli_exit_code == ExitCode.configuration_error
        assert error.as_record() == {
            "type": "error",
            "code": "unknown_check_relation",
            "message": "unknown relation `tests`",
            "relation": "tests",
            "scope": ["check `coverage`"],
        }


class TestUnknownPrerequisite:
    def test_as_record__identifies_check_and_undeclared_prerequisite(self) -> None:
        error = errors.UnknownPrerequisite(scope=("check `coverage`",), prerequisite=CheckName("review"))

        assert error.cli_exit_code == ExitCode.configuration_error
        record = error.as_record()
        assert record["code"] == "unknown_check_prerequisite"
        assert record["scope"] == ["check `coverage`"]
        assert record["prerequisite"] == "review"
        assert "`review`" in error.format_message()


class TestSelfPrerequisite:
    def test_as_record__identifies_check_that_lists_itself(self) -> None:
        error = errors.SelfPrerequisite(scope=("check `coverage`",))

        assert error.cli_exit_code == ExitCode.configuration_error
        record = error.as_record()
        assert record["code"] == "check_self_prerequisite"
        assert record["scope"] == ["check `coverage`"]
        assert "itself" in error.format_message()


class TestUnknownCheckFileset:
    def test_as_record__identifies_check_mode_and_undeclared_fileset(self) -> None:
        error = errors.UnknownCheckFileset(
            scope=("check `coverage`", "mode `feature`"), fileset=FilesetName("feature.Changed-2")
        )

        assert error.cli_exit_code == ExitCode.configuration_error
        record = error.as_record()
        assert record["code"] == "unknown_check_fileset"
        assert record["scope"] == ["check `coverage`", "mode `feature`"]
        assert record["fileset"] == "feature.Changed-2"
        assert "`feature.Changed-2`" in error.format_message()


class TestUnknownCheck:
    def test_as_record__identifies_the_requested_check(self) -> None:
        error = errors.UnknownCheck(check=CheckName("review"))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "unknown_check"
        assert record["check"] == "review"
        assert "`review`" in error.format_message()
        assert error.ways_to_fix


class TestUnknownRelationFilter:
    def test_as_record__identifies_the_requested_relation(self) -> None:
        error = errors.UnknownRelationFilter(relation=RelationId("missing"))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "unknown_check_relation_filter"
        assert record["relation"] == "missing"
        assert "`missing`" in error.format_message()
        assert any("depmesh relations" in hint for hint in error.ways_to_fix)


class TestUnknownMode:
    def test_as_record__identifies_the_requested_mode(self) -> None:
        error = errors.UnknownMode(mode=ModeName("feature"))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "unknown_mode"
        assert record["mode"] == "feature"
        assert "`feature`" in error.format_message()
        assert error.ways_to_fix


class TestMissingCheckMode:
    def test_as_record__identifies_the_check_and_missing_mode(self) -> None:
        error = errors.MissingCheckMode(check=CheckName("audit"), mode=ModeName("feature"))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "missing_check_mode"
        assert record["check"] == "audit"
        assert record["mode"] == "feature"
        assert "`audit`" in error.format_message()
        assert "`feature`" in error.format_message()
        assert error.ways_to_fix
