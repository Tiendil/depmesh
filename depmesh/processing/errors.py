import json

import pydantic

from depmesh.checks.entities import CheckName, PositiveDuration, ProcessorKind, ProcessorName, RecordId
from depmesh.core import errors as core_errors


class EnvironmentError(core_errors.EnvironmentError):
    code: str = "processing_error"


class ProcessorError(EnvironmentError):
    """Identify a batch by its first record in dispatch order."""

    check: CheckName
    processor: ProcessorName
    record_id: RecordId


class UnsupportedProcessor(ProcessorError):
    code: str = "unsupported_processor"
    message: str = (
        "Check `{error.check}` selected processor `{error.processor}` for record {error.record_id}. "
        "Depmesh cannot run processors of kind `{error.processor_kind}`."
    )
    ways_to_fix: list[str] = [
        "Use a `constant` or `command` processor, or inspect the record with "
        "`depmesh checks query --context CONTEXT --record {error.record_id}` and use `checks mark` after assessment."
    ]
    processor_kind: ProcessorKind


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

    @pydantic.field_serializer("stderr", when_used="json")
    def serialize_stderr(self, stderr: str) -> str:
        """Keep arbitrary diagnostics on one metadata line in all protocols."""
        if not stderr.isprintable() or stderr.startswith('"'):
            return json.dumps(stderr)
        return stderr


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
        "Write one UTF-8 JSON object per record to stdout with record_id, an allowed status and optional report. "
        "Send diagnostics to stderr."
    ]
    reason: str
