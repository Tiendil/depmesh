from __future__ import annotations

import hashlib
from datetime import timedelta

import pydantic
import pytest
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import ProjectPathId

from depmesh.checks.entities import (
    BatchPolicy,
    CheckContext,
    CheckDefinition,
    CheckDescription,
    CheckFileSelection,
    CheckMode,
    CheckName,
    CheckRecordContext,
    CheckReport,
    CheckStatus,
    CodexProcessor,
    CommandProcessor,
    ConstantProcessor,
    FileSelectorDefinitions,
    FileSelectorName,
    ModeName,
    PairSelectionPolicy,
    PositiveDuration,
    ProcessorKind,
    ProcessorName,
    RecordDetails,
    RecordField,
    RecordId,
    RecordIdentity,
    _duration_input,
)
from depmesh.checks.tests.make import STATUS_FIELDS
from depmesh.domain.entities import FileState, RelationDescription, RelationDirection, RelationId

EMPTY_FILE_DIGEST = hashlib.sha256(b"").digest()
CHECK = {"relation": "governs", **STATUS_FIELDS}
COMMAND = {"kind": "command", "input": ["pending"], "output": ["passed", "failed"], "command": ["tool"]}
CODEX = {"kind": "codex", "input": ["pending"], "output": ["passed", "failed"], "prompt": "Review."}
CONSTANT = {"kind": "constant", "input": ["pending"], "output": ["passed"]}


class SelectorTable(BaseEntity):
    file_selectors: FileSelectorDefinitions


class TestFileSelectorName:
    @pytest.mark.parametrize("name", ["", "2_branch", "-branch", "branch ", "a.b", "a-b", "ñ", 42])
    def test_model_validate__rejects_invalid_selector_names(self, name: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            SelectorTable.model_validate({"file_selectors": {name: ["tool"]}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("file_selectors", name, "[key]")
        assert "FileSelectorName" in error["msg"]


class TestValidateDeclaredFileSelectorName:
    def test_rejects_reserved_name(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            SelectorTable.model_validate({"file_selectors": {"all": ["tool"]}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("file_selectors", "all", "[key]")
        assert "reserved" in error["msg"]

    @pytest.mark.parametrize("name", ["All", "ALL", "_", "all_changed2"])
    def test_accepts_other_valid_names(self, name: str) -> None:
        table = SelectorTable.model_validate({"file_selectors": {name: ["tool"]}})

        assert table.file_selectors == {FileSelectorName(name): ("tool",)}


class TestValidateCommand:
    @pytest.mark.parametrize("command", [["tool"], [" ", "", " --arg ", "--arg", "--arg"]])
    def test_preserves_each_command_item(self, command: list[str]) -> None:
        table = SelectorTable.model_validate({"file_selectors": {"changed": command}})

        assert table.file_selectors[FileSelectorName("changed")] == tuple(command)

    @pytest.mark.parametrize("command", ["tool --arg", {"command": "tool"}, {"tool"}, None, [], ["", "arg"]])
    def test_requires_an_array_with_an_executable(self, command: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            SelectorTable.model_validate({"file_selectors": {"changed": command}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("file_selectors", "changed")

    @pytest.mark.parametrize(("command", "position"), [([42], 0), (["tool", False], 1), (["tool", b"raw"], 1)])
    def test_requires_string_items(self, command: list[object], position: int) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            SelectorTable.model_validate({"file_selectors": {"changed": command}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("file_selectors", "changed", position)


class TestModeName:
    @pytest.mark.parametrize("name", ["", "2_feature", "feature ", "a/b", "a.b", "a-b"])
    def test_model_validate__rejects_invalid_mode_names(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "modes": {name: {"files": "all", "policy": "either"}}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("modes", name, "[key]")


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


class TestCheckMode:
    @pytest.mark.parametrize("policy", ["source", "target", "both", "either"])
    def test_model_validate__accepts_supported_policies(self, policy: str) -> None:
        mode = CheckMode.model_validate({"files": "Branch_changes2", "policy": policy})

        assert mode.files == "Branch_changes2"
        assert mode.policy.value == policy

    @pytest.mark.parametrize(
        "data",
        [
            {"files": "all"},
            {"policy": "either"},
            {"files": "2_bad", "policy": "target"},
            {"files": ["changed"], "policy": "source"},
            {"files": "all", "policy": "Both"},
            {"files": "all", "policy": "any"},
            {"files": "all", "policy": "either", "extra": True},
        ],
    )
    def test_model_validate__rejects_invalid_mode_declarations(self, data: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckMode.model_validate(data)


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


class TestCheckContext:
    adapter: pydantic.TypeAdapter[CheckContext] = pydantic.TypeAdapter(CheckContext)

    @pytest.mark.parametrize("value", [" Review:ci/α ", " "])
    def test_validate_python__preserves_exact_text(self, value: str) -> None:
        assert self.adapter.validate_python(value) == value

    @pytest.mark.parametrize("value", ["", 42, b"review"])
    def test_validate_python__requires_nonempty_text(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            self.adapter.validate_python(value)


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
        check = CheckDefinition.model_validate({**CHECK, "statuses": statuses, "final_statuses": ["Pending"]})

        assert list(check.statuses.items()) == list(statuses.items())
        assert check.is_final(CheckStatus("Pending"))
        assert not check.is_final(CheckStatus("pending"))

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
    @pytest.mark.parametrize("field", ["final_statuses", "prerequisites"])
    @pytest.mark.parametrize("value", ["pending", {"pending": "passed"}, {"pending", "passed"}, None])
    def test_rejects_non_arrays(self, field: str, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, field: value})

        (error,) = caught.value.errors()
        assert error["loc"] == (field,)


class TestValidateUnique:
    @pytest.mark.parametrize("names", [[], ["review", "Review"]])
    def test_accepts_distinct_prerequisite_names(self, names: list[str]) -> None:
        check = CheckDefinition.model_validate({**CHECK, "prerequisites": names})

        assert set(check.prerequisites) == set(names)

    @pytest.mark.parametrize(
        ("field", "values"),
        [
            ("final_statuses", ["passed", "failed", "passed"]),
            ("prerequisites", ["audit", "review", "audit"]),
        ],
    )
    def test_identifies_duplicate_value(self, field: str, values: list[str]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, field: values})

        (error,) = caught.value.errors()
        assert error["loc"] == (field,)
        assert "duplicate" in error["msg"]
        assert values[-1] in error["msg"]


class TestProcessorName:
    @pytest.mark.parametrize("name", ["", "2_review", "review ", "a.b", "a-b", "ñ", 42])
    def test_model_validate__rejects_invalid_names(self, name: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "processors": {name: COMMAND}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("processors", name, "[key]")


class TestProcessorDefinition:
    @pytest.mark.parametrize("field", ["kind", "input", "output", "command", "prompt"])
    def test_model_validate__requires_kind_status_lists_and_adapter_fields(self, field: str) -> None:
        definition = CODEX if field == "prompt" else COMMAND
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
            CommandProcessor.model_validate({**COMMAND, field: value})

        (error,) = caught.value.errors()
        assert error["loc"][0] == field

    @pytest.mark.parametrize("policy", ["pair", "source", "target", "frontier"])
    def test_model_validate__preserves_batch_settings(self, policy: str) -> None:
        processor = CodexProcessor.model_validate({**CODEX, "batch_by": policy, "max_batch_size": 1})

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


class TestCommandProcessor:
    def test_model_validate__preserves_arguments_and_applies_batch_defaults(self) -> None:
        processor = CommandProcessor.model_validate({**COMMAND, "command": ["./tool", "", " --arg ", "--arg"]})

        assert processor.kind == ProcessorKind.command
        assert processor.command == ("./tool", "", " --arg ", "--arg")
        assert processor.batch_by == BatchPolicy.pair
        assert processor.max_batch_size is None
        assert processor.timeout is None

    def test_model_validate__accepts_a_positive_batch_timeout(self) -> None:
        processor = CommandProcessor.model_validate({**COMMAND, "timeout": "1m0.5s"})

        assert processor.timeout == timedelta(seconds=60.5)

    @pytest.mark.parametrize("value", ["", "0s", "-1s", "1ns", "1", 1, True])
    def test_model_validate__rejects_invalid_timeouts(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CommandProcessor.model_validate({**COMMAND, "timeout": value})

        (error,) = caught.value.errors()
        assert error["loc"] == ("timeout",)

    @pytest.mark.parametrize("command", ["tool", [], ["", "arg"], ["tool", 1]])
    def test_model_validate__requires_an_executable_and_string_arguments(self, command: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            CommandProcessor.model_validate({**COMMAND, "command": command})

    @pytest.mark.parametrize("extra", [{"prompt": "Review."}, {"model": "small"}, {"reasoning_effort": "high"}])
    def test_model_validate__rejects_codex_settings(self, extra: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError):
            CommandProcessor.model_validate({**COMMAND, **extra})


class TestCodexProcessor:
    @pytest.mark.parametrize("prompt", ["  Compare.\nExplain.  ", " \n "])
    def test_model_validate__preserves_prompt(self, prompt: str) -> None:
        processor = CodexProcessor.model_validate({**CODEX, "prompt": prompt})

        assert processor.kind == ProcessorKind.codex
        assert processor.prompt == prompt
        assert processor.model is None
        assert processor.reasoning_effort is None
        assert processor.timeout is None

    def test_model_validate__preserves_model_and_effort_and_parses_batch_timeout(self) -> None:
        processor = CodexProcessor.model_validate(
            {**CODEX, "model": "custom/model", "reasoning_effort": "future level", "timeout": "1m0.5s"}
        )

        assert (processor.model, processor.reasoning_effort) == ("custom/model", "future level")
        assert processor.timeout == timedelta(seconds=60.5)

    @pytest.mark.parametrize("setting", ["model", "reasoning_effort"])
    @pytest.mark.parametrize("value", ["", " \t\n", 1, b"raw"])
    def test_model_validate__requires_nonblank_text_for_codex_options(self, setting: str, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CodexProcessor.model_validate({**CODEX, setting: value})

        (error,) = caught.value.errors()
        assert error["loc"] == (setting,)

    @pytest.mark.parametrize("prompt", ["", b"raw", 42, None])
    def test_model_validate__requires_a_nonempty_string_prompt(self, prompt: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            CodexProcessor.model_validate({**CODEX, "prompt": prompt})

    @pytest.mark.parametrize("extra", [{"command": ["tool"]}, {"timeout": "0s"}, {"timeout": 1}, {"role": "reviewer"}])
    def test_model_validate__rejects_invalid_settings(self, extra: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CodexProcessor.model_validate({**CODEX, **extra})

        (error,) = caught.value.errors()
        assert error["loc"] == tuple(extra)


class TestConstantProcessor:
    def test_model_validate__accepts_one_output_and_shared_batch_settings(self) -> None:
        definition = {**CONSTANT, "batch_by": "target", "max_batch_size": 2}
        check = CheckDefinition.model_validate({**CHECK, "processors": {"finish": definition}})

        processor = check.processor_for(CheckStatus("pending"))
        assert isinstance(processor, ConstantProcessor)
        assert processor.kind == ProcessorKind.constant
        assert processor.output == ("passed",)
        assert processor.batch_by == BatchPolicy.target
        assert processor.max_batch_size == 2

    @pytest.mark.parametrize("output", [[], ["passed", "failed"]])
    def test_model_validate__requires_exactly_one_output(self, output: list[str]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ConstantProcessor.model_validate({**CONSTANT, "output": output})

        (error,) = caught.value.errors()
        assert error["loc"] == ("output",)

    @pytest.mark.parametrize(
        "extra",
        [
            {"command": ["tool"]},
            {"prompt": "Review."},
            {"timeout": "1s"},
            {"model": "small"},
            {"reasoning_effort": "high"},
        ],
    )
    def test_model_validate__rejects_other_processor_fields(self, extra: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ConstantProcessor.model_validate({**CONSTANT, **extra})

        (error,) = caught.value.errors()
        assert error["loc"] == tuple(extra)


class TestCheckDefinition:
    def test_model_validate__allows_omitted_description(self) -> None:
        assert CheckDefinition.model_validate(CHECK).description is None

    @pytest.mark.parametrize("field", ["statuses", "final_statuses"])
    def test_model_validate__requires_explicit_status_fields(self, field: str) -> None:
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
                "final_statuses": [status for status in statuses if status != "pending"],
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

    @pytest.mark.parametrize("final", [[], [""], [False]])
    def test_model_validate__requires_a_nonempty_array_of_final_status_names(self, final: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "final_statuses": final})

        (error,) = caught.value.errors()
        assert error["loc"][0] == "final_statuses"

    @pytest.mark.parametrize("status", ["pending", "Passed", "failed "])
    def test_validate_final_statuses__requires_declared_results(self, status: str) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "final_statuses": ["passed", status]})

        (error,) = caught.value.errors()
        assert "final" in error["msg"]
        assert status in error["msg"]

    def test_is_final__distinguishes_intermediate_results_in_manual_checks(self) -> None:
        check = CheckDefinition.model_validate({**CHECK, "final_statuses": ["passed"]})

        assert check.is_final(CheckStatus("passed"))
        assert not check.is_final(CheckStatus("failed"))
        assert not check.is_final(CheckStatus("pending"))
        assert not check.is_final(CheckStatus("removed"))
        assert check.processors == {}
        assert check.processor_for(CheckStatus("failed")) is None

    @pytest.mark.parametrize("processors", [[], "review", {"review": "command"}])
    def test_model_validate__requires_named_processor_tables(self, processors: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckDefinition.model_validate({**CHECK, "processors": processors})

    @pytest.mark.parametrize(
        ("field", "status", "reason"),
        [("input", "Pending", "input"), ("output", "passed ", "output"), ("input", "failed", "final")],
    )
    def test_validate_processor_statuses__identifies_processor_and_status(
        self, field: str, status: str, reason: str
    ) -> None:
        processor = {**COMMAND, field: ["pending" if field == "input" else "passed", status]}
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "processors": {"review": processor}})

        (error,) = caught.value.errors()
        assert all(fragment in error["msg"] for fragment in ("review", status, reason))

    def test_processor_for__accepts_shared_outputs_and_acyclic_transitions_to_pending(self) -> None:
        processors = {
            "Review_2": {**COMMAND, "input": [" retry ", "Review"], "output": ["passed", "pending"]},
            "review_2": CODEX,
        }
        statuses = dict.fromkeys(["pending", "Review", " retry ", "passed", "failed", "manual"], "Description")
        check = CheckDefinition.model_validate({**CHECK, "statuses": statuses, "processors": processors})

        retry = check.processors[ProcessorName("Review_2")]
        assert isinstance(retry, CommandProcessor)
        assert retry.input == (" retry ", "Review")
        assert retry.output == ("passed", "pending")
        assert check.processor_for(CheckStatus("Review")) == retry
        assert check.processor_for(CheckStatus(" retry ")) == retry
        assert check.processor_for(CheckStatus("retry")) is None
        assert check.processor_for(CheckStatus("pending")) == check.processors[ProcessorName("review_2")]
        assert check.processor_for(CheckStatus("manual")) is None
        assert check.processor_for(CheckStatus("passed")) is None

    def test_validate_transitions__identifies_both_processors_accepting_one_status(self) -> None:
        processors = {"first": COMMAND, "second": {**CODEX, "output": ["passed"]}}
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "processors": processors})

        (error,) = caught.value.errors()
        assert all(fragment in error["msg"] for fragment in ("first", "second", "pending"))

    @pytest.mark.parametrize(
        ("processors", "cycle"),
        [
            ({"retry": {**COMMAND, "output": ["passed", "pending"]}}, ["retry", "pending"]),
            (
                {
                    "first": {**COMMAND, "input": ["manual", "pending"], "output": ["passed", "suspected"]},
                    "second": {**CODEX, "input": ["suspected"], "output": ["pending"]},
                },
                ["first", "second", "pending", "suspected"],
            ),
            (
                {
                    "one": {**COMMAND, "input": ["manual"], "output": ["suspected"]},
                    "two": {**CODEX, "input": ["suspected"], "output": ["retry"]},
                    "three": {**COMMAND, "input": ["retry"], "output": ["manual"]},
                },
                ["one", "two", "three", "manual", "suspected", "retry"],
            ),
        ],
        ids=["self", "second-input-and-output", "unreachable"],
    )
    def test_validate_transitions__rejects_cycles_on_any_automatic_path(
        self, processors: dict[str, object], cycle: list[str]
    ) -> None:
        statuses = dict.fromkeys(["pending", "suspected", "manual", "retry", "passed", "failed"], "Description")
        with pytest.raises(pydantic.ValidationError) as caught:
            CheckDefinition.model_validate({**CHECK, "statuses": statuses, "processors": processors})

        (error,) = caught.value.errors()
        assert "cycle" in error["msg"]
        assert all(fragment in error["msg"] for fragment in cycle)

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

    @pytest.mark.parametrize("modes", [[], "feature", {"feature": "changed"}])
    def test_model_validate__requires_named_mode_tables(self, modes: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            CheckDefinition.model_validate({**CHECK, "modes": modes})

    @pytest.mark.parametrize("data", [CHECK, {**CHECK, "modes": {}}])
    def test_resolve_mode__supplies_default_without_adding_a_declaration(self, data: object) -> None:
        check = CheckDefinition.model_validate(data)

        assert check.resolve_mode(ModeName("default")) == CheckMode(
            files=FileSelectorName("all"), policy=PairSelectionPolicy.either
        )
        assert check.modes == {}

    def test_resolve_mode__does_not_add_default_to_declared_modes(self) -> None:
        check = CheckDefinition.model_validate(
            {**CHECK, "modes": {"feature": {"files": "branch", "policy": "target"}}}
        )

        assert check.resolve_mode(ModeName("default")) is None

    @pytest.mark.parametrize("name", ["default", "Feature_changed2"])
    def test_resolve_mode__uses_explicit_definition(self, name: str) -> None:
        check = CheckDefinition.model_validate({**CHECK, "modes": {name: {"files": "branch", "policy": "target"}}})

        assert check.resolve_mode(ModeName(name)) == CheckMode(
            files=FileSelectorName("branch"), policy=PairSelectionPolicy.target
        )

    def test_resolve_mode__returns_none_for_undeclared_name(self) -> None:
        check = CheckDefinition.model_validate(CHECK)

        assert check.resolve_mode(ModeName("Default")) is None
