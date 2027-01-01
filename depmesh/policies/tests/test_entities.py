from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import ProjectConfigPath, ProjectPathId

from depmesh.domain.entities import FilesetName, FileState, RelationDescription, RelationDirection, RelationId
from depmesh.policies.entities import (
    ActionRequest,
    ActionRequestConfig,
    ActionRequestId,
    BatchPolicy,
    CheckedTaskId,
    EndpointMatch,
    FilesetExpression,
    JsonTaskId,
    PolicyDefinition,
    PolicyDescription,
    PolicyFileSelection,
    PolicyName,
    PositiveDuration,
    ProcessingLimits,
    ProcessingOptions,
    ProcessorConfig,
    ProcessorName,
    TaskContext,
    TaskDetails,
    TaskField,
    TaskId,
    TaskIdentity,
    TaskReport,
    TaskStatus,
    _duration_input,
    _validate_template,
    parse_processor_prompt_template,
)
from depmesh.policies.errors import ActionRequestTextFailed
from depmesh.policies.tests.make import STATUS_FIELDS, make_processing_options

EMPTY_FILE_DIGEST = hashlib.sha256(b"").digest()
POLICY = {"relation": "governs", **STATUS_FIELDS}
COMMAND = {"kind": "command", "input": ["pending"], "output": ["passed", "failed"], "command": ["tool"]}
CODEX_CLI = {"kind": "codex_cli", "input": ["pending"], "output": ["passed", "failed"], "prompt": "Review."}
CONSTANT = {"kind": "constant", "input": ["pending"], "output": ["passed"]}
ACTION_REQUEST = {"kind": "action_request", "input": ["pending"], "output": ["failed", "passed"], "text": "Review."}


class TestEndpointMatch:
    @pytest.mark.parametrize("match", tuple(EndpointMatch))
    @pytest.mark.parametrize(
        ("source_selected", "target_selected", "matching"),
        [
            (False, False, ()),
            (True, False, (EndpointMatch.source, EndpointMatch.either)),
            (False, True, (EndpointMatch.target, EndpointMatch.either)),
            (True, True, tuple(EndpointMatch)),
        ],
    )
    def test_matches__selected_endpoints(
        self,
        match: EndpointMatch,
        source_selected: bool,
        target_selected: bool,
        matching: tuple[EndpointMatch, ...],
    ) -> None:
        assert match.matches(source_selected=source_selected, target_selected=target_selected) == (match in matching)


class TestPolicyFileSelection:
    @pytest.mark.parametrize("match", tuple(EndpointMatch))
    @pytest.mark.parametrize(("paths", "expected"), [(None, True), (frozenset(), False)])
    def test_matches_pair__distinguishes_unrestricted_and_empty_selections(
        self, match: EndpointMatch, paths: frozenset[ProjectPathId] | None, expected: bool
    ) -> None:
        selection = PolicyFileSelection(paths=paths, match=match)

        assert selection.matches_pair(source=ProjectPathId("@/a"), target=ProjectPathId("@/b")) == expected

    @pytest.mark.parametrize(
        ("match", "source", "target", "expected"),
        [
            (EndpointMatch.source, "@/a", "@/other", True),
            (EndpointMatch.source, "@/other", "@/a", False),
            (EndpointMatch.target, "@/other", "@/b", True),
            (EndpointMatch.target, "@/b", "@/other", False),
            (EndpointMatch.both, "@/a", "@/other", False),
            (EndpointMatch.both, "@/a", "@/b", True),
            (EndpointMatch.either, "@/other", "@/a", True),
            (EndpointMatch.both, "@/a", "@/a", True),
            (EndpointMatch.either, "@/other", "@/other", False),
        ],
    )
    def test_matches_pair__uses_canonical_endpoint_membership(
        self, match: EndpointMatch, source: str, target: str, expected: bool
    ) -> None:
        paths = frozenset({ProjectPathId("@/a"), ProjectPathId("@/b")})
        selection = PolicyFileSelection(paths=paths, match=match)

        assert selection.matches_pair(source=ProjectPathId(source), target=ProjectPathId(target)) == expected


class TestPolicyName:
    class Model(BaseEntity):
        value: PolicyName

    @pytest.mark.parametrize("value", ["_", "Audit_Policy2", "policy_2"])
    def test_model_validate__accepts_relation_id_characters(self, value: str) -> None:
        assert self.Model.model_validate({"value": value}).value == value

    @pytest.mark.parametrize("value", ["", "2", "-a", ".a", "a.b", "a-b", "ñ", " a", "a ", 2, b"a"])
    def test_model_validate__rejects_invalid_names(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.Model.model_validate({"value": value})


class TestActionRequestId:
    def test_build__encodes_the_request_number_in_the_checked_format(self) -> None:
        assert ActionRequestId.build(42) == "AR-42-Q"

    @pytest.mark.parametrize("value", ["42", "AR-42", "AR-42-A", "ID-42-Q"])
    def test_validate_python__rejects_other_prefixes_and_missing_or_wrong_suffixes(self, value: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(ActionRequestId).validate_python(value)


class TestCheckedTaskId:
    @pytest.mark.parametrize(("number", "text"), [(42, "T-42-Q"), (62, "T-62-ba")])
    def test_build__round_trips_the_task_number(self, number: int, text: str) -> None:
        assert CheckedTaskId.build(number) == text
        assert CheckedTaskId.decode(text) == number

    @pytest.mark.parametrize("value", [42, "42", "T-0-a", "T-42-q", "CR-42-Q", "AR-42-Q"])
    def test_decode__requires_a_checked_positive_task_id(self, value: object) -> None:
        with pytest.raises(ValueError):
            CheckedTaskId.decode(value)

    @pytest.mark.parametrize("value", [42, "42", "T-42", "T-42-q", "T-042-Q", "AR-42-Q"])
    def test_validate_python__requires_a_checked_task_id(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(CheckedTaskId).validate_python(value)


class TestTaskIdInput:
    def test_decodes_checked_strings_only_in_json(self) -> None:
        adapter: pydantic.TypeAdapter[TaskId] = pydantic.TypeAdapter(JsonTaskId)

        assert adapter.validate_json('"T-12-m"') == 12
        assert adapter.validate_python(12) == 12
        with pytest.raises(pydantic.ValidationError):
            adapter.validate_python("T-12-m")


class TestProcessingLimits:
    @pytest.mark.parametrize("name", ["max_dispatches", "jobs"])
    @pytest.mark.parametrize("value", [0, -1])
    def test_model_validate__requires_positive_counts(self, name: str, value: int) -> None:
        limits = {
            "max_dispatches": None,
            "soft_stop_after": None,
            "jobs": 1,
            name: value,
        }

        with pytest.raises(pydantic.ValidationError) as caught:
            ProcessingLimits.model_validate(limits)

        (error,) = caught.value.errors()
        assert error["loc"] == (name,)

    @pytest.mark.parametrize("extra", [{}, {"jobs": None}, {"jobs": True}, {"jobs": 1.0}, {"jobs": "1"}])
    def test_model_validate__requires_an_explicit_integer_job_count(self, extra: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ProcessingLimits.model_validate({"max_dispatches": None, "soft_stop_after": None, **extra})

        (error,) = caught.value.errors()
        assert error["loc"] == ("jobs",)

    @pytest.mark.parametrize(
        "extra",
        [{}, {"soft_stop_after": timedelta()}, {"soft_stop_after": timedelta(seconds=-1)}, {"soft_stop_after": 1}],
    )
    def test_model_validate__requires_a_positive_duration_or_explicit_none(self, extra: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ProcessingLimits.model_validate({"max_dispatches": None, "jobs": 1, **extra})

        (error,) = caught.value.errors()
        assert error["loc"] == ("soft_stop_after",)


class TestProcessingOptions:
    options = make_processing_options(
        ProjectConfigPath(Path("/project/depmesh.toml")), policy_names=(PolicyName("audit"),)
    )

    def test_is_equivalent_to__ignores_policy_order_and_duplicates(self) -> None:
        policies = (PolicyName("review"), PolicyName("coverage"))
        original = self.options.replace(policy_names=policies)
        repeated = original.replace(policy_names=policies[::-1] * 2)

        assert original.is_equivalent_to(repeated)
        assert repeated.is_equivalent_to(original)

    @pytest.mark.parametrize(
        "changed",
        [
            options.replace(config_path=ProjectConfigPath(Path("/project/other.toml"))),
            options.replace(policy_names=(PolicyName("review"),)),
            options.replace(files=FilesetExpression("changes & sources")),
            options.replace(scan=True),
            options.replace(limits=options.limits.replace(soft_stop_after=timedelta(seconds=1))),
        ],
        ids=["config", "policies", "files", "scan", "limits"],
    )
    def test_is_equivalent_to__distinguishes_each_processing_input(self, changed: ProcessingOptions) -> None:
        assert not self.options.is_equivalent_to(changed)

    def test_is_equivalent_to__compares_expression_text_as_supplied(self) -> None:
        original = self.options.replace(files=FilesetExpression("changes & sources"))
        spaced = original.replace(files=FilesetExpression(" changes & sources "))

        assert not original.is_equivalent_to(spaced)


class TestDurationInput:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [("1d12h", timedelta(hours=36)), ("1.5h", timedelta(minutes=90))],
    )
    def test_parses_duration_strings(self, value: str, expected: timedelta) -> None:
        assert _duration_input(value) == expected

    def test_preserves_a_timedelta(self) -> None:
        assert _duration_input(timedelta(days=1)) == timedelta(days=1)

    @pytest.mark.parametrize("value", [1, True])
    def test_rejects_other_types_with_a_quoted_example(self, value: object) -> None:
        with pytest.raises(ValueError, match='duration string such as "1h"'):
            _duration_input(value)


class TestPositiveDuration:
    adapter: pydantic.TypeAdapter[timedelta] = pydantic.TypeAdapter(PositiveDuration)

    def test_validate_python__accepts_one_microsecond(self) -> None:
        assert self.adapter.validate_python("1us") == timedelta(microseconds=1)

    @pytest.mark.parametrize("value", ["", "1", "0s", "-1d", "1ns", "1000000000d", "P1D", "12:00:00", timedelta()])
    def test_validate_python__rejects_invalid_or_nonpositive_durations(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.adapter.validate_python(value)


class TestTaskIdentity:
    @pytest.fixture
    def task_data(self) -> dict[str, object]:
        return {
            "policy": "audit",
            "source": "@/z",
            "source_digest": EMPTY_FILE_DIGEST,
            "target": "@/a",
            "target_digest": None,
        }

    @pytest.mark.parametrize(
        "change",
        [
            {"policy": "review"},
            {"source": "@/other"},
            {"source_digest": hashlib.sha256(b"changed").digest()},
            {"source_digest": None},
            {"target": "@/other"},
            {"target_digest": EMPTY_FILE_DIGEST},
            {"source": "@/a", "source_digest": None, "target": "@/z", "target_digest": EMPTY_FILE_DIGEST},
        ],
    )
    def test_eq__distinguishes_each_identity_component(
        self, task_data: dict[str, object], change: dict[str, object]
    ) -> None:
        assert TaskIdentity.model_validate(task_data) != TaskIdentity.model_validate(task_data | change)

    def test_model_validate_json__preserves_binary_digest_and_canonical_endpoint_order(
        self, task_data: dict[str, object]
    ) -> None:
        identity = TaskIdentity.model_validate(task_data)

        restored = TaskIdentity.model_validate_json(identity.model_dump_json())

        assert restored.model_dump() == task_data
        assert {identity, restored} == {identity}

    @pytest.mark.parametrize("digests", [{}, {"source_digest": b"", "target_digest": b""}])
    def test_model_validate__requires_explicit_digests_or_none(self, digests: dict[str, bytes]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            TaskIdentity.model_validate({"policy": "audit", "source": "@/z", "target": "@/a", **digests})

        assert {error["loc"] for error in caught.value.errors()} == {("source_digest",), ("target_digest",)}


class TestTaskDetails:
    @pytest.fixture
    def task(self) -> TaskDetails:
        return TaskDetails(
            task_id=TaskId(12),
            policy=PolicyName("review"),
            source=ProjectPathId("@/src.py"),
            source_state=FileState.present,
            target=ProjectPathId("@/test.py"),
            target_state=FileState.missing,
            status=TaskStatus(" Needs review "),
            report=TaskReport("first\nsecond\n"),
        )

    def test_model_dump__uses_the_checked_id_only_in_json(self, task: TaskDetails) -> None:
        assert task.model_dump()["task_id"] == 12
        assert task.model_dump(mode="json")["task_id"] == "T-12-m"

    def test_from_json__round_trips_the_checked_task_id(self, task: TaskDetails) -> None:
        data = task.to_json()

        assert json.loads(data)["task_id"] == "T-12-m"
        restored = TaskDetails.from_json(data)
        assert restored == task
        assert restored.task_id == 12

    @pytest.mark.parametrize("value", [12, "12", "T-12-n", "T-0-a", "AR-12-m"])
    def test_from_json__rejects_invalid_task_ids(self, task: TaskDetails, value: object) -> None:
        data = task.model_dump(mode="json") | {"task_id": value}

        with pytest.raises(pydantic.ValidationError) as caught:
            TaskDetails.from_json(json.dumps(data))

        (error,) = caught.value.errors()
        assert error["loc"] == ("task_id",)

    @pytest.mark.parametrize(
        ("field", "expected"),
        [
            (TaskField.task_id, 12),
            (TaskField.policy, "review"),
            (TaskField.relation, "tests"),
            (TaskField.source, "@/src.py"),
            (TaskField.source_state, "present"),
            (TaskField.target, "@/test.py"),
            (TaskField.target_state, "missing"),
            (TaskField.status, " Needs review "),
            (TaskField.report, "first\nsecond\n"),
            (TaskField.policy_description, " Check tests. "),
            (TaskField.relation_description, "Related tests."),
        ],
    )
    def test_field_value__reads_unformatted_task_and_context_values(
        self, task: TaskDetails, field: TaskField, expected: str | int
    ) -> None:
        context = TaskContext(
            description=PolicyDescription(" Check tests. "),
            relation=RelationDirection(id=RelationId("tests"), description=RelationDescription("Related tests.")),
        )

        assert task.field_value(field, context) == expected

    @pytest.mark.parametrize("field", [TaskField.policy_description, TaskField.relation_description, TaskField.report])
    def test_field_value__preserves_absence(self, task: TaskDetails, field: TaskField) -> None:
        context = TaskContext(description=None, relation=RelationDirection(id=RelationId("tests"), description=None))

        assert task.replace(report=None).field_value(field, context) is None


class TestPolicyDescription:
    @pytest.mark.parametrize("description", ["  Check changed lines.  ", " \n "])
    def test_model_validate__preserves_nonempty_text(self, description: str) -> None:
        policy = PolicyDefinition.model_validate({**POLICY, "description": description})

        assert policy.description == description

    @pytest.mark.parametrize("description", ["", 42, b"description"])
    def test_model_validate__requires_nonempty_text(self, description: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            PolicyDefinition.model_validate({**POLICY, "description": description})


class TestTaskStatus:
    def test_model_validate__preserves_case_and_whitespace(self) -> None:
        statuses = ["pending", "Pending", " pending ", " "]
        processor = {**ACTION_REQUEST, "input": ["pending", " pending "], "output": ["Pending", " "]}
        policy = PolicyDefinition.model_validate({**POLICY, "statuses": statuses, "processors": {"review": processor}})

        assert policy.statuses == tuple(statuses)
        assert policy.processor_for(TaskStatus("Pending")) is None
        assert policy.processor_for(TaskStatus("pending")) == policy.processors[ProcessorName("review")]

    @pytest.mark.parametrize("status", ["", 42, b"passed"])
    def test_model_validate__requires_nonempty_strings(self, status: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "statuses": ["pending", status]})

        (error,) = caught.value.errors()
        assert error["loc"] == ("statuses", 1)


class TestValidateArray:
    @pytest.mark.parametrize("value", ["pending", {"pending": "passed"}, {"pending", "passed"}, None])
    def test_rejects_non_arrays(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "prerequisites": value})

        (error,) = caught.value.errors()
        assert error["loc"] == ("prerequisites",)


class TestValidateUnique:
    @pytest.mark.parametrize("names", [[], ["review", "Review"]])
    def test_accepts_distinct_prerequisite_names(self, names: list[str]) -> None:
        policy = PolicyDefinition.model_validate({**POLICY, "prerequisites": names})

        assert set(policy.prerequisites) == set(names)

    def test_identifies_duplicate_prerequisites(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "prerequisites": ["audit", "review", "audit"]})

        (error,) = caught.value.errors()
        assert error["loc"] == ("prerequisites",)
        assert "duplicate" in error["msg"]
        assert "audit" in error["msg"]


class TestProcessorName:
    @pytest.mark.parametrize("name", ["", "2_review", "review ", "a.b", "a-b", "ñ", 42])
    def test_model_validate__rejects_invalid_names(self, name: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": {name: COMMAND}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("processors", name, "[key]")


class TestProcessorConfig:
    @pytest.mark.parametrize("field", ["kind", "input", "output", "command", "prompt"])
    def test_model_validate__requires_kind_status_lists_and_adapter_fields(self, field: str) -> None:
        definition = CODEX_CLI if field == "prompt" else COMMAND
        processor = {key: value for key, value in definition.items() if key != field}

        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": {"review": processor}})

        (error,) = caught.value.errors()
        assert error["loc"][:2] == ("processors", "review")
        assert field in error["loc"] or field in error["msg"]

    @pytest.mark.parametrize("field", ["input", "output"])
    @pytest.mark.parametrize("value", ["pending", {"pending"}, [], [""], [42], ["pending", "pending"]])
    def test_model_validate__requires_nonempty_arrays_of_distinct_statuses(self, field: str, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ProcessorConfig.model_validate({**CONSTANT, field: value})

        (error,) = caught.value.errors()
        assert error["loc"][0] == field

    @pytest.mark.parametrize("batch_by", ["pair", "source", "target", "frontier"])
    def test_model_validate__preserves_batch_settings(self, batch_by: str) -> None:
        processor = ProcessorConfig.model_validate({**CONSTANT, "batch_by": batch_by, "max_batch_size": 1})

        assert processor.batch_by == BatchPolicy(batch_by)
        assert processor.max_batch_size == 1

    @pytest.mark.parametrize(
        "change",
        [
            {"kind": "Command"},
            {"batch_by": "both"},
            {"max_batch_size": 0},
            {"max_batch_size": -1},
            {"max_batch_size": "2"},
            {"max_batch_size": 1.0},
            {"max_batch_size": True},
            {"unknown": True},
        ],
    )
    def test_model_validate__rejects_invalid_settings(self, change: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": {"review": {**COMMAND, **change}}})

        (error,) = caught.value.errors()
        assert error["loc"][:2] == ("processors", "review")


class TestValidateTemplate:
    @pytest.mark.parametrize("text", ["{{unknown}}", "{source.upper}", "{source[0]!r:>{target[0]}}"])
    def test_accepts_python_formatting_without_evaluating_fields(self, text: str) -> None:
        _validate_template(text, fields=("source", "target"))

    @pytest.mark.parametrize("text", ["{", "}", "{prompt:{batch}"])
    def test_rejects_unbalanced_braces(self, text: str) -> None:
        with pytest.raises(ValueError):
            _validate_template(text, fields=("prompt", "batch"))

    @pytest.mark.parametrize("text", ["{other}", "{other[0]}", "{other.name}", "{prompt:.{other}}"])
    def test_identifies_unknown_arguments_including_nested_fields(self, text: str) -> None:
        with pytest.raises(ValueError) as caught:
            _validate_template(text, fields=("prompt", "batch"))

        assert all(fragment in str(caught.value) for fragment in ("other", "prompt", "batch"))


class TestParseProcessorPromptTemplate:
    @pytest.mark.parametrize(
        "text", ["", "Literal", "{prompt:.5}", "{batch}", "  {batch}\n{{literal}} {prompt!r} {prompt}  "]
    )
    def test_preserves_templates_using_each_argument_zero_or_more_times(self, text: str) -> None:
        assert parse_processor_prompt_template(text) == text

    def test_rejects_action_request_arguments(self) -> None:
        with pytest.raises(ValueError, match="task_id"):
            parse_processor_prompt_template("{task_id}")


class TestActionRequest:
    @pytest.fixture
    def task(self) -> TaskDetails:
        return TaskDetails(
            task_id=TaskId(12),
            policy=PolicyName("review"),
            source=ProjectPathId("@/src/{report}.py"),
            source_state=FileState.present,
            target=ProjectPathId("@/guide.md"),
            target_state=FileState.missing,
            status=TaskStatus("review"),
            report=TaskReport("Evidence"),
        )

    def test_from_task__formats_the_instructions_and_preserves_choice_order(self, task: TaskDetails) -> None:
        processor = ActionRequestConfig.model_validate(
            {
                **ACTION_REQUEST,
                "input": ["review"],
                "text": "Assess {target!r} ({report:.3})",
                "output": ["passed", "failed"],
            }
        )

        request = ActionRequest.from_task(task, processor).unwrap()

        assert request.task_id == 12
        assert request.policy == task.policy
        assert request.text == "Assess '@/guide.md' (Evi)"
        assert request.transitions == ("passed", "failed")

    @pytest.mark.parametrize(
        ("report", "expected"),
        [(None, ""), (TaskReport(""), ""), (TaskReport(" {task_id}\n{{end}} "), " {task_id}\n{{end}} ")],
    )
    def test_from_task__substitutes_task_values_once_and_preserves_literal_braces(
        self, task: TaskDetails, report: TaskReport | None, expected: str
    ) -> None:
        text = (
            "  {{policy}} {policy} #{task_id} [{status}]\n"
            "{source} ({source_state}) to {target} ({target_state})\n"
            "{{{report}}}  "
        )
        processor = ActionRequestConfig.model_validate({**ACTION_REQUEST, "input": [" Needs review "], "text": text})
        task = task.replace(status=TaskStatus(" Needs review "), report=report)

        assert ActionRequest.from_task(task, processor).unwrap().text == (
            "  {policy} review #T-12-m [ Needs review ]\n"
            "@/src/{report}.py (present) to @/guide.md (missing)\n"
            "{" + expected + "}  "
        )

    @pytest.mark.parametrize("text", ["{report[99]}", "{status.name}", "{task_id:03d}"])
    def test_from_task__identifies_the_task_when_formatting_fails(self, task: TaskDetails, text: str) -> None:
        processor = ActionRequestConfig.model_validate({**ACTION_REQUEST, "input": ["review"], "text": text})

        (error,) = ActionRequest.from_task(task, processor).unwrap_err()

        assert isinstance(error, ActionRequestTextFailed)
        assert (error.policy, error.task_id) == ("review", 12)
        assert error.reason

    def test_digest__distinguishes_task_instructions_and_ordered_choices(self) -> None:
        request = ActionRequest(
            policy=PolicyName("review"),
            task_id=TaskId(2),
            text="Review.",
            transitions=(TaskStatus("passed"), TaskStatus("failed")),
        )

        assert request.digest == ActionRequest.model_validate_json(request.model_dump_json()).digest
        assert request.digest == request.replace(policy=PolicyName("other")).digest
        assert request.digest != request.replace(task_id=TaskId(3)).digest
        assert request.digest != request.replace(text="Review!").digest
        assert request.digest != request.replace(transitions=request.transitions[::-1]).digest


class TestActionRequestConfig:
    @pytest.mark.parametrize("field", ["kind", "input", "output", "text"])
    def test_model_validate__requires_the_request_fields(self, field: str) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ActionRequestConfig.model_validate({key: value for key, value in ACTION_REQUEST.items() if key != field})

        (error,) = caught.value.errors()
        assert error["loc"] == (field,)

    @pytest.mark.parametrize("field", ["input", "output"])
    @pytest.mark.parametrize("value", ["pending", {"pending"}, [], [""], [42], ["pending", "pending"]])
    def test_model_validate__requires_nonempty_arrays_of_distinct_statuses(self, field: str, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ActionRequestConfig.model_validate({**ACTION_REQUEST, field: value})

        (error,) = caught.value.errors()
        assert error["loc"][0] == field

    @pytest.mark.parametrize("text", ["", "  \t\n", None, 42, b"review"])
    def test_model_validate__requires_nonblank_text(self, text: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ActionRequestConfig.model_validate({**ACTION_REQUEST, "text": text})

        (error,) = caught.value.errors()
        assert error["loc"] == ("text",)

    @pytest.mark.parametrize(
        "text",
        [
            "{",
            "}",
            "{}",
            "{0}",
            "{unknown}",
            "{check}",
            "{record_id}",
            "{Source}",
            "{source:{prompt}}",
        ],
    )
    def test_validate_text__rejects_invalid_placeholders(self, text: str) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ActionRequestConfig.model_validate({**ACTION_REQUEST, "text": text})

        (error,) = caught.value.errors()
        assert error["loc"] == ("text",)

    @pytest.mark.parametrize(
        "extra",
        [{"batch_by": "pair"}, {"max_batch_size": 1}, {"timeout": "1m"}, {"command": ["tool"]}, {"prompt": "Run."}],
    )
    def test_model_validate__rejects_automatic_processor_settings(self, extra: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ActionRequestConfig.model_validate({**ACTION_REQUEST, **extra})

        (error,) = caught.value.errors()
        assert error["loc"] == tuple(extra)
        assert error["type"] == "extra_forbidden"


class TestPolicyDefinition:
    def test_model_validate__allows_omitted_description(self) -> None:
        assert PolicyDefinition.model_validate(POLICY).description is None

    @pytest.mark.parametrize("field", ["statuses", "processors"])
    def test_model_validate__requires_statuses_and_processors(self, field: str) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({key: value for key, value in POLICY.items() if key != field})

        (error,) = caught.value.errors()
        assert error["loc"] == (field,)

    @pytest.mark.parametrize(
        "statuses", [("pending", "done"), ("inconsistent", "pending", "consistent"), ("done", "pending")]
    )
    def test_validate_statuses__preserves_declaration_order(self, statuses: tuple[str, ...]) -> None:
        policy = PolicyDefinition.model_validate(
            {
                **POLICY,
                "statuses": list(statuses),
                "processors": {
                    "review": {**ACTION_REQUEST, "output": [status for status in statuses if status != "pending"]}
                },
            }
        )

        assert policy.statuses == statuses

    @pytest.mark.parametrize(
        "statuses",
        [
            "pending",
            {"pending": "Awaiting decision.", "passed": "OK", "failed": "Error"},
            [],
            ["pending"],
            ["passed", "failed"],
            ["pending", "passed", "failed", "passed"],
            ["pending", "passed", "failed", "pending"],
        ],
    )
    def test_validate_statuses__rejects_invalid_declarations(self, statuses: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "statuses": statuses})

        assert caught.value.errors()[0]["loc"] == ("statuses",)

    def test_validate_statuses__shows_the_supplied_spelling_when_pending_is_missing(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "statuses": ["Pending", "passed", "failed"]})

        (error,) = caught.value.errors()
        assert error["loc"] == ("statuses",)
        assert all(fragment in error["msg"] for fragment in ("pending", "Pending", "passed", "failed"))

    def test_model_validate__rejects_the_removed_final_statuses_field(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "final_statuses": ["passed"]})

        (error,) = caught.value.errors()
        assert error["loc"] == ("final_statuses",)
        assert error["type"] == "extra_forbidden"

    @pytest.mark.parametrize("processors", [{}, {"retry": {**CONSTANT, "input": ["failed"]}}])
    def test_validate_processor_statuses__requires_a_processor_accepting_pending(self, processors: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": processors})

        (error,) = caught.value.errors()
        assert "processor" in error["msg"]
        assert "pending" in error["msg"]

    @pytest.mark.parametrize("processors", [[], "review", {"review": "command"}])
    def test_model_validate__requires_named_processor_tables(self, processors: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            PolicyDefinition.model_validate({**POLICY, "processors": processors})

    @pytest.mark.parametrize(
        ("field", "status"),
        [("input", "Pending"), ("output", "passed ")],
    )
    @pytest.mark.parametrize("definition", [COMMAND, ACTION_REQUEST])
    def test_validate_processor_statuses__identifies_processor_and_unknown_status(
        self, definition: dict[str, object], field: str, status: str
    ) -> None:
        processor = {**definition, field: ["pending" if field == "input" else "passed", status]}
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": {"review": processor}})

        (error,) = caught.value.errors()
        assert all(fragment in error["msg"] for fragment in ("review", status, field))

    @pytest.mark.parametrize("field", ["input", "output"])
    def test_validate_processor_statuses__shows_both_spellings_of_a_mismatched_status(self, field: str) -> None:
        statuses = ["pending", "Suspected", "passed", "failed"]
        processor = {**COMMAND, field: ["pending", "suspected"]}

        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "statuses": statuses, "processors": {"review": processor}})

        (error,) = caught.value.errors()
        assert all(fragment in error["msg"] for fragment in ("review", field, "suspected", "Suspected", "[statuses]"))

    def test_processor_for__accepts_shared_outputs_and_transitions_to_pending(self) -> None:
        processors = {
            "Review_2": {**COMMAND, "input": [" retry ", "Review"], "output": ["passed", "pending"]},
            "review_2": CODEX_CLI,
        }
        statuses = ["pending", "Review", " retry ", "passed", "failed", "manual"]
        policy = PolicyDefinition.model_validate({**POLICY, "statuses": statuses, "processors": processors})

        retry = policy.processors[ProcessorName("Review_2")]
        assert retry.kind == "command"
        assert retry.input == (" retry ", "Review")
        assert retry.output == ("passed", "pending")
        assert policy.processor_for(TaskStatus("Review")) == retry
        assert policy.processor_for(TaskStatus(" retry ")) == retry
        assert policy.processor_for(TaskStatus("retry")) is None
        assert policy.processor_for(TaskStatus("pending")) == policy.processors[ProcessorName("review_2")]
        assert policy.processor_for(TaskStatus("manual")) is None
        assert policy.processor_for(TaskStatus("passed")) is None
        assert policy.processor_for(TaskStatus("removed")) is None

    @pytest.mark.parametrize("second", [CODEX_CLI, ACTION_REQUEST])
    def test_validate_processor_statuses__identifies_both_processors_accepting_one_status(
        self, second: dict[str, object]
    ) -> None:
        processors = {"first": COMMAND, "second": second}
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": processors})

        (error,) = caught.value.errors()
        assert all(fragment in error["msg"] for fragment in ("first", "second", "pending"))

    @pytest.mark.parametrize(
        "processors",
        [
            {"retry": {**COMMAND, "output": ["passed", "pending"]}},
            {
                "first": {**COMMAND, "input": ["manual", "pending"], "output": ["passed", "suspected"]},
                "second": {**CODEX_CLI, "input": ["suspected"], "output": ["pending"]},
            },
            {
                "start": CONSTANT,
                "one": {**COMMAND, "input": ["manual"], "output": ["suspected"]},
                "two": {**CODEX_CLI, "input": ["suspected"], "output": ["retry"]},
                "three": {**COMMAND, "input": ["retry"], "output": ["manual"]},
            },
            {
                "check": COMMAND,
                "review": {**ACTION_REQUEST, "input": ["failed"], "output": ["pending", "passed"]},
            },
        ],
        ids=["self", "second-input-and-output", "unreachable", "action-request"],
    )
    def test_model_validate__accepts_cycles(self, processors: dict[str, object]) -> None:
        statuses = ["pending", "suspected", "manual", "retry", "passed", "failed"]
        policy = PolicyDefinition.model_validate({**POLICY, "statuses": statuses, "processors": processors})

        assert list(policy.processors) == list(processors)

    @pytest.mark.parametrize("definition", [{}, {"relation": ""}, {"relation": "2_links"}, {"relation": ["governs"]}])
    def test_model_validate__requires_one_relation_id(self, definition: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError):
            PolicyDefinition.model_validate({**STATUS_FIELDS, **definition})

    def test_model_validate__rejects_unknown_fields(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            PolicyDefinition.model_validate({**POLICY, "unknown": True})

    def test_model_validate__defaults_to_no_prerequisites(self) -> None:
        assert PolicyDefinition.model_validate(POLICY).prerequisites == ()

    @pytest.mark.parametrize("name", ["", "2_review", "review ", 42])
    def test_model_validate__identifies_invalid_prerequisite_name(self, name: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "prerequisites": ["audit", name]})

        (error,) = caught.value.errors()
        assert error["loc"] == ("prerequisites", 1)

    def test_model_validate__defaults_to_unrestricted_files_and_either_endpoint(self) -> None:
        policy = PolicyDefinition.model_validate(POLICY)

        assert policy.files is None
        assert policy.match == EndpointMatch.either

    def test_model_validate__omitting_files_keeps_the_match_mode_without_restricting_paths(self) -> None:
        policy = PolicyDefinition.model_validate({**POLICY, "match": "both"})

        assert policy.files is None
        assert policy.match == EndpointMatch.both

    @pytest.mark.parametrize("name", ["all", "module-2.changes"])
    def test_model_validate__defaults_to_either_when_files_are_set_without_a_match_mode(self, name: str) -> None:
        policy = PolicyDefinition.model_validate({**POLICY, "files": name})

        assert policy.files == FilesetName(name)
        assert policy.match == EndpointMatch.either

    @pytest.mark.parametrize("match", ["source", "target", "both", "either"])
    def test_model_validate__accepts_supported_match_modes(self, match: str) -> None:
        policy = PolicyDefinition.model_validate({**POLICY, "files": "Branch_changes2", "match": match})

        assert policy.files == FilesetName("Branch_changes2")
        assert policy.match.value == match

    @pytest.mark.parametrize("files", ["", "2_bad", "@/src", "changes | code", ["changed"]])
    def test_model_validate__requires_a_fileset_name(self, files: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "files": files})

        (error,) = caught.value.errors()
        assert error["loc"] == ("files",)

    @pytest.mark.parametrize("match", ["", "Both", "any", False])
    def test_model_validate__rejects_invalid_match_modes(self, match: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "match": match})

        (error,) = caught.value.errors()
        assert error["loc"] == ("match",)
