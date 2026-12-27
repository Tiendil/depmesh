from datetime import timedelta

import pytest

from depmesh.checks.entities import CheckName, ProcessorKind, ProcessorName, RecordId
from depmesh.processing.errors import (
    InvalidProcessorResponse,
    ProcessorFailed,
    ProcessorStartFailed,
    ProcessorTimedOut,
    UnsupportedProcessor,
)


class TestUnsupportedProcessor:
    def test_as_record__identifies_the_selected_processor_and_record(self) -> None:
        error = UnsupportedProcessor(
            check=CheckName("audit"),
            processor=ProcessorName("review"),
            processor_kind=ProcessorKind.codex,
            record_id=RecordId(17),
        )

        record = error.as_record()
        assert record["code"] == "unsupported_processor"
        assert record["check"] == "audit"
        assert record["processor"] == "review"
        assert record["processor_kind"] == "codex"
        assert record["record_id"] == 17
        assert all(value in error.format_message() for value in ("audit", "review", "codex", "17"))
        assert error.ways_to_fix


class TestProcessorStartFailed:
    def test_as_record__reports_the_start_failure(self) -> None:
        error = ProcessorStartFailed(
            check=CheckName("audit"), processor=ProcessorName("review"), record_id=RecordId(17), reason="denied"
        )

        record = error.as_record()
        assert (record["code"], record["reason"]) == ("processor_start_failed", "denied")
        assert all(value in error.format_message() for value in ("audit", "review", "17", "denied"))


class TestProcessorFailed:
    @pytest.mark.parametrize(
        ("stderr", "metadata"),
        [("first\nsecond", '"first\\nsecond"'), ('"quoted"', '"\\"quoted\\""')],
    )
    def test_serialize_stderr__preserves_diagnostics_on_one_metadata_line(self, stderr: str, metadata: str) -> None:
        error = ProcessorFailed(
            check=CheckName("audit"),
            processor=ProcessorName("review"),
            record_id=RecordId(17),
            returncode=9,
            stderr=stderr,
        )

        assert error.as_record()["stderr"] == metadata
        assert error.stderr == stderr
        assert error.format_message().isprintable()

    def test_as_record__reports_the_exit_code_and_stderr(self) -> None:
        error = ProcessorFailed(
            check=CheckName("audit"),
            processor=ProcessorName("review"),
            record_id=RecordId(17),
            returncode=9,
            stderr="failed",
        )

        record = error.as_record()
        assert (record["code"], record["returncode"], record["stderr"]) == ("processor_failed", 9, "failed")
        assert all(value in error.format_message() for value in ("audit", "review", "17", "9"))


class TestProcessorTimedOut:
    def test_as_record__identifies_the_timed_out_batch(self) -> None:
        error = ProcessorTimedOut(
            check=CheckName("audit"),
            processor=ProcessorName("review"),
            record_id=RecordId(17),
            timeout=timedelta(seconds=5),
        )

        record = error.as_record()
        assert record["code"] == "processor_timed_out"
        assert (record["check"], record["processor"], record["record_id"]) == ("audit", "review", 17)
        assert all(value in error.format_message() for value in ("audit", "review", "17"))


class TestInvalidProcessorResponse:
    def test_as_record__identifies_why_the_response_was_rejected(self) -> None:
        error = InvalidProcessorResponse(
            check=CheckName("audit"), processor=ProcessorName("review"), record_id=RecordId(17), reason="invalid ID"
        )

        record = error.as_record()
        assert (record["code"], record["reason"]) == ("invalid_processor_response", "invalid ID")
        assert all(value in error.format_message() for value in ("audit", "review", "17", "invalid ID"))
