"""Exchange one frontier batch with a configured command."""

import io
import json
from collections.abc import Sequence
from typing import ClassVar, Self

import pydantic
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh.core.commands import CommandArguments
from depmesh.lib.processors.execution import ExternalDecision, execute, unique_fields
from depmesh.policies.entities import (
    CheckedTaskId,
    ProcessorConfig,
    ProcessorName,
    ProcessorTimeout,
    TaskDetails,
    TaskReport,
)
from depmesh.processing.entities import ProcessorDecision
from depmesh.processing.errors import InvalidProcessorResponse


class Config(ProcessorConfig):
    command: CommandArguments
    timeout: ProcessorTimeout | None = None


class CommandDecision(ExternalDecision):
    """Only omission can request preservation of a report in JSON Lines."""

    unit: ClassVar[str] = "line"
    report: TaskReport | None = None

    @pydantic.model_validator(mode="after")
    def validate_report(self) -> Self:
        if "report" in self.model_fields_set and self.report is None:
            raise ValueError("supply report as text or omit it")
        return self


@unwrap_to_error
def run(name: ProcessorName, processor: Config, batch: Sequence[TaskDetails]) -> Result[Sequence[ProcessorDecision]]:
    """Send and receive one JSON line per task."""
    first = batch[0]
    records = (
        {
            "task_id": CheckedTaskId.build(task.task_id),
            "source": task.source.removeprefix("@/"),
            "target": task.target.removeprefix("@/"),
            "status": task.status,
            "report": task.report,
        }
        for task in batch
    )
    data = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records).encode("utf-8")
    stdout = execute(name, first, processor.command, data, processor.timeout).unwrap()
    return _parse_response(stdout, name, first)


def _parse_response(stdout: bytes, name: ProcessorName, first: TaskDetails) -> Result[Sequence[ProcessorDecision]]:
    """Identify invalid command output by line, counting from one."""

    def invalid(reason: str) -> InvalidProcessorResponse:
        return InvalidProcessorResponse(policy=first.policy, processor=name, task_id=first.task_id, reason=reason)

    decisions: list[CommandDecision] = []
    for number, line in enumerate(io.BytesIO(stdout), start=1):
        try:
            data = json.loads(line.decode("utf-8"), object_pairs_hook=unique_fields)
            decisions.append(CommandDecision.model_validate(data, strict=True))
        except json.JSONDecodeError as error:
            return Err([invalid(f"line {number}, column {error.colno}: {error.msg}").with_cause(error)])
        except pydantic.ValidationError as error:
            issue = error.errors(include_input=False, include_url=False)[0]
            location = repr(issue["loc"][0]) if issue["loc"] else "decision"
            return Err([invalid(f"line {number}, {location}: {issue['msg']}").with_cause(error)])
        except (ValueError, RecursionError) as error:
            return Err([invalid(f"line {number}: {error}").with_cause(error)])

    return Ok(decisions)
