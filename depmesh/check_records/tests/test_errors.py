import pytest
from llm_tool_cli.core.entities import ExitCode

from depmesh.check_records.errors import RecordNotCurrent, StaleRecord, StatusNotAllowed, UnknownRecordSelector
from depmesh.checks.entities import CheckName, CheckStatus, FileSelectorName, RecordId


class TestUnknownRecordSelector:
    def test_as_record__identifies_the_requested_selector(self) -> None:
        error = UnknownRecordSelector(selector=FileSelectorName("Changes"))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "unknown_record_selector"
        assert record["selector"] == "Changes"
        assert "Changes" in error.format_message()
        assert error.ways_to_fix


class TestRecordNotCurrent:
    def test_as_record__identifies_the_requested_record(self) -> None:
        error = RecordNotCurrent(record_id=RecordId(17))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "record_not_current"
        assert record["record_id"] == 17
        assert "17" in error.format_message()
        assert error.ways_to_fix


class TestStaleRecord:
    def test_as_record__identifies_the_outdated_assessment_and_recommends_a_scan(self) -> None:
        error = StaleRecord(record_id=RecordId(17))

        record = error.as_record()
        assert error.cli_exit_code == ExitCode.environment_error
        assert (record["code"], record["record_id"]) == ("stale_record", 17)
        assert "17" in error.format_message()
        guidance = " ".join(error.ways_to_fix)
        assert all(fragment in guidance for fragment in ("checks scan", "--context", "--mode"))


class TestStatusNotAllowed:
    def test_as_record__identifies_the_check_and_requested_status(self) -> None:
        error = StatusNotAllowed(check=CheckName("audit"), status=CheckStatus(" STOP "))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "status_not_allowed"
        assert record["check"] == "audit"
        assert record["status"] == " STOP "
        assert "audit" in error.format_message()
        assert " STOP " in error.format_message()
        assert error.ways_to_fix

    @pytest.mark.parametrize(
        ("status", "metadata"),
        [
            (" café ", " café "),
            ("first\nsecond", '"first\\nsecond"'),
            ("stop\x1b[31m", '"stop\\u001b[31m"'),
        ],
    )
    def test_serialize_status__preserves_the_status_and_escapes_control_characters(
        self, status: str, metadata: str
    ) -> None:
        error = StatusNotAllowed(check=CheckName("audit"), status=CheckStatus(status))

        assert error.as_record()["status"] == metadata
        assert error.status == status
        assert error.format_message().isprintable()
