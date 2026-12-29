import time
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import TypedDict

import pytest
from llm_tool_cli.cli.errors import InvalidArguments
from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Err, Ok
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectPathId, ProjectRootPath, resolve_project_path
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from llm_tool_cli.protocol import Protocol
from pytest_mock import MockerFixture

from depmesh.check_records import issue_action_request, mark_records, scan
from depmesh.check_records.entities import FileCount, ScanResult
from depmesh.check_records.errors import ActionRequestStatusNotAllowed
from depmesh.check_records.tests.helpers import queue, resolve_checks
from depmesh.checks.entities import (
    PENDING,
    ActionRequest,
    ActionRequestId,
    CheckName,
    CheckReport,
    CheckStatus,
    JobCount,
    PairSelectionPolicy,
    ProcessingLimits,
    RecordCutoff,
    RecordDirectory,
    RecordField,
    RecordFilters,
    RecordId,
    RecordLimit,
    RecordQueryScope,
    RecordSelection,
)
from depmesh.checks.errors import UnknownCheck
from depmesh.checks.errors import UnknownRelationFilter as UnknownCheckRelationFilter
from depmesh.checks.tests.make import make_processing_options
from depmesh.discovery.errors import UnknownRelationFilter
from depmesh.domain.entities import ArtifactId, Dependency, FilesetName, FileState, RelationId
from depmesh.filesets import (
    FilesetCache,
    GlobSelection,
    Selection,
    fileset_cache,
)
from depmesh.filesets.errors import FilesetCommandFailed, UnknownFilesetArgument
from depmesh.processing.errors import ActionRequestContinuationFailed
from depmesh.processing.tests.helpers import processors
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
)
from depmesh.runtime import commands
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.tests.helpers import read_records, seed_completed_result, storage_scope
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "runtime_settings", "storage_scope", "workspace_scope"]


@pytest.mark.usefixtures("workspace_scope")
class TestArtifactQueryContext:
    def test_returns_active_workspace_and_resolved_project_root(self, project: PathInput) -> None:
        assert commands._artifact_query_context().unwrap() == (workspace.get(), ProjectRootPath(project.resolve()))

    def test_propagates_root_resolution_failure(self, project: PathInput, mocker: MockerFixture) -> None:
        error = PathResolutionFailed(path=str(project), reason="denied")
        mocker.patch.object(commands, "resolve_project_root", return_value=Err([error]))

        assert commands._artifact_query_context().unwrap_err() == [error]


class TestNormalizeInputArtifacts:
    @pytest.fixture
    def root(self, tmp_path: Path) -> ProjectRootPath:
        return ProjectRootPath(tmp_path.resolve())

    def test_sorts_and_deduplicates_mixed_paths(self, root: ProjectRootPath) -> None:
        cwd = PathInput(root / "src")
        artifacts = [
            ArtifactId("b.py"),
            ArtifactId("@/src/./a.py"),
            ArtifactId("./a.py"),
            ArtifactId(str(cwd / "b.py")),
            ArtifactId("b.py"),
        ]

        assert commands.normalize_input_artifacts(
            artifacts, root, cwd=cwd, allow_trailing_separator=False
        ).unwrap() == [
            ProjectPathId("@/src/a.py"),
            ProjectPathId("@/src/b.py"),
        ]

    @pytest.mark.parametrize("base", [None, "nested"])
    def test_rejects_empty_path_with_shared_diagnostic(self, root: ProjectRootPath, base: str | None) -> None:
        cwd = None if base is None else PathInput(root / base)

        result = commands.normalize_input_artifacts([ArtifactId("")], root, cwd=cwd, allow_trailing_separator=False)

        assert result.unwrap_err() == [InvalidArguments(reason=InvalidProjectPath(path="").format_message())]

    def test_dot_identifies_explicit_non_root_base(self, root: ProjectRootPath) -> None:
        result = commands.normalize_input_artifacts(
            [ArtifactId(".")],
            root,
            cwd=PathInput(root / "nested"),
            allow_trailing_separator=False,
        )

        assert result.unwrap() == [ProjectPathId("@/nested")]

    def test_file_paths_reject_trailing_separators(self, root: ProjectRootPath) -> None:
        result = commands.normalize_input_artifacts(
            [ArtifactId("@/src//")], root, cwd=None, allow_trailing_separator=False
        )

        assert result.is_err(InvalidArguments)

    def test_directory_paths_accept_trailing_separators(self, root: ProjectRootPath) -> None:
        result = commands.normalize_input_artifacts(
            [ArtifactId("@/src//")], root, cwd=None, allow_trailing_separator=True
        )

        assert result.unwrap() == [ProjectPathId("@/src")]

    def test_directory_error_preserves_trailing_separators(self, root: ProjectRootPath) -> None:
        invalid = ArtifactId("@/../")

        result = commands.normalize_input_artifacts([invalid], root, cwd=None, allow_trailing_separator=True)

        assert result.unwrap_err() == [InvalidArguments(reason=InvalidProjectPath(path=invalid).format_message())]

    def test_empty_input(self, root: ProjectRootPath) -> None:
        assert commands.normalize_input_artifacts([], root, cwd=None, allow_trailing_separator=False).unwrap() == []


@pytest.mark.usefixtures("workspace_scope")
class TestSelectedRelationIds:
    @pytest.mark.parametrize("filters", [None, []])
    def test_omitted_filters_select_all_directions(self, filters: list[RelationId] | None) -> None:
        result = commands.selected_relation_ids(workspace.get().directions_by_id, filters)

        assert result.unwrap() == {"docs", "docs_for", "tests", "tested_by"}

    def test_repeated_filters_select_each_direction_once(self) -> None:
        result = commands.selected_relation_ids(
            workspace.get().directions_by_id, [RelationId("docs_for"), RelationId("docs"), RelationId("docs_for")]
        )

        assert result.unwrap() == {"docs", "docs_for"}

    def test_reports_first_unknown_filter_in_argument_order(self) -> None:
        result = commands.selected_relation_ids(
            workspace.get().directions_by_id, [RelationId("tests"), RelationId("zeta"), RelationId("absent")]
        )

        assert result.unwrap_err() == [UnknownRelationFilter(relation=RelationId("zeta"))]


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestScanChecks:
    def test_counts_only_paired_endpoints_including_missing_counterparts(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        (project / "changes.py").write_text("print('src/a.py')")

        commands.scan_checks(check_names=(), relation_filters=()).unwrap()

        (cell,) = collected_output.cells
        assert isinstance(cell, CheckScanCell)
        assert list(cell.statuses_by_check.items()) == [
            ("documentation", {"pending": 1}),
            ("review", {"pending": 1}),
            ("coverage", {"pending": 2}),
        ]
        assert cell.files_examined == 4
        assert cell.records_created == 4
        assert cell.records_removed == 0
        assert [(row.check, row.target) for row in read_records()] == [
            ("documentation", "@/README.md"),
            ("review", "@/README.md"),
            ("coverage", "@/tests/a.py"),
            ("coverage", "@/tests/shared.py"),
        ]

    def test_reports_configured_statuses_before_sorted_removed_statuses(
        self, collected_output: CollectingEmitter, mocker: MockerFixture
    ) -> None:
        check = CheckName("documentation")
        result = ScanResult(
            statuses_by_check={
                check: {
                    CheckStatus("warn"): 1,
                    CheckStatus("failed"): 1,
                    CheckStatus("deferred"): 1,
                    CheckStatus("passed"): 1,
                    PENDING: 1,
                }
            },
            files_examined=FileCount(6),
            records_created=1,
            records_removed=2,
        )
        mocker.patch.object(commands, "scan_records", return_value=Ok(result))

        commands.scan_checks(check_names=[check], relation_filters=()).unwrap()

        (cell,) = collected_output.cells
        assert isinstance(cell, CheckScanCell)
        assert list(cell.statuses_by_check[check].items()) == [
            ("passed", 1),
            ("failed", 1),
            ("pending", 1),
            ("deferred", 1),
            ("warn", 1),
        ]
        assert cell.files_examined == 6
        assert cell.records_created == 1
        assert cell.records_removed == 2

    def test_unknown_check_suppresses_summary(self, collected_output: CollectingEmitter) -> None:
        check = CheckName("unknown")

        result = commands.scan_checks(check_names=[check], relation_filters=())

        assert result.unwrap_err() == [UnknownCheck(check=check)]
        assert collected_output.cells == []

    def test_fileset_failure_suppresses_summary_before_opening_the_cache(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        (project / "changes.py").write_text("raise SystemExit(7)")

        result = commands.scan_checks(check_names=(), relation_filters=())

        assert result.unwrap_err() == [FilesetCommandFailed(scope=("fileset `changes`",), returncode=7, stderr="")]
        assert not runtime_config.get().cache_dir.exists()
        assert collected_output.cells == []

    def test_discovery_failure_suppresses_summary(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        (project / "src").symlink_to(project / "tests")

        result = commands.scan_checks(check_names=[CheckName("documentation")], relation_filters=())

        assert result.is_err(InvalidProjectPath)
        assert collected_output.cells == []


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestProcessChecks:
    def test_submits_counts_then_the_summary_and_request_for_the_same_selection(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        before = queue(
            ("review", "@/a", "@/doc"),
            ("documentation", "@/a", "@/doc"),
            ("coverage", "@/a", "@/test"),
            ("review", "@/b", "@/doc"),
        )
        selection = RecordSelection(files=frozenset({ProjectPathId("@/a")}), policy=PairSelectionPolicy.source)

        commands.process_checks(
            limits=ProcessingLimits(
                at_most=None, max_dispatches=None, frontier=True, jobs=JobCount(1), launch_window=None
            ),
            selection=selection,
            scan=False,
            check_names=[CheckName("review"), CheckName("coverage")],
            relation_filters=[RelationId("docs")],
        ).unwrap()

        cell, summary, request = collected_output.cells
        assert isinstance(cell, CheckProcessCell)
        assert cell.result.frontier_size == 1
        assert (cell.result.records_processed, cell.result.dispatches, cell.result.batches) == (0, 0, 0)
        assert isinstance(summary, CheckSummaryCell)
        assert summary.statuses_by_check == {"review": {PENDING: 1}}
        assert isinstance(request, ActionRequestCell)
        assert isinstance(request.action_request_id, ActionRequestId)
        assert request.request.record_id == before[0].id
        assert request.request.text == "Check @/a against @/doc."
        assert request.request.transitions == ("passed", "failed")
        assert request.config_path == Path(project) / "depmesh.toml"
        assert request.cache_dir == runtime_config.get().cache_dir
        assert read_records() == before

    def test_scan_discovers_all_pairs_and_only_processes_and_counts_the_configured_files(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        (project / "changes.py").write_text(
            "from pathlib import Path\nPath('ran').touch(exist_ok=False)\nprint('src/missing.py')"
        )
        check = CheckName("coverage")

        commands.process_checks(
            limits=ProcessingLimits(
                at_most=None, max_dispatches=None, frontier=False, jobs=JobCount(1), launch_window=None
            ),
            selection=None,
            scan=True,
            check_names=[check],
            relation_filters=(),
        ).unwrap()

        rows = read_records()
        assert [(row.check, row.source, row.target) for row in rows] == [
            (check, "@/src/a.py", "@/tests/a.py"),
            (check, "@/src/a.py", "@/tests/shared.py"),
            (check, "@/src/missing.py", "@/tests/shared.py"),
        ]
        cell, summary, request = collected_output.cells
        assert isinstance(cell, CheckProcessCell)
        assert cell.result.frontier_size == 1
        assert isinstance(summary, CheckSummaryCell)
        assert summary.statuses_by_check == {check: {PENDING: 1}}
        assert isinstance(request, ActionRequestCell)
        assert request.request.record_id == rows[2].id

    def test_summary_includes_completed_and_pending_matches_beyond_the_initial_frontier(
        self, collected_output: CollectingEmitter
    ) -> None:
        first, next_record, other = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/b", "@/c"),
            ("documentation", "@/x", "@/y"),
        )
        selection = RecordSelection(
            files=frozenset({ProjectPathId("@/a"), ProjectPathId("@/b")}), policy=PairSelectionPolicy.source
        )

        with processors(accept={"kind": "constant", "input": ["pending"], "output": ["passed"]}):
            commands.process_checks(
                limits=ProcessingLimits(
                    at_most=None, max_dispatches=None, frontier=True, jobs=JobCount(1), launch_window=None
                ),
                selection=selection,
                scan=False,
                check_names=[CheckName("documentation")],
                relation_filters=(),
            ).unwrap()

        cell, summary = collected_output.cells
        assert isinstance(cell, CheckProcessCell)
        assert cell.result.frontier_size == 1
        assert cell.result.action_request is None
        assert cell.result.records_processed == 1
        assert isinstance(summary, CheckSummaryCell)
        assert list(summary.statuses_by_check[CheckName("documentation")].items()) == [(PENDING, 1), ("passed", 1)]
        assert {row.id: row.status for row in read_records()} == {
            first.id: "passed",
            next_record.id: PENDING,
            other.id: PENDING,
        }

    def test_selection_failure_suppresses_output(self, collected_output: CollectingEmitter) -> None:
        missing = FilesetName("unknown")
        result = commands.process_checks(
            limits=ProcessingLimits(
                at_most=RecordLimit(1), max_dispatches=None, frontier=False, jobs=JobCount(1), launch_window=None
            ),
            selection=RecordSelection(files=missing, policy=None),
            scan=True,
            check_names=[CheckName("review")],
            relation_filters=(),
        )

        assert result.unwrap_err() == [UnknownFilesetArgument(fileset=missing)]
        assert not runtime_config.get().cache_dir.exists()
        assert not collected_output.cells

    def test_scan_failure_leaves_the_queue_unchanged_and_suppresses_output(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        before = queue(("documentation", "@/a", "@/doc"))
        (project / "src").symlink_to(project / "tests")

        with processors(accept={"kind": "constant", "input": ["pending"], "output": ["passed"]}):
            result = commands.process_checks(
                limits=ProcessingLimits(
                    at_most=None, max_dispatches=None, frontier=False, jobs=JobCount(1), launch_window=None
                ),
                selection=None,
                scan=True,
                check_names=[CheckName("documentation")],
                relation_filters=(),
            )

        assert result.is_err(InvalidProjectPath)
        assert not collected_output.cells
        assert read_records() == before

    @pytest.mark.parametrize("operation", ["process", "summarize_records", "issue_action_request"])
    def test_processing_summary_or_request_failure_suppresses_all_cells(
        self, operation: str, project: PathInput, collected_output: CollectingEmitter, mocker: MockerFixture
    ) -> None:
        queue(("documentation", "@/a", "@/doc"))
        failure = CheckDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(commands, operation, return_value=Err([failure]))

        result = commands.process_checks(
            limits=ProcessingLimits(
                at_most=None, max_dispatches=None, frontier=False, jobs=JobCount(1), launch_window=None
            ),
            selection=None,
            scan=False,
            check_names=[CheckName("documentation")],
            relation_filters=(),
        )

        assert result.unwrap_err() == [failure]
        assert not collected_output.cells


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestCompleteActionRequest:
    @staticmethod
    def issue(record_id: int) -> ActionRequestId:
        request = ActionRequest(
            record_id=RecordId(record_id),
            text="Check @/a against @/doc.",
            transitions=(CheckStatus("passed"), CheckStatus("failed")),
        )
        options = make_processing_options(project_config.get().config_path).replace(
            check_names=(CheckName("review"),),
            selection=RecordSelection(files=FilesetName("changes"), policy=PairSelectionPolicy.source),
        )
        return issue_action_request(request, options).unwrap()

    def test_no_continue_emits_only_the_count_without_evaluating_selection(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        selected, other = queue(("review", "@/a", "@/doc"), ("review", "@/b", "@/doc"))
        request_id = self.issue(selected.id)
        (project / "changes.py").write_text("raise SystemExit(7)")

        commands.complete_action_request(
            request_id, CheckStatus("failed"), report=CheckReport("details"), no_continue=True
        ).unwrap()

        (cell,) = collected_output.cells
        assert cell.model_dump()["meta"] == {"type": "check_mark", "records_changed": 1}
        assert {row.id: (row.status, row.report) for row in read_records()} == {
            selected.id: ("failed", "details"),
            other.id: (PENDING, None),
        }

    def test_reuses_selection_and_emits_the_acknowledgement_before_processing(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        selected, other, excluded = queue(
            ("review", "@/a", "@/doc"), ("review", "@/b", "@/doc"), ("review", "@/c", "@/doc")
        )
        request_id = self.issue(selected.id)
        (project / "changes.py").write_text("print('a')\nprint('b')")

        commands.complete_action_request(request_id, CheckStatus("passed"), report=None, no_continue=False).unwrap()

        marked, counts, summary, request = collected_output.cells
        assert marked.model_dump()["meta"] == {"type": "check_mark", "records_changed": 1}
        assert isinstance(counts, CheckProcessCell)
        assert counts.result.frontier_size == 1
        assert isinstance(summary, CheckSummaryCell)
        assert summary.statuses_by_check == {"review": {PENDING: 1, "passed": 1}}
        assert isinstance(request, ActionRequestCell)
        assert request.request.record_id == other.id
        assert request.action_request_id != request_id
        assert {row.id: row.status for row in read_records()} == {
            selected.id: "passed",
            other.id: PENDING,
            excluded.id: PENDING,
        }

    def test_reused_request_reports_removed_filters_in_original_argument_order(
        self, collected_output: CollectingEmitter
    ) -> None:
        queue(("review", "@/a", "@/doc"))
        review = CheckName("review")
        checks = (CheckName("documentation"), CheckName("coverage"), review)
        relations = (RelationId("tests"), RelationId("tested_by"), RelationId("docs"))
        selection = RecordSelection(files=frozenset({ProjectPathId("@/a")}), policy=PairSelectionPolicy.source)
        limits = make_processing_options(project_config.get().config_path).limits
        for names, filters in ((checks * 2, relations * 2), (checks[::-1], relations[::-1])):
            commands.process_checks(
                limits=limits, selection=selection, scan=False, check_names=names, relation_filters=filters
            ).unwrap()
        first, repeated = (cell for cell in collected_output.cells if isinstance(cell, ActionRequestCell))
        assert first.action_request_id == repeated.action_request_id
        active = workspace.get()
        reduced = active.replace(
            checks={review: active.checks[review]}, relations=(active.get_relation(RelationId("docs")),)
        )

        with workspace.scope(reduced):
            result = commands.complete_action_request(
                first.action_request_id, CheckStatus("passed"), report=None, no_continue=False
            )

        assert result.unwrap_err() == [
            UnknownCheck(check=CheckName("documentation")),
            UnknownCheck(check=CheckName("coverage")),
            UnknownCheckRelationFilter(relation=RelationId("tests")),
            UnknownCheckRelationFilter(relation=RelationId("tested_by")),
            ActionRequestContinuationFailed(action_request_id=first.action_request_id),
        ]
        assert read_records()[0].status == "passed"

    def test_failure_during_continuation_preserves_the_decision(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        (record,) = queue(("review", "@/a", "@/doc"))
        request_id = self.issue(record.id)
        (project / "changes.py").write_text("raise SystemExit(7)")

        result = commands.complete_action_request(request_id, CheckStatus("passed"), report=None, no_continue=False)

        assert result.unwrap_err() == [
            FilesetCommandFailed(scope=("fileset `changes`",), returncode=7, stderr=""),
            ActionRequestContinuationFailed(action_request_id=request_id),
        ]
        (saved,) = read_records()
        assert (saved.id, saved.status) == (record.id, "passed")

    def test_rejected_status_suppresses_the_acknowledgement(self, collected_output: CollectingEmitter) -> None:
        before = queue(("review", "@/a", "@/doc"))
        request_id = self.issue(before[0].id)

        result = commands.complete_action_request(request_id, PENDING, report=None, no_continue=False)

        assert result.unwrap_err() == [ActionRequestStatusNotAllowed(action_request_id=request_id, status=PENDING)]
        assert collected_output.cells == []
        assert read_records() == before


@pytest.mark.usefixtures("workspace_scope")
class TestOrderedStatusCounts:
    def test_orders_only_stored_statuses_and_keeps_empty_checks(self) -> None:
        counts = commands._ordered_status_counts(
            {
                CheckName("review"): {},
                CheckName("coverage"): {
                    CheckStatus("z"): 2,
                    PENDING: 1,
                    CheckStatus("a"): 3,
                    CheckStatus("failed"): 4,
                },
            }
        )

        assert [(name, list(row.items())) for name, row in counts.items()] == [
            ("review", []),
            ("coverage", [("failed", 4), ("pending", 1), ("a", 3), ("z", 2)]),
        ]


class CommandFilters(TypedDict):
    selection: RecordSelection | None
    check_names: Sequence[CheckName]
    relation_filters: Sequence[RelationId]
    sources: Sequence[ArtifactId]
    targets: Sequence[ArtifactId]
    statuses: Sequence[CheckStatus]
    record_ids: Sequence[RecordId]
    older_than: timedelta | None


@pytest.fixture
def command_filters() -> CommandFilters:
    return CommandFilters(
        selection=None,
        check_names=(),
        relation_filters=(),
        sources=(),
        targets=(),
        statuses=(),
        record_ids=(),
        older_than=None,
    )


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestSummarizeChecks:
    def test_normalizes_both_endpoints_and_submits_one_summary(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        queue(("coverage", "@/src/a.py", "@/tests/a.py"), ("coverage", "@/src/a.py", "@/tests/b.py"))

        command_filters["relation_filters"] = [RelationId("tested_by")]
        command_filters["sources"] = [ArtifactId("../src/a.py")]
        command_filters["targets"] = [ArtifactId("./a.py"), ArtifactId("@/tests/a.py")]

        commands.summarize_checks(cwd=PathInput(project / "tests"), **command_filters).unwrap()

        (cell,) = collected_output.cells
        assert isinstance(cell, CheckSummaryCell)
        assert cell.statuses_by_check == {"coverage": {PENDING: 1}}

    def test_invalid_path_suppresses_summary(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        command_filters["sources"] = [ArtifactId("@/../outside")]

        result = commands.summarize_checks(cwd=project, **command_filters)

        assert result.is_err(InvalidArguments)
        assert not collected_output.cells

    def test_selection_failure_suppresses_summary(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        missing, check = FilesetName("missing"), CheckName("review")
        command_filters["selection"] = RecordSelection(files=missing, policy=None)
        command_filters["check_names"] = [check]

        result = commands.summarize_checks(cwd=project, **command_filters)

        assert result.unwrap_err() == [UnknownFilesetArgument(fileset=missing)]
        assert not collected_output.cells


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestQueryChecks:
    def test_passes_selected_fields_independently_of_order_and_limit(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        first, selected = queue(("coverage", "@/a", "@/z"), ("review", "@/b", "@/doc"))
        seed_completed_result(first.id, "passed", None)
        seed_completed_result(selected.id, "failed", "omitted")
        fields = (RecordField.relation, RecordField.source)

        commands.query_checks(
            cwd=project,
            scope=RecordQueryScope.current,
            fields=fields,
            order_by=(RecordField.target,),
            limit=RecordLimit(1),
            **command_filters,
        ).unwrap()

        (cell,) = collected_output.cells
        assert isinstance(cell, CheckRecordsCell)
        assert cell.fields == fields
        (record,) = cell.records
        assert record.record_id == selected.id
        assert record.report is None
        assert set(cell.checks) == {"review"}
        assert cell.checks[record.check].relation.id == "docs"

    def test_emits_the_retained_version_with_active_check_context(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        checks = [CheckName("documentation")]
        scan(selection=resolve_checks(*checks)).unwrap()
        (original,) = read_records()
        mark_records(
            CheckStatus("failed"),
            report=CheckReport("details"),
            if_current=False,
            selection=None,
            check_names=(),
            relation_filters=(),
            filters=RecordFilters(),
        ).unwrap()
        source.write_text("changed")
        with fileset_cache.scope(FilesetCache()):
            scan(selection=resolve_checks(*checks)).unwrap()

        commands.query_checks(
            cwd=project,
            scope=RecordQueryScope.obsolete,
            fields=None,
            order_by=None,
            limit=None,
            **command_filters,
        ).unwrap()

        (cell,) = collected_output.cells
        assert isinstance(cell, CheckRecordsCell)
        (record,) = cell.records
        assert (record.record_id, record.status, record.report) == (original.id, "failed", "details")
        assert cell.checks[record.check].relation.id == "docs"

    def test_frontier_uses_check_direction_and_emits_only_ready_record_context(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        _, ready = queue(("review", "@/a", "@/b"), ("review", "@/b", "@/c"))

        command_filters["relation_filters"] = [RelationId("docs")]

        commands.query_checks(
            cwd=project,
            scope=RecordQueryScope.frontier,
            fields=None,
            order_by=None,
            limit=None,
            **command_filters,
        ).unwrap()

        (cell,) = collected_output.cells
        assert isinstance(cell, CheckRecordsCell)
        (record,) = cell.records
        assert (record.record_id, record.source, record.target) == (ready.id, "@/b", "@/c")
        assert cell.checks[record.check].relation.id == "docs"

    def test_normalizes_endpoint_filters_and_emits_matching_records_in_order(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        source = project / "src"
        source.mkdir()
        (source / "a.py").touch()
        (project / "changes.py").write_text("print('src/a.py')")
        check = CheckName("coverage")
        with fileset_cache.scope(FilesetCache()):
            scan(selection=resolve_checks(check)).unwrap()
        first, second = read_records()

        command_filters["check_names"] = [check]
        command_filters["relation_filters"] = [RelationId("tested_by")]
        command_filters["sources"] = [ArtifactId("a.py"), ArtifactId("@/src/./a.py")]
        command_filters["targets"] = [ArtifactId("../tests/shared.py")]
        command_filters["statuses"] = [PENDING]
        command_filters["record_ids"] = [RecordId(second.id), RecordId(first.id)]

        commands.query_checks(
            cwd=PathInput(source),
            scope=RecordQueryScope.current,
            fields=None,
            order_by=None,
            limit=RecordLimit(1),
            **command_filters,
        ).unwrap()

        (cell,) = collected_output.cells
        assert isinstance(cell, CheckRecordsCell)
        (record,) = cell.records
        assert record.record_id == second.id
        assert record.target_state == FileState.missing
        assert set(cell.checks) == {check}
        assert cell.checks[check].relation.id == "tests"
        assert cell.checks[check].relation.description == "Related tests."
        assert cell.checks[check].description is None

    def test_submits_one_ordered_result_with_canonical_relations(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        (project / "changes.py").write_text("print('src/a.py')\nprint('README.md')")
        with fileset_cache.scope(FilesetCache()):
            scan(selection=resolve_checks()).unwrap()

        commands.query_checks(
            cwd=project,
            scope=RecordQueryScope.current,
            fields=None,
            order_by=None,
            limit=None,
            **command_filters,
        ).unwrap()

        (cell,) = collected_output.cells
        assert isinstance(cell, CheckRecordsCell)
        assert [(record.check, record.target) for record in cell.records] == [
            ("documentation", "@/README.md"),
            ("review", "@/README.md"),
            ("coverage", "@/tests/a.py"),
            ("coverage", "@/tests/shared.py"),
        ]
        assert {name: context.relation.id for name, context in cell.checks.items()} == {
            "documentation": "docs",
            "review": "docs",
            "coverage": "tests",
        }

    @pytest.mark.parametrize("scope", list(RecordQueryScope))
    def test_no_matches_submit_an_empty_result(
        self,
        project: PathInput,
        collected_output: CollectingEmitter,
        scope: RecordQueryScope,
        command_filters: CommandFilters,
    ) -> None:
        commands.query_checks(
            cwd=project, scope=scope, fields=None, order_by=None, limit=None, **command_filters
        ).unwrap()

        (cell,) = collected_output.cells
        assert isinstance(cell, CheckRecordsCell)
        assert cell.records == ()
        assert cell.checks == {}

    def test_propagates_selection_failure_without_emitting_cells(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        missing, check = FilesetName("missing"), CheckName("review")
        command_filters["selection"] = RecordSelection(files=missing, policy=None)
        command_filters["check_names"] = [check]

        result = commands.query_checks(
            cwd=project,
            scope=RecordQueryScope.current,
            fields=None,
            order_by=None,
            limit=None,
            **command_filters,
        )

        assert result.unwrap_err() == [UnknownFilesetArgument(fileset=missing)]
        assert collected_output.cells == []

    @pytest.mark.parametrize("endpoint", ["source", "target"])
    def test_rejects_invalid_endpoints_without_emitting_cells(
        self, endpoint: str, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        invalid = ArtifactId("@/../outside")
        command_filters["sources"] = [invalid] if endpoint == "source" else []
        command_filters["targets"] = [invalid] if endpoint == "target" else []

        result = commands.query_checks(
            cwd=project,
            scope=RecordQueryScope.current,
            fields=None,
            order_by=None,
            limit=None,
            **command_filters,
        )

        assert result.unwrap_err() == [InvalidArguments(reason=InvalidProjectPath(path=invalid).format_message())]
        assert collected_output.cells == []


@pytest.mark.usefixtures("workspace_scope")
class TestNormalizeRecordArtifacts:
    @pytest.mark.parametrize("policy", [None, PairSelectionPolicy.both])
    def test_normalizes_and_deduplicates_paths_even_when_missing(
        self, project: PathInput, policy: PairSelectionPolicy | None
    ) -> None:
        paths = [ArtifactId("../src/a.py"), ArtifactId("@/src/./a.py"), ArtifactId(str(project / "tests/a.py"))]

        selection = commands.normalize_record_artifacts(
            paths, policy=policy, cwd=PathInput(project / "tests")
        ).unwrap()

        assert selection == RecordSelection(
            files=frozenset({ProjectPathId("@/src/a.py"), ProjectPathId("@/tests/a.py")}), policy=policy
        )

    def test_empty_input_selects_no_files(self, project: PathInput) -> None:
        selection = commands.normalize_record_artifacts([], policy=PairSelectionPolicy.source, cwd=project).unwrap()

        assert selection.files == frozenset()

    def test_invalid_path_rejects_the_whole_selection(self, project: PathInput) -> None:
        invalid = ArtifactId("@/../outside")

        result = commands.normalize_record_artifacts(
            [ArtifactId("README.md"), invalid], policy=PairSelectionPolicy.either, cwd=project
        )

        assert result.unwrap_err() == [InvalidArguments(reason=InvalidProjectPath(path=invalid).format_message())]


@pytest.mark.usefixtures("workspace_scope")
class TestNormalizeRecordDirectory:
    @pytest.mark.parametrize(
        ("directory", "expected"),
        [(".", "@/tests"), ("../src/", "@/src"), ("@/src//", "@/src"), ("@/tests/../src/", "@/src"), ("@/", "@/")],
    )
    @pytest.mark.parametrize("policy", [None, PairSelectionPolicy.target])
    def test_normalizes_existing_and_missing_directories(
        self, project: PathInput, directory: str, expected: str, policy: PairSelectionPolicy | None
    ) -> None:
        selection = commands.normalize_record_directory(
            ArtifactId(directory), policy=policy, cwd=PathInput(project / "tests")
        ).unwrap()

        assert selection == RecordSelection(files=RecordDirectory(directory=ProjectPathId(expected)), policy=policy)

    @pytest.mark.parametrize("invalid", ["", "@/../outside", "../outside", "/"])
    def test_rejects_empty_or_outside_paths(self, project: PathInput, invalid: str) -> None:
        result = commands.normalize_record_directory(
            ArtifactId(invalid), policy=PairSelectionPolicy.source, cwd=project
        )

        assert result.is_err(InvalidArguments)

    def test_rejects_a_symlink_in_the_project(self, project: PathInput) -> None:
        (project / "link").symlink_to(project / "tests")

        result = commands.normalize_record_directory(
            ArtifactId("link"), policy=PairSelectionPolicy.target, cwd=project
        )

        assert result.is_err(InvalidArguments)


class TestNormalizeRecordFilters:
    def test_age_uses_one_reference_time_and_preserves_microseconds(
        self, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        now = time.time_ns() // 1000
        clock = mocker.patch.object(time, "time_ns", return_value=now * 1000 + 999)

        filters = commands.normalize_record_filters(
            root=ProjectRootPath(tmp_path.resolve()),
            cwd=PathInput(tmp_path),
            sources=[],
            targets=[],
            statuses=[],
            record_ids=[],
            older_than=timedelta(days=200_000, seconds=17, microseconds=1),
        ).unwrap()

        clock.assert_called_once_with()
        assert filters.updated_before == RecordCutoff(now - (200_000 * 86_400 + 17) * 1_000_000 - 1)

    def test_normalizes_and_deduplicates_endpoints_and_preserves_exact_statuses(self, tmp_path: Path) -> None:
        root = ProjectRootPath(tmp_path.resolve())
        status = CheckStatus(" needs review ")
        filters = commands.normalize_record_filters(
            root=root,
            cwd=PathInput(root / "src"),
            sources=[ArtifactId("a.py"), ArtifactId("@/src/./a.py")],
            targets=[ArtifactId("../README.md"), ArtifactId(str(root / "README.md"))],
            statuses=[PENDING, status, status],
            record_ids=[RecordId(7), RecordId(7)],
            older_than=None,
        ).unwrap()

        assert filters == RecordFilters(
            sources=frozenset({ProjectPathId("@/src/a.py")}),
            targets=frozenset({ProjectPathId("@/README.md")}),
            statuses=frozenset({PENDING, status}),
            record_ids=frozenset({RecordId(7)}),
        )

    @pytest.mark.parametrize("endpoint", ["source", "target"])
    def test_rejects_invalid_endpoints(self, tmp_path: Path, endpoint: str) -> None:
        invalid = ArtifactId("@/../outside")
        result = commands.normalize_record_filters(
            root=ProjectRootPath(tmp_path.resolve()),
            cwd=PathInput(tmp_path),
            sources=[invalid] if endpoint == "source" else [],
            targets=[invalid] if endpoint == "target" else [],
            statuses=[],
            record_ids=[],
            older_than=None,
        )

        assert result.unwrap_err() == [InvalidArguments(reason=InvalidProjectPath(path=invalid).format_message())]


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestMarkChecks:
    def test_marks_normalized_matches_and_emits_the_committed_count(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        source = project / "src"
        source.mkdir()
        (source / "a.py").touch()
        (source / "b.py").touch()
        check = CheckName("documentation")
        scan(selection=resolve_checks(check)).unwrap()

        command_filters["check_names"] = [check]
        command_filters["relation_filters"] = [RelationId("docs_for")]
        command_filters["sources"] = [ArtifactId("b.py")]
        command_filters["targets"] = [ArtifactId("../README.md")]
        command_filters["statuses"] = [PENDING]

        commands.mark_checks(
            CheckStatus("failed"),
            cwd=PathInput(source),
            report=CheckReport("details"),
            if_current=False,
            **command_filters,
        ).unwrap()

        (cell,) = collected_output.cells
        assert cell.model_dump()["meta"] == {"type": "check_mark", "records_changed": 1}
        assert [(row.source, row.status, row.report) for row in read_records()] == [
            ("@/src/a.py", PENDING, None),
            ("@/src/b.py", "failed", "details"),
        ]

    @pytest.mark.parametrize("if_current", [False, True])
    def test_no_matches_emit_a_zero_count(
        self,
        project: PathInput,
        collected_output: CollectingEmitter,
        if_current: bool,
        command_filters: CommandFilters,
    ) -> None:
        command_filters["record_ids"] = [RecordId(17)] if if_current else []

        commands.mark_checks(PENDING, cwd=project, report=None, if_current=if_current, **command_filters).unwrap()

        (cell,) = collected_output.cells
        assert cell.model_dump()["meta"] == {"type": "check_mark", "records_changed": 0}

    def test_invalid_filter_suppresses_summary(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        invalid = ArtifactId("@/../outside")
        command_filters["targets"] = [invalid]

        result = commands.mark_checks(PENDING, cwd=project, report=None, if_current=False, **command_filters)

        assert result.unwrap_err() == [InvalidArguments(reason=InvalidProjectPath(path=invalid).format_message())]
        assert not collected_output.cells

    def test_selection_failure_suppresses_summary(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        missing, check = FilesetName("missing"), CheckName("review")
        command_filters["selection"] = RecordSelection(files=missing, policy=None)
        command_filters["check_names"] = [check]

        result = commands.mark_checks(PENDING, cwd=project, report=None, if_current=False, **command_filters)

        assert result.unwrap_err() == [UnknownFilesetArgument(fileset=missing)]
        assert not collected_output.cells


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestDeleteChecks:
    def test_normalizes_both_endpoints_and_reports_only_committed_removals(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        _, survivor = queue(("coverage", "@/src/a.py", "@/tests/a.py"), ("coverage", "@/src/a.py", "@/tests/b.py"))

        command_filters["sources"] = [ArtifactId("../src/a.py")]
        command_filters["targets"] = [ArtifactId("a.py"), ArtifactId("@/tests/a.py")]
        command_filters["relation_filters"] = [RelationId("tested_by")]

        commands.delete_checks(cwd=PathInput(project / "tests"), obsolete=False, **command_filters).unwrap()

        (cell,) = collected_output.cells
        assert cell.model_dump()["meta"] == {"type": "check_delete", "records_removed": 1}
        assert read_records() == [survivor]

    def test_invalid_path_leaves_records_intact_and_suppresses_count(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        before = queue(("review", "@/a", "@/doc"))

        command_filters["targets"] = [ArtifactId("@/../outside")]

        result = commands.delete_checks(cwd=project, obsolete=False, **command_filters)

        assert result.is_err(InvalidArguments)
        assert not collected_output.cells
        assert read_records() == before

    def test_selection_error_suppresses_count(
        self, project: PathInput, collected_output: CollectingEmitter, command_filters: CommandFilters
    ) -> None:
        missing, check = FilesetName("missing"), CheckName("review")
        before = queue((check, "@/a", "@/doc"))

        command_filters["selection"] = RecordSelection(files=missing, policy=None)
        command_filters["check_names"] = [check]

        result = commands.delete_checks(cwd=project, obsolete=False, **command_filters)

        assert result.unwrap_err() == [UnknownFilesetArgument(fileset=missing)]
        assert not collected_output.cells
        assert read_records() == before


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestDeleteUnconfiguredChecks:
    def test_reports_removals_and_empty_retries(self, collected_output: CollectingEmitter) -> None:
        survivor, _ = queue(("review", "@/a", "@/doc"), ("hidden", "@/a", "@/doc"))

        commands.delete_unconfigured_checks().unwrap()
        commands.delete_unconfigured_checks().unwrap()

        assert [cell.model_dump()["meta"] for cell in collected_output.cells] == [
            {"type": "check_delete", "records_removed": 1},
            {"type": "check_delete", "records_removed": 0},
        ]
        assert read_records() == [survivor]

    def test_failed_cleanup_suppresses_count(
        self, collected_output: CollectingEmitter, project: PathInput, mocker: MockerFixture
    ) -> None:
        before = queue(("hidden", "@/a", "@/doc"))
        failure = CheckDatabaseError(path=project / "db.sqlite3", reason="write failed")
        mocker.patch.object(commands, "delete_unconfigured_records", return_value=Err([failure]))

        assert commands.delete_unconfigured_checks().unwrap_err() == [failure]
        assert not collected_output.cells
        assert read_records() == before


@pytest.mark.usefixtures("project_settings", "runtime_settings", "storage_scope")
class TestListCheckContexts:
    def test_submits_record_counts_without_a_workspace(self, collected_output: CollectingEmitter) -> None:
        queue(("review", "@/a", "@/doc"), ("hidden", "@/a", "@/doc"))

        commands.list_check_contexts().unwrap()

        (cell,) = collected_output.cells
        assert isinstance(cell, ContextCell)
        assert (cell.context, cell.records) == ("test", 2)

    def test_failed_read_emits_no_cells(
        self, collected_output: CollectingEmitter, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        failure = CheckDatabaseError(path=tmp_path / "db.sqlite3", reason="unreadable")
        mocker.patch.object(commands, "list_contexts", return_value=Err([failure]))

        assert commands.list_check_contexts().unwrap_err() == [failure]
        assert not collected_output.cells


@pytest.mark.usefixtures("project_settings", "runtime_settings", "storage_scope")
class TestDeleteCheckContext:
    def test_reports_committed_deletions_without_a_workspace(self, collected_output: CollectingEmitter) -> None:
        queue(("review", "@/a", "@/doc"))

        commands.delete_check_context().unwrap()

        (cell,) = collected_output.cells
        assert cell.model_dump()["meta"] == {"type": "context_delete", "records_removed": 1}
        assert read_records() == []

    def test_failed_deletion_emits_no_count(
        self, collected_output: CollectingEmitter, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        before = queue(("review", "@/a", "@/doc"))
        failure = CheckDatabaseError(path=tmp_path / "db.sqlite3", reason="write failed")
        mocker.patch.object(commands, "delete_context", return_value=Err([failure]))

        assert commands.delete_check_context().unwrap_err() == [failure]
        assert not collected_output.cells
        assert read_records() == before


@pytest.mark.usefixtures("workspace_scope")
class TestDependencies:
    def test_merges_inputs_into_complete_cell_without_cli(
        self,
        collected_output: CollectingEmitter,
        project: PathInput,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        cwd = project / "src"
        cwd.mkdir()

        commands.dependencies(
            [ArtifactId("b.py"), ArtifactId("@/src/a.py"), ArtifactId("./a.py")],
            [],
            cwd=PathInput(cwd),
        ).unwrap()
        cell = collected_output.cells[-1]
        assert isinstance(cell, DependenciesCell)

        assert cell.result.dependencies == (
            Dependency(relation=RelationId("docs"), artifact=ArtifactId("@/README.md"), state=FileState.present),
            Dependency(relation=RelationId("tests"), artifact=ArtifactId("@/tests/a.py"), state=FileState.present),
            Dependency(relation=RelationId("tests"), artifact=ArtifactId("@/tests/b.py"), state=FileState.present),
            Dependency(
                relation=RelationId("tests"), artifact=ArtifactId("@/tests/shared.py"), state=FileState.missing
            ),
        )
        assert {direction.id: direction.description for direction in cell.directions} == {
            "tests": "Related tests.",
            "tested_by": "Tested modules.",
            "docs": None,
            "docs_for": None,
        }
        assert capsys.readouterr() == ("", "")

    def test_discovers_shared_fileset_once_per_invocation(
        self, collected_output: CollectingEmitter, project: PathInput, mocker: MockerFixture
    ) -> None:
        artifacts = [ArtifactId("@/src/a.py"), ArtifactId("@/src/new.py")]
        discover = mocker.spy(GlobSelection, "discover_matches")

        commands.dependencies(artifacts, [RelationId("tests")], cwd=project).unwrap()
        assert discover.call_count == 1

        (project / "tests/new.py").touch()
        commands.dependencies(artifacts, [RelationId("tests")], cwd=project).unwrap()
        assert discover.call_count == 1

        with fileset_cache.scope(FilesetCache()):
            commands.dependencies(artifacts, [RelationId("tests")], cwd=project).unwrap()

        assert discover.call_count == 2
        initial, repeated, updated = collected_output.cells
        assert isinstance(initial, DependenciesCell)
        assert repeated == initial
        assert isinstance(updated, DependenciesCell)
        new_test = Dependency(
            relation=RelationId("tests"), artifact=ArtifactId("@/tests/new.py"), state=FileState.present
        )
        assert new_test not in initial.result.dependencies
        assert new_test in updated.result.dependencies

    def test_checks_each_output_state_once_across_inputs_rules_and_directions(
        self, collected_output: CollectingEmitter, project: PathInput, mocker: MockerFixture
    ) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"docs": "@/future.md | @/README.md"},
                "relations": {"links": {"reverse_id": "linked_by", "rules": ["docs => docs", "docs => docs"]}},
            }
        )
        validate_declarations(config).unwrap()
        artifacts = [ArtifactId("@/future.md"), ArtifactId("README.md"), ArtifactId("future.md")]
        state = mocker.patch("depmesh.filesets.context.resolve_project_path", wraps=resolve_project_path)

        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            commands.dependencies(artifacts, [], cwd=project).unwrap()

        assert sorted(call.args[0] for call in state.call_args_list) == ["@/README.md", "@/future.md"]
        (cell,) = collected_output.cells
        assert isinstance(cell, DependenciesCell)
        assert cell.result.dependencies == tuple(
            Dependency(relation=RelationId(relation), artifact=ArtifactId(artifact), state=file_state)
            for relation in ("linked_by", "links")
            for artifact, file_state in (("@/README.md", FileState.present), ("@/future.md", FileState.missing))
        )

    def test_evaluates_distinct_paths_in_order_with_both_selected_directions(
        self, collected_output: CollectingEmitter, project: PathInput, mocker: MockerFixture
    ) -> None:
        cwd = PathInput(project / "src")
        cwd.mkdir()
        (cwd / "a.py").touch()
        artifacts = [ArtifactId("a.py"), ArtifactId("@/README.md"), ArtifactId("@/src/./a.py")]
        collect = mocker.spy(commands, "collect_dependency_matches")

        commands.dependencies(
            artifacts, [RelationId("docs"), RelationId("docs_for"), RelationId("docs")], cwd=cwd
        ).unwrap()

        assert [call.args[1] for call in collect.call_args_list] == ["@/README.md", "@/src/a.py"]
        cell = collected_output.cells[-1]
        assert isinstance(cell, DependenciesCell)
        assert cell.result.dependencies == (
            Dependency(relation=RelationId("docs"), artifact=ArtifactId("@/README.md"), state=FileState.present),
            Dependency(relation=RelationId("docs_for"), artifact=ArtifactId("@/src/a.py"), state=FileState.present),
        )

    @pytest.mark.parametrize("artifacts", [[], [ArtifactId("@/unmatched")]])
    def test_empty_result(
        self,
        collected_output: CollectingEmitter,
        project: PathInput,
        artifacts: list[ArtifactId],
    ) -> None:
        commands.dependencies(artifacts, [], cwd=project).unwrap()
        cell = collected_output.cells[-1]
        assert isinstance(cell, DependenciesCell)

        assert cell.result.dependencies == ()
        assert cell.render(Protocol.automation) == []

    def test_unknown_relation_precedes_input_validation(self, project: PathInput) -> None:
        failures = commands.dependencies(
            [ArtifactId("@/../outside")], [RelationId("unknown")], cwd=project
        ).unwrap_err()

        assert failures == [UnknownRelationFilter(relation=RelationId("unknown"))]

    def test_invalid_input_becomes_argument_error_with_original_spelling(self, project: PathInput) -> None:
        artifact = ArtifactId("@/src//./../../outside")
        failures = commands.dependencies([artifact], [], cwd=project).unwrap_err()

        assert failures == [InvalidArguments(reason=InvalidProjectPath(path=artifact).format_message())]

    def test_root_failure_precedes_unknown_filter_and_invalid_path(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        error = PathResolutionFailed(path=str(project), reason="denied")
        mocker.patch.object(commands, "resolve_project_root", return_value=Err([error]))

        assert commands.dependencies(
            [ArtifactId("@/../outside")], [RelationId("unknown")], cwd=project
        ).unwrap_err() == [error]

    def test_input_resolution_failure_is_preserved(self, project: PathInput, mocker: MockerFixture) -> None:
        error = PathResolutionFailed(path="~/a.py", reason="home unavailable")
        mocker.patch.object(commands, "normalize_path", return_value=Err([error]))

        assert commands.dependencies([ArtifactId("~/a.py")], [], cwd=project).unwrap_err() == [error]

    def test_query_failure_is_not_an_argument_error(self, project: PathInput) -> None:
        linked = project / "tests/shared.py"
        linked.symlink_to(project / "tests/a.py")

        (error,) = commands.dependencies([ArtifactId("@/src/a.py")], [], cwd=project).unwrap_err()

        assert isinstance(error, InvalidProjectPath)
        assert error.path == str(linked)


class TestRelations:
    @pytest.mark.usefixtures("workspace_scope")
    def test_returns_ordered_cells(
        self, collected_output: CollectingEmitter, capsys: pytest.CaptureFixture[str]
    ) -> None:
        commands.relations().unwrap()
        cells = collected_output.cells

        assert [cell.model_dump()["meta"] for cell in cells] == [
            {"type": "relation", "relation": "docs"},
            {"type": "relation", "relation": "docs_for"},
            {"type": "relation", "relation": "tested_by"},
            {"type": "relation", "relation": "tests"},
        ]
        assert [cell.model_dump()["content"] for cell in cells] == [None, None, "Tested modules.", "Related tests."]
        assert capsys.readouterr() == ("", "")

    def test_empty_configuration(self, collected_output: CollectingEmitter) -> None:
        with workspace.scope(construct_workspace(Config(version=3))):
            commands.relations().unwrap()

        assert collected_output.cells == []


class TestListFilesets:
    @pytest.mark.usefixtures("workspace_scope")
    def test_catalog_lists_ordered_definitions(self, collected_output: CollectingEmitter) -> None:
        commands.list_filesets().unwrap()

        assert [cell.model_dump()["meta"] for cell in collected_output.cells] == [
            {"type": "fileset", "fileset": "changes", "properties": []},
            {"type": "fileset", "fileset": "code", "properties": ["module={module}"]},
            {"type": "fileset", "fileset": "named_tests", "properties": ["module={module}"]},
            {"type": "fileset", "fileset": "readme", "properties": []},
            {"type": "fileset", "fileset": "shared_test", "properties": []},
        ]

    def test_empty_catalog(self, collected_output: CollectingEmitter) -> None:
        with workspace.scope(construct_workspace(Config(version=3))):
            commands.list_filesets().unwrap()

        assert collected_output.cells == []


@pytest.mark.usefixtures("workspace_scope")
class TestListFilesetMembers:
    def test_orders_paths_and_resolves_only_the_requested_fileset(self, collected_output: CollectingEmitter) -> None:
        commands.list_fileset_members(FilesetName("named_tests")).unwrap()

        (cell,) = collected_output.cells
        assert isinstance(cell, FilesetMembersCell)
        assert cell.fileset == "named_tests"
        assert list(cell.members.items()) == [
            ("@/tests/a.py", (FileState.present, {"module": "a"})),
            ("@/tests/b.py", (FileState.present, {"module": "b"})),
        ]

    def test_includes_missing_exact_paths(self, collected_output: CollectingEmitter) -> None:
        commands.list_fileset_members(FilesetName("shared_test")).unwrap()

        (cell,) = collected_output.cells
        assert isinstance(cell, FilesetMembersCell)
        assert cell.members == {"@/tests/shared.py": (FileState.missing, {})}

    def test_rejects_unknown_names_without_emitting_members(self, collected_output: CollectingEmitter) -> None:
        absent = FilesetName("Code")

        assert commands.list_fileset_members(absent).unwrap_err() == [UnknownFilesetArgument(fileset=absent)]
        assert collected_output.cells == []

    def test_preserves_source_errors_without_emitting_members(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        (project / "changes.py").write_text("print('src/a.py')\nraise SystemExit(7)")

        result = commands.list_fileset_members(FilesetName("changes"))

        assert result.is_err(FilesetCommandFailed)
        assert collected_output.cells == []


@pytest.mark.usefixtures("workspace_scope")
class TestInspectFilesetMemberships:
    def test_shares_matches_only_within_one_workspace(
        self, collected_output: CollectingEmitter, project: PathInput, mocker: MockerFixture
    ) -> None:
        evaluate = mocker.spy(Selection, "match_fileset_steps")
        for path in ("@/a.py", "@/b.py"):
            config = Config.model_validate({"version": 3, "filesets": {"base": path, "alias": "base"}})
            validate_declarations(config).unwrap()
            with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
                commands.inspect_fileset_memberships([ArtifactId("@/a.py")], cwd=project).unwrap()

            assert evaluate.call_count == 2
            evaluate.reset_mock()
            assert len(collected_output.cells) == 1

    def test_memberships_use_sorted_distinct_paths(
        self, collected_output: CollectingEmitter, project: PathInput
    ) -> None:
        artifacts = [
            ArtifactId("@/tests/shared.py"),
            ArtifactId("src/b.py"),
            ArtifactId("@/src/./b.py"),
            ArtifactId(str(project / "src/b.py")),
            ArtifactId("@/src/a.py"),
            ArtifactId("@/unmatched.txt"),
        ]
        (project / "src").mkdir()
        (project / "src/b.py").touch()

        (project / "changes.py").write_text("print('src/b.py')")
        commands.inspect_fileset_memberships(artifacts, cwd=project).unwrap()

        results = []
        for cell in collected_output.cells:
            assert isinstance(cell, FilesetMembershipsCell)
            results.append((cell.artifact, cell.state, cell.memberships))
        assert results == [
            ("@/src/a.py", FileState.missing, {"code": {"module": "a"}}),
            ("@/src/b.py", FileState.present, {"code": {"module": "b"}, "changes": {}}),
            ("@/tests/shared.py", FileState.missing, {"named_tests": {"module": "shared"}, "shared_test": {}}),
        ]

    def test_directory_has_no_memberships(self, collected_output: CollectingEmitter, project: PathInput) -> None:
        (project / "src/folder.py").mkdir(parents=True)

        commands.inspect_fileset_memberships([ArtifactId("@/src/folder.py")], cwd=project).unwrap()

        assert collected_output.cells == []

    def test_invalid_input_becomes_argument_error(
        self, collected_output: CollectingEmitter, project: PathInput
    ) -> None:
        failures = commands.inspect_fileset_memberships([ArtifactId("@/../outside")], cwd=project).unwrap_err()

        assert failures == [InvalidArguments(reason=InvalidProjectPath(path="@/../outside").format_message())]
        assert collected_output.cells == []
