"""Command diagnostics and JSON decoding shared by external processors."""

from collections.abc import Sequence

import pydantic
from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.result import Err, Ok, Result

from depmesh.checks.entities import CheckedRecordId, ProcessorName, ProcessorTimeout, RecordDetails, RecordId
from depmesh.core.commands import run_command
from depmesh.core.errors import CommandStartFailed, CommandTimedOut
from depmesh.processing.entities import ProcessorDecision
from depmesh.processing.errors import (
    ProcessorFailed,
    ProcessorStartFailed,
    ProcessorTimedOut,
)


class ExternalDecision(ProcessorDecision):
    """Decode a checked ID before validating the decision against the Python processor contract."""

    @pydantic.field_validator("record_id", mode="before", json_schema_input_type=CheckedRecordId)
    @classmethod
    def parse_record_id(cls, value: object) -> RecordId:
        return CheckedRecordId.decode(value)


def execute(
    name: ProcessorName,
    first: RecordDetails,
    command: Sequence[str],
    data: bytes,
    timeout: ProcessorTimeout | None,
) -> Result[bytes]:
    """Run one batch in the configuration root. Only a successful exit can supply decisions."""
    result = run_command(command, cwd=project_config.get().project_dir, stdin=data, timeout=timeout)
    if result.is_err():
        (error,) = result.unwrap_err()
        assert error.cause is not None
        if isinstance(error, CommandTimedOut):
            expired = ProcessorTimedOut(
                check=first.check, processor=name, record_id=first.record_id, timeout=error.timeout
            )
            return Err([expired.with_cause(error.cause)])
        assert isinstance(error, CommandStartFailed)
        failure = ProcessorStartFailed(
            check=first.check, processor=name, record_id=first.record_id, reason=error.reason
        )
        return Err([failure.with_cause(error.cause)])

    output = result.unwrap()
    if output.returncode:
        return Err(
            [
                ProcessorFailed(
                    check=first.check,
                    processor=name,
                    record_id=first.record_id,
                    returncode=output.returncode,
                    stderr=output.stderr_text,
                )
            ]
        )
    return Ok(output.stdout)


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Prevent ambiguous decisions when the JSON decoder would silently keep the last value."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields
