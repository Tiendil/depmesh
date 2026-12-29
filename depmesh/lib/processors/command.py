"""Exchange one frontier batch with a configured command."""

import io
import json
from collections.abc import Sequence
from typing import ClassVar, Self

import pydantic
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh.checks.entities import (
    CheckReport,
    ProcessorConfig,
    ProcessorName,
    ProcessorTimeout,
    RecordDetails,
)
from depmesh.core.commands import CommandArguments
from depmesh.lib.processors.execution import ExternalDecision, execute, unique_fields
from depmesh.processing.entities import ProcessorDecision
from depmesh.processing.errors import InvalidProcessorResponse
from depmesh.workspace import workspace


class Config(ProcessorConfig):
    command: CommandArguments
    timeout: ProcessorTimeout | None = None


class CommandDecision(ExternalDecision):
    """Only omission can request preservation of a report in JSON Lines."""

    unit: ClassVar[str] = "line"
    report: CheckReport | None = None

    @pydantic.model_validator(mode="after")
    def validate_report(self) -> Self:
        if "report" in self.model_fields_set and self.report is None:
            raise ValueError("supply report as text or omit it")
        return self


@unwrap_to_error
def run(name: ProcessorName, processor: Config, batch: Sequence[RecordDetails]) -> Result[Sequence[ProcessorDecision]]:
    """Send and receive one JSON line per record."""
    first = batch[0]
    project = workspace.get()
    relation = project.get_relation(project.checks[first.check].relation).id
    data = "".join(
        json.dumps({**record.model_dump(mode="json"), "relation": relation}, ensure_ascii=False) + "\n"
        for record in batch
    ).encode("utf-8")
    stdout = execute(name, first, processor.command, data, processor.timeout).unwrap()
    return _parse_response(stdout, name, first)


def _parse_response(stdout: bytes, name: ProcessorName, first: RecordDetails) -> Result[Sequence[ProcessorDecision]]:
    """Identify invalid command output by line, counting from one."""

    def invalid(reason: str) -> InvalidProcessorResponse:
        return InvalidProcessorResponse(check=first.check, processor=name, record_id=first.record_id, reason=reason)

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
