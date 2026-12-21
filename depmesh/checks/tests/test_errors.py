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


class TestInvalidPathEncoding:
    def test_as_record__identifies_the_line_with_invalid_utf8(self) -> None:
        error = errors.InvalidPathEncoding(line=3)

        assert error.cli_exit_code == ExitCode.environment_error
        record = error.as_record()
        assert record["code"] == "invalid_path_encoding"
        assert record["line"] == 3
        assert "UTF-8" in error.format_message()
        assert error.ways_to_fix


class TestInvalidSelectedPath:
    def test_as_record__identifies_the_line_and_original_path(self) -> None:
        error = errors.InvalidSelectedPath(line=2, path="../file")

        assert error.cli_exit_code == ExitCode.environment_error
        record = error.as_record()
        assert record["code"] == "invalid_selected_path"
        assert record["line"] == 2
        assert record["path"] == "../file"
        assert "../file" in error.format_message()
        assert error.ways_to_fix


class TestFileSelectorStartFailed:
    def test_as_record__identifies_the_selector_and_reason(self) -> None:
        error = errors.FileSelectorStartFailed(scope=("file selector `changes`",), reason="access denied")

        assert error.cli_exit_code == ExitCode.environment_error
        record = error.as_record()
        assert record["code"] == "file_selector_start_failed"
        assert record["scope"] == ["file selector `changes`"]
        assert record["reason"] == "access denied"
        assert "access denied" in error.format_message()


class TestFileSelectorFailed:
    def test_as_record__includes_exit_code_and_stderr(self) -> None:
        error = errors.FileSelectorFailed(scope=("file selector `changes`",), returncode=3, stderr="reason\n")

        assert error.cli_exit_code == ExitCode.environment_error
        record = error.as_record()
        assert record["code"] == "file_selector_failed"
        assert record["scope"] == ["file selector `changes`"]
        assert record["returncode"] == 3
        assert record["stderr"] == "reason\n"
        assert "exit code 3" in error.format_message()
        assert "reason" in error.format_message()
