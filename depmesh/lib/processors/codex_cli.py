"""Assess a batch with the Codex CLI in a fresh session with a constrained final response."""

import json
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, NewType, Self

import pydantic
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh.lib.processors.execution import ExternalDecision, execute, task_record, unique_fields
from depmesh.policies.entities import CheckedTaskId, ProcessorConfig, ProcessorName, ProcessorTimeout, TaskDetails
from depmesh.policies.errors import TEMPLATE_FORMAT_ERRORS
from depmesh.processing.entities import ProcessorDecision
from depmesh.processing.errors import (
    AssessmentFailed,
    InvalidProcessorResponse,
    ProcessorIOFailed,
    ProcessorPromptFailed,
)
from depmesh.workspace import workspace

CodexModel = NewType("CodexModel", str)
ReasoningEffort = NewType("ReasoningEffort", str)
ProcessorPrompt = NewType("ProcessorPrompt", str)


class Config(ProcessorConfig):
    prompt: Annotated[ProcessorPrompt, pydantic.StringConstraints(strict=True, min_length=1)]
    model: Annotated[CodexModel, pydantic.StringConstraints(strict=True, pattern=r"\S")] | None = None
    reasoning_effort: Annotated[ReasoningEffort, pydantic.StringConstraints(strict=True, pattern=r"\S")] | None = None
    timeout: ProcessorTimeout | None = None


class CodexResponse(BaseEntity):
    decisions: list[ExternalDecision]
    error: str | None

    @pydantic.model_validator(mode="after")
    def validate_failure(self) -> Self:
        if self.error is not None:
            if not self.error.strip() or self.decisions:
                raise ValueError("an assessment failure requires a reason and no decisions")
            self.error.encode("utf-8")
        return self


@unwrap_to_error
def run(name: ProcessorName, processor: Config, batch: Sequence[TaskDetails]) -> Result[Sequence[ProcessorDecision]]:
    """Keep the request and response files private to this invocation, including during concurrent runs."""
    first = batch[0]
    prompt = _prompt(name, processor, batch).unwrap()
    try:
        with TemporaryDirectory(prefix="depmesh-codex-") as directory:
            schema = Path(directory) / "schema.json"
            result = Path(directory) / "result.json"
            schema.write_text(json.dumps(_schema(processor, batch)), encoding="utf-8")
            command = [
                "codex",
                "exec",
                "--ephemeral",
                "--output-schema",
                str(schema),
                "--output-last-message",
                str(result),
            ]
            if processor.model is not None:
                command.append(f"--model={processor.model}")
            if processor.reasoning_effort is not None:
                command.append(f"--effort={processor.reasoning_effort}")
            command.append("-")
            execute(name, first, command, prompt.encode("utf-8"), processor.timeout).unwrap()
            try:
                data = result.read_bytes()
            except FileNotFoundError as error:
                missing = InvalidProcessorResponse(
                    policy=first.policy,
                    processor=name,
                    task_id=first.task_id,
                    reason="Codex exited without writing its final message",
                )
                return Err([missing.with_cause(error)])
    except OSError as error:
        failure = ProcessorIOFailed(policy=first.policy, processor=name, task_id=first.task_id, reason=str(error))
        return Err([failure.with_cause(error)])
    return _parse_response(data, name, first)


def _prompt(name: ProcessorName, processor: Config, batch: Sequence[TaskDetails]) -> Result[str]:
    """Format the project template with the processor instructions and the JSON batch."""
    project = workspace.get()
    first = batch[0]
    policy = project.policies[first.policy]
    relation = project.get_relation(policy.relation)
    context = {
        "policy": first.policy,
        "policy_description": policy.description,
        "relation": relation.id,
        "relation_description": relation.description,
        "current_statuses": {task.status: project.statuses[task.status] for task in batch},
        "output_statuses": {status: project.statuses[status] for status in processor.output},
        "tasks": [task_record(task) for task in batch],
    }
    data = json.dumps(context, ensure_ascii=False)
    try:
        return Ok(project.processor_prompt_template.format(prompt=processor.prompt, batch=data))
    except TEMPLATE_FORMAT_ERRORS as error:
        failure = ProcessorPromptFailed(policy=first.policy, processor=name, task_id=first.task_id, reason=str(error))
        return Err([failure.with_cause(error)])


def _schema(processor: Config, batch: Sequence[TaskDetails]) -> dict[str, object]:
    """Narrow the response model's ID and status fields to the choices for this batch."""
    schema = CodexResponse.model_json_schema()
    fields = schema["$defs"][ExternalDecision.__name__]["properties"]
    fields["task_id"] = {"type": "string", "enum": [CheckedTaskId.build(task.task_id) for task in batch]}
    fields["status"] = {"type": "string", "enum": list(processor.output)}
    return schema


def _parse_response(data: bytes, name: ProcessorName, first: TaskDetails) -> Result[Sequence[ProcessorDecision]]:
    """Validate the final message independently of Codex's schema enforcement."""
    try:
        raw = json.loads(data.decode("utf-8"), object_pairs_hook=unique_fields)
        response = CodexResponse.model_validate(raw, strict=True)
    except (ValueError, RecursionError) as error:
        if isinstance(error, pydantic.ValidationError):
            issue = error.errors(include_input=False, include_url=False)[0]
            match issue["loc"]:
                case ("decisions", int(index), *fields):
                    location = f"decision {index + 1}"
                    if fields:
                        location += f", {fields[0]!r}"
                case (field,):
                    location = f"response field {field!r}"
                case _:
                    location = "response"
            reason = f"{location}: {issue['msg']}"
        else:
            reason = str(error)
        invalid = InvalidProcessorResponse(policy=first.policy, processor=name, task_id=first.task_id, reason=reason)
        return Err([invalid.with_cause(error)])

    if response.error is not None:
        return Err(
            [AssessmentFailed(policy=first.policy, processor=name, task_id=first.task_id, reason=response.error)]
        )
    return Ok(response.decisions)
