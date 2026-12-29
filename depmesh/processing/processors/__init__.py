"""Dispatch a batch to the implementation of its configured processor kind."""

from collections.abc import Sequence
from importlib import import_module

import pydantic
from llm_tool_cli.core.result import Err, Ok, Result

from depmesh.checks import BUILTIN_PROCESSORS, processor_module_name
from depmesh.checks.entities import CheckedRecordId, ProcessorConfig, ProcessorName, RecordDetails
from depmesh.processing.entities import BatchDecisions, ProcessorDecision
from depmesh.processing.errors import InvalidProcessorResponse, ProcessorError, ProcessorExecutionFailed
from depmesh.workspace import workspace

__all__ = ["dispatch"]


def dispatch(processor: ProcessorConfig, batch: Sequence[RecordDetails]) -> Result[BatchDecisions]:
    """Run a nonempty batch and return its decisions without accessing storage."""
    first = batch[0]
    check = workspace.get().checks[first.check]
    name = next(name for name, definition in check.processors.items() if definition == processor)
    path = processor_module_name(processor.kind)
    module = import_module(path)
    try:
        result = module.run(name, processor, tuple(batch))
        if isinstance(result, Result):
            if result.is_ok():
                # Custom sequences may perform part of the assessment during iteration.
                return collect_decisions(name, processor, batch, result.unwrap())
            errors = result.unwrap_err()
            if (
                isinstance(errors, list)
                and errors
                and all(
                    isinstance(issue, ProcessorError)
                    and (issue.check, issue.processor, issue.record_id) == (first.check, name, first.record_id)
                    for issue in errors
                )
            ):
                return Err(errors)
    except Exception as error:
        if path.startswith(f"{BUILTIN_PROCESSORS}."):
            raise
        failure = ProcessorExecutionFailed(
            check=first.check, processor=name, record_id=first.record_id, reason=str(error)
        )
        return Err([failure.with_cause(error)])

    return Err(
        [
            InvalidProcessorResponse(
                check=first.check,
                processor=name,
                record_id=first.record_id,
                reason="run must return Ok with decisions or Err with a nonempty list of errors for this batch",
            )
        ]
    )


def collect_decisions(
    name: ProcessorName,
    processor: ProcessorConfig,
    batch: Sequence[RecordDetails],
    decisions: Sequence[ProcessorDecision],
) -> Result[BatchDecisions]:
    """Require one unambiguous decision per dispatched ID in any order."""

    def invalid(reason: str) -> InvalidProcessorResponse:
        return InvalidProcessorResponse(
            check=batch[0].check, processor=name, record_id=batch[0].record_id, reason=reason
        )

    if not isinstance(decisions, Sequence) or isinstance(decisions, (str, bytes)):
        return Err([invalid("expected a sequence of processor decisions")])
    expected = {record.record_id for record in batch}
    updates: BatchDecisions = {}
    for number, item in enumerate(decisions, start=1):
        if not isinstance(item, ProcessorDecision):
            return Err([invalid(f"decision {number}: expected a ProcessorDecision")])
        unit = item.unit
        try:
            decision = ProcessorDecision.model_validate(item, strict=True)
        except pydantic.ValidationError as error:
            issue = error.errors(include_input=False, include_url=False)[0]
            return Err([invalid(f"{unit} {number}: {issue['msg']}").with_cause(error)])
        record_id = decision.record_id
        if record_id not in expected:
            return Err([invalid(f"{unit} {number}: unexpected record_id {CheckedRecordId.build(record_id)}")])
        if record_id in updates:
            return Err([invalid(f"{unit} {number}: duplicate record_id {CheckedRecordId.build(record_id)}")])
        if decision.status not in processor.output:
            return Err([invalid(f"{unit} {number}: status {decision.status!r} is outside the processor's output")])
        updates[record_id] = decision.status, decision.report

    if len(updates) != len(expected):
        missing = ", ".join(CheckedRecordId.build(record_id) for record_id in sorted(expected.difference(updates)))
        return Err([invalid(f"missing decisions for record IDs {missing}")])
    return Ok(updates)
