import pytest
from llm_tool_cli.core.entities import ExitCode

from depmesh.policies.entities import ActionRequestId, PolicyName, TaskId, TaskStatus
from depmesh.tasks.errors import (
    ActionRequestStatusNotAllowed,
    ActionRequestUnavailable,
    InvalidFilesetExpression,
    StaleTask,
    StatusNotAllowed,
    TaskNotCurrent,
)


class TestInvalidFilesetExpression:
    def test_as_record__identifies_the_option_and_preserves_the_reason(self) -> None:
        error = InvalidFilesetExpression(reason="Expected an operand at line 2, column 1")

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert (record["code"], record["reason"]) == ("invalid_fileset_expression", error.reason)
        assert "--fileset" in error.format_message()
        assert error.reason in error.format_message()
        assert error.ways_to_fix


class TestTaskNotCurrent:
    def test_as_record__identifies_the_requested_task(self) -> None:
        error = TaskNotCurrent(task_id=TaskId(17))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "task_not_current"
        assert record["task_id"] == "T-17-r"
        assert "T-17-r" in error.format_message()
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
        error = ActionRequestStatusNotAllowed(action_request_id=ActionRequestId.build(42), status=TaskStatus(" BAD "))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "action_request_status_not_allowed"
        assert record["action_request_id"] == "AR-42-Q"
        assert record["status"] == " BAD "
        assert "AR-42-Q" in error.format_message()
        assert " BAD " in error.format_message()
        assert error.ways_to_fix

    def test_as_record__escapes_control_characters_in_diagnostic_metadata(self) -> None:
        status = TaskStatus("first\nsecond")
        error = ActionRequestStatusNotAllowed(action_request_id=ActionRequestId.build(42), status=status)

        assert error.as_record()["status"] == '"first\\nsecond"'
        assert error.status == status
        assert error.format_message().isprintable()


class TestStaleTask:
    def test_as_record__identifies_the_stale_task_and_recommends_a_scan(self) -> None:
        error = StaleTask(task_id=TaskId(17))

        record = error.as_record()
        assert error.cli_exit_code == ExitCode.environment_error
        assert (record["code"], record["task_id"]) == ("stale_task", "T-17-r")
        assert "T-17-r" in error.format_message()
        guidance = " ".join(error.ways_to_fix)
        assert all(fragment in guidance for fragment in ("tasks process", "--scan"))


class TestStatusNotAllowed:
    def test_as_record__identifies_the_policy_and_requested_status(self) -> None:
        error = StatusNotAllowed(policy=PolicyName("audit"), status=TaskStatus(" STOP "))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "status_not_allowed"
        assert record["policy"] == "audit"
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
        error = StatusNotAllowed(policy=PolicyName("audit"), status=TaskStatus(status))

        assert error.as_record()["status"] == metadata
        assert error.status == status
        assert error.format_message().isprintable()
