"""Advance records without assessing their files."""

from collections.abc import Sequence
from typing import Annotated

import pydantic
from llm_tool_cli.core.result import Ok, Result

from depmesh.checks.entities import ProcessorConfig, ProcessorName, RecordDetails, StatusList
from depmesh.processing.entities import ProcessorDecision


class Config(ProcessorConfig):
    output: Annotated[StatusList, pydantic.Field(max_length=1)]


def run(name: ProcessorName, processor: Config, batch: Sequence[RecordDetails]) -> Result[Sequence[ProcessorDecision]]:
    """Assign the sole output status to every record without supplying a report."""
    return Ok(
        [ProcessorDecision(record_id=record.record_id, status=processor.output[0], report=None) for record in batch]
    )
