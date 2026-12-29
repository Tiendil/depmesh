import pytest
from llm_tool_cli.core.entities import ExitCode

from depmesh.check_records.errors import (
    ActionRequestStatusNotAllowed,
    ActionRequestUnavailable,
    RecordNotCurrent,
    StaleRecord,
    StatusNotAllowed,
)
from depmesh.checks.entities import ActionRequestId, CheckName, CheckStatus, RecordId


class TestRecordNotCurrent:
    def test_as_record__identifies_the_requested_record(self) -> None:
        error = RecordNotCurrent(record_id=RecordId(17))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "record_not_current"
        assert record["record_id"] == "CR-17-r"
        assert "CR-17-r" in error.format_message()
        assert error.ways_to_fix


class TestActionRequestUnavailable:
    def test_as_record__identifies_the_request(self) -> None:
        request_id = ActionRequestId.build(42)
        error = ActionRequestUnavailable(action_request_id=request_id)

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert (record["code"], record["action_request_id"]) == ("action_request_unavailable", "AR-42-Q")
        assert "AR-42-Q" in error.format_message()
        assert error.ways_to_fix


class TestActionRequestStatusNotAllowed:
    def test_as_record__identifies_the_request_and_disallowed_status(self) -> None:
        error = ActionRequestStatusNotAllowed(action_request_id=ActionRequestId.build(42), status=CheckStatus(" BAD "))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "action_request_status_not_allowed"
        assert record["action_request_id"] == "AR-42-Q"
        assert record["status"] == " BAD "
        assert "AR-42-Q" in error.format_message()
        assert " BAD " in error.format_message()
        assert error.ways_to_fix

    def test_as_record__escapes_control_characters_in_diagnostic_metadata(self) -> None:
        status = CheckStatus("first\nsecond")
        error = ActionRequestStatusNotAllowed(action_request_id=ActionRequestId.build(42), status=status)

        assert error.as_record()["status"] == '"first\\nsecond"'
        assert error.status == status
        assert error.format_message().isprintable()


class TestStaleRecord:
    def test_as_record__identifies_the_outdated_assessment_and_recommends_a_scan(self) -> None:
        error = StaleRecord(record_id=RecordId(17))

        record = error.as_record()
        assert error.cli_exit_code == ExitCode.environment_error
        assert (record["code"], record["record_id"]) == ("stale_record", "CR-17-r")
        assert "CR-17-r" in error.format_message()
        guidance = " ".join(error.ways_to_fix)
        assert all(fragment in guidance for fragment in ("checks process", "--scan"))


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
    def test_as_record__preserves_the_status_and_escapes_control_characters(self, status: str, metadata: str) -> None:
        error = StatusNotAllowed(check=CheckName("audit"), status=CheckStatus(status))

        assert error.as_record()["status"] == metadata
        assert error.status == status
        assert error.format_message().isprintable()
