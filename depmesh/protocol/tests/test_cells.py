import json
import shlex
from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.core.entities import ToolName
from llm_tool_cli.paths import CacheRootPath, ProjectConfigPath, ProjectPathId
from llm_tool_cli.protocol import Protocol
from llm_tool_cli.protocol.logic_cells.base import LogicCell
from llm_tool_cli.protocol.output_cells import AutomationOutputCell, HumanOutputCell, LLMOutputCell
from llm_tool_cli.protocol.output_cells.base import OutputCell, RenderContext
from llm_tool_cli.protocol.tests.helpers import cell_payloads

from depmesh.checks.entities import (
    PENDING,
    ActionRequest,
    ActionRequestId,
    CheckContext,
    CheckDescription,
    CheckName,
    CheckRecordContext,
    CheckReport,
    CheckStatus,
    DispatchCount,
    RecordCount,
    RecordDetails,
    RecordField,
    RecordFieldValue,
    RecordId,
)
from depmesh.discovery.entities import QueryResult
from depmesh.domain.entities import (
    ArtifactId,
    Dependency,
    FileState,
    RelationDescription,
    RelationDirection,
    RelationId,
)
from depmesh.filesets import PropertyTemplate
from depmesh.filesets.entities import DeclaredPropertyName, FilesetName, PropertyValue
from depmesh.processing.entities import BatchCount, ProcessingResult
from depmesh.protocol.cells import (
    ActionRequestCell,
    CheckProcessCell,
    CheckRecordsCell,
    CheckScanCell,
    CheckSummaryCell,
    ContextCell,
    DependenciesCell,
    FilesetMembersCell,
    FilesetMembershipsCell,
    _bash_argument,
    _display_detail,
    _display_name,
    _display_record_value,
    _display_statuses,
    check_delete_cell,
    check_mark_cell,
    context_delete_cell,
    fileset_cell,
    relation_cells,
)


def dependency(relation: str, artifact: str, state: FileState) -> Dependency:
    return Dependency(relation=RelationId(relation), artifact=ArtifactId(artifact), state=state)


def direction(id_: str, description: str | None) -> RelationDirection:
    return RelationDirection(
        id=RelationId(id_),
        description=RelationDescription(description) if description is not None else None,
    )


def payloads(cells: list[OutputCell]) -> list[dict[str, object]]:
    return [cell.model_dump(exclude={"id"}) for cell in cells]


def render_one(cell: LogicCell, protocol: Protocol) -> str:
    (output,) = cell.render(protocol)
    context = RenderContext(index=0, total=1, tool_name=ToolName("depmesh"))
    return output.render(context).decode("utf-8")


class TestDisplayName:
    @pytest.mark.parametrize("name", ["modules", "@/café notes.md", "draft (missing) copy"])
    def test_leaves_ordinary_names_unchanged(self, name: str) -> None:
        assert _display_name(name, separator=None) == name

    @pytest.mark.parametrize(
        "name", [" leading", "trailing ", 'a"b', "a'b", "a\\b", "a\nb", "a\rb", "a\tb", "a (missing)"]
    )
    def test_quotes_ambiguous_names_as_json_strings(self, name: str) -> None:
        assert _display_name(name, separator=None) == json.dumps(name)


class TestDisplayRecordValue:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (None, "null"),
            (RecordId(12), "12"),
            (FileState.missing, "missing"),
            (CheckReport("two words"), "two words"),
        ],
    )
    def test_displays_unambiguous_values(self, value: RecordFieldValue, expected: str) -> None:
        assert _display_record_value(value, "  ") == expected

    @pytest.mark.parametrize("value", ["", "null", " padded ", "two  words", "a\r\nb\n", "a\tb", "a\x1bb"])
    def test_quotes_ambiguous_values_without_losing_text(self, value: str) -> None:
        assert _display_record_value(CheckReport(value), "  ") == json.dumps(value)


class TestDisplayDetail:
    @pytest.mark.parametrize(
        ("text", "display"),
        [
            ("line\n", "line"),
            ("first\nsecond\nthird", "first\n    second\n    third"),
            ("first\r\nsecond\r\n", "first\n    second"),
            ("first\none\ttwo\nlast", 'first\n    "one\\ttwo"\n    last'),
        ],
    )
    def test_indents_continuations_and_quotes_only_unsafe_lines(self, text: str, display: str) -> None:
        assert _display_detail(text) == display

    def test_preserves_an_internal_blank_line(self) -> None:
        assert [line.rstrip() for line in _display_detail("first\n\nlast").splitlines()] == ["first", "", "    last"]

    @pytest.mark.parametrize("text", ["", " padded ", "line\rbreak", "line\tbreak", "a\x1bb"])
    def test_quotes_empty_or_nonprintable_text(self, text: str) -> None:
        assert _display_detail(text) == json.dumps(text)


class TestDisplayStatuses:
    def test_empty_counts(self) -> None:
        assert _display_statuses({}) == ""

    @pytest.mark.parametrize("name", ["left,right", "left=right", "value ", "line\nbreak"])
    def test_quotes_ambiguous_names_and_separates_counts(self, name: str) -> None:
        assert _display_statuses({CheckStatus(name): 1, PENDING: 2}) == f"{json.dumps(name)}=1, pending=2"


class TestDependenciesCell:
    @pytest.mark.parametrize(
        ("artifact", "state", "display"),
        [
            ("@/ok", FileState.present, "@/ok"),
            ("@/ok ", FileState.present, '"@/ok "'),
            ("@/a\nb", FileState.present, r'"@/a\nb"'),
            ("@/a\u2028b", FileState.present, r'"@/a\u2028b"'),
            (r"@/a\nb", FileState.present, r'"@/a\\nb"'),
            ("@/a\rb", FileState.present, r'"@/a\rb"'),
            ("@/a\tb", FileState.present, r'"@/a\tb"'),
            ('@/a"b', FileState.present, r'"@/a\"b"'),
            ("@/file", FileState.missing, "@/file (missing)"),
            ("@/file (missing)", FileState.present, '"@/file (missing)"'),
            ("@/file (missing)", FileState.missing, '"@/file (missing)" (missing)'),
        ],
    )
    def test_render__keeps_path_and_state_distinct_on_one_line(
        self, artifact: str, state: FileState, display: str
    ) -> None:
        result = QueryResult(dependencies=(dependency("tests", artifact, state),))
        cell = DependenciesCell(result=result, directions=())

        for protocol in (Protocol.human, Protocol.llm):
            lines = render_one(cell, protocol).splitlines()
            # The last line is the human separator or the closing LLM frame.
            assert lines[lines.index("") + 1 : -1] == [f"- {display}"]

        (record,) = cell_payloads([json.loads(render_one(cell, Protocol.automation))])
        assert (record["dependency"], record["state"]) == (artifact, state.value)

    def test_model_validate__rejects_journal_delivery(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            DependenciesCell.model_validate(
                {"result": QueryResult(dependencies=()), "directions": (), "is_journal": True}
            )

    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_render__repeated_calls_preserve_payloads_and_input(self, protocol: Protocol) -> None:
        cell = DependenciesCell(
            result=QueryResult(dependencies=(dependency("tests", "@/a.py", FileState.present),)),
            directions=(direction("tests", "Tests for café."),),
        )
        original = cell.model_dump()

        first = cell.render(protocol)
        cell.render(Protocol.automation)
        second = cell.render(protocol)

        assert payloads(first) == payloads(second)
        assert {output.id for output in first}.isdisjoint(output.id for output in second)
        assert cell.model_dump() == original

    @pytest.fixture
    def dependencies_cell(self) -> DependenciesCell:
        result = QueryResult(
            dependencies=(
                dependency("tests", "@/b.py", FileState.missing),
                dependency("imports", "@/a.py", FileState.present),
                dependency("tests", "@/a.py", FileState.present),
                dependency("tests", "@/a.py", FileState.present),
            )
        )
        return DependenciesCell(result=result, directions=(direction("tests", "Tests for café."),))

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__grouped_markdown_is_sorted_and_deduplicated(
        self, protocol: Protocol, dependencies_cell: DependenciesCell
    ) -> None:
        assert payloads(dependencies_cell.render(protocol)) == [
            {
                "kind": "dependencies",
                "media_type": "text/markdown",
                "content": "- @/a.py",
                "meta": {"type": "dependencies", "relation": "imports"},
            },
            {
                "kind": "dependencies",
                "media_type": "text/markdown",
                "content": "Tests for café.\n\n- @/a.py\n- @/b.py (missing)",
                "meta": {"type": "dependencies", "relation": "tests"},
            },
        ]

    def test_render__automation_keeps_individual_structured_dependencies(
        self, dependencies_cell: DependenciesCell
    ) -> None:
        assert payloads(dependencies_cell.render(Protocol.automation)) == [
            {
                "kind": "dependency",
                "media_type": None,
                "content": None,
                "meta": {"type": "dependency", "relation": "imports", "dependency": "@/a.py", "state": "present"},
            },
            {
                "kind": "dependency",
                "media_type": None,
                "content": None,
                "meta": {"type": "dependency", "relation": "tests", "dependency": "@/a.py", "state": "present"},
            },
            {
                "kind": "dependency",
                "media_type": None,
                "content": None,
                "meta": {"type": "dependency", "relation": "tests", "dependency": "@/b.py", "state": "missing"},
            },
        ]

    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_render__empty_result(self, protocol: Protocol) -> None:
        assert DependenciesCell(result=QueryResult(dependencies=()), directions=()).render(protocol) == []

    @pytest.mark.parametrize("description", [None, "Artifacts tested by this artifact."])
    def test_render__optional_description(self, description: str | None) -> None:
        cells = DependenciesCell(
            result=QueryResult(dependencies=(dependency("tested_by", "@/a.py", FileState.present),)),
            directions=(direction("tested_by", description),),
        ).render(Protocol.llm)

        prefix = f"{description}\n\n" if description else ""
        assert cells[0].content == prefix + "- @/a.py"

    @pytest.mark.parametrize(
        ("protocol", "cell_type"),
        [
            (Protocol.human, HumanOutputCell),
            (Protocol.llm, LLMOutputCell),
            (Protocol.automation, AutomationOutputCell),
        ],
    )
    def test_render__results_use_selected_output_type(self, protocol: Protocol, cell_type: type[OutputCell]) -> None:
        cell = DependenciesCell(
            result=QueryResult(dependencies=(dependency("tests", "@/a.py", FileState.present),)),
            directions=(),
        )

        outputs = cell.render(protocol)

        assert len(outputs) == 1
        assert all(isinstance(output, cell_type) for output in outputs)


class TestCheckSummaryCell:
    @pytest.fixture
    def cell(self) -> CheckSummaryCell:
        return CheckSummaryCell(
            statuses_by_check={
                CheckName("review"): {PENDING: 2},
                CheckName("audit"): {},
                CheckName("coverage"): {CheckStatus("failed"): 1, PENDING: 1},
            }
        )

    def test_totals__accumulates_statuses_in_first_appearance_order(self, cell: CheckSummaryCell) -> None:
        assert list(cell.totals.items()) == [("pending", 3), ("failed", 1)]

    def test_model_validate__rejects_journal_delivery(self, cell: CheckSummaryCell) -> None:
        assert not cell.is_journal
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            CheckSummaryCell.model_validate({**cell.model_dump(), "is_journal": True})

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__ends_with_totals_without_scan_statistics(
        self, protocol: Protocol, cell: CheckSummaryCell
    ) -> None:
        (output,) = cell.render(protocol)

        assert output.kind == "check_summary"
        assert output.media_type == "text/markdown"
        assert output.model_dump()["meta"] == {"type": "check_summary"}
        assert output.content is not None
        assert [line.split() for line in output.content.splitlines() if line.strip()] == [
            ["Check", "Pairs", "Statuses"],
            ["review", "2", "pending=2"],
            ["audit", "0"],
            ["coverage", "2", "failed=1,", "pending=1"],
            ["Total", "4", "pending=3,", "failed=1"],
        ]

    def test_render__automation_preserves_zero_rows_and_exact_status_names(self) -> None:
        status = CheckStatus(" retired ")
        cell = CheckSummaryCell(statuses_by_check={CheckName("review"): {status: 2}, CheckName("audit"): {}})

        assert cell_payloads([json.loads(render_one(cell, Protocol.automation))]) == [
            {
                "type": "check_summary",
                "checks": [
                    {"check": "review", "pairs": 2, "statuses": {status: 2}},
                    {"check": "audit", "pairs": 0, "statuses": {}},
                ],
                "pairs": 2,
                "statuses": {status: 2},
                "content": None,
            }
        ]

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__zero_totals_without_participating_checks(self, protocol: Protocol) -> None:
        (output,) = CheckSummaryCell(statuses_by_check={}).render(protocol)

        assert output.content is not None
        assert output.content.splitlines()[-1].split() == ["Total", "0"]


class TestCheckScanCell:
    @pytest.fixture
    def cell(self) -> CheckScanCell:
        return CheckScanCell(
            statuses_by_check={
                CheckName("review"): {CheckStatus("passed"): 1, PENDING: 2},
                CheckName("audit"): {},
                CheckName("coverage"): {PENDING: 1},
            },
            files_examined=4,
            records_created=1,
            records_removed=2,
        )

    def test_totals__accumulates_statuses_in_first_appearance_order(self, cell: CheckScanCell) -> None:
        assert list(cell.totals.items()) == [("passed", 1), ("pending", 3)]

    def test_model_validate__rejects_journal_delivery(self, cell: CheckScanCell) -> None:
        assert not cell.is_journal
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            CheckScanCell.model_validate({**cell.model_dump(), "is_journal": True})

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__shows_all_counts_in_declaration_order(self, protocol: Protocol, cell: CheckScanCell) -> None:
        (output,) = cell.render(protocol)

        assert output.kind == "check_scan"
        assert output.media_type == "text/markdown"
        assert output.content is not None
        assert [line.split() for line in output.content.splitlines() if line.strip()] == [
            ["Check", "Pairs", "Statuses"],
            ["review", "3", "passed=1,", "pending=2"],
            ["audit", "0"],
            ["coverage", "1", "pending=1"],
            ["Total", "4", "passed=1,", "pending=3"],
            ["Files", "examined", "4"],
            ["Records", "created", "1"],
            ["Records", "removed", "2"],
        ]

    def test_render__automation_has_structured_counts(self, cell: CheckScanCell) -> None:
        assert cell_payloads([json.loads(render_one(cell, Protocol.automation))]) == [
            {
                "type": "check_scan",
                "checks": [
                    {"check": "review", "pairs": 3, "statuses": {"passed": 1, "pending": 2}},
                    {"check": "audit", "pairs": 0, "statuses": {}},
                    {"check": "coverage", "pairs": 1, "statuses": {"pending": 1}},
                ],
                "pairs": 4,
                "statuses": {"passed": 1, "pending": 3},
                "files_examined": 4,
                "records_created": 1,
                "records_removed": 2,
                "content": None,
            }
        ]

    def test_render__preserves_custom_status_text_without_inserting_new_lines(self) -> None:
        status = CheckStatus(" needs\nreview ")
        cell = CheckScanCell(
            statuses_by_check={CheckName("review"): {status: 1}},
            files_examined=2,
            records_created=0,
            records_removed=0,
        )
        for protocol in (Protocol.human, Protocol.llm):
            output = render_one(cell, protocol)
            assert output.count(f"{json.dumps(status)}=1") == 2
        (record,) = cell_payloads([json.loads(render_one(cell, Protocol.automation))])
        assert record["statuses"] == {status: 1}

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__zero_totals_without_participating_checks(self, protocol: Protocol) -> None:
        cell = CheckScanCell(statuses_by_check={}, files_examined=0, records_created=0, records_removed=0)
        (output,) = cell.render(protocol)

        assert output.content is not None
        lines = [line.split() for line in output.content.splitlines()]
        assert ["Total", "0"] in lines
        assert ["Files", "examined", "0"] in lines
        assert ["Records", "created", "0"] in lines
        assert ["Records", "removed", "0"] in lines


@pytest.fixture
def action_request() -> ActionRequest:
    return ActionRequest(
        record_id=RecordId(17),
        text="Review @/café.py.\nCompare the two versions.",
        transitions=(CheckStatus("consistent"), CheckStatus(" needs 'review' "), CheckStatus("-skip"), PENDING),
    )


class TestCheckProcessCell:
    @pytest.fixture
    def result(self, action_request: ActionRequest) -> ProcessingResult:
        return ProcessingResult(
            records_processed=RecordCount(3),
            dispatches=DispatchCount(5),
            batches=BatchCount(2),
            frontier_size=RecordCount(4),
            action_request=action_request,
        )

    def test_model_validate__rejects_journal_delivery(self, result: ProcessingResult) -> None:
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            CheckProcessCell.model_validate({"result": result, "is_journal": True})

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__shows_work_counts_and_frontier_size(self, result: ProcessingResult, protocol: Protocol) -> None:
        (output,) = CheckProcessCell(result=result).render(protocol)

        assert output.kind == "check_process"
        assert output.media_type == "text/markdown"
        assert output.content is not None
        assert [" ".join(line.split()) for line in output.content.splitlines()] == [
            "Records processed 3",
            "Dispatches 5",
            "Batches 2",
            "Frontier size 4",
        ]

    def test_render__automation_keeps_the_request_separate_from_work_counts(self, result: ProcessingResult) -> None:
        cell = CheckProcessCell(result=result)
        assert cell_payloads([json.loads(render_one(cell, Protocol.automation))]) == [
            {
                "type": "check_process",
                "records_processed": 3,
                "dispatches": 5,
                "batches": 2,
                "frontier_size": 4,
                "content": None,
            }
        ]


class TestActionRequestCell:
    @pytest.fixture
    def cell(self, action_request: ActionRequest, tmp_path: Path) -> ActionRequestCell:
        return ActionRequestCell(
            action_request_id=ActionRequestId.build(42),
            request=action_request,
            config_path=ProjectConfigPath(tmp_path / "custom config.toml"),
            cache_dir=CacheRootPath(tmp_path / "project's cache"),
        )

    def test_model_validate__rejects_journal_delivery(self, cell: ActionRequestCell) -> None:
        assert not cell.is_journal
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            ActionRequestCell.model_validate({**cell.model_dump(), "is_journal": True})

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__shows_one_completion_command_per_status_in_order(
        self, cell: ActionRequestCell, protocol: Protocol
    ) -> None:
        (output,) = cell.render(protocol)

        assert output.kind == "action_request"
        assert output.media_type == "text/markdown"
        assert output.model_dump()["meta"] == {"type": "action_request", "action_request_id": "AR-42-Q"}
        assert output.content is not None
        assert cell.request.text in output.content
        assert "--no-continue" in output.content
        commands = [shlex.split(line) for line in output.content.splitlines() if "complete-action-request" in line]
        assert [command[command.index("complete-action-request") :] for command in commands] == [
            ["complete-action-request", "AR-42-Q", "consistent"],
            ["complete-action-request", "AR-42-Q", " needs 'review' "],
            ["complete-action-request", "AR-42-Q", "--", "-skip"],
            ["complete-action-request", "AR-42-Q", "pending"],
        ]
        for command in commands:
            assert command[0] == "depmesh"
            assert command[command.index("--config") + 1] == str(cell.config_path)
            assert command[command.index("--cache-dir") + 1] == str(cell.cache_dir)
            if protocol == Protocol.llm:
                assert command[command.index("-p") + 1] == "llm"

    def test_render__escapes_terminal_controls_only_for_text(self, cell: ActionRequestCell) -> None:
        text = "Review this report.\r\nWarning\x1b[31m\nSee the source."
        status = CheckStatus("needs\nreview\x1b")
        cell = cell.replace(request=cell.request.replace(text=text, transitions=(status,)))

        for protocol in (Protocol.human, Protocol.llm):
            output = render_one(cell, protocol)
            assert "\x1b" not in output
            assert "Review this report.\nWarning\\x1b[31m\nSee the source." in output
            assert r"complete-action-request AR-42-Q $'needs\x0areview\x1b'" in output

        (record,) = cell_payloads([json.loads(render_one(cell, Protocol.automation))])
        assert record["content"] == text
        assert record["transitions"] == [status]

    def test_render__automation_preserves_instructions_and_exact_status_names(self, cell: ActionRequestCell) -> None:
        assert cell_payloads([json.loads(render_one(cell, Protocol.automation))]) == [
            {
                "type": "action_request",
                "action_request_id": "AR-42-Q",
                "content": "Review @/café.py.\nCompare the two versions.",
                "transitions": ["consistent", " needs 'review' ", "-skip", "pending"],
            }
        ]


class TestBashArgument:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("approved", "approved"),
            ("needs review", "'needs review'"),
            ("a'\\\nb", r"$'a\x27\x5c\x0ab'"),
            ("a\u2028b", r"$'a\xe2\x80\xa8b'"),
        ],
    )
    def test_quotes_one_argument_without_control_characters(self, value: str, expected: str) -> None:
        assert _bash_argument(value) == expected


class TestCheckMarkCell:
    @pytest.mark.parametrize("count", [0, 3])
    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_delivers_a_metadata_only_count_in_all_protocols(self, protocol: Protocol, count: int) -> None:
        cell = check_mark_cell(RecordCount(count))

        assert not cell.is_journal
        assert payloads(cell.render(protocol)) == [
            {
                "kind": "check_mark",
                "media_type": None,
                "content": None,
                "meta": {"type": "check_mark", "records_changed": count},
            }
        ]


class TestCheckDeleteCell:
    @pytest.mark.parametrize("count", [0, 3])
    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_delivers_a_metadata_only_count_in_all_protocols(self, protocol: Protocol, count: int) -> None:
        cell = check_delete_cell(RecordCount(count))

        assert not cell.is_journal
        assert payloads(cell.render(protocol)) == [
            {
                "kind": "check_delete",
                "media_type": None,
                "content": None,
                "meta": {"type": "check_delete", "records_removed": count},
            }
        ]


class TestContextCell:
    def test_model_validate__rejects_journal_delivery(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            ContextCell.model_validate({"context": "strict", "records": 1, "is_journal": True})

    @pytest.mark.parametrize(
        ("name", "display"),
        [("strict", "strict"), (" padded ", '" padded "'), ("a\nb", r'"a\nb"'), ('"quoted"', r'"\"quoted\""')],
    )
    def test_render__quotes_ambiguous_names_only_for_text(self, name: str, display: str) -> None:
        cell = ContextCell(context=CheckContext(name), records=RecordCount(2))

        for protocol, separator in ((Protocol.human, ": "), (Protocol.llm, "=")):
            lines = render_one(cell, protocol).splitlines()
            assert f"context{separator}{display}" in lines
            assert f"records{separator}2" in lines
        assert cell_payloads([json.loads(render_one(cell, Protocol.automation))]) == [
            {"type": "context", "context": name, "records": 2, "content": None}
        ]


class TestContextDeleteCell:
    @pytest.mark.parametrize("count", [0, 3])
    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_delivers_a_metadata_only_count_in_all_protocols(self, protocol: Protocol, count: int) -> None:
        cell = context_delete_cell(RecordCount(count))

        assert not cell.is_journal
        assert payloads(cell.render(protocol)) == [
            {
                "kind": "context_delete",
                "media_type": None,
                "content": None,
                "meta": {"type": "context_delete", "records_removed": count},
            }
        ]


class TestCheckRecordsCell:
    @pytest.fixture
    def record(self) -> RecordDetails:
        return RecordDetails(
            record_id=RecordId(17),
            check=CheckName("review"),
            source=ProjectPathId("@/docs.md"),
            source_state=FileState.present,
            target=ProjectPathId("@/missing.py"),
            target_state=FileState.missing,
            status=PENDING,
            report=None,
        )

    @pytest.fixture
    def cell(self, record: RecordDetails) -> CheckRecordsCell:
        governs = direction("governs", "Governed artifacts.")
        return CheckRecordsCell(
            records=(
                record,
                record.replace(
                    record_id=RecordId(3),
                    check=CheckName("audit"),
                    status=CheckStatus("failed"),
                    report=CheckReport("Check the first line.\nSee the next line."),
                ),
                record.replace(
                    record_id=RecordId(14),
                    source=ProjectPathId("@/future.md"),
                    source_state=FileState.missing,
                    target=ProjectPathId("@/app.py"),
                    target_state=FileState.present,
                ),
                record.replace(record_id=RecordId(42), check=CheckName("coverage")),
            ),
            checks={
                CheckName("coverage"): CheckRecordContext(
                    description=None, relation=direction("covers", "Covered artifacts.")
                ),
                CheckName("audit"): CheckRecordContext(description=CheckDescription("Audit code."), relation=governs),
                CheckName("review"): CheckRecordContext(
                    description=CheckDescription("Check rules."), relation=governs
                ),
            },
            fields=None,
        )

    def test_model_validate__rejects_journal_delivery(self, cell: CheckRecordsCell) -> None:
        assert not cell.is_journal
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            CheckRecordsCell.model_validate({**cell.model_dump(), "is_journal": True})

    @pytest.mark.parametrize("protocol", list(Protocol))
    @pytest.mark.parametrize("fields", [None, (RecordField.check,)])
    def test_render__empty_result(self, protocol: Protocol, fields: tuple[RecordField, ...] | None) -> None:
        assert CheckRecordsCell(records=(), checks={}, fields=fields).render(protocol) == []

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__projects_only_requested_columns_and_preserves_duplicate_rows(
        self, cell: CheckRecordsCell, protocol: Protocol
    ) -> None:
        projected = CheckRecordsCell(
            records=cell.records, checks=cell.checks, fields=(RecordField.target, RecordField.source_state)
        )

        (output,) = projected.render(protocol)

        assert output.content is not None
        assert [line.split() for line in output.content.splitlines()] == [
            ["target", "source_state"],
            ["@/missing.py", "present"],
            ["@/missing.py", "present"],
            ["@/app.py", "missing"],
            ["@/missing.py", "present"],
        ]

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__projects_descriptions_and_reports_in_their_own_rows(
        self, cell: CheckRecordsCell, protocol: Protocol
    ) -> None:
        fields = (RecordField.report, RecordField.check_description, RecordField.relation_description)
        projected = CheckRecordsCell(records=cell.records, checks=cell.checks, fields=fields)

        (output,) = projected.render(protocol)

        assert output.content is not None
        assert [" ".join(line.split()) for line in output.content.splitlines()] == [
            "report check_description relation_description",
            "null Check rules. Governed artifacts.",
            r'"Check the first line.\nSee the next line." Audit code. Governed artifacts.',
            "null Check rules. Governed artifacts.",
            "null null Covered artifacts.",
        ]

    @pytest.mark.parametrize("report", [None, "", "null", "line one\r\nline two\n"])
    def test_render__automation_keeps_exact_selected_values_and_omits_all_other_fields(
        self, record: RecordDetails, report: str | None
    ) -> None:
        completed = record.replace(
            status=CheckStatus("failed"), report=CheckReport(report) if report is not None else None
        )
        projected = CheckRecordsCell(
            records=(completed,),
            checks={record.check: CheckRecordContext(description=None, relation=direction("governs", None))},
            fields=(
                RecordField.report,
                RecordField.target_state,
                RecordField.record_id,
                RecordField.relation_description,
            ),
        )

        assert cell_payloads([json.loads(render_one(projected, Protocol.automation))]) == [
            {
                "type": "check_record",
                "report": report,
                "target_state": "missing",
                "record_id": 17,
                "relation_description": None,
                "content": None,
            }
        ]

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__shares_descriptions_in_first_appearance_order(
        self, cell: CheckRecordsCell, protocol: Protocol
    ) -> None:
        (output,) = cell.render(protocol)

        assert output.kind == "check_records"
        assert output.media_type == "text/markdown"
        assert output.model_dump()["meta"] == {"type": "check_records"}
        assert output.content is not None
        lines = output.content.splitlines()
        assert [line for line in lines if line.startswith("Check ")] == [
            "Check review (relation governs) — Check rules.",
            "Check audit (relation governs) — Audit code.",
            "Check coverage (relation covers)",
        ]
        assert [line for line in lines if line.startswith("Relation ")] == [
            "Relation governs — Governed artifacts.",
            "Relation covers — Covered artifacts.",
        ]

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__keeps_rows_in_query_order_and_indents_reports_under_their_record(
        self, cell: CheckRecordsCell, protocol: Protocol
    ) -> None:
        (output,) = cell.render(protocol)

        assert output.content is not None
        lines = output.content.splitlines()
        header = [line.split() for line in lines].index(["ID", "Status", "Check", "Source", "Target"])
        rows = lines[header + 1 :]
        assert [" ".join(line.split()) for line in rows] == [
            "17 pending review @/docs.md @/missing.py (missing)",
            "3 failed audit @/docs.md @/missing.py (missing)",
            "Report: Check the first line.",
            "See the next line.",
            "14 pending review @/future.md (missing) @/app.py",
            "42 pending coverage @/docs.md @/missing.py (missing)",
        ]
        assert rows[2].startswith(" ") and rows[3].startswith(" ")

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__preserves_a_long_path_without_padding_every_row_to_its_length(
        self, record: RecordDetails, protocol: Protocol
    ) -> None:
        source = ProjectPathId("@/" + "a" * 200 + ".md")
        cell = CheckRecordsCell(
            records=(record, record.replace(record_id=RecordId(18), source=source)),
            checks={record.check: CheckRecordContext(description=None, relation=direction("governs", None))},
            fields=None,
        )

        (output,) = cell.render(protocol)

        assert output.content is not None
        short_row, long_row = output.content.splitlines()[-2:]
        assert len(short_row) < len(source)
        assert source in long_row

    @pytest.mark.parametrize(
        ("status", "source", "target"),
        [
            (" review ", "@/docs\nnotes.md", "@/app.py (missing)"),
            ("needs  review", "@/two  words.md", "@/app  code.py"),
        ],
    )
    def test_render__quotes_ambiguous_names_in_one_row_only_for_text(
        self, record: RecordDetails, status: str, source: str, target: str
    ) -> None:
        ambiguous = record.replace(
            source=ProjectPathId(source), target=ProjectPathId(target), status=CheckStatus(status)
        )
        cell = CheckRecordsCell(
            records=(ambiguous,),
            checks={record.check: CheckRecordContext(description=None, relation=direction("governs", None))},
            fields=None,
        )

        for protocol in (Protocol.human, Protocol.llm):
            (output,) = cell.render(protocol)
            assert output.content is not None
            row = output.content.splitlines()[-1]
            assert json.dumps(source) in row
            assert json.dumps(status) in row
            assert row.endswith(f"{json.dumps(target)} (missing)")
        (payload,) = cell_payloads([json.loads(render_one(cell, Protocol.automation))])
        assert (payload["status"], payload["source"], payload["target"]) == (status, source, target)

    def test_render__automation_emits_individual_records_with_their_own_descriptions(
        self, cell: CheckRecordsCell
    ) -> None:
        outputs = cell.render(Protocol.automation)

        assert all(output.kind == "check_record" for output in outputs)
        assert len({output.id for output in outputs}) == 4
        records = cell_payloads(
            [
                json.loads(output.render(RenderContext(index=i, total=len(outputs), tool_name=ToolName("depmesh"))))
                for i, output in enumerate(outputs)
            ]
        )
        assert [(row["record_id"], row["check"], row["check_description"]) for row in records] == [
            (17, "review", "Check rules."),
            (3, "audit", "Audit code."),
            (14, "review", "Check rules."),
            (42, "coverage", None),
        ]
        assert [(row["relation"], row["relation_description"]) for row in records] == [
            ("governs", "Governed artifacts."),
            ("governs", "Governed artifacts."),
            ("governs", "Governed artifacts."),
            ("covers", "Covered artifacts."),
        ]
        assert [row["report"] for row in records] == [None, "Check the first line.\nSee the next line.", None, None]

    @pytest.mark.parametrize(
        ("report", "display"),
        [
            ("", '""'),
            (" padded ", '" padded "'),
            ("first\nsecond\n", "first\n    second"),
            ("first\r\none\ttwo\r\nlast\r\n", 'first\n    "one\\ttwo"\n    last'),
        ],
    )
    def test_render__formats_report_lines_for_text_and_keeps_exact_automation_text(
        self, record: RecordDetails, report: str, display: str
    ) -> None:
        completed = CheckRecordsCell(
            records=(record.replace(status=CheckStatus("failed"), report=CheckReport(report)),),
            checks={record.check: CheckRecordContext(description=None, relation=direction("governs", None))},
            fields=None,
        )

        for protocol in (Protocol.human, Protocol.llm):
            (output,) = completed.render(protocol)
            assert output.content is not None
            assert output.content.endswith(f"\n    Report: {display}")
        assert cell_payloads([json.loads(render_one(completed, Protocol.automation))]) == [
            {
                "type": "check_record",
                "record_id": 17,
                "check": "review",
                "relation": "governs",
                "source": "@/docs.md",
                "source_state": "present",
                "target": "@/missing.py",
                "target_state": "missing",
                "status": "failed",
                "report": report,
                "check_description": None,
                "relation_description": None,
                "content": None,
            }
        ]


class TestRelationCells:
    def test_sorted_cells_use_description_as_content_and_preserve_direction_ids(self) -> None:
        cells = relation_cells((direction("tests", "Tests for café."), direction("imports", None)))

        assert [cell.model_dump() for cell in cells] == [
            {
                "kind": "relation",
                "media_type": None,
                "content": None,
                "meta": {"type": "relation", "relation": "imports"},
            },
            {
                "kind": "relation",
                "media_type": "text/markdown",
                "content": "Tests for café.",
                "meta": {"type": "relation", "relation": "tests"},
            },
        ]

    def test_empty(self) -> None:
        assert relation_cells(()) == []


class TestFilesetCell:
    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_projects_sorted_property_definitions(self, protocol: Protocol) -> None:
        cell = fileset_cell(
            fileset=FilesetName("modules"),
            properties={
                DeclaredPropertyName("module"): PropertyTemplate("{module}"),
                DeclaredPropertyName("kind"): PropertyTemplate(" detail=value "),
            },
        )

        assert not cell.is_journal
        assert payloads(cell.render(protocol)) == [
            {
                "kind": "fileset",
                "media_type": None,
                "content": None,
                "meta": {
                    "type": "fileset",
                    "fileset": "modules",
                    "properties": ["kind= detail=value ", "module={module}"],
                },
            }
        ]

    def test_preserves_fileset_name_and_template_text(self) -> None:
        name = FilesetName("docs.v-2")
        template = " {module}\n\t{module?}\\n "
        cell = fileset_cell(fileset=name, properties={DeclaredPropertyName("label"): PropertyTemplate(template)})
        properties = [f"label={template}"]

        for protocol, separator in ((Protocol.human, ": "), (Protocol.llm, "=")):
            lines = render_one(cell, protocol).splitlines()
            assert f"fileset{separator}{name}" in lines
            assert f"properties{separator}{properties}" in lines

        assert cell_payloads([json.loads(render_one(cell, Protocol.automation))]) == [
            {"type": "fileset", "fileset": name, "properties": properties, "content": None}
        ]


class TestFilesetMembersCell:
    @pytest.fixture
    def cell(self) -> FilesetMembersCell:
        return FilesetMembersCell(
            fileset=FilesetName("docs.v-2"),
            members={
                ProjectPathId("@/a\nb"): (FileState.present, {}),
                ProjectPathId("@/next"): (
                    FileState.missing,
                    {
                        DeclaredPropertyName("module"): PropertyValue("app"),
                        DeclaredPropertyName("kind"): PropertyValue("one\ntwo"),
                    },
                ),
            },
        )

    def test_model_validate__rejects_journal_delivery(self, cell: FilesetMembersCell) -> None:
        assert not cell.is_journal
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            FilesetMembersCell.model_validate({**cell.model_dump(), "is_journal": True})

    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_render__empty_fileset_has_no_output(self, protocol: Protocol) -> None:
        assert FilesetMembersCell(fileset=FilesetName("empty"), members={}).render(protocol) == []

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__keeps_members_on_one_line_with_sorted_properties(
        self, cell: FilesetMembersCell, protocol: Protocol
    ) -> None:
        (output,) = cell.render(protocol)

        assert output.kind == "fileset_members"
        assert output.media_type == "text/markdown"
        assert output.model_dump()["meta"] == {"type": "fileset_members", "fileset": cell.fileset}
        assert output.content is not None
        first, second = output.content.splitlines()
        assert first == r'- "@/a\nb"'
        assert second.split() == ["-", "@/next", "(missing)", r'kind="one\ntwo"', "module=app"]

    def test_render__automation_emits_distinct_ids_and_preserves_exact_values(self, cell: FilesetMembersCell) -> None:
        outputs = cell.render(Protocol.automation)
        assert len({output.id for output in outputs}) == 2
        records = cell_payloads(
            [
                json.loads(output.render(RenderContext(index=i, total=len(outputs), tool_name=ToolName("depmesh"))))
                for i, output in enumerate(outputs)
            ]
        )

        assert records == [
            {
                "type": "fileset_member",
                "fileset": cell.fileset,
                "artifact": "@/a\nb",
                "state": "present",
                "properties": {},
                "content": None,
            },
            {
                "type": "fileset_member",
                "fileset": cell.fileset,
                "artifact": "@/next",
                "state": "missing",
                "properties": {"module": "app", "kind": "one\ntwo"},
                "content": None,
            },
        ]


class TestFilesetMembershipsCell:
    def test_render__keeps_artifact_names_and_property_values_on_their_own_lines(self) -> None:
        artifact = ProjectPathId("@/src/line\nbreak.py")
        name = FilesetName("module.v-1")
        value = PropertyValue("a\nb\rc\td\\n")
        cell = FilesetMembershipsCell(
            artifact=artifact,
            state=FileState.present,
            memberships={name: {DeclaredPropertyName("kind"): value}},
        )

        for protocol, separator in ((Protocol.human, ": "), (Protocol.llm, "=")):
            lines = render_one(cell, protocol).splitlines()
            assert f"artifact{separator}{json.dumps(artifact)}" in lines
            assert lines[lines.index("") + 1 : -1] == [r"- module.v-1 ['kind=a\nb\rc\td\\n']"]

        assert cell_payloads([json.loads(render_one(cell, Protocol.automation))]) == [
            {
                "type": "fileset_memberships",
                "artifact": artifact,
                "state": "present",
                "memberships": {name: {"kind": value}},
                "content": None,
            }
        ]

    @pytest.fixture
    def cell(self) -> FilesetMembershipsCell:
        return FilesetMembershipsCell(
            artifact=ProjectPathId("@/src/api.py"),
            state=FileState.missing,
            memberships={
                FilesetName("modules"): {
                    DeclaredPropertyName("module"): PropertyValue("api"),
                    DeclaredPropertyName("kind"): PropertyValue(" detail = value "),
                },
                FilesetName("application"): {},
            },
        )

    def test_model_validate__rejects_journal_delivery(self, cell: FilesetMembershipsCell) -> None:
        assert not cell.is_journal
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            FilesetMembershipsCell.model_validate({**cell.model_dump(), "is_journal": True})

    def test_render__projects_the_same_memberships_without_a_workspace(self, cell: FilesetMembershipsCell) -> None:
        original = cell.model_dump()
        (human,) = cell.render(Protocol.human)
        (llm,) = cell.render(Protocol.llm)
        (automation,) = cell.render(Protocol.automation)

        assert isinstance(human, HumanOutputCell)
        assert isinstance(llm, LLMOutputCell)
        assert isinstance(automation, AutomationOutputCell)
        metadata = {"type": "fileset_memberships", "artifact": "@/src/api.py", "state": "missing"}
        assert (
            payloads([human])
            == payloads([llm])
            == [
                {
                    "kind": "fileset_memberships",
                    "media_type": "text/markdown",
                    "content": "- application []\n- modules ['kind= detail = value ', 'module=api']",
                    "meta": metadata,
                }
            ]
        )
        context = RenderContext(index=0, total=1, tool_name=ToolName("depmesh"))
        assert automation.kind == "fileset_memberships"
        assert cell_payloads([json.loads(automation.render(context))]) == [
            {
                **metadata,
                "memberships": {
                    "application": {},
                    "modules": {"kind": " detail = value ", "module": "api"},
                },
                "content": None,
            }
        ]
        assert cell.model_dump() == original

    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_render__repeated_calls_generate_fresh_ids(self, cell: FilesetMembershipsCell, protocol: Protocol) -> None:
        (first,) = cell.render(protocol)
        (second,) = cell.render(protocol)

        assert first.id != second.id
        assert payloads([first]) == payloads([second])
