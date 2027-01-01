import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths import PathInput

from depmesh.lib.processors.codex_cli import (
    CodexModel,
    CodexResponse,
    Config,
    ProcessorPrompt,
    ReasoningEffort,
    _parse_response,
    _prompt,
    _schema,
    run,
)
from depmesh.lib.processors.tests.make import review_batch
from depmesh.policies.entities import (
    PolicyDefinition,
    PolicyName,
    ProcessorName,
    StatusDescription,
    TaskReport,
    TaskStatus,
    parse_processor_prompt_template,
)
from depmesh.processing.errors import (
    AssessmentFailed,
    InvalidProcessorResponse,
    ProcessorFailed,
    ProcessorIOFailed,
    ProcessorPromptFailed,
    ProcessorStartFailed,
    ProcessorTimedOut,
)
from depmesh.processing.tests.helpers import fake_codex
from depmesh.workspace import workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "workspace_scope"]

NAME = ProcessorName("assess")
CODEX_CLI = {"kind": "codex_cli", "input": ["pending"], "output": ["passed", "failed"], "prompt": "Review."}
PROCESSOR = Config.model_validate(
    {
        "kind": "codex_cli",
        "prompt": "  Vérifiez les fichiers.\nKeep the original wording.  ",
        "input": ["review"],
        "output": ["passed", "pending"],
        "batch_by": "frontier",
    }
)
BATCH = review_batch()


class TestConfig:
    @pytest.mark.parametrize("prompt", ["  Compare.\nExplain.  ", " \n "])
    def test_model_validate__preserves_prompt(self, prompt: str) -> None:
        processor = Config.model_validate({**CODEX_CLI, "prompt": prompt})

        assert processor.kind == "codex_cli"
        assert processor.prompt == prompt
        assert processor.model is None
        assert processor.reasoning_effort is None
        assert processor.timeout is None

    def test_model_validate__preserves_model_and_effort_and_parses_batch_timeout(self) -> None:
        processor = Config.model_validate(
            {**CODEX_CLI, "model": "custom/model", "reasoning_effort": "future level", "timeout": "1m0.5s"}
        )

        assert (processor.model, processor.reasoning_effort) == ("custom/model", "future level")
        assert processor.timeout == timedelta(seconds=60.5)

    def test_model_validate__accepts_a_24_day_timeout(self) -> None:
        processor = Config.model_validate({**CODEX_CLI, "timeout": "24d"})

        assert processor.timeout == timedelta(days=24)

    def test_model_validate__rejects_timeouts_above_24_days(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({**CODEX_CLI, "timeout": "24d1us"})

        (error,) = caught.value.errors()
        assert error["loc"] == ("timeout",)
        assert "24 days" in error["msg"]

    @pytest.mark.parametrize("setting", ["model", "reasoning_effort"])
    @pytest.mark.parametrize("value", ["", " \t\n", 1, b"raw"])
    def test_model_validate__requires_nonblank_text_for_codex_options(self, setting: str, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({**CODEX_CLI, setting: value})

        (error,) = caught.value.errors()
        assert error["loc"] == (setting,)

    @pytest.mark.parametrize("prompt", ["", b"raw", 42, None])
    def test_model_validate__requires_a_nonempty_string_prompt(self, prompt: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({**CODEX_CLI, "prompt": prompt})

    @pytest.mark.parametrize("extra", [{"command": ["tool"]}, {"timeout": "0s"}, {"timeout": 1}, {"role": "reviewer"}])
    def test_model_validate__rejects_invalid_settings(self, extra: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({**CODEX_CLI, **extra})

        (error,) = caught.value.errors()
        assert error["loc"] == tuple(extra)


class TestCodexResponse:
    def test_validate_failure__preserves_the_explanation(self) -> None:
        response = CodexResponse.model_validate({"decisions": [], "error": " Missing\ninformation. "})

        assert response.error == " Missing\ninformation. "
        assert response.decisions == []

    @pytest.mark.parametrize(
        "data",
        [
            {"decisions": []},
            {"error": "Insufficient evidence."},
            {"decisions": [], "error": ""},
            {"decisions": [], "error": " \n\t"},
            {"decisions": [], "error": "\ud800"},
            {"decisions": [{"task_id": "T-1-b", "status": "passed", "report": None}], "error": "Cannot decide."},
        ],
    )
    def test_validate_failure__rejects_incomplete_ambiguous_or_invalid_failures(self, data: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError):
            CodexResponse.model_validate(data)


@pytest.fixture
def codex_cli_workspace(workspace_scope: None) -> Iterator[None]:
    active = workspace.get()
    policies = dict(active.policies)
    policies[PolicyName("review")] = PolicyDefinition.model_validate(
        {
            "description": "Check the test coverage.",
            "relation": "tested_by",
            "statuses": ["pending", "review", "passed", "other"],
            "processors": {
                "prepare": {"kind": "constant", "input": ["pending"], "output": ["review"]},
                NAME: PROCESSOR,
            },
        }
    )
    statuses = {
        **active.statuses,
        TaskStatus("review"): StatusDescription(" Check this candidate. "),
        TaskStatus("other"): StatusDescription("Unused."),
    }
    with workspace.scope(active.replace(policies=policies, statuses=statuses)):
        yield


@pytest.mark.usefixtures("codex_cli_workspace")
class TestRun:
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
    def test_runs_an_ephemeral_session_in_the_project_and_reads_only_the_final_message(
        self, project: PathInput, monkeypatch: pytest.MonkeyPatch, processor: Config, options: list[str]
    ) -> None:
        fake_codex(
            project,
            monkeypatch,
            """import json
with open(schema, encoding="utf-8") as file:
    request = dict(args=args, prompt=prompt, schema=json.load(file))
write_text("invocation.json", json.dumps(request))
print("Progress on stdout")
decisions = [
    dict(task_id="T-3-d", status="passed", report="Résumé"),
    dict(task_id="T-7-h", status="pending", report=None),
]
write_text(response, json.dumps(dict(decisions=decisions, error=None), ensure_ascii=False))
""",
        )

        decisions = run(NAME, processor, BATCH).unwrap()

        assert [(decision.task_id, decision.status, decision.report) for decision in decisions] == [
            (3, "passed", "Résumé"),
            (7, "pending", None),
        ]
        invocation = json.loads((project / "invocation.json").read_text())
        args = invocation["args"]
        schema, response = Path(args[3]), Path(args[5])
        assert args == [
            "exec",
            "--ephemeral",
            "--output-schema",
            str(schema),
            "--output-last-message",
            str(response),
            *options,
            "-",
        ]
        assert invocation["prompt"] == _prompt(NAME, processor, BATCH).unwrap()
        assert invocation["schema"] == _schema(processor, BATCH)
        assert schema != response
        assert not schema.exists()
        assert not response.exists()

    def test_formatting_failure_prevents_codex_startup(
        self, project: PathInput, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_codex(project, monkeypatch, 'write_text("started", "")')
        template = parse_processor_prompt_template("{prompt[999]}")

        with workspace.scope(workspace.get().replace(processor_prompt_template=template)):
            result = run(NAME, PROCESSOR, BATCH)

        assert result.is_err(ProcessorPromptFailed)
        assert not (project / "started").exists()

    def test_missing_executable_identifies_the_selected_processor(
        self, project: PathInput, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PATH", str(project))

        (error,) = run(NAME, PROCESSOR, BATCH).unwrap_err()

        assert isinstance(error, ProcessorStartFailed)
        assert (error.policy, error.processor, error.task_id) == ("review", "assess", 7)
        assert "codex" in error.reason

    def test_enforces_the_configured_batch_timeout(self, project: PathInput, monkeypatch: pytest.MonkeyPatch) -> None:
        fake_codex(project, monkeypatch, "import time\ntime.sleep(3)")
        processor = PROCESSOR.replace(timeout=timedelta(milliseconds=50))

        (error,) = run(NAME, processor, BATCH).unwrap_err()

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

        (error,) = run(NAME, PROCESSOR, BATCH).unwrap_err()

        assert isinstance(error, expected)
        assert (error.policy, error.processor, error.task_id) == ("review", "assess", 7)
        assert not Path((project / "directory").read_text()).exists()


@pytest.mark.usefixtures("codex_cli_workspace")
class TestPrompt:
    def test_default_includes_the_verbatim_prompt_and_batch_protocol(self) -> None:
        instructions, _ = _prompt(NAME, PROCESSOR, BATCH).unwrap().rsplit("\n", 1)
        lines = instructions.replace(PROCESSOR.prompt, "").splitlines()

        assert PROCESSOR.prompt in instructions
        assert all(line.endswith(".") and ". " not in line for line in lines if line)
        assert "independently" in instructions
        assert "evidence only" in instructions
        assert "Return exactly one decision per task." in lines
        assert "Set error to null on success." in lines
        assert "A text report replaces the previous report." in lines
        assert "A null report preserves the previous report when assigning a result." in lines
        assert "empty decisions array" in instructions and "error" in instructions
        assert "Do not edit files" not in instructions
        assert "cache lock" not in instructions
        assert "pending" not in instructions

    def test_substitutes_each_placeholder_once_without_interpreting_braces_in_values(self) -> None:
        template = parse_processor_prompt_template("{batch}\n{{prompt}} {prompt} / {prompt}  ")
        processor = PROCESSOR.replace(prompt=ProcessorPrompt(" Read {batch}.\n"))
        task = BATCH[0].replace(report=TaskReport("Check {prompt} and {{batch}}."))

        with workspace.scope(workspace.get().replace(processor_prompt_template=template)):
            context, instructions = _prompt(NAME, processor, [task]).unwrap().split("\n", 1)

        assert instructions == f"{{prompt}} {processor.prompt} / {processor.prompt}  "
        assert json.loads(context)["tasks"][0]["report"] == task.report

    @pytest.mark.parametrize(
        ("text", "expected"),
        [("Literal", "Literal"), ("{prompt:.{prompt[0]}} {prompt[1]!r}", "3ab 'a'"), ("{batch[0]}", "{")],
    )
    def test_formats_only_the_requested_arguments(self, text: str, expected: str) -> None:
        template = parse_processor_prompt_template(text)
        processor = PROCESSOR.replace(prompt=ProcessorPrompt("3abcd"))

        with workspace.scope(workspace.get().replace(processor_prompt_template=template)):
            assert _prompt(NAME, processor, BATCH).unwrap() == expected

    def test_identifies_the_batch_when_formatting_fails(self) -> None:
        template = parse_processor_prompt_template("{batch:03d}")

        with workspace.scope(workspace.get().replace(processor_prompt_template=template)):
            (error,) = _prompt(NAME, PROCESSOR, BATCH).unwrap_err()

        assert isinstance(error, ProcessorPromptFailed)
        assert (error.policy, error.processor, error.task_id) == ("review", "assess", 7)
        assert error.reason

    def test_includes_shared_context_and_five_fields_per_task_in_dispatch_order(self) -> None:
        _, context = _prompt(NAME, PROCESSOR, BATCH).unwrap().rsplit("\n", 1)

        assert json.loads(context) == {
            "policy": "review",
            "policy_description": "Check the test coverage.",
            "relation": "tests",
            "relation_description": "Related tests.",
            "current_statuses": {"review": " Check this candidate. "},
            "output_statuses": {"passed": "Passed.", "pending": "No result yet."},
            "tasks": [
                {
                    "task_id": task_id,
                    "source": source,
                    "target": "README.md",
                    "status": "review",
                    "report": report,
                }
                for task_id, source, report in [("T-7-h", "src/é.py", "Check.\n"), ("T-3-d", "src/module.py", None)]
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
        decision = schema["$defs"][decisions["items"]["$ref"].removeprefix("#/$defs/")]
        assert not decision["additionalProperties"]
        assert set(decision["required"]) == {"task_id", "status", "report"}
        fields = decision["properties"]
        assert fields["task_id"] == {"type": "string", "enum": ["T-7-h", "T-3-d"]}
        assert fields["status"] == {"type": "string", "enum": ["passed", "pending"]}
        for field in (fields["report"], schema["properties"]["error"]):
            assert {option["type"] for option in field["anyOf"]} == {"string", "null"}


class TestParseResponse:
    def test_reports_an_explicit_failure_with_its_reason(self) -> None:
        response = b'{"decisions":[],"error":"Insufficient evidence."}'

        (error,) = _parse_response(response, NAME, BATCH[0]).unwrap_err()

        assert isinstance(error, AssessmentFailed)
        assert (error.policy, error.processor, error.task_id) == ("review", "assess", 7)
        assert error.reason == "Insufficient evidence."

    @pytest.mark.parametrize(
        ("data", "location"),
        [
            (b"[]", "response"),
            (b'{"decisions":[]}', "response field 'error'"),
            (b'{"decisions":[null],"error":null}', "decision 1"),
            (b'{"decisions":[{"task_id":"T-7-h","status":"passed"}],"error":null}', "decision 1, 'report'"),
            (
                b'{"decisions":[{"task_id":"T-7-h","status":"passed","report":null},'
                b'{"task_id":"T-3-d","status":"passed"}],"error":null}',
                "decision 2, 'report'",
            ),
        ],
    )
    def test_identifies_invalid_response_fields_and_numbers_decisions_from_one(
        self, data: bytes, location: str
    ) -> None:
        (error,) = _parse_response(data, NAME, BATCH[0]).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert error.reason.startswith(f"{location}: ")

    @pytest.mark.parametrize("task_id", [7, "AR-7-h", "T-7-i"])
    def test_validates_the_checked_id_independently_of_the_schema(self, task_id: object) -> None:
        decision = {"task_id": task_id, "status": "passed", "report": None}
        data = json.dumps({"decisions": [decision], "error": None}).encode()

        (error,) = _parse_response(data, NAME, BATCH[0]).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert "decision 1" in error.reason
        assert "task_id" in error.reason

    @pytest.mark.parametrize(
        "data",
        [
            pytest.param(b"\xff", id="invalid-utf8"),
            pytest.param(b'{"decisions":[],"error":"first","error":"second"}', id="duplicate-key"),
            pytest.param(b'{"decisions":[],"error":"failed","extra":0}', id="unexpected-field"),
            pytest.param(
                b'{"decisions":[{"task_id":"T-7-h","status":"pending","report":""}],"error":null}',
                id="pending-with-report",
            ),
        ],
    )
    def test_rejects_malformed_responses(self, data: bytes) -> None:
        (error,) = _parse_response(data, NAME, BATCH[0]).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert (error.policy, error.processor, error.task_id) == ("review", "assess", 7)
        assert error.reason
