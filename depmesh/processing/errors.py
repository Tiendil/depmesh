from depmesh.core import errors as core_errors
from depmesh.policies.entities import (
    ActionRequestId,
    CheckedTaskId,
    JsonTaskId,
    PolicyName,
    PositiveDuration,
    ProcessorName,
)


class EnvironmentError(core_errors.EnvironmentError):
    code: str = "processing_error"


class ActionRequestContinuationFailed(EnvironmentError):
    code: str = "action_request_continuation_failed"
    message: str = "Depmesh saved the decision for {error.action_request_id}, but processing failed afterwards."
    ways_to_fix: list[str] = [
        "Fix the reported problem and rerun the original `tasks process` command. The completed ID cannot be reused."
    ]
    action_request_id: ActionRequestId


class ProcessorError(EnvironmentError):
    """Identify a batch by its first task in dispatch order."""

    policy: PolicyName
    processor: ProcessorName
    task_id: JsonTaskId

    @property
    def checked_task_id(self) -> CheckedTaskId:
        return CheckedTaskId.build(self.task_id)


class AssessmentFailed(ProcessorError):
    code: str = "assessment_failed"
    message: str = (
        "Codex could not assess the batch starting at task {error.checked_task_id} "
        "for `{error.policy}.{error.processor}` ({error.reason!r})."
    )
    ways_to_fix: list[str] = [
        "Check the reported obstacle, file access and processor prompt. Rerun the original `tasks process` command."
    ]
    reason: core_errors.DiagnosticText


class ProcessorExecutionFailed(ProcessorError):
    code: str = "processor_execution_failed"
    message: str = (
        "Processor `{error.policy}.{error.processor}` raised an exception for the batch starting at "
        "task {error.checked_task_id} ({error.reason!r})."
    )
    ways_to_fix: list[str] = ["Check the Python processor module and rerun the original `tasks process` command."]
    reason: core_errors.DiagnosticText


class ProcessorPromptFailed(ProcessorError):
    code: str = "processor_prompt_failed"
    message: str = (
        "Could not format `processor_prompt_template` for `{error.policy}.{error.processor}` "
        "for the batch starting at task {error.checked_task_id} ({error.reason!r})."
    )
    ways_to_fix: list[str] = ["Check the template against the prompt and batch text and retry."]
    reason: core_errors.DiagnosticText


class ProcessorIOFailed(ProcessorError):
    code: str = "processor_io_failed"
    message: str = (
        "Could not access temporary files for `{error.policy}.{error.processor}` "
        "for the batch starting at task {error.checked_task_id} ({error.reason!r})."
    )
    ways_to_fix: list[str] = ["Check temporary directory permissions and available space."]
    reason: core_errors.DiagnosticText


class ProcessorStartFailed(ProcessorError):
    code: str = "processor_start_failed"
    message: str = (
        "Could not start `{error.policy}.{error.processor}` for the batch starting at task {error.checked_task_id} "
        "({error.reason})."
    )
    ways_to_fix: list[str] = ["Check the executable path, permissions and arguments from the configuration root."]
    reason: core_errors.DiagnosticText


class ProcessorFailed(ProcessorError):
    code: str = "processor_failed"
    message: str = (
        "Processor `{error.policy}.{error.processor}` failed for the batch starting at "
        "task {error.checked_task_id} with exit code {error.returncode} (stderr {error.stderr!r})."
    )
    ways_to_fix: list[str] = ["Fix the reported failure and rerun the original `tasks process` command."]
    returncode: int
    stderr: core_errors.DiagnosticText


class ProcessorTimedOut(ProcessorError):
    code: str = "processor_timed_out"
    message: str = (
        "Processor `{error.policy}.{error.processor}` exceeded its timeout of {error.timeout} "
        "for the batch starting at task {error.checked_task_id}."
    )
    ways_to_fix: list[str] = [
        "Check the command. If the batch has multiple tasks, lower `max_batch_size`. "
        "Set `timeout` to at most `24d` or omit it for unlimited time."
    ]
    timeout: PositiveDuration


class InvalidProcessorResponse(ProcessorError):
    code: str = "invalid_processor_response"
    message: str = (
        "Invalid response from `{error.policy}.{error.processor}` for the batch starting at "
        "task {error.checked_task_id} ({error.reason})."
    )
    ways_to_fix: list[str] = [
        "Check the response format and return one decision per task with an allowed status. "
        "Use JSON Lines on stdout for commands and the supplied response schema for Codex."
    ]
    reason: core_errors.DiagnosticText
