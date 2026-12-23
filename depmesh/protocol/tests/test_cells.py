import json

import pydantic
import pytest
from llm_tool_cli.core.entities import ToolName
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.protocol import Protocol
from llm_tool_cli.protocol.logic_cells.base import LogicCell
from llm_tool_cli.protocol.output_cells import AutomationOutputCell, HumanOutputCell, LLMOutputCell
from llm_tool_cli.protocol.output_cells.base import OutputCell, RenderContext
from llm_tool_cli.protocol.tests.helpers import cell_payloads

from depmesh.checks.entities import (
    PENDING,
    CheckDescription,
    CheckName,
    CheckReport,
    CheckStatus,
    RecordDetails,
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
from depmesh.protocol.cells import (
    CheckRecordCell,
    CheckScanCell,
    DependenciesCell,
    FilesetCell,
    FilesetMembershipsCell,
    _display_name,
    _display_statuses,
    relation_cells,
)


def dependency(relation: str, artifact: str, state: FileState = FileState.present) -> Dependency:
    return Dependency(relation=RelationId(relation), artifact=ArtifactId(artifact), state=state)


def direction(id_: str, description: str | None = None) -> RelationDirection:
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
        assert _display_name(name) == name

    @pytest.mark.parametrize(
        "name", [" leading", "trailing ", 'a"b', "a'b", "a\\b", "a\nb", "a\rb", "a\tb", "a (missing)"]
    )
    def test_quotes_ambiguous_names_as_json_strings(self, name: str) -> None:
        assert _display_name(name) == json.dumps(name)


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
            result=QueryResult(dependencies=(dependency("tests", "@/a.py"),)),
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
                dependency("imports", "@/a.py"),
                dependency("tests", "@/a.py"),
                dependency("tests", "@/a.py"),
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
            result=QueryResult(dependencies=(dependency("tested_by", "@/a.py"),)),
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
            result=QueryResult(dependencies=(dependency("tests", "@/a.py"),)),
            directions=(),
        )

        outputs = cell.render(protocol)

        assert len(outputs) == 1
        assert all(isinstance(output, cell_type) for output in outputs)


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


class TestCheckRecordCell:
    @pytest.fixture
    def cell(self) -> CheckRecordCell:
        return CheckRecordCell(
            record=RecordDetails(
                record_id=RecordId(17),
                check=CheckName("review"),
                source=ProjectPathId("@/docs.md"),
                source_state=FileState.present,
                target=ProjectPathId("@/missing.py"),
                target_state=FileState.missing,
                status=PENDING,
                report=None,
            ),
            relation=RelationId("governs"),
            check_description=None,
            relation_description=None,
        )

    def test_model_validate__rejects_journal_delivery(self, cell: CheckRecordCell) -> None:
        assert not cell.is_journal
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            CheckRecordCell.model_validate({**cell.model_dump(), "is_journal": True})

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__omits_empty_sections_and_keeps_stored_states(
        self, cell: CheckRecordCell, protocol: Protocol
    ) -> None:
        (output,) = cell.render(protocol)

        assert output.kind == "check_record"
        assert output.content is None
        assert output.media_type is None
        assert output.model_dump()["meta"] == {
            "type": "check_record",
            "record_id": 17,
            "check": "review",
            "relation": "governs",
            "source": "@/docs.md",
            "source_state": "present",
            "target": "@/missing.py",
            "target_state": "missing",
            "status": "pending",
        }

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__separates_descriptions_and_report_and_quotes_ambiguous_metadata(
        self, cell: CheckRecordCell, protocol: Protocol
    ) -> None:
        report = CheckReport("Check the first line.\nSee the next line.")
        record = cell.record.replace(
            source=ProjectPathId("@/docs\nnotes.md"), status=CheckStatus(" review "), report=report
        )
        described = CheckRecordCell(
            record=record,
            relation=cell.relation,
            check_description=CheckDescription("Check rules."),
            relation_description=RelationDescription("Governed artifacts."),
        )

        (output,) = described.render(protocol)

        assert output.media_type == "text/markdown"
        assert output.content is not None
        assert "Check description\nCheck rules." in output.content
        assert "Relation description\nGoverned artifacts." in output.content
        assert f"Report\n{report}" in output.content
        metadata = output.model_dump()["meta"]
        assert metadata["source"] == json.dumps(record.source)
        assert metadata["status"] == json.dumps(record.status)

    @pytest.mark.parametrize("report", ["", " padded ", "line\rbreak", "line\tbreak"])
    def test_render__quotes_empty_or_nonprintable_reports_in_text_only(
        self, cell: CheckRecordCell, report: str
    ) -> None:
        record = cell.record.replace(status=CheckStatus("failed"), report=CheckReport(report))
        completed = CheckRecordCell(
            record=record, relation=cell.relation, check_description=None, relation_description=None
        )

        for protocol in (Protocol.human, Protocol.llm):
            assert json.dumps(report) in render_one(completed, protocol)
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
        cells = relation_cells((direction("tests", "Tests for café."), direction("imports")))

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
    def test_model_validate__rejects_journal_delivery(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            FilesetCell.model_validate({"fileset": "modules", "properties": {}, "is_journal": True})

    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_render__projects_sorted_property_definitions(self, protocol: Protocol) -> None:
        cell = FilesetCell(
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

    def test_render__quotes_fileset_metadata_and_preserves_template_text(self) -> None:
        name = FilesetName("group\nname")
        template = " {module}\n\t{module?}\\n "
        cell = FilesetCell(fileset=name, properties={DeclaredPropertyName("label"): PropertyTemplate(template)})
        properties = [f"label={template}"]

        for protocol, separator in ((Protocol.human, ": "), (Protocol.llm, "=")):
            lines = render_one(cell, protocol).splitlines()
            assert f"fileset{separator}{json.dumps(name)}" in lines
            assert f"properties{separator}{properties}" in lines

        assert cell_payloads([json.loads(render_one(cell, Protocol.automation))]) == [
            {"type": "fileset", "fileset": name, "properties": properties, "content": None}
        ]


class TestFilesetMembershipsCell:
    def test_render__keeps_artifact_names_and_property_values_on_their_own_lines(self) -> None:
        artifact = ProjectPathId("@/src/line\nbreak.py")
        name = FilesetName("module\rname")
        value = PropertyValue("a\nb\rc\td\\n")
        cell = FilesetMembershipsCell(
            artifact=artifact,
            state=FileState.present,
            memberships={name: {DeclaredPropertyName("kind"): value}},
        )

        for protocol, separator in ((Protocol.human, ": "), (Protocol.llm, "=")):
            lines = render_one(cell, protocol).splitlines()
            assert f"artifact{separator}{json.dumps(artifact)}" in lines
            assert lines[lines.index("") + 1 : -1] == [r"""- "module\rname" ['kind=a\nb\rc\td\\n']"""]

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
