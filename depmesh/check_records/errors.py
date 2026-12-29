from typing import Annotated, ClassVar

import pydantic
from llm_tool_cli.core.entities import ExitCode

from depmesh.checks.entities import ActionRequestId, CheckName, CheckStatus, RecordId
from depmesh.core import errors as core_errors


class EnvironmentError(core_errors.EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "check_record_error"


class RecordNotCurrent(EnvironmentError):
    code: str = "record_not_current"
    message: str = "Record {error.record_id} is not eligible for this update."
    ways_to_fix: list[str] = [
        "Check the original ID in the same project, cache and context with "
        "`depmesh checks query --context CONTEXT --record {error.record_id}` "
        "and `depmesh checks query --context CONTEXT --outdated --record {error.record_id}`.",
        "Keep the result tied to the ID you assessed. An obsolete record can receive a result only while pending.",
    ]
    record_id: RecordId


class StaleRecord(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.environment_error
    code: str = "stale_record"
    message: str = (
        "Files for record {error.record_id} no longer match the scan. Depmesh skipped this decision "
        "and saved decisions for matching records."
    )
    ways_to_fix: list[str] = [
        "Run `depmesh checks process` again with `--scan` in the same `--context` to refresh the affected pairs."
    ]
    record_id: RecordId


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
