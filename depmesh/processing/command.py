"""Exchange one frontier batch with a configured command."""

import io
import json
import subprocess  # noqa: S404
from collections.abc import Sequence

import pydantic
from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.result import Err, Ok, Result

from depmesh.checks.entities import (
    CommandProcessor,
    PositiveDuration,
    ProcessorName,
    RecordDetails,
    RecordId,
    RecordUpdate,
)
from depmesh.processing.entities import CommandDecision
from depmesh.processing.errors import (
    InvalidProcessorResponse,
    ProcessorFailed,
    ProcessorStartFailed,
    ProcessorTimedOut,
)
from depmesh.workspace import workspace

_MAX_WAIT_SECONDS = (2**31 - 1) // 1000


def run_command(
    name: ProcessorName, processor: CommandProcessor, batch: Sequence[RecordDetails]
) -> Result[dict[RecordId, RecordUpdate]]:
    """Run one command in the configuration root. Only a successful exit can supply decisions."""
    first = batch[0]
    project = workspace.get()
    relation = project.get_relation(project.checks[first.check].relation).id
    data = "".join(
        json.dumps({**record.model_dump(mode="json"), "relation": relation}, ensure_ascii=False) + "\n"
        for record in batch
    ).encode("utf-8")

    # TODO: Use llm_tool_cli when it supports a working directory, byte streams and a per-command timeout.
    try:
        process = subprocess.Popen(  # noqa: S603
            processor.command,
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
            stdout, stderr = _communicate(process, data, processor.timeout)
        except subprocess.TimeoutExpired as error:
            process.kill()
            assert processor.timeout is not None
            timeout = ProcessorTimedOut(
                check=first.check, processor=name, record_id=first.record_id, timeout=processor.timeout
            )
            return Err([timeout.with_cause(error)])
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
    return _parse_response(stdout, name, processor, batch)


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


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Prevent ambiguous decisions when the JSON decoder would silently keep the last value."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def _parse_response(
    stdout: bytes, name: ProcessorName, processor: CommandProcessor, batch: Sequence[RecordDetails]
) -> Result[dict[RecordId, RecordUpdate]]:
    """Require one unambiguous decision per dispatched ID in any order."""

    def invalid(reason: str) -> InvalidProcessorResponse:
        return InvalidProcessorResponse(
            check=batch[0].check, processor=name, record_id=batch[0].record_id, reason=reason
        )

    expected = {record.record_id for record in batch}
    decisions: dict[RecordId, RecordUpdate] = {}
    for number, line in enumerate(io.BytesIO(stdout), start=1):
        try:
            data = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_fields)
            decision = CommandDecision.model_validate(data, strict=True)
            if decision.report is not None:
                # Escaped unpaired surrogates survive JSON decoding but cannot be stored as UTF-8.
                decision.report.encode("utf-8")
        except json.JSONDecodeError as error:
            return Err([invalid(f"line {number}, column {error.colno}: {error.msg}").with_cause(error)])
        except pydantic.ValidationError as error:
            issue = error.errors(include_input=False, include_url=False)[0]
            location = repr(issue["loc"][0]) if issue["loc"] else "decision"
            return Err([invalid(f"line {number}, {location}: {issue['msg']}").with_cause(error)])
        except (ValueError, RecursionError) as error:
            return Err([invalid(f"line {number}: {error}").with_cause(error)])

        record_id = decision.record_id
        if record_id not in expected:
            return Err([invalid(f"line {number}: unexpected record_id {record_id}")])
        if record_id in decisions:
            return Err([invalid(f"line {number}: duplicate record_id {record_id}")])
        if decision.status not in processor.output:
            return Err([invalid(f"line {number}: status {decision.status!r} is outside the processor's output")])
        decisions[record_id] = decision.status, decision.report

    if len(decisions) != len(expected):
        return Err([invalid(f"missing decisions for record IDs {sorted(expected.difference(decisions))}")])
    return Ok(decisions)
