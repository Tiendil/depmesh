import json
import subprocess  # noqa: S404
import sys
from datetime import timedelta

import pytest
from llm_tool_cli.paths import PathInput, ProjectPathId
from pytest_mock import MockerFixture

from depmesh.checks.entities import (
    CheckName,
    CheckReport,
    CheckStatus,
    CommandProcessor,
    ProcessorName,
    RecordDetails,
    RecordId,
)
from depmesh.domain.entities import FileState
from depmesh.processing.command import _communicate, _parse_response, _unique_fields, run_command
from depmesh.processing.errors import (
    InvalidProcessorResponse,
    ProcessorFailed,
    ProcessorStartFailed,
    ProcessorTimedOut,
)
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "workspace_scope"]

NAME = ProcessorName("assess")
PROCESSOR = CommandProcessor.model_validate(
    {"kind": "command", "command": ["./missing"], "input": ["review"], "output": ["passed", "pending"]}
)
FIRST = RecordDetails(
    record_id=RecordId(7),
    check=CheckName("review"),
    source=ProjectPathId("@/src/é.py"),
    source_state=FileState.missing,
    target=ProjectPathId("@/README.md"),
    target_state=FileState.present,
    status=CheckStatus("review"),
    report=CheckReport("Check.\n"),
)
SECOND = FIRST.replace(record_id=RecordId(3), source=ProjectPathId("@/src/module.py"), report=None)
BATCH = (FIRST, SECOND)


@pytest.mark.usefixtures("workspace_scope")
class TestRunCommand:
    @pytest.mark.parametrize("timeout", [None, timedelta(days=30)], ids=["unbounded", "beyond-poll-limit"])
    def test_sends_stored_states_and_reports_in_batch_order_and_accepts_reversed_decisions(
        self, project: PathInput, timeout: timedelta | None
    ) -> None:
        script = """import sys
from pathlib import Path

Path("request.jsonl").write_bytes(sys.stdin.buffer.read())
print('{"record_id":3,"status":"passed","report":"Résumé"}')
print('{"record_id":7,"status":"pending"}')
"""
        processor = PROCESSOR.replace(command=(sys.executable, "-c", script), timeout=timeout)

        decisions = run_command(NAME, processor, BATCH).unwrap()

        assert decisions == {7: ("pending", None), 3: ("passed", "Résumé")}
        data = (project / "request.jsonl").read_bytes()
        assert data.endswith(b"\n")
        assert [json.loads(line.decode("utf-8")) for line in data.splitlines()] == [
            {
                "record_id": row.record_id,
                "check": "review",
                "relation": "docs",
                "source": row.source,
                "source_state": "missing",
                "target": "@/README.md",
                "target_state": "present",
                "status": "review",
                "report": row.report,
            }
            for row in BATCH
        ]

    @pytest.mark.parametrize("program", ["./missing", "invalid\x00path"])
    def test_reports_start_failure(self, program: str) -> None:
        processor = PROCESSOR.replace(command=(program,))

        (error,) = run_command(NAME, processor, BATCH).unwrap_err()

        assert isinstance(error, ProcessorStartFailed)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert error.reason

    def test_nonzero_exit_precedes_response_errors_and_reports_stderr(self) -> None:
        script = "import sys\nprint('invalid')\nprint('échec', file=sys.stderr, end='')\nraise SystemExit(7)"
        processor = PROCESSOR.replace(command=(sys.executable, "-c", script))

        (error,) = run_command(NAME, processor, BATCH).unwrap_err()

        assert isinstance(error, ProcessorFailed)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert (error.returncode, error.stderr) == (7, "échec")

    def test_enforces_a_per_batch_timeout(self) -> None:
        processor = PROCESSOR.replace(
            command=(sys.executable, "-c", "import time\ntime.sleep(3)"), timeout=timedelta(milliseconds=50)
        )

        (error,) = run_command(NAME, processor, BATCH).unwrap_err()

        assert isinstance(error, ProcessorTimedOut)
        assert error.timeout == timedelta(milliseconds=50)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)


class TestCommunicate:
    def test_continues_waiting_without_resending_the_request(self, mocker: MockerFixture) -> None:
        mocker.patch("depmesh.processing.command._MAX_WAIT_SECONDS", 2)
        process = mocker.Mock(spec=subprocess.Popen)
        process.communicate.side_effect = [subprocess.TimeoutExpired("tool", 2), (b"output", b"diagnostic")]

        assert _communicate(process, b"request", timedelta(seconds=3)) == (b"output", b"diagnostic")
        assert process.communicate.call_args_list == [mocker.call(b"request", timeout=2), mocker.call(None, timeout=1)]


class TestUniqueFields:
    def test_preserves_fields_with_distinct_names(self) -> None:
        assert _unique_fields([("Status", 1), ("status", 2)]) == {"Status": 1, "status": 2}

    def test_rejects_repeated_names_even_when_the_values_match(self) -> None:
        with pytest.raises(ValueError, match="duplicate"):
            _unique_fields([("status", "passed"), ("status", "passed")])


FIRST_LINE = b'{"record_id":7,"status":"passed"}\n'
SECOND_LINE = b'{"record_id":3,"status":"passed"}'


class TestParseResponse:
    def test_empty_output_identifies_all_missing_records(self) -> None:
        (error,) = _parse_response(b"", NAME, PROCESSOR, BATCH).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert all(fragment in error.reason for fragment in ("missing", "3", "7"))
        assert "line" not in error.reason

    def test_malformed_json_identifies_only_the_offending_line(self) -> None:
        (error,) = _parse_response(FIRST_LINE + b"not JSON", NAME, PROCESSOR, BATCH).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert "line 2" in error.reason
        assert "line 1" not in error.reason

    @pytest.mark.parametrize("terminator", [b"", b"\n", b"\r\n"])
    def test_accepts_one_decision_per_record_in_any_order(self, terminator: bytes) -> None:
        output = b'{"record_id":3,"status":"passed","report":""}\r\n{"record_id":7,"status":"pending"}'

        result = _parse_response(output + terminator, NAME, PROCESSOR, BATCH)

        assert result.unwrap() == {7: ("pending", None), 3: ("passed", "")}

    @pytest.mark.parametrize(
        "output",
        [
            pytest.param(FIRST_LINE, id="missing"),
            pytest.param(FIRST_LINE + FIRST_LINE + SECOND_LINE, id="duplicate"),
            pytest.param(FIRST_LINE + b'{"record_id":5,"status":"passed"}\n' + SECOND_LINE, id="foreign"),
            pytest.param(FIRST_LINE + b'{"record_id":3,"status":"failed"}', id="undeclared-output"),
            pytest.param(FIRST_LINE + b'{"record_id":3,"status":"passed "}', id="extra-space"),
            pytest.param(FIRST_LINE + b'{"record_id":7,"record_id":3,"status":"passed"}', id="duplicate-key"),
            pytest.param(FIRST_LINE + b'{"record_id":3,"status":"passed","report":"\xff"}', id="invalid-utf8"),
            pytest.param(FIRST_LINE + b'{"record_id":3,"status":"passed","report":"\\ud800"}', id="surrogate"),
            pytest.param(FIRST_LINE + b"\n" + SECOND_LINE, id="blank-line"),
            pytest.param(FIRST_LINE + b"[]", id="non-object"),
        ],
    )
    def test_rejects_the_entire_response(self, output: bytes) -> None:
        (error,) = _parse_response(output, NAME, PROCESSOR, BATCH).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert error.reason
