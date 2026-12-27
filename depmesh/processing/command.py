"""Exchange one frontier batch with a configured command."""

import io
import json
from collections.abc import Sequence

import pydantic
from llm_tool_cli.core.result import Err, Result, unwrap_to_error

from depmesh.checks.entities import CommandProcessor, ProcessorName, RecordDetails, RecordId, RecordUpdate
from depmesh.processing.entities import CommandDecision
from depmesh.processing.errors import InvalidProcessorResponse
from depmesh.processing.execution import collect_decisions, execute, unique_fields
from depmesh.workspace import workspace


@unwrap_to_error
def run_command(
    name: ProcessorName, processor: CommandProcessor, batch: Sequence[RecordDetails]
) -> Result[dict[RecordId, RecordUpdate]]:
    """Send and receive one JSON line per record."""
    first = batch[0]
    project = workspace.get()
    relation = project.get_relation(project.checks[first.check].relation).id
    data = "".join(
        json.dumps({**record.model_dump(mode="json"), "relation": relation}, ensure_ascii=False) + "\n"
        for record in batch
    ).encode("utf-8")
    stdout = execute(name, first, processor.command, data, processor.timeout).unwrap()
    return _parse_response(stdout, name, processor, batch)


def _parse_response(
    stdout: bytes, name: ProcessorName, processor: CommandProcessor, batch: Sequence[RecordDetails]
) -> Result[dict[RecordId, RecordUpdate]]:
    """Identify invalid command output by line, counting from one."""

    def invalid(reason: str) -> InvalidProcessorResponse:
        return InvalidProcessorResponse(
            check=batch[0].check, processor=name, record_id=batch[0].record_id, reason=reason
        )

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

    return collect_decisions(name, processor, batch, decisions)
