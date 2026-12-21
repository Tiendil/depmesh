from __future__ import annotations

from llm_tool_cli.core.entities import ExitCode

from depmesh.checks import errors
from depmesh.checks.entities import CheckName, FileSelectorName
from depmesh.domain.entities import RelationId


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


class TestUnknownFileSelector:
    def test_as_record__identifies_check_mode_and_undeclared_selector(self) -> None:
        error = errors.UnknownFileSelector(
            scope=("check `coverage`", "mode `feature`"), selector=FileSelectorName("changed")
        )

        assert error.cli_exit_code == ExitCode.configuration_error
        record = error.as_record()
        assert record["code"] == "unknown_file_selector"
        assert record["scope"] == ["check `coverage`", "mode `feature`"]
        assert record["selector"] == "changed"
        assert "`changed`" in error.format_message()
