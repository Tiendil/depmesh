"""Advance tasks without assessing their files."""

from collections.abc import Sequence
from typing import Annotated

import pydantic
from llm_tool_cli.core.result import Ok, Result

from depmesh.policies.entities import ProcessorConfig, ProcessorName, StatusList, TaskDetails
from depmesh.processing.entities import ProcessorDecision


class Config(ProcessorConfig):
    output: Annotated[StatusList, pydantic.Field(max_length=1)]


def run(name: ProcessorName, processor: Config, batch: Sequence[TaskDetails]) -> Result[Sequence[ProcessorDecision]]:
    """Assign the sole output status to every task without supplying a report."""
    return Ok([ProcessorDecision(task_id=task.task_id, status=processor.output[0], report=None) for task in batch])
