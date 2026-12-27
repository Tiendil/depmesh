"""Run an external processor and match its decisions to the dispatched records."""

import subprocess  # noqa: S404
from collections.abc import Sequence

from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.result import Err, Ok, Result

from depmesh.checks.entities import (
    CodexProcessor,
    CommandProcessor,
    PositiveDuration,
    ProcessorName,
    RecordDetails,
    RecordId,
    RecordUpdate,
)
from depmesh.processing.entities import ProcessorDecision
from depmesh.processing.errors import (
    InvalidProcessorResponse,
    ProcessorFailed,
    ProcessorStartFailed,
    ProcessorTimedOut,
)

_MAX_WAIT_SECONDS = (2**31 - 1) // 1000


def execute(
    name: ProcessorName,
    first: RecordDetails,
    command: Sequence[str],
    data: bytes,
    timeout: PositiveDuration | None,
) -> Result[bytes]:
    """Run one batch in the configuration root. Only a successful exit can supply decisions."""
    # TODO: Use llm_tool_cli when it supports a working directory, byte streams and a per-command timeout.
    try:
        process = subprocess.Popen(  # noqa: S603
            command,
            cwd=project_config.get().project_dir,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (OSError, ValueError) as error:
        failure = ProcessorStartFailed(check=first.check, processor=name, record_id=first.record_id, reason=str(error))
        return Err([failure.with_cause(error)])

    with process:
        try:
            stdout, stderr = _communicate(process, data, timeout)
        except subprocess.TimeoutExpired as error:
            process.kill()
            assert timeout is not None
            expired = ProcessorTimedOut(check=first.check, processor=name, record_id=first.record_id, timeout=timeout)
            return Err([expired.with_cause(error)])
        except BaseException:
            # Reap the child on interruption without waiting for it to finish its work.
            process.kill()
            raise

    if process.returncode:
        return Err(
            [
                ProcessorFailed(
                    check=first.check,
                    processor=name,
                    record_id=first.record_id,
                    returncode=process.returncode,
                    stderr=stderr.decode("utf-8", errors="replace"),
                )
            ]
        )
    return Ok(stdout)


def _communicate(
    process: subprocess.Popen[bytes], data: bytes, timeout: PositiveDuration | None
) -> tuple[bytes, bytes]:
    """Keep each wait below poll's signed 32-bit millisecond limit."""
    if timeout is None:
        return process.communicate(data)

    remaining = timeout.total_seconds()
    request: bytes | None = data
    while remaining > _MAX_WAIT_SECONDS:
        try:
            return process.communicate(request, timeout=_MAX_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            # communicate retains the output and must not receive the request twice.
            request = None
            remaining -= _MAX_WAIT_SECONDS
    return process.communicate(request, timeout=remaining)


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Prevent ambiguous decisions when the JSON decoder would silently keep the last value."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def collect_decisions(
    name: ProcessorName,
    processor: CommandProcessor | CodexProcessor,
    batch: Sequence[RecordDetails],
    decisions: Sequence[ProcessorDecision],
) -> Result[dict[RecordId, RecordUpdate]]:
    """Require one unambiguous decision per dispatched ID in any order."""

    def invalid(reason: str) -> InvalidProcessorResponse:
        return InvalidProcessorResponse(
            check=batch[0].check, processor=name, record_id=batch[0].record_id, reason=reason
        )

    expected = {record.record_id for record in batch}
    updates: dict[RecordId, RecordUpdate] = {}
    unit = "line" if isinstance(processor, CommandProcessor) else "decision"
    for number, decision in enumerate(decisions, start=1):
        record_id = decision.record_id
        if record_id not in expected:
            return Err([invalid(f"{unit} {number}: unexpected record_id {record_id}")])
        if record_id in updates:
            return Err([invalid(f"{unit} {number}: duplicate record_id {record_id}")])
        if decision.status not in processor.output:
            return Err([invalid(f"{unit} {number}: status {decision.status!r} is outside the processor's output")])
        updates[record_id] = decision.status, decision.report

    if len(updates) != len(expected):
        return Err([invalid(f"missing decisions for record IDs {sorted(expected.difference(updates))}")])
    return Ok(updates)
