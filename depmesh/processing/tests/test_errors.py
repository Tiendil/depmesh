from datetime import timedelta

import pytest

from depmesh.checks.entities import ActionRequestId, CheckName, ProcessorName, RecordId
from depmesh.processing.errors import (
    ActionRequestContinuationFailed,
    AssessmentFailed,
    InvalidProcessorResponse,
    ProcessorExecutionFailed,
    ProcessorFailed,
    ProcessorIOFailed,
    ProcessorStartFailed,
    ProcessorTimedOut,
)


class TestActionRequestContinuationFailed:
    def test_as_record__identifies_the_saved_decision_and_how_to_resume(self) -> None:
        error = ActionRequestContinuationFailed(action_request_id=ActionRequestId.build(42))

        record = error.as_record()

        assert record["code"] == "action_request_continuation_failed"
        assert record["action_request_id"] == "AR-42-Q"
        assert "AR-42-Q" in error.format_message()
        assert "saved" in error.format_message()
        assert any("checks process" in hint for hint in error.ways_to_fix)


class TestAssessmentFailed:
    def test_as_record__identifies_the_selected_processor_and_record(self) -> None:
        error = AssessmentFailed(
            check=CheckName("audit"),
            processor=ProcessorName("review"),
            reason="Missing data.",
            record_id=RecordId(17),
        )

        record = error.as_record()
        assert record["code"] == "assessment_failed"
        assert record["check"] == "audit"
        assert record["processor"] == "review"
        assert record["reason"] == "Missing data."
        assert record["record_id"] == "CR-17-r"
        assert all(value in error.format_message() for value in ("audit", "review", "Missing data.", "CR-17-r"))
        assert error.ways_to_fix


class TestProcessorExecutionFailed:
    def test_as_record__identifies_the_failing_processor_and_reason(self) -> None:
        error = ProcessorExecutionFailed(
            check=CheckName("audit"), processor=ProcessorName("review"), record_id=RecordId(17), reason="crashed"
        )

        record = error.as_record()
        assert (record["code"], record["reason"]) == ("processor_execution_failed", "crashed")
        assert all(value in error.format_message() for value in ("audit", "review", "CR-17-r", "crashed"))


class TestProcessorIOFailed:
    def test_as_record__reports_the_file_error(self) -> None:
        error = ProcessorIOFailed(
            check=CheckName("audit"), processor=ProcessorName("review"), record_id=RecordId(17), reason="denied"
        )

        record = error.as_record()
        assert (record["code"], record["reason"]) == ("processor_io_failed", "denied")
        assert all(value in error.format_message() for value in ("audit", "review", "CR-17-r", "denied"))
        assert error.ways_to_fix


class TestProcessorStartFailed:
    def test_as_record__reports_the_start_failure(self) -> None:
        error = ProcessorStartFailed(
            check=CheckName("audit"), processor=ProcessorName("review"), record_id=RecordId(17), reason="denied"
        )

        record = error.as_record()
        assert (record["code"], record["reason"]) == ("processor_start_failed", "denied")
        assert all(value in error.format_message() for value in ("audit", "review", "CR-17-r", "denied"))


class TestProcessorError:
    @pytest.mark.parametrize(
        ("stderr", "metadata"),
        [("first\nsecond", '"first\\nsecond"'), ('"quoted"', '"\\"quoted\\""')],
    )
    def test_serialize_diagnostic__keeps_stderr_and_reason_on_one_line(self, stderr: str, metadata: str) -> None:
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

        assessment = AssessmentFailed(
            check=error.check, processor=error.processor, record_id=error.record_id, reason=stderr
        )
        assert assessment.as_record()["reason"] == metadata
        assert assessment.reason == stderr
        assert assessment.format_message().isprintable()


class TestProcessorFailed:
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
        assert all(value in error.format_message() for value in ("audit", "review", "CR-17-r", "9"))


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
        assert (record["check"], record["processor"], record["record_id"]) == ("audit", "review", "CR-17-r")
        assert all(value in error.format_message() for value in ("audit", "review", "CR-17-r"))


class TestInvalidProcessorResponse:
    def test_as_record__identifies_why_the_response_was_rejected(self) -> None:
        error = InvalidProcessorResponse(
            check=CheckName("audit"), processor=ProcessorName("review"), record_id=RecordId(17), reason="invalid ID"
        )

        record = error.as_record()
        assert (record["code"], record["reason"]) == ("invalid_processor_response", "invalid ID")
        assert all(value in error.format_message() for value in ("audit", "review", "CR-17-r", "invalid ID"))
