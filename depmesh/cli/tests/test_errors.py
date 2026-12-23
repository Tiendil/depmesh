from llm_tool_cli.core.entities import ExitCode

from depmesh.cli.errors import FileListReadFailed, ReportReadFailed


class TestFileListReadFailed:
    def test_as_record__identifies_the_read_failure(self) -> None:
        error = FileListReadFailed(reason="access denied")

        assert error.cli_exit_code == ExitCode.environment_error
        record = error.as_record()
        assert record["code"] == "file_list_read_failed"
        assert record["reason"] == "access denied"
        assert "access denied" in error.format_message()


class TestReportReadFailed:
    def test_as_record__identifies_the_read_failure(self) -> None:
        error = ReportReadFailed(reason="access denied")

        assert error.cli_exit_code == ExitCode.environment_error
        record = error.as_record()
        assert record["code"] == "report_read_failed"
        assert record["reason"] == "access denied"
        assert "access denied" in error.format_message()
