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

from depmesh.discovery.entities import QueryResult
from depmesh.discovery.tests.make import make_relation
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
from depmesh.policies.entities import (
    PENDING,
    ActionRequest,
    ActionRequestId,
    DispatchCount,
    PolicyDefinition,
    PolicyDescription,
    PolicyName,
    TaskContext,
    TaskCount,
    TaskDetails,
    TaskField,
    TaskId,
    TaskReport,
    TaskStatus,
)
from depmesh.policies.tests.make import make_policy
from depmesh.processing.entities import BatchCount, ProcessingResult
from depmesh.protocol.cells import (
    ActionRequestCell,
    DependenciesCell,
    FilesetMembersCell,
    FilesetMembershipsCell,
    PolicyCell,
    RelationsCell,
    TaskProcessCell,
    TaskScanCell,
    TasksCell,
    TaskSummaryCell,
    _bash_argument,
    _display_detail,
    _display_name,
    _display_properties,
    _display_status_names,
    _display_statuses,
    _display_task_value,
    fileset_cell,
    task_delete_cell,
    task_mark_cell,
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


class TestDisplayTaskValue:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (None, "null"),
            ("T-12-m", "T-12-m"),
            (FileState.missing, "missing"),
            (TaskReport("two words"), "two words"),
        ],
    )
    def test_displays_unambiguous_values(self, value: str | None, expected: str) -> None:
        assert _display_task_value(value, "  ") == expected

    @pytest.mark.parametrize("value", ["", "null", " padded ", "two  words", "a\r\nb\n", "a\tb", "a\x1bb"])
    def test_quotes_ambiguous_values_without_losing_text(self, value: str) -> None:
        assert _display_task_value(TaskReport(value), "  ") == json.dumps(value)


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
        assert _display_statuses({TaskStatus(name): 1, PENDING: 2}) == f"{json.dumps(name)}=1, pending=2"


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


class TestTaskSummaryCell:
    @pytest.fixture
    def cell(self) -> TaskSummaryCell:
        return TaskSummaryCell(
            statuses_by_policy={
                PolicyName("review"): {PENDING: 2},
                PolicyName("audit"): {},
                PolicyName("coverage"): {TaskStatus("failed"): 1, PENDING: 1},
            }
        )

    def test_totals__accumulates_statuses_in_first_appearance_order(self, cell: TaskSummaryCell) -> None:
        assert list(cell.totals.items()) == [("pending", 3), ("failed", 1)]

    def test_model_validate__rejects_journal_delivery(self, cell: TaskSummaryCell) -> None:
        assert not cell.is_journal
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            TaskSummaryCell.model_validate({**cell.model_dump(), "is_journal": True})

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__ends_with_totals_without_scan_statistics(self, protocol: Protocol, cell: TaskSummaryCell) -> None:
        (output,) = cell.render(protocol)

        assert output.kind == "task_summary"
        assert output.media_type == "text/markdown"
        assert output.model_dump()["meta"] == {"type": "task_summary"}
        assert output.content is not None
        assert [line.split() for line in output.content.splitlines() if line.strip()] == [
            ["Policy", "Tasks", "Statuses"],
            ["review", "2", "pending=2"],
            ["audit", "0"],
            ["coverage", "2", "failed=1,", "pending=1"],
            ["Total", "4", "pending=3,", "failed=1"],
        ]

    def test_render__automation_preserves_zero_rows_and_exact_status_names(self) -> None:
        status = TaskStatus(" retired ")
        cell = TaskSummaryCell(statuses_by_policy={PolicyName("review"): {status: 2}, PolicyName("audit"): {}})

        assert cell_payloads([json.loads(render_one(cell, Protocol.automation))]) == [
            {
                "type": "task_summary",
                "policies": [
                    {"policy": "review", "tasks": 2, "statuses": {status: 2}},
                    {"policy": "audit", "tasks": 0, "statuses": {}},
                ],
                "tasks": 2,
                "statuses": {status: 2},
                "content": None,
            }
        ]

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__zero_totals_without_participating_policies(self, protocol: Protocol) -> None:
        (output,) = TaskSummaryCell(statuses_by_policy={}).render(protocol)

        assert output.content is not None
        assert output.content.splitlines()[-1].split() == ["Total", "0"]


class TestTaskScanCell:
    @pytest.fixture
    def cell(self) -> TaskScanCell:
        return TaskScanCell(
            statuses_by_policy={
                PolicyName("review"): {TaskStatus("passed"): 1, PENDING: 2},
                PolicyName("audit"): {},
                PolicyName("coverage"): {PENDING: 1},
            },
            files_examined=4,
            tasks_created=1,
            tasks_removed=2,
        )

    def test_totals__accumulates_statuses_in_first_appearance_order(self, cell: TaskScanCell) -> None:
        assert list(cell.totals.items()) == [("passed", 1), ("pending", 3)]

    def test_model_validate__rejects_journal_delivery(self, cell: TaskScanCell) -> None:
        assert not cell.is_journal
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            TaskScanCell.model_validate({**cell.model_dump(), "is_journal": True})

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__shows_all_counts_in_declaration_order(self, protocol: Protocol, cell: TaskScanCell) -> None:
        (output,) = cell.render(protocol)

        assert output.kind == "task_scan"
        assert output.media_type == "text/markdown"
        assert output.content is not None
        assert [line.split() for line in output.content.splitlines() if line.strip()] == [
            ["Policy", "Tasks", "Statuses"],
            ["review", "3", "passed=1,", "pending=2"],
            ["audit", "0"],
            ["coverage", "1", "pending=1"],
            ["Total", "4", "passed=1,", "pending=3"],
            ["Files", "examined", "4"],
            ["Tasks", "created", "1"],
            ["Tasks", "removed", "2"],
        ]

    def test_render__automation_has_structured_counts(self, cell: TaskScanCell) -> None:
        assert cell_payloads([json.loads(render_one(cell, Protocol.automation))]) == [
            {
                "type": "task_scan",
                "policies": [
                    {"policy": "review", "tasks": 3, "statuses": {"passed": 1, "pending": 2}},
                    {"policy": "audit", "tasks": 0, "statuses": {}},
                    {"policy": "coverage", "tasks": 1, "statuses": {"pending": 1}},
                ],
                "tasks": 4,
                "statuses": {"passed": 1, "pending": 3},
                "files_examined": 4,
                "tasks_created": 1,
                "tasks_removed": 2,
                "content": None,
            }
        ]

    def test_render__preserves_custom_status_text_without_inserting_new_lines(self) -> None:
        status = TaskStatus(" needs\nreview ")
        cell = TaskScanCell(
            statuses_by_policy={PolicyName("review"): {status: 1}},
            files_examined=2,
            tasks_created=0,
            tasks_removed=0,
        )
        for protocol in (Protocol.human, Protocol.llm):
            output = render_one(cell, protocol)
            assert output.count(f"{json.dumps(status)}=1") == 2
        (record,) = cell_payloads([json.loads(render_one(cell, Protocol.automation))])
        assert record["statuses"] == {status: 1}

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__zero_totals_without_participating_policies(self, protocol: Protocol) -> None:
        cell = TaskScanCell(statuses_by_policy={}, files_examined=0, tasks_created=0, tasks_removed=0)
        (output,) = cell.render(protocol)

        assert output.content is not None
        lines = [line.split() for line in output.content.splitlines()]
        assert ["Total", "0"] in lines
        assert ["Files", "examined", "0"] in lines
        assert ["Tasks", "created", "0"] in lines
        assert ["Tasks", "removed", "0"] in lines


@pytest.fixture
def action_request() -> ActionRequest:
    return ActionRequest(
        policy=PolicyName("review"),
        task_id=TaskId(17),
        text="Review @/café.py.\nCompare the two versions.",
        transitions=(TaskStatus("consistent"), TaskStatus(" needs 'review' "), TaskStatus("-skip"), PENDING),
    )


class TestTaskProcessCell:
    @pytest.fixture
    def result(self, action_request: ActionRequest) -> ProcessingResult:
        return ProcessingResult(
            tasks_processed=TaskCount(3),
            dispatches=DispatchCount(5),
            batches=BatchCount(2),
            frontier_size=TaskCount(4),
            unresolved=TaskCount(6),
            action_request=action_request,
        )

    def test_model_validate__rejects_journal_delivery(self, result: ProcessingResult) -> None:
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            TaskProcessCell.model_validate({"result": result, "is_journal": True})

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__shows_work_counts_and_frontier_size(self, result: ProcessingResult, protocol: Protocol) -> None:
        (output,) = TaskProcessCell(result=result).render(protocol)

        assert output.kind == "task_process"
        assert output.media_type == "text/markdown"
        assert output.content is not None
        assert [" ".join(line.split()) for line in output.content.splitlines()] == [
            "Tasks processed 3",
            "Dispatches 5",
            "Batches 2",
            "Frontier size 4",
        ]

    def test_render__automation_keeps_the_request_separate_from_work_counts(self, result: ProcessingResult) -> None:
        cell = TaskProcessCell(result=result)
        assert cell_payloads([json.loads(render_one(cell, Protocol.automation))]) == [
            {
                "type": "task_process",
                "tasks_processed": 3,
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
        status = TaskStatus("needs\nreview\x1b")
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


class TestTaskMarkCell:
    @pytest.mark.parametrize("count", [0, 3])
    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_delivers_a_metadata_only_count_in_all_protocols(self, protocol: Protocol, count: int) -> None:
        cell = task_mark_cell(TaskCount(count))

        assert not cell.is_journal
        assert payloads(cell.render(protocol)) == [
            {
                "kind": "task_mark",
                "media_type": None,
                "content": None,
                "meta": {"type": "task_mark", "tasks_changed": count},
            }
        ]


class TestTaskDeleteCell:
    @pytest.mark.parametrize("count", [0, 3])
    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_delivers_a_metadata_only_count_in_all_protocols(self, protocol: Protocol, count: int) -> None:
        cell = task_delete_cell(TaskCount(count))

        assert not cell.is_journal
        assert payloads(cell.render(protocol)) == [
            {
                "kind": "task_delete",
                "media_type": None,
                "content": None,
                "meta": {"type": "task_delete", "tasks_removed": count},
            }
        ]


class TestTasksCell:
    @pytest.fixture
    def task(self) -> TaskDetails:
        return TaskDetails(
            task_id=TaskId(17),
            policy=PolicyName("review"),
            source=ProjectPathId("@/docs.md"),
            source_state=FileState.present,
            target=ProjectPathId("@/missing.py"),
            target_state=FileState.missing,
            status=PENDING,
            report=None,
        )

    @pytest.fixture
    def cell(self, task: TaskDetails) -> TasksCell:
        governs = direction("governs", "Governed artifacts.")
        return TasksCell(
            tasks=(
                task,
                task.replace(
                    task_id=TaskId(3),
                    policy=PolicyName("audit"),
                    status=TaskStatus("failed"),
                    report=TaskReport("Check the first line.\nSee the next line."),
                ),
                task.replace(
                    task_id=TaskId(14),
                    source=ProjectPathId("@/future.md"),
                    source_state=FileState.missing,
                    target=ProjectPathId("@/app.py"),
                    target_state=FileState.present,
                ),
                task.replace(task_id=TaskId(42), policy=PolicyName("coverage")),
            ),
            policies={
                PolicyName("coverage"): TaskContext(
                    description=None, relation=direction("covers", "Covered artifacts.")
                ),
                PolicyName("audit"): TaskContext(description=PolicyDescription("Audit code."), relation=governs),
                PolicyName("review"): TaskContext(description=PolicyDescription("Check rules."), relation=governs),
            },
            fields=None,
        )

    def test_model_validate__rejects_journal_delivery(self, cell: TasksCell) -> None:
        assert not cell.is_journal
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            TasksCell.model_validate({**cell.model_dump(), "is_journal": True})

    @pytest.mark.parametrize("protocol", list(Protocol))
    @pytest.mark.parametrize("fields", [None, (TaskField.policy,)])
    def test_render__empty_result(self, protocol: Protocol, fields: tuple[TaskField, ...] | None) -> None:
        assert TasksCell(tasks=(), policies={}, fields=fields).render(protocol) == []

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__projects_only_requested_columns_and_preserves_duplicate_rows(
        self, cell: TasksCell, protocol: Protocol
    ) -> None:
        projected = TasksCell(
            tasks=cell.tasks, policies=cell.policies, fields=(TaskField.target, TaskField.source_state)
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
    def test_render__projects_the_full_checked_id(self, cell: TasksCell, protocol: Protocol) -> None:
        projected = TasksCell(
            tasks=(cell.tasks[0].replace(task_id=TaskId(62)),),
            policies=cell.policies,
            fields=(TaskField.task_id,),
        )

        (output,) = projected.render(protocol)

        assert output.content is not None
        assert output.content.splitlines() == ["task_id", "T-62-ba"]

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__projects_descriptions_and_reports_in_their_own_rows(
        self, cell: TasksCell, protocol: Protocol
    ) -> None:
        fields = (TaskField.report, TaskField.policy_description, TaskField.relation_description)
        projected = TasksCell(tasks=cell.tasks, policies=cell.policies, fields=fields)

        (output,) = projected.render(protocol)

        assert output.content is not None
        assert [" ".join(line.split()) for line in output.content.splitlines()] == [
            "report policy_description relation_description",
            "null Check rules. Governed artifacts.",
            r'"Check the first line.\nSee the next line." Audit code. Governed artifacts.',
            "null Check rules. Governed artifacts.",
            "null null Covered artifacts.",
        ]

    @pytest.mark.parametrize("report", [None, "", "null", "line one\r\nline two\n"])
    def test_render__automation_keeps_exact_selected_values_and_omits_all_other_fields(
        self, task: TaskDetails, report: str | None
    ) -> None:
        completed = task.replace(
            status=TaskStatus("failed"), report=TaskReport(report) if report is not None else None
        )
        projected = TasksCell(
            tasks=(completed,),
            policies={task.policy: TaskContext(description=None, relation=direction("governs", None))},
            fields=(
                TaskField.report,
                TaskField.target_state,
                TaskField.task_id,
                TaskField.relation_description,
            ),
        )

        assert cell_payloads([json.loads(render_one(projected, Protocol.automation))]) == [
            {
                "type": "task",
                "report": report,
                "target_state": "missing",
                "task_id": "T-17-r",
                "relation_description": None,
                "content": None,
            }
        ]

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__shares_descriptions_in_first_appearance_order(self, cell: TasksCell, protocol: Protocol) -> None:
        (output,) = cell.render(protocol)

        assert output.kind == "tasks"
        assert output.media_type == "text/markdown"
        assert output.model_dump()["meta"] == {"type": "tasks"}
        assert output.content is not None
        lines = output.content.splitlines()
        assert [line for line in lines if line.startswith("Policy ")] == [
            "Policy review (relation governs) — Check rules.",
            "Policy audit (relation governs) — Audit code.",
            "Policy coverage (relation covers)",
        ]
        assert [line for line in lines if line.startswith("Relation ")] == [
            "Relation governs — Governed artifacts.",
            "Relation covers — Covered artifacts.",
        ]

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__keeps_rows_in_query_order_and_indents_reports_under_their_task(
        self, cell: TasksCell, protocol: Protocol
    ) -> None:
        (output,) = cell.render(protocol)

        assert output.content is not None
        lines = output.content.splitlines()
        header = [line.split() for line in lines].index(["ID", "Status", "Policy", "Source", "Target"])
        rows = lines[header + 1 :]
        assert [" ".join(line.split()) for line in rows] == [
            "T-17-r pending review @/docs.md @/missing.py (missing)",
            "T-3-d failed audit @/docs.md @/missing.py (missing)",
            "Report: Check the first line.",
            "See the next line.",
            "T-14-o pending review @/future.md (missing) @/app.py",
            "T-42-Q pending coverage @/docs.md @/missing.py (missing)",
        ]
        assert rows[2].startswith(" ") and rows[3].startswith(" ")

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__preserves_a_long_path_without_padding_every_row_to_its_length(
        self, task: TaskDetails, protocol: Protocol
    ) -> None:
        source = ProjectPathId("@/" + "a" * 200 + ".md")
        cell = TasksCell(
            tasks=(task, task.replace(task_id=TaskId(18), source=source)),
            policies={task.policy: TaskContext(description=None, relation=direction("governs", None))},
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
        self, task: TaskDetails, status: str, source: str, target: str
    ) -> None:
        ambiguous = task.replace(source=ProjectPathId(source), target=ProjectPathId(target), status=TaskStatus(status))
        cell = TasksCell(
            tasks=(ambiguous,),
            policies={task.policy: TaskContext(description=None, relation=direction("governs", None))},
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

    def test_render__automation_emits_individual_tasks_with_their_own_descriptions(self, cell: TasksCell) -> None:
        outputs = cell.render(Protocol.automation)

        assert all(output.kind == "task" for output in outputs)
        assert len({output.id for output in outputs}) == 4
        tasks = cell_payloads(
            [
                json.loads(output.render(RenderContext(index=i, total=len(outputs), tool_name=ToolName("depmesh"))))
                for i, output in enumerate(outputs)
            ]
        )
        assert [(row["task_id"], row["policy"], row["policy_description"]) for row in tasks] == [
            ("T-17-r", "review", "Check rules."),
            ("T-3-d", "audit", "Audit code."),
            ("T-14-o", "review", "Check rules."),
            ("T-42-Q", "coverage", None),
        ]
        assert [(row["relation"], row["relation_description"]) for row in tasks] == [
            ("governs", "Governed artifacts."),
            ("governs", "Governed artifacts."),
            ("governs", "Governed artifacts."),
            ("covers", "Covered artifacts."),
        ]
        assert [row["report"] for row in tasks] == [None, "Check the first line.\nSee the next line.", None, None]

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
        self, task: TaskDetails, report: str, display: str
    ) -> None:
        completed = TasksCell(
            tasks=(task.replace(status=TaskStatus("failed"), report=TaskReport(report)),),
            policies={task.policy: TaskContext(description=None, relation=direction("governs", None))},
            fields=None,
        )

        for protocol in (Protocol.human, Protocol.llm):
            (output,) = completed.render(protocol)
            assert output.content is not None
            assert output.content.endswith(f"\n    Report: {display}")
        assert cell_payloads([json.loads(render_one(completed, Protocol.automation))]) == [
            {
                "type": "task",
                "task_id": "T-17-r",
                "policy": "review",
                "relation": "governs",
                "source": "@/docs.md",
                "source_state": "present",
                "target": "@/missing.py",
                "target_state": "missing",
                "status": "failed",
                "report": report,
                "policy_description": None,
                "relation_description": None,
                "content": None,
            }
        ]


class TestRelationsCell:
    @pytest.fixture
    def cell(self) -> RelationsCell:
        return RelationsCell(
            relations=(
                make_relation("documents", "documented_by").replace(
                    reverse_description=RelationDescription("Documentation.\nMore details.")
                ),
                make_relation("verified_by", "verifies").replace(description=RelationDescription("Tests for café.")),
            )
        )

    def test_model_validate__rejects_journal_delivery(self, cell: RelationsCell) -> None:
        assert not cell.is_journal
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            RelationsCell.model_validate({**cell.model_dump(), "is_journal": True})

    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_render__empty_listing_has_no_output(self, protocol: Protocol) -> None:
        assert RelationsCell(relations=()).render(protocol) == []

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__pairs_ids_in_one_table_and_labels_available_descriptions(
        self, cell: RelationsCell, protocol: Protocol
    ) -> None:
        (output,) = cell.render(protocol)

        assert output.kind == "relations"
        assert output.media_type == "text/markdown"
        assert output.model_dump()["meta"] == {"type": "relations"}
        assert output.content is not None
        lines = output.content.splitlines()
        assert [line.split() for line in lines[:3]] == [
            ["Canonical", "Reverse"],
            ["documents", "documented_by"],
            ["verified_by", "verifies"],
        ]
        assert [line for line in lines[3:] if line] == [
            "documented_by — Documentation.",
            "    More details.",
            "verified_by — Tests for café.",
        ]

    def test_render__automation_preserves_each_pair_and_its_optional_descriptions(self, cell: RelationsCell) -> None:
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
                "type": "relation",
                "relation": "documents",
                "reverse_id": "documented_by",
                "description": None,
                "reverse_description": "Documentation.\nMore details.",
                "content": None,
            },
            {
                "type": "relation",
                "relation": "verified_by",
                "reverse_id": "verifies",
                "description": "Tests for café.",
                "reverse_description": None,
                "content": None,
            },
        ]


class TestDisplayStatusNames:
    def test_preserves_order_and_quotes_separators_and_line_breaks(self) -> None:
        statuses = (PENDING, TaskStatus("passed,failed"), TaskStatus("first → second"), TaskStatus("a\nb"))

        assert _display_status_names(statuses) == r'pending, "passed,failed", "first \u2192 second", "a\nb"'


class TestPolicyCell:
    @pytest.fixture
    def cell(self) -> PolicyCell:
        definition = PolicyDefinition.model_validate(
            {
                "relation": "tested_by",
                "description": "Check coverage.",
                "files": "changes",
                "match": "target",
                "statuses": ["passed", "needs review", "pending"],
                "prerequisites": ["setup", "build"],
                "processors": {
                    "verify": {
                        "kind": "command",
                        "command": ["private-program"],
                        "input": ["pending"],
                        "output": ["passed", "needs review"],
                    },
                    "decide": {
                        "kind": "action_request",
                        "text": "Private instructions for {source}",
                        "input": ["needs review"],
                        "output": ["passed", "pending"],
                    },
                },
            }
        )
        return PolicyCell(name=PolicyName("audit"), definition=definition)

    def test_model_validate__rejects_journal_delivery(self, cell: PolicyCell) -> None:
        assert not cell.is_journal
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            PolicyCell.model_validate({**cell.model_dump(), "is_journal": True})

    def test_render__text_groups_ordered_transitions_without_processor_settings(self, cell: PolicyCell) -> None:
        human = cell.render(Protocol.human)
        llm = cell.render(Protocol.llm)

        assert payloads(human) == payloads(llm)
        (output,) = human
        assert output.kind == "policy"
        assert output.media_type == "text/markdown"
        assert output.model_dump()["meta"] == {"type": "policy", "policy": "audit"}
        assert output.content is not None
        assert [" ".join(line.split()) for line in output.content.splitlines() if line] == [
            "Check coverage.",
            "Relation tested_by",
            "Fileset changes",
            "Match target",
            'Statuses passed, "needs review", pending',
            "Prerequisites setup, build",
            "Processors",
            '- verify (command) pending → passed, "needs review"',
            '- decide (action_request) "needs review" → passed, pending',
        ]

    def test_render__automation_preserves_order_and_omits_processor_settings(self, cell: PolicyCell) -> None:
        assert cell_payloads([json.loads(render_one(cell, Protocol.automation))]) == [
            {
                "type": "policy",
                "policy": "audit",
                "description": "Check coverage.",
                "relation": "tested_by",
                "files": "changes",
                "match": "target",
                "statuses": ["passed", "needs review", "pending"],
                "prerequisites": ["setup", "build"],
                "processors": [
                    {"name": "verify", "kind": "command", "input": ["pending"], "output": ["passed", "needs review"]},
                    {
                        "name": "decide",
                        "kind": "action_request",
                        "input": ["needs review"],
                        "output": ["passed", "pending"],
                    },
                ],
                "content": None,
            }
        ]

    def test_render__describes_unrestricted_defaults_without_a_description(self) -> None:
        cell = PolicyCell(name=PolicyName("review"), definition=make_policy(relation=RelationId("tests")))

        for protocol in (Protocol.human, Protocol.llm):
            (output,) = cell.render(protocol)
            assert output.content is not None
            lines = [" ".join(line.split()) for line in output.content.splitlines()]
            assert lines[:3] == ["Relation tests", "Fileset all files", "Match either"]
            assert "Prerequisites (none)" in lines
        (record,) = cell_payloads([json.loads(render_one(cell, Protocol.automation))])
        assert record["description"] is None
        assert record["files"] is None
        assert record["match"] == "either"
        assert record["prerequisites"] == []


class TestDisplayProperties:
    def test_omits_an_empty_property_list(self) -> None:
        assert _display_properties("sources", {}) == "- sources"

    def test_quotes_the_separator_in_a_property_value(self) -> None:
        properties = {DeclaredPropertyName("note"): PropertyValue("primary  role=review")}

        assert _display_properties("sources", properties) == '- sources  note="primary  role=review"'

    def test_appends_properties_in_name_order_and_quotes_ambiguous_values(self) -> None:
        properties = {
            DeclaredPropertyName("module"): PropertyValue("app"),
            DeclaredPropertyName("kind"): PropertyValue("one\ntwo"),
        }

        assert _display_properties("sources", properties) == r'- sources  kind="one\ntwo"  module=app'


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
    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__omits_fileset_metadata_for_an_anonymous_selection(self, protocol: Protocol) -> None:
        cell = FilesetMembersCell(fileset=None, members={ProjectPathId("@/doc"): (FileState.missing, {})})

        (output,) = cell.render(protocol)

        assert output.model_dump()["meta"] == {"type": "fileset_members"}
        assert output.content == "- @/doc (missing)"

    def test_render__automation_uses_null_for_an_anonymous_selection(self) -> None:
        cell = FilesetMembersCell(fileset=None, members={ProjectPathId("@/doc"): (FileState.present, {})})

        (record,) = cell_payloads([json.loads(render_one(cell, Protocol.automation))])

        assert record == {
            "type": "fileset_member",
            "fileset": None,
            "artifact": "@/doc",
            "state": "present",
            "properties": {},
            "content": None,
        }

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__quotes_a_path_containing_the_property_separator(self, protocol: Protocol) -> None:
        cell = FilesetMembersCell(
            fileset=FilesetName("docs"),
            members={ProjectPathId("@/notes  role=review"): (FileState.present, {})},
        )

        (output,) = cell.render(protocol)

        assert output.content == '- "@/notes  role=review"'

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
        tasks = cell_payloads(
            [
                json.loads(output.render(RenderContext(index=i, total=len(outputs), tool_name=ToolName("depmesh"))))
                for i, output in enumerate(outputs)
            ]
        )

        assert tasks == [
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
            assert lines[lines.index("") + 1 : -1] == [r'- module.v-1  kind="a\nb\rc\td\\n"']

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
                    "content": '- application\n- modules  kind=" detail = value "  module=api',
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
