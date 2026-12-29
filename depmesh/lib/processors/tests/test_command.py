import json
import sys
from datetime import timedelta

import pydantic
import pytest
from llm_tool_cli.paths import PathInput

from depmesh.checks.entities import BatchPolicy, ProcessorName
from depmesh.lib.processors.command import CommandDecision, Config, _parse_response, run
from depmesh.lib.processors.tests.make import review_batch
from depmesh.processing.errors import InvalidProcessorResponse, ProcessorTimedOut
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "workspace_scope"]

NAME = ProcessorName("assess")
COMMAND = {"kind": "command", "input": ["pending"], "output": ["passed", "failed"], "command": ["tool"]}
PROCESSOR = Config.model_validate(
    {"kind": "command", "command": ["./missing"], "input": ["review"], "output": ["passed", "pending"]}
)
BATCH = review_batch()


class TestConfig:
    def test_model_validate__preserves_arguments_and_applies_batch_defaults(self) -> None:
        processor = Config.model_validate({**COMMAND, "command": ["./tool", "", " --arg ", "--arg"]})

        assert processor.kind == "command"
        assert processor.command == ("./tool", "", " --arg ", "--arg")
        assert processor.batch_by == BatchPolicy.pair
        assert processor.max_batch_size is None
        assert processor.timeout is None

    @pytest.mark.parametrize(
        ("timeout", "expected"), [("1m0.5s", timedelta(seconds=60.5)), ("24d", timedelta(days=24))]
    )
    def test_model_validate__accepts_batch_timeouts_up_to_24_days(self, timeout: str, expected: timedelta) -> None:
        processor = Config.model_validate({**COMMAND, "timeout": timeout})

        assert processor.timeout == expected

    def test_model_validate__rejects_timeouts_above_24_days(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({**COMMAND, "timeout": "24d1us"})

        (error,) = caught.value.errors()
        assert error["loc"] == ("timeout",)
        assert "24 days" in error["msg"]

    @pytest.mark.parametrize("value", ["", "0s", "-1s", "1ns", "1", 1, True])
    def test_model_validate__rejects_invalid_timeouts(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({**COMMAND, "timeout": value})

        (error,) = caught.value.errors()
        assert error["loc"] == ("timeout",)

    @pytest.mark.parametrize("command", ["tool", [], ["", "arg"], ["tool", 1]])
    def test_model_validate__requires_an_executable_and_string_arguments(self, command: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({**COMMAND, "command": command})

    @pytest.mark.parametrize("extra", [{"prompt": "Review."}, {"model": "small"}, {"reasoning_effort": "high"}])
    def test_model_validate__rejects_codex_settings(self, extra: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({**COMMAND, **extra})


class TestCommandDecision:
    @pytest.mark.parametrize("status", ["pending", " Passed "])
    def test_validate_report__accepts_an_omitted_report_and_rejects_explicit_null(self, status: str) -> None:
        decision = CommandDecision.model_validate({"record_id": "CR-1-b", "status": status})

        assert (decision.record_id, decision.status, decision.report) == (1, status, None)
        with pytest.raises(pydantic.ValidationError):
            CommandDecision.model_validate({"record_id": "CR-1-b", "status": status, "report": None})


@pytest.mark.usefixtures("workspace_scope")
class TestRun:
    @pytest.mark.parametrize("timeout", [None, timedelta(days=24)], ids=["unbounded", "maximum"])
    def test_sends_stored_states_and_reports_in_batch_order_and_accepts_reversed_decisions(
        self, project: PathInput, timeout: timedelta | None
    ) -> None:
        script = """import sys
from pathlib import Path

Path("request.jsonl").write_bytes(sys.stdin.buffer.read())
print('{"record_id":"CR-3-d","status":"passed","report":"Résumé"}')
print('{"record_id":"CR-7-h","status":"pending"}')
"""
        processor = PROCESSOR.replace(command=(sys.executable, "-c", script), timeout=timeout)

        decisions = run(NAME, processor, BATCH).unwrap()

        assert [(decision.record_id, decision.status, decision.report) for decision in decisions] == [
            (3, "passed", "Résumé"),
            (7, "pending", None),
        ]
        data = (project / "request.jsonl").read_bytes()
        assert data.endswith(b"\n")
        assert [json.loads(line.decode("utf-8")) for line in data.splitlines()] == [
            {
                "record_id": record_id,
                "check": "review",
                "relation": "docs",
                "source": row.source,
                "source_state": "missing",
                "target": "@/README.md",
                "target_state": "present",
                "status": "review",
                "report": row.report,
            }
            for row, record_id in zip(BATCH, ("CR-7-h", "CR-3-d"), strict=True)
        ]

    def test_enforces_a_per_batch_timeout(self) -> None:
        processor = PROCESSOR.replace(
            command=(sys.executable, "-c", "import time\ntime.sleep(3)"), timeout=timedelta(milliseconds=50)
        )

        (error,) = run(NAME, processor, BATCH).unwrap_err()

        assert isinstance(error, ProcessorTimedOut)
        assert error.timeout == timedelta(milliseconds=50)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)


FIRST_LINE = b'{"record_id":"CR-7-h","status":"passed"}\n'
SECOND_LINE = b'{"record_id":"CR-3-d","status":"passed"}'


class TestParseResponse:
    def test_malformed_json_identifies_only_the_offending_line(self) -> None:
        (error,) = _parse_response(FIRST_LINE + b"not JSON", NAME, BATCH[0]).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert "line 2" in error.reason
        assert "line 1" not in error.reason

    @pytest.mark.parametrize("terminator", [b"", b"\n", b"\r\n"])
    def test_accepts_one_decision_per_record_in_any_order(self, terminator: bytes) -> None:
        output = b'{"record_id":"CR-3-d","status":"passed","report":""}\r\n{"record_id":"CR-7-h","status":"pending"}'

        result = _parse_response(output + terminator, NAME, BATCH[0])

        assert [(decision.record_id, decision.status, decision.report) for decision in result.unwrap()] == [
            (3, "passed", ""),
            (7, "pending", None),
        ]

    @pytest.mark.parametrize("record_id", [3, "AR-3-d", "CR-3-e"])
    def test_rejects_an_invalid_record_id_after_a_valid_decision(self, record_id: object) -> None:
        second = json.dumps({"record_id": record_id, "status": "passed"}).encode()

        (error,) = _parse_response(FIRST_LINE + second, NAME, BATCH[0]).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert "line 2" in error.reason
        assert "record_id" in error.reason

    @pytest.mark.parametrize(
        "output",
        [
            pytest.param(
                FIRST_LINE + b'{"record_id":"CR-7-h","record_id":"CR-3-d","status":"passed"}', id="duplicate-key"
            ),
            pytest.param(FIRST_LINE + b'{"record_id":"CR-3-d","status":"passed","report":"\xff"}', id="invalid-utf8"),
            pytest.param(FIRST_LINE + b'{"record_id":"CR-3-d","status":"passed","report":"\\ud800"}', id="surrogate"),
            pytest.param(FIRST_LINE + b"\n" + SECOND_LINE, id="blank-line"),
            pytest.param(FIRST_LINE + b"[]", id="non-object"),
        ],
    )
    def test_rejects_the_entire_response(self, output: bytes) -> None:
        (error,) = _parse_response(output, NAME, BATCH[0]).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert error.reason
