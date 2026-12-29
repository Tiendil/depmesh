from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import ProjectConfigPath, ProjectPathId

from depmesh.checks.entities import (
    ActionRequest,
    ActionRequestConfig,
    ActionRequestId,
    BatchPolicy,
    CheckDefinition,
    CheckDescription,
    CheckedRecordId,
    CheckFileSelection,
    CheckName,
    CheckRecordContext,
    CheckReport,
    CheckStatus,
    JsonRecordId,
    PairSelectionPolicy,
    PositiveDuration,
    ProcessingLimits,
    ProcessingOptions,
    ProcessorConfig,
    ProcessorName,
    RecordDetails,
    RecordField,
    RecordId,
    RecordIdentity,
    _duration_input,
)
from depmesh.checks.tests.make import STATUS_FIELDS, make_processing_options
from depmesh.domain.entities import FilesetName, FileState, RelationDescription, RelationDirection, RelationId

EMPTY_FILE_DIGEST = hashlib.sha256(b"").digest()
CHECK = {"relation": "governs", **STATUS_FIELDS}
COMMAND = {"kind": "command", "input": ["pending"], "output": ["passed", "failed"], "command": ["tool"]}
CODEX_CLI = {"kind": "codex_cli", "input": ["pending"], "output": ["passed", "failed"], "prompt": "Review."}
CONSTANT = {"kind": "constant", "input": ["pending"], "output": ["passed"]}
ACTION_REQUEST = {"kind": "action_request", "input": ["pending"], "output": ["failed", "passed"], "text": "Review."}


class TestPairSelectionPolicy:
    @pytest.mark.parametrize("policy", tuple(PairSelectionPolicy))
    @pytest.mark.parametrize(
        ("source_selected", "target_selected", "matching"),
        [
            (False, False, ()),
            (True, False, (PairSelectionPolicy.source, PairSelectionPolicy.either)),
            (False, True, (PairSelectionPolicy.target, PairSelectionPolicy.either)),
            (True, True, tuple(PairSelectionPolicy)),
        ],
    )
    def test_matches__selected_endpoints(
        self,
        policy: PairSelectionPolicy,
        source_selected: bool,
        target_selected: bool,
        matching: tuple[PairSelectionPolicy, ...],
    ) -> None:
        assert policy.matches(source_selected=source_selected, target_selected=target_selected) == (policy in matching)


class TestCheckFileSelection:
    @pytest.mark.parametrize("policy", tuple(PairSelectionPolicy))
    @pytest.mark.parametrize(("paths", "expected"), [(None, True), (frozenset(), False)])
    def test_matches_pair__distinguishes_unrestricted_and_empty_selections(
        self, policy: PairSelectionPolicy, paths: frozenset[ProjectPathId] | None, expected: bool
    ) -> None:
        selection = CheckFileSelection(paths=paths, policy=policy)

        assert selection.matches_pair(source=ProjectPathId("@/a"), target=ProjectPathId("@/b")) == expected

    @pytest.mark.parametrize(
        ("policy", "source", "target", "expected"),
        [
            (PairSelectionPolicy.source, "@/a", "@/other", True),
            (PairSelectionPolicy.source, "@/other", "@/a", False),
            (PairSelectionPolicy.target, "@/other", "@/b", True),
            (PairSelectionPolicy.target, "@/b", "@/other", False),
            (PairSelectionPolicy.both, "@/a", "@/other", False),
            (PairSelectionPolicy.both, "@/a", "@/b", True),
            (PairSelectionPolicy.either, "@/other", "@/a", True),
            (PairSelectionPolicy.both, "@/a", "@/a", True),
            (PairSelectionPolicy.either, "@/other", "@/other", False),
        ],
    )
    def test_matches_pair__uses_canonical_endpoint_membership(
        self, policy: PairSelectionPolicy, source: str, target: str, expected: bool
    ) -> None:
        paths = frozenset({ProjectPathId("@/a"), ProjectPathId("@/b")})
        selection = CheckFileSelection(paths=paths, policy=policy)

        assert selection.matches_pair(source=ProjectPathId(source), target=ProjectPathId(target)) == expected


class TestCheckName:
    class Model(BaseEntity):
        value: CheckName

    @pytest.mark.parametrize("value", ["_", "Audit_Check2", "check_2"])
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
    def test_validate_python__rejects_other_prefixes_and_missing_or_wrong_checks(self, value: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(ActionRequestId).validate_python(value)


class TestCheckedRecordId:
    @pytest.mark.parametrize(("number", "text"), [(42, "CR-42-Q"), (62, "CR-62-ba")])
    def test_build__round_trips_the_record_number(self, number: int, text: str) -> None:
        assert CheckedRecordId.build(number) == text
        assert CheckedRecordId.decode(text) == number

    @pytest.mark.parametrize("value", [42, "42", "CR-0-a", "CR-42-q", "AR-42-Q"])
    def test_decode__requires_a_checked_positive_record_id(self, value: object) -> None:
        with pytest.raises(ValueError):
            CheckedRecordId.decode(value)

    @pytest.mark.parametrize("value", [42, "42", "CR-42", "CR-42-q", "CR-042-Q", "AR-42-Q"])
    def test_validate_python__requires_a_checked_record_id(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(CheckedRecordId).validate_python(value)


class TestRecordIdInput:
    def test_decodes_checked_strings_only_in_json(self) -> None:
        adapter: pydantic.TypeAdapter[RecordId] = pydantic.TypeAdapter(JsonRecordId)

        assert adapter.validate_json('"CR-12-m"') == 12
        assert adapter.validate_python(12) == 12
        with pytest.raises(pydantic.ValidationError):
            adapter.validate_python("CR-12-m")


class TestProcessingLimits:
    @pytest.mark.parametrize("name", ["at_most", "max_dispatches", "jobs"])
    @pytest.mark.parametrize("value", [0, -1])
    def test_model_validate__requires_positive_counts(self, name: str, value: int) -> None:
        limits = {
            "at_most": None,
            "max_dispatches": None,
            "launch_window": None,
            "frontier": False,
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
            ProcessingLimits.model_validate(
                {"at_most": None, "max_dispatches": None, "launch_window": None, "frontier": False, **extra}
            )

        (error,) = caught.value.errors()
        assert error["loc"] == ("jobs",)

    @pytest.mark.parametrize(
        "extra", [{}, {"launch_window": timedelta()}, {"launch_window": timedelta(seconds=-1)}, {"launch_window": 1}]
    )
    def test_model_validate__requires_a_positive_duration_or_explicit_none(self, extra: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ProcessingLimits.model_validate(
                {"at_most": None, "max_dispatches": None, "frontier": False, "jobs": 1, **extra}
            )

        (error,) = caught.value.errors()
        assert error["loc"] == ("launch_window",)


class TestProcessingOptions:
    options = make_processing_options(ProjectConfigPath(Path("/project/depmesh.toml")))

    def test_is_equivalent_to__ignores_filter_order_and_duplicates(self) -> None:
        checks = (CheckName("review"), CheckName("coverage"))
        relations = (RelationId("tests"), RelationId("docs"))
        original = self.options.replace(check_names=checks, relation_filters=relations)
        repeated = original.replace(check_names=checks[::-1] * 2, relation_filters=relations[::-1] * 2)

        assert original.is_equivalent_to(repeated)
        assert repeated.is_equivalent_to(original)

    @pytest.mark.parametrize(
        "changed",
        [
            options.replace(config_path=ProjectConfigPath(Path("/project/other.toml"))),
            options.replace(check_names=(CheckName("review"),)),
            options.replace(relation_filters=(RelationId("docs"),)),
            options.replace(selection=options.selection.replace(files=FilesetName("changes"))),
            options.replace(scan=True),
            options.replace(limits=options.limits.replace(frontier=True)),
        ],
        ids=["config", "checks", "relations", "selection", "scan", "limits"],
    )
    def test_is_equivalent_to__distinguishes_each_processing_input(self, changed: ProcessingOptions) -> None:
        assert not self.options.is_equivalent_to(changed)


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


class TestRecordIdentity:
    @pytest.fixture
    def record_data(self) -> dict[str, object]:
        return {
            "check": "audit",
            "source": "@/z",
            "source_digest": EMPTY_FILE_DIGEST,
            "target": "@/a",
            "target_digest": None,
        }

    @pytest.mark.parametrize(
        "change",
        [
            {"check": "review"},
            {"source": "@/other"},
            {"source_digest": hashlib.sha256(b"changed").digest()},
            {"source_digest": None},
            {"target": "@/other"},
            {"target_digest": EMPTY_FILE_DIGEST},
            {"source": "@/a", "source_digest": None, "target": "@/z", "target_digest": EMPTY_FILE_DIGEST},
        ],
    )
    def test_eq__distinguishes_each_identity_component(
        self, record_data: dict[str, object], change: dict[str, object]
    ) -> None:
        assert RecordIdentity.model_validate(record_data) != RecordIdentity.model_validate(record_data | change)

    def test_model_validate_json__preserves_binary_digest_and_canonical_endpoint_order(
        self, record_data: dict[str, object]
    ) -> None:
        identity = RecordIdentity.model_validate(record_data)

        restored = RecordIdentity.model_validate_json(identity.model_dump_json())

        assert restored.model_dump() == record_data
        assert {identity, restored} == {identity}

    @pytest.mark.parametrize("digests", [{}, {"source_digest": b"", "target_digest": b""}])
    def test_model_validate__requires_explicit_digests_or_none(self, digests: dict[str, bytes]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            RecordIdentity.model_validate({"check": "audit", "source": "@/z", "target": "@/a", **digests})

        assert {error["loc"] for error in caught.value.errors()} == {("source_digest",), ("target_digest",)}


class TestRecordDetails:
    @pytest.fixture
    def record(self) -> RecordDetails:
        return RecordDetails(
            record_id=RecordId(12),
            check=CheckName("review"),
            source=ProjectPathId("@/src.py"),
            source_state=FileState.present,
            target=ProjectPathId("@/test.py"),
            target_state=FileState.missing,
            status=CheckStatus(" Needs review "),
            report=CheckReport("first\nsecond\n"),
        )

    def test_model_dump__uses_the_checked_id_only_in_json(self, record: RecordDetails) -> None:
        assert record.model_dump()["record_id"] == 12
        assert record.model_dump(mode="json")["record_id"] == "CR-12-m"

    def test_from_json__round_trips_the_checked_record_id(self, record: RecordDetails) -> None:
        data = record.to_json()

        assert json.loads(data)["record_id"] == "CR-12-m"
        restored = RecordDetails.from_json(data)
        assert restored == record
        assert restored.record_id == 12

    @pytest.mark.parametrize("value", [12, "12", "CR-12-n", "CR-0-a", "AR-12-m"])
    def test_from_json__rejects_invalid_record_ids(self, record: RecordDetails, value: object) -> None:
        data = record.model_dump(mode="json") | {"record_id": value}

        with pytest.raises(pydantic.ValidationError) as caught:
            RecordDetails.from_json(json.dumps(data))

        (error,) = caught.value.errors()
        assert error["loc"] == ("record_id",)

    @pytest.mark.parametrize(
        ("field", "expected"),
        [
            (RecordField.record_id, 12),
            (RecordField.check, "review"),
            (RecordField.relation, "tests"),
            (RecordField.source, "@/src.py"),
            (RecordField.source_state, "present"),
            (RecordField.target, "@/test.py"),
            (RecordField.target_state, "missing"),
            (RecordField.status, " Needs review "),
            (RecordField.report, "first\nsecond\n"),
            (RecordField.check_description, " Check tests. "),
            (RecordField.relation_description, "Related tests."),
        ],
    )
    def test_field_value__reads_unformatted_record_and_context_values(
        self, record: RecordDetails, field: RecordField, expected: str | int
    ) -> None:
        context = CheckRecordContext(
            description=CheckDescription(" Check tests. "),
            relation=RelationDirection(id=RelationId("tests"), description=RelationDescription("Related tests.")),
        )

        assert record.field_value(field, context) == expected

    @pytest.mark.parametrize(
        "field", [RecordField.check_description, RecordField.relation_description, RecordField.report]
    )
    def test_field_value__preserves_absence(self, record: RecordDetails, field: RecordField) -> None:
        context = CheckRecordContext(
            description=None, relation=RelationDirection(id=RelationId("tests"), description=None)
        )

        assert record.replace(report=None).field_value(field, context) is None


class TestCheckDescription:
    @pytest.mark.parametrize("description", ["  Check changed lines.  ", " \n "])
    def test_model_validate__preserves_nonempty_text(self, description: str) -> None:
        check = CheckDefinition.model_validate({**CHECK, "description": description})

        assert check.description == description

    @pytest.mark.parametrize("description", ["", 42, b"description"])
    def test_model_validate__requires_nonempty_text(self, description: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckDefinition.model_validate({**CHECK, "description": description})


class TestCheckStatus:
    def test_model_validate__preserves_case_and_whitespace(self) -> None:
        statuses = {"pending": "No result.", "Pending": " Pending ", " pending ": " \n ", " ": "Blank."}
        processor = {**ACTION_REQUEST, "input": ["pending", " pending "], "output": ["Pending", " "]}
        check = CheckDefinition.model_validate({**CHECK, "statuses": statuses, "processors": {"review": processor}})

        assert list(check.statuses.items()) == list(statuses.items())
        assert check.processor_for(CheckStatus("Pending")) is None
        assert check.processor_for(CheckStatus("pending")) == check.processors[ProcessorName("review")]

    @pytest.mark.parametrize("status", ["", 42, b"passed"])
    def test_model_validate__requires_nonempty_strings(self, status: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "statuses": {"pending": "No result.", status: "Done."}})

        (error,) = caught.value.errors()
        assert error["loc"][0] == "statuses"
        assert error["loc"][-1] == "[key]"


class TestStatusDescription:
    @pytest.mark.parametrize("description", ["", 42, b"raw"])
    def test_model_validate__requires_nonempty_strings(self, description: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate(
                {**CHECK, "statuses": {"pending": description, "passed": "OK", "failed": "Error"}}
            )

        (error,) = caught.value.errors()
        assert error["loc"] == ("statuses", "pending")


class TestValidateArray:
    @pytest.mark.parametrize("value", ["pending", {"pending": "passed"}, {"pending", "passed"}, None])
    def test_rejects_non_arrays(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "prerequisites": value})

        (error,) = caught.value.errors()
        assert error["loc"] == ("prerequisites",)


class TestValidateUnique:
    @pytest.mark.parametrize("names", [[], ["review", "Review"]])
    def test_accepts_distinct_prerequisite_names(self, names: list[str]) -> None:
        check = CheckDefinition.model_validate({**CHECK, "prerequisites": names})

        assert set(check.prerequisites) == set(names)

    def test_identifies_duplicate_prerequisites(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "prerequisites": ["audit", "review", "audit"]})

        (error,) = caught.value.errors()
        assert error["loc"] == ("prerequisites",)
        assert "duplicate" in error["msg"]
        assert "audit" in error["msg"]


class TestProcessorName:
    @pytest.mark.parametrize("name", ["", "2_review", "review ", "a.b", "a-b", "ñ", 42])
    def test_model_validate__rejects_invalid_names(self, name: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "processors": {name: COMMAND}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("processors", name, "[key]")


class TestProcessorConfig:
    @pytest.mark.parametrize("field", ["kind", "input", "output", "command", "prompt"])
    def test_model_validate__requires_kind_status_lists_and_adapter_fields(self, field: str) -> None:
        definition = CODEX_CLI if field == "prompt" else COMMAND
        processor = {key: value for key, value in definition.items() if key != field}

        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "processors": {"review": processor}})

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

    @pytest.mark.parametrize("policy", ["pair", "source", "target", "frontier"])
    def test_model_validate__preserves_batch_settings(self, policy: str) -> None:
        processor = ProcessorConfig.model_validate({**CONSTANT, "batch_by": policy, "max_batch_size": 1})

        assert processor.batch_by == BatchPolicy(policy)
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
            CheckDefinition.model_validate({**CHECK, "processors": {"review": {**COMMAND, **change}}})

        (error,) = caught.value.errors()
        assert error["loc"][:2] == ("processors", "review")


class TestActionRequest:
    def test_from_record__renders_the_instructions_and_preserves_choice_order(self) -> None:
        processor = ActionRequestConfig.model_validate(
            {
                **ACTION_REQUEST,
                "input": ["review"],
                "text": "Assess {source} ({report})",
                "output": ["passed", "failed"],
            }
        )
        record = RecordDetails(
            record_id=RecordId(12),
            check=CheckName("review"),
            source=ProjectPathId("@/src/a.py"),
            source_state=FileState.present,
            target=ProjectPathId("@/guide.md"),
            target_state=FileState.missing,
            status=processor.input[0],
            report=CheckReport("Evidence"),
        )

        request = ActionRequest.from_record(record, processor)

        assert request.record_id == 12
        assert request.text == "Assess @/src/a.py (Evidence)"
        assert request.transitions == ("passed", "failed")

    def test_digest__distinguishes_record_instructions_and_ordered_choices(self) -> None:
        request = ActionRequest(
            record_id=RecordId(2), text="Review.", transitions=(CheckStatus("passed"), CheckStatus("failed"))
        )

        assert request.digest == ActionRequest.model_validate_json(request.model_dump_json()).digest
        assert request.digest != request.replace(record_id=RecordId(3)).digest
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
            "{Source}",
            "{source!r}",
            "{target:}",
            "{record_id:03d}",
            "{source[0]}",
            "{status.name}",
            "{record_id:{source}}",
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

    @pytest.mark.parametrize(
        ("report", "expected"),
        [(None, ""), (CheckReport(""), ""), (CheckReport(" {record_id}\n{{end}} "), " {record_id}\n{{end}} ")],
    )
    def test_render__substitutes_record_values_once_and_preserves_literal_braces(
        self, report: CheckReport | None, expected: str
    ) -> None:
        text = (
            "  {{check}} {check} #{record_id} [{status}]\n"
            "{source} ({source_state}) to {target} ({target_state})\n"
            "{{{report}}}  "
        )
        processor = ActionRequestConfig.model_validate({**ACTION_REQUEST, "text": text})
        record = RecordDetails(
            record_id=RecordId(12),
            check=CheckName("review"),
            source=ProjectPathId("@/src/{report}.py"),
            source_state=FileState.present,
            target=ProjectPathId("@/guide.md"),
            target_state=FileState.missing,
            status=CheckStatus(" Needs review "),
            report=report,
        )

        assert processor.render(record) == (
            "  {check} review #CR-12-m [ Needs review ]\n"
            "@/src/{report}.py (present) to @/guide.md (missing)\n"
            "{" + expected + "}  "
        )


class TestCheckDefinition:
    def test_model_validate__allows_omitted_description(self) -> None:
        assert CheckDefinition.model_validate(CHECK).description is None

    @pytest.mark.parametrize("field", ["statuses", "processors"])
    def test_model_validate__requires_statuses_and_processors(self, field: str) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({key: value for key, value in CHECK.items() if key != field})

        (error,) = caught.value.errors()
        assert error["loc"] == (field,)

    @pytest.mark.parametrize(
        "statuses", [("pending", "done"), ("inconsistent", "pending", "consistent"), ("done", "pending")]
    )
    def test_validate_statuses__preserves_declaration_order(self, statuses: tuple[str, ...]) -> None:
        check = CheckDefinition.model_validate(
            {
                **CHECK,
                "statuses": dict.fromkeys(statuses, "Description"),
                "processors": {
                    "review": {**ACTION_REQUEST, "output": [status for status in statuses if status != "pending"]}
                },
            }
        )

        assert tuple(check.statuses) == statuses

    @pytest.mark.parametrize(
        "statuses",
        [
            ["pending", "passed", "failed"],
            {},
            {"pending": "Awaiting decision."},
            {"passed": "OK", "failed": "Error"},
            {"Pending": "Awaiting decision.", "passed": "OK", "failed": "Error"},
        ],
    )
    def test_validate_statuses__rejects_invalid_declarations(self, statuses: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "statuses": statuses})

        assert caught.value.errors()[0]["loc"] == ("statuses",)

    def test_model_validate__rejects_the_removed_final_statuses_field(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "final_statuses": ["passed"]})

        (error,) = caught.value.errors()
        assert error["loc"] == ("final_statuses",)
        assert error["type"] == "extra_forbidden"

    @pytest.mark.parametrize("processors", [{}, {"retry": {**CONSTANT, "input": ["failed"]}}])
    def test_validate_processor_statuses__requires_a_processor_accepting_pending(self, processors: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "processors": processors})

        (error,) = caught.value.errors()
        assert "processor" in error["msg"]
        assert "pending" in error["msg"]

    @pytest.mark.parametrize("processors", [[], "review", {"review": "command"}])
    def test_model_validate__requires_named_processor_tables(self, processors: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckDefinition.model_validate({**CHECK, "processors": processors})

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
            CheckDefinition.model_validate({**CHECK, "processors": {"review": processor}})

        (error,) = caught.value.errors()
        assert all(fragment in error["msg"] for fragment in ("review", status, field))

    def test_processor_for__accepts_shared_outputs_and_transitions_to_pending(self) -> None:
        processors = {
            "Review_2": {**COMMAND, "input": [" retry ", "Review"], "output": ["passed", "pending"]},
            "review_2": CODEX_CLI,
        }
        statuses = dict.fromkeys(["pending", "Review", " retry ", "passed", "failed", "manual"], "Description")
        check = CheckDefinition.model_validate({**CHECK, "statuses": statuses, "processors": processors})

        retry = check.processors[ProcessorName("Review_2")]
        assert retry.kind == "command"
        assert retry.input == (" retry ", "Review")
        assert retry.output == ("passed", "pending")
        assert check.processor_for(CheckStatus("Review")) == retry
        assert check.processor_for(CheckStatus(" retry ")) == retry
        assert check.processor_for(CheckStatus("retry")) is None
        assert check.processor_for(CheckStatus("pending")) == check.processors[ProcessorName("review_2")]
        assert check.processor_for(CheckStatus("manual")) is None
        assert check.processor_for(CheckStatus("passed")) is None
        assert check.processor_for(CheckStatus("removed")) is None

    @pytest.mark.parametrize("second", [CODEX_CLI, ACTION_REQUEST])
    def test_validate_processor_statuses__identifies_both_processors_accepting_one_status(
        self, second: dict[str, object]
    ) -> None:
        processors = {"first": COMMAND, "second": second}
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "processors": processors})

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
        statuses = dict.fromkeys(["pending", "suspected", "manual", "retry", "passed", "failed"], "Description")
        check = CheckDefinition.model_validate({**CHECK, "statuses": statuses, "processors": processors})

        assert list(check.processors) == list(processors)

    @pytest.mark.parametrize("definition", [{}, {"relation": ""}, {"relation": "2_links"}, {"relation": ["governs"]}])
    def test_model_validate__requires_one_relation_id(self, definition: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckDefinition.model_validate({**STATUS_FIELDS, **definition})

    def test_model_validate__rejects_unknown_fields(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckDefinition.model_validate({**CHECK, "unknown": True})

    def test_model_validate__defaults_to_no_prerequisites(self) -> None:
        assert CheckDefinition.model_validate(CHECK).prerequisites == ()

    @pytest.mark.parametrize("name", ["", "2_review", "review ", 42])
    def test_model_validate__identifies_invalid_prerequisite_name(self, name: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "prerequisites": ["audit", name]})

        (error,) = caught.value.errors()
        assert error["loc"] == ("prerequisites", 1)

    def test_model_validate__defaults_to_unrestricted_files_and_either_endpoint(self) -> None:
        check = CheckDefinition.model_validate(CHECK)

        assert check.files is None
        assert check.policy == PairSelectionPolicy.either

    def test_model_validate__omitting_files_keeps_the_policy_without_restricting_paths(self) -> None:
        check = CheckDefinition.model_validate({**CHECK, "policy": "both"})

        assert check.files is None
        assert check.policy == PairSelectionPolicy.both

    @pytest.mark.parametrize("name", ["all", "module-2.changes"])
    def test_model_validate__uses_either_for_a_fileset_without_a_policy(self, name: str) -> None:
        check = CheckDefinition.model_validate({**CHECK, "files": name})

        assert check.files == FilesetName(name)
        assert check.policy == PairSelectionPolicy.either

    @pytest.mark.parametrize("policy", ["source", "target", "both", "either"])
    def test_model_validate__accepts_supported_policies(self, policy: str) -> None:
        check = CheckDefinition.model_validate({**CHECK, "files": "Branch_changes2", "policy": policy})

        assert check.files == FilesetName("Branch_changes2")
        assert check.policy.value == policy

    @pytest.mark.parametrize("files", ["", "2_bad", "@/src", "changes | code", ["changed"]])
    def test_model_validate__requires_a_fileset_name(self, files: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "files": files})

        (error,) = caught.value.errors()
        assert error["loc"] == ("files",)

    @pytest.mark.parametrize("policy", ["", "Both", "any", False])
    def test_model_validate__rejects_invalid_policies(self, policy: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "policy": policy})

        (error,) = caught.value.errors()
        assert error["loc"] == ("policy",)
