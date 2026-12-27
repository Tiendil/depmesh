import json

import pydantic

from depmesh.checks.entities import CheckName, PositiveDuration, ProcessorName, RecordId
from depmesh.core import errors as core_errors


class EnvironmentError(core_errors.EnvironmentError):
    code: str = "processing_error"


class ProcessorError(EnvironmentError):
    """Identify a batch by its first record in dispatch order."""

    check: CheckName
    processor: ProcessorName
    record_id: RecordId

    @pydantic.field_serializer("stderr", "reason", when_used="json", check_fields=False)
    def serialize_diagnostic(self, value: str) -> str:
        """Keep arbitrary diagnostics on one metadata line in all protocols."""
        if not value.isprintable() or value.startswith('"'):
            return json.dumps(value)
        return value


class AssessmentFailed(ProcessorError):
    code: str = "assessment_failed"
    message: str = (
        "Codex could not assess the batch starting at record {error.record_id} "
        "for `{error.check}.{error.processor}` ({error.reason!r})."
    )
    ways_to_fix: list[str] = [
        "Check the reported obstacle, file access and processor prompt. Retry in the same context."
    ]
    reason: str


class ProcessorExecutionFailed(ProcessorError):
    code: str = "processor_execution_failed"
    message: str = (
        "Processor `{error.check}.{error.processor}` raised an exception for the batch starting at "
        "record {error.record_id} ({error.reason!r})."
    )
    ways_to_fix: list[str] = ["Check the Python processor module and rerun `checks process` in the same context."]
    reason: str


class ProcessorIOFailed(ProcessorError):
    code: str = "processor_io_failed"
    message: str = (
        "Could not access temporary files for `{error.check}.{error.processor}` "
        "for the batch starting at record {error.record_id} ({error.reason!r})."
    )
    ways_to_fix: list[str] = ["Check temporary directory permissions and available space."]
    reason: str


class ProcessorStartFailed(ProcessorError):
    code: str = "processor_start_failed"
    message: str = (
        "Could not start `{error.check}.{error.processor}` for the batch starting at record {error.record_id} "
        "({error.reason})."
    )
    ways_to_fix: list[str] = ["Check the executable path, permissions and arguments from the configuration root."]
    reason: str


class ProcessorFailed(ProcessorError):
    code: str = "processor_failed"
    message: str = (
        "Processor `{error.check}.{error.processor}` failed for the batch starting at record {error.record_id} "
        "with exit code {error.returncode} (stderr {error.stderr!r})."
    )
    ways_to_fix: list[str] = ["Fix the reported failure and rerun `checks process` in the same context."]
    returncode: int
    stderr: str


class ProcessorTimedOut(ProcessorError):
    code: str = "processor_timed_out"
    message: str = (
        "Processor `{error.check}.{error.processor}` exceeded its timeout of {error.timeout} "
        "for the batch starting at record {error.record_id}."
    )
    ways_to_fix: list[str] = ["Check the command, reduce max_batch_size or increase the processor timeout."]
    timeout: PositiveDuration


class InvalidProcessorResponse(ProcessorError):
    code: str = "invalid_processor_response"
    message: str = (
        "Invalid response from `{error.check}.{error.processor}` for the batch starting at record {error.record_id} "
        "({error.reason})."
    )
    ways_to_fix: list[str] = [
        "Check the response format and return one decision per record with an allowed status. "
        "Use JSON Lines on stdout for commands and the supplied response schema for Codex."
    ]
    reason: str
