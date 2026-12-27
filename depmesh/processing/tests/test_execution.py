import subprocess  # noqa: S404
import sys
from datetime import timedelta

import pytest
from pytest_mock import MockerFixture

from depmesh.checks.entities import CheckStatus, CommandProcessor, ProcessorName, RecordId
from depmesh.processing.entities import ProcessorDecision
from depmesh.processing.errors import InvalidProcessorResponse, ProcessorFailed, ProcessorStartFailed
from depmesh.processing.execution import _communicate, collect_decisions, execute, unique_fields
from depmesh.processing.tests.make import review_batch
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "workspace_scope"]

NAME = ProcessorName("assess")
BATCH = review_batch()


@pytest.mark.usefixtures("workspace_scope")
class TestExecute:
    def test_returns_stdout_as_bytes_without_decoding_or_mixing_in_stderr(self) -> None:
        script = "import sys\nprint('log', file=sys.stderr)\nsys.stdout.buffer.write(sys.stdin.buffer.read())"

        output = execute(NAME, BATCH[0], (sys.executable, "-c", script), b"\xff\n", None)

        assert output.unwrap() == b"\xff\n"

    @pytest.mark.parametrize("program", ["./missing", "invalid\x00path"])
    def test_reports_start_failure(self, program: str) -> None:
        (error,) = execute(NAME, BATCH[0], (program,), b"", None).unwrap_err()

        assert isinstance(error, ProcessorStartFailed)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert error.reason

    def test_nonzero_exit_precedes_response_errors_and_reports_stderr(self) -> None:
        script = "import sys\nprint('invalid')\nprint('échec', file=sys.stderr, end='')\nraise SystemExit(7)"

        (error,) = execute(NAME, BATCH[0], (sys.executable, "-c", script), b"", None).unwrap_err()

        assert isinstance(error, ProcessorFailed)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert (error.returncode, error.stderr) == (7, "échec")


class TestCommunicate:
    def test_continues_waiting_without_resending_the_request(self, mocker: MockerFixture) -> None:
        mocker.patch("depmesh.processing.execution._MAX_WAIT_SECONDS", 2)
        process = mocker.Mock(spec=subprocess.Popen)
        process.communicate.side_effect = [subprocess.TimeoutExpired("tool", 2), (b"output", b"diagnostic")]

        assert _communicate(process, b"request", timedelta(seconds=3)) == (b"output", b"diagnostic")
        assert process.communicate.call_args_list == [mocker.call(b"request", timeout=2), mocker.call(None, timeout=1)]


class TestUniqueFields:
    def test_preserves_fields_with_distinct_names(self) -> None:
        assert unique_fields([("Status", 1), ("status", 2)]) == {"Status": 1, "status": 2}

    def test_rejects_repeated_names_even_when_the_values_match(self) -> None:
        with pytest.raises(ValueError, match="duplicate"):
            unique_fields([("status", "passed"), ("status", "passed")])


class TestCollectDecisions:
    @pytest.mark.parametrize(
        ("record_id", "status", "reason"),
        [(7, "passed", "duplicate"), (9, "passed", "unexpected"), (3, "pending", "output")],
    )
    def test_invalid_decision_identifies_the_command_line_and_the_batch(
        self, record_id: int, status: str, reason: str
    ) -> None:
        command = CommandProcessor.model_validate(
            {"kind": "command", "command": ["assess"], "input": ["review"], "output": ["passed"]}
        )
        decisions = [
            ProcessorDecision(record_id=RecordId(7), status=CheckStatus("passed"), report=None),
            ProcessorDecision(record_id=RecordId(record_id), status=CheckStatus(status), report=None),
        ]

        (error,) = collect_decisions(NAME, command, BATCH, decisions).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert error.record_id == 7
        assert "line 2" in error.reason
        assert reason in error.reason
