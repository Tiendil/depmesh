import json
from typing import ClassVar

import pydantic
from llm_tool_cli.core.entities import ExitCode

from depmesh.checks.entities import CheckName, CheckStatus, FileSelectorName, RecordId
from depmesh.core import errors as core_errors


class EnvironmentError(core_errors.EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "check_record_error"


class UnknownRecordSelector(EnvironmentError):
    code: str = "unknown_record_selector"
    message: str = "Unknown file selector `{error.selector}`."
    ways_to_fix: list[str] = ["Use a name declared in the `file_selectors` table with --selector."]
    selector: FileSelectorName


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
        "Run `depmesh checks scan` in the same `--context` with a `--mode` that covers the affected pairs. "
        "Then resume `checks process`."
    ]
    record_id: RecordId


class StatusNotAllowed(EnvironmentError):
    code: str = "status_not_allowed"
    message: str = "Check `{error.check}` does not allow status {error.status!r}."
    ways_to_fix: list[str] = ["Choose a status allowed by every matching check or narrow the selection."]
    check: CheckName
    status: CheckStatus

    @pydantic.field_serializer("status", when_used="json")
    def serialize_status(self, status: CheckStatus) -> str:
        """Keep the diagnostic metadata on one line even for a status with control characters."""
        return status if status.isprintable() else json.dumps(status)
