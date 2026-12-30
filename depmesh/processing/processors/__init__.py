"""Dispatch a batch to the implementation of its configured processor kind."""

from collections.abc import Sequence
from importlib import import_module

import pydantic
from llm_tool_cli.core.result import Err, Ok, Result

from depmesh.policies import BUILTIN_PROCESSORS, processor_module_name
from depmesh.policies.entities import CheckedTaskId, ProcessorConfig, ProcessorName, TaskDetails
from depmesh.processing.entities import BatchDecisions, ProcessorDecision
from depmesh.processing.errors import InvalidProcessorResponse, ProcessorError, ProcessorExecutionFailed
from depmesh.workspace import workspace

__all__ = ["dispatch"]


def dispatch(processor: ProcessorConfig, batch: Sequence[TaskDetails]) -> Result[BatchDecisions]:
    """Run a nonempty batch and return its decisions without accessing storage."""
    first = batch[0]
    policy = workspace.get().policies[first.policy]
    name = next(name for name, definition in policy.processors.items() if definition == processor)
    path = processor_module_name(processor.kind)
    module = import_module(path)
    try:
        result = module.run(name, processor, tuple(batch))
        if isinstance(result, Result):
            if result.is_ok():
                # Custom sequences may process tasks during iteration.
                return collect_decisions(name, processor, batch, result.unwrap())
            errors = result.unwrap_err()
            if (
                isinstance(errors, list)
                and errors
                and all(
                    isinstance(issue, ProcessorError)
                    and (issue.policy, issue.processor, issue.task_id) == (first.policy, name, first.task_id)
                    for issue in errors
                )
            ):
                return Err(errors)
    except Exception as error:
        if path.startswith(f"{BUILTIN_PROCESSORS}."):
            raise
        failure = ProcessorExecutionFailed(
            policy=first.policy, processor=name, task_id=first.task_id, reason=str(error)
        )
        return Err([failure.with_cause(error)])

    return Err(
        [
            InvalidProcessorResponse(
                policy=first.policy,
                processor=name,
                task_id=first.task_id,
                reason="run must return Ok with decisions or Err with a nonempty list of errors for this batch",
            )
        ]
    )


def collect_decisions(
    name: ProcessorName,
    processor: ProcessorConfig,
    batch: Sequence[TaskDetails],
    decisions: Sequence[ProcessorDecision],
) -> Result[BatchDecisions]:
    """Require one unambiguous decision per dispatched ID in any order."""

    def invalid(reason: str) -> InvalidProcessorResponse:
        return InvalidProcessorResponse(
            policy=batch[0].policy, processor=name, task_id=batch[0].task_id, reason=reason
        )

    if not isinstance(decisions, Sequence) or isinstance(decisions, (str, bytes)):
        return Err([invalid("expected a sequence of processor decisions")])
    expected = {task.task_id for task in batch}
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
        task_id = decision.task_id
        if task_id not in expected:
            return Err([invalid(f"{unit} {number}: unexpected task_id {CheckedTaskId.build(task_id)}")])
        if task_id in updates:
            return Err([invalid(f"{unit} {number}: duplicate task_id {CheckedTaskId.build(task_id)}")])
        if decision.status not in processor.output:
            return Err([invalid(f"{unit} {number}: status {decision.status!r} is outside the processor's output")])
        updates[task_id] = decision.status, decision.report

    if len(updates) != len(expected):
        missing = ", ".join(CheckedTaskId.build(task_id) for task_id in sorted(expected.difference(updates)))
        return Err([invalid(f"missing decisions for task IDs {missing}")])
    return Ok(updates)
