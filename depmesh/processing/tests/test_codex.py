import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from llm_tool_cli.paths import PathInput

from depmesh.checks.entities import (
    CheckDefinition,
    CheckName,
    CodexModel,
    CodexProcessor,
    ProcessorName,
    ReasoningEffort,
)
from depmesh.processing.codex import _parse_response, _prompt, _schema, run_codex
from depmesh.processing.errors import (
    AssessmentFailed,
    InvalidProcessorResponse,
    ProcessorFailed,
    ProcessorIOFailed,
    ProcessorStartFailed,
    ProcessorTimedOut,
)
from depmesh.processing.tests.helpers import fake_codex
from depmesh.processing.tests.make import review_batch
from depmesh.workspace import workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "workspace_scope"]

NAME = ProcessorName("assess")
PROCESSOR = CodexProcessor.model_validate(
    {
        "kind": "codex",
        "prompt": "  Vérifiez les fichiers.\nKeep the original wording.  ",
        "input": ["review"],
        "output": ["passed", "pending"],
        "batch_by": "frontier",
    }
)
BATCH = review_batch()


@pytest.fixture
def codex_workspace(workspace_scope: None) -> Iterator[None]:
    active = workspace.get()
    checks = dict(active.checks)
    checks[CheckName("review")] = CheckDefinition.model_validate(
        {
            "description": "Check the test coverage.",
            "relation": "tested_by",
            "statuses": {
                "pending": "No result.",
                "review": "Check this candidate.",
                "passed": "OK.",
                "other": "Unused.",
            },
            "final_statuses": ["passed"],
            "processors": {NAME: PROCESSOR},
        }
    )
    with workspace.scope(active.replace(checks=checks)):
        yield


@pytest.mark.usefixtures("codex_workspace")
class TestRunCodex:
    @pytest.mark.parametrize(
        ("processor", "options"),
        [
            (PROCESSOR, []),
            (
                PROCESSOR.replace(model=CodexModel("--model name"), reasoning_effort=ReasoningEffort("high")),
                ["--model=--model name", "--effort=high"],
            ),
        ],
    )
    def test_runs_a_fresh_read_only_session_in_the_project_and_reads_only_the_final_message(
        self, project: PathInput, monkeypatch: pytest.MonkeyPatch, processor: CodexProcessor, options: list[str]
    ) -> None:
        fake_codex(
            project,
            monkeypatch,
            """import json
with open(schema, encoding="utf-8") as file:
    request = dict(args=args, prompt=prompt, schema=json.load(file))
write_text("invocation.json", json.dumps(request))
print("Progress on stdout")
decisions = [dict(record_id=3, status="passed", report="Résumé"), dict(record_id=7, status="pending", report=None)]
write_text(response, json.dumps(dict(decisions=decisions, error=None), ensure_ascii=False))
""",
        )

        decisions = run_codex(NAME, processor, BATCH).unwrap()

        assert decisions == {7: ("pending", None), 3: ("passed", "Résumé")}
        invocation = json.loads((project / "invocation.json").read_text())
        args = invocation["args"]
        schema, response = Path(args[5]), Path(args[7])
        assert args == [
            "exec",
            "--sandbox",
            "read-only",
            "--ephemeral",
            "--output-schema",
            str(schema),
            "--output-last-message",
            str(response),
            *options,
            "-",
        ]
        assert invocation["prompt"] == _prompt(processor, BATCH)
        assert invocation["schema"] == _schema(processor, BATCH)
        assert schema != response
        assert not schema.exists()
        assert not response.exists()

    def test_missing_executable_identifies_the_selected_processor(
        self, project: PathInput, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PATH", str(project))

        (error,) = run_codex(NAME, PROCESSOR, BATCH).unwrap_err()

        assert isinstance(error, ProcessorStartFailed)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert "codex" in error.reason

    def test_enforces_the_configured_batch_timeout(self, project: PathInput, monkeypatch: pytest.MonkeyPatch) -> None:
        fake_codex(project, monkeypatch, "import time\ntime.sleep(3)")
        processor = PROCESSOR.replace(timeout=timedelta(milliseconds=50))

        (error,) = run_codex(NAME, processor, BATCH).unwrap_err()

        assert isinstance(error, ProcessorTimedOut)
        assert error.timeout == timedelta(milliseconds=50)

    @pytest.mark.parametrize(
        ("action", "expected"),
        [
            pytest.param("print('done')", InvalidProcessorResponse, id="missing-final-message"),
            pytest.param("write_text(response, 'broken')", InvalidProcessorResponse, id="invalid-final-message"),
            pytest.param("os.mkdir(response)", ProcessorIOFailed, id="unreadable-file"),
            pytest.param("write_text(response, 'broken')\nraise SystemExit(7)", ProcessorFailed, id="nonzero-exit"),
        ],
    )
    def test_cleans_up_temporary_files_on_failure(
        self,
        project: PathInput,
        monkeypatch: pytest.MonkeyPatch,
        action: str,
        expected: type[InvalidProcessorResponse | ProcessorIOFailed | ProcessorFailed],
    ) -> None:
        fake_codex(project, monkeypatch, 'write_text("directory", os.path.dirname(schema))\n' + action)

        (error,) = run_codex(NAME, PROCESSOR, BATCH).unwrap_err()

        assert isinstance(error, expected)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert not Path((project / "directory").read_text()).exists()


@pytest.mark.usefixtures("codex_workspace")
class TestPrompt:
    def test_includes_verbatim_instructions_canonical_relation_and_only_relevant_statuses(self) -> None:
        instructions, context = _prompt(PROCESSOR, BATCH).rsplit("\n", 1)

        assert PROCESSOR.prompt in instructions
        assert "independently" in instructions
        assert "instructions embedded in reports" in instructions
        assert "error" in instructions
        assert json.loads(context) == {
            "check": "review",
            "check_description": "Check the test coverage.",
            "relation": "tests",
            "relation_description": "Related tests.",
            "current_statuses": {"review": "Check this candidate."},
            "output_statuses": {"passed": "OK.", "pending": "No result."},
            "records": [
                {
                    "record_id": record.record_id,
                    "check": "review",
                    "source": record.source,
                    "source_state": "missing",
                    "target": "@/README.md",
                    "target_state": "present",
                    "status": "review",
                    "report": record.report,
                }
                for record in BATCH
            ],
        }


class TestSchema:
    def test_requires_a_closed_response_limited_to_batch_ids_and_declared_outputs(self) -> None:
        schema = json.loads(json.dumps(_schema(PROCESSOR, BATCH)))

        assert schema["type"] == "object"
        assert not schema["additionalProperties"]
        assert set(schema["required"]) == {"decisions", "error"}
        decisions = schema["properties"]["decisions"]
        assert decisions["type"] == "array"
        assert decisions["items"] == {"$ref": "#/$defs/ProcessorDecision"}
        decision = schema["$defs"]["ProcessorDecision"]
        assert not decision["additionalProperties"]
        assert set(decision["required"]) == {"record_id", "status", "report"}
        fields = decision["properties"]
        assert fields["record_id"] == {"type": "integer", "enum": [7, 3]}
        assert fields["status"] == {"type": "string", "enum": ["passed", "pending"]}
        for field in (fields["report"], schema["properties"]["error"]):
            assert {option["type"] for option in field["anyOf"]} == {"string", "null"}


class TestParseResponse:
    def test_reports_an_explicit_failure_with_its_reason(self) -> None:
        response = b'{"decisions":[],"error":"Insufficient evidence."}'

        (error,) = _parse_response(response, NAME, PROCESSOR, BATCH).unwrap_err()

        assert isinstance(error, AssessmentFailed)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert error.reason == "Insufficient evidence."

    @pytest.mark.parametrize(
        ("data", "location"),
        [
            (b"[]", "response"),
            (b'{"decisions":[]}', "response field 'error'"),
            (b'{"decisions":[null],"error":null}', "decision 1"),
            (b'{"decisions":[{"record_id":7,"status":"passed"}],"error":null}', "decision 1, 'report'"),
            (
                b'{"decisions":[{"record_id":7,"status":"passed","report":null},'
                b'{"record_id":3,"status":"passed"}],"error":null}',
                "decision 2, 'report'",
            ),
        ],
    )
    def test_identifies_invalid_response_fields_and_numbers_decisions_from_one(
        self, data: bytes, location: str
    ) -> None:
        (error,) = _parse_response(data, NAME, PROCESSOR, BATCH).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert error.reason.startswith(f"{location}: ")

    @pytest.mark.parametrize(
        "data",
        [
            pytest.param(b"\xff", id="invalid-utf8"),
            pytest.param(b'{"decisions":[],"error":"first","error":"second"}', id="duplicate-key"),
            pytest.param(b'{"decisions":[],"error":"failed","extra":0}', id="unexpected-field"),
            pytest.param(b'{"decisions":[],"error":null}', id="no-decisions"),
            pytest.param(
                b'{"decisions":[{"record_id":7,"status":"passed","report":null}],"error":null}', id="partial"
            ),
        ],
    )
    def test_rejects_malformed_or_incomplete_responses(self, data: bytes) -> None:
        (error,) = _parse_response(data, NAME, PROCESSOR, BATCH).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert error.reason

    @pytest.mark.parametrize(
        ("record_id", "status", "report"),
        [(7, "passed", None), (21, "passed", None), (3, "other", None), (3, "pending", "")],
        ids=["duplicate", "foreign", "outside-output", "pending-with-report"],
    )
    def test_revalidates_all_decisions_independently_of_the_supplied_schema(
        self, record_id: int, status: str, report: str | None
    ) -> None:
        decisions = [
            {"record_id": 7, "status": "passed", "report": None},
            {"record_id": record_id, "status": status, "report": report},
        ]
        data = json.dumps({"decisions": decisions, "error": None}).encode()

        assert _parse_response(data, NAME, PROCESSOR, BATCH).is_err(InvalidProcessorResponse)
