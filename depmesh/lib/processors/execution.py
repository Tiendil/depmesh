"""Task records, command diagnostics and JSON decoding shared by external processors."""

from collections.abc import Sequence

import pydantic
from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.result import Err, Ok, Result
from llm_tool_cli.subprocesses import run_command
from llm_tool_cli.subprocesses.errors import CommandStartFailed, CommandTimedOut

from depmesh.policies.entities import CheckedTaskId, ProcessorName, ProcessorTimeout, TaskDetails, TaskId
from depmesh.processing.entities import ProcessorDecision
from depmesh.processing.errors import (
    ProcessorFailed,
    ProcessorStartFailed,
    ProcessorTimedOut,
)


def task_record(task: TaskDetails) -> dict[str, str | None]:
    """Provide the checked ID and paths relative to the processor's working directory."""
    return {
        "task_id": CheckedTaskId.build(task.task_id),
        "source": task.source.removeprefix("@/"),
        "target": task.target.removeprefix("@/"),
        "status": task.status,
        "report": task.report,
    }


class ExternalDecision(ProcessorDecision):
    """Decode a checked ID before validating the decision against the Python processor contract."""

    @pydantic.field_validator("task_id", mode="before", json_schema_input_type=CheckedTaskId)
    @classmethod
    def parse_task_id(cls, value: object) -> TaskId:
        return CheckedTaskId.decode(value)


def execute(
    name: ProcessorName,
    first: TaskDetails,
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
                policy=first.policy, processor=name, task_id=first.task_id, timeout=error.timeout
            )
            return Err([expired.with_cause(error.cause)])
        assert isinstance(error, CommandStartFailed)
        failure = ProcessorStartFailed(policy=first.policy, processor=name, task_id=first.task_id, reason=error.reason)
        return Err([failure.with_cause(error.cause)])

    output = result.unwrap()
    if output.returncode:
        return Err(
            [
                ProcessorFailed(
                    policy=first.policy,
                    processor=name,
                    task_id=first.task_id,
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
