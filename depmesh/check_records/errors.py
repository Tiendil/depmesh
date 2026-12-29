from typing import Annotated, ClassVar

import pydantic
from llm_tool_cli.core.entities import ExitCode

from depmesh.checks.entities import ActionRequestId, CheckedRecordId, CheckName, CheckStatus, JsonRecordId
from depmesh.core import errors as core_errors


class EnvironmentError(core_errors.EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "check_record_error"


class _RecordError(EnvironmentError):
    record_id: JsonRecordId

    @property
    def checked_record_id(self) -> CheckedRecordId:
        return CheckedRecordId.build(self.record_id)


class RecordNotCurrent(_RecordError):
    code: str = "record_not_current"
    message: str = "Record {error.checked_record_id} is not eligible for this update."
    ways_to_fix: list[str] = [
        "Check the original ID in the same project and cache with "
        "`depmesh checks query --record {error.checked_record_id}` "
        "and `depmesh checks query --outdated --record {error.checked_record_id}`.",
        "Keep the result tied to the ID you assessed. An obsolete record can receive a result only while pending.",
    ]


class StaleRecord(_RecordError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.environment_error
    code: str = "stale_record"
    message: str = (
        "Files for record {error.checked_record_id} no longer match the scan. Depmesh skipped this decision "
        "and saved decisions for matching records."
    )
    ways_to_fix: list[str] = ["Run `depmesh checks process` again with `--scan` to refresh the affected pairs."]


class ActionRequestUnavailable(EnvironmentError):
    code: str = "action_request_unavailable"
    message: str = "No current action request matches {error.action_request_id}."
    ways_to_fix: list[str] = [
        "Look for the latest request for this record. Use its configuration file and cache.",
        "If needed, run `depmesh checks process` with the intended options. "
        "Review any new request before choosing a status.",
    ]
    action_request_id: ActionRequestId


_DiagnosticStatus = Annotated[CheckStatus, pydantic.PlainSerializer(core_errors.diagnostic_text, when_used="json")]


class ActionRequestStatusNotAllowed(EnvironmentError):
    code: str = "action_request_status_not_allowed"
    message: str = "Action request {error.action_request_id} does not allow status {error.status!r}."
    ways_to_fix: list[str] = ["Choose a status from the current action request's completion commands."]
    action_request_id: ActionRequestId
    status: _DiagnosticStatus


class StatusNotAllowed(EnvironmentError):
    code: str = "status_not_allowed"
    message: str = "Check `{error.check}` does not allow status {error.status!r}."
    ways_to_fix: list[str] = [
        "Choose a configured status. For a removed status, restore it or use `checks mark` to update the record."
    ]
    check: CheckName
    status: _DiagnosticStatus
