import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Err
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectPathId
from pytest_mock import MockerFixture

from depmesh import storage
from depmesh.check_records import processing_frontier, resolve_record_selection
from depmesh.check_records.errors import StatusNotAllowed
from depmesh.check_records.listing import (
    _order_records,
    _restrict_to_frontier,
    _select_records,
    _with_reports,
    delete_context,
    delete_records,
    delete_unconfigured_records,
    list_contexts,
    query_records,
    summarize_records,
)
from depmesh.check_records.tests.helpers import ALL_CHECKS, FULL_OUTPUT, queue, unrestricted_selection
from depmesh.checks.entities import (
    PENDING,
    ActionRequestConfig,
    CheckContext,
    CheckDefinition,
    CheckDescription,
    CheckFileSelection,
    CheckName,
    CheckStatus,
    DirectorySelection,
    PairSelectionPolicy,
    RecordDirectory,
    RecordField,
    RecordFilters,
    RecordId,
    RecordLimit,
    RecordQueryScope,
    RecordSelection,
)
from depmesh.checks.errors import UnknownCheck, UnknownRelationFilter
from depmesh.checks.tests.make import STATUS_FIELDS
from depmesh.domain.entities import FilesetName, FileState, RelationId
from depmesh.filesets import FilesetCache, fileset_cache
from depmesh.filesets.errors import FilesetCommandFailed, UnknownFilesetArgument
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.tests.helpers import deactivate_records, read_records, seed_completed_result, storage_scope
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "runtime_settings", "storage_scope", "workspace_scope"]

pytestmark = pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")


@pytest.fixture
def status_order(workspace_scope: None) -> Iterator[None]:
    config = Config.model_validate(
        {
            "version": 3,
            "relations": {"docs": {"reverse_id": "docs_for"}},
            "checks": {
                "review": {"relation": "docs_for", **STATUS_FIELDS},
                "audit": {
                    "relation": "docs",
                    "statuses": {"pending": "No result.", "failed": "Error.", "passed": "OK.", "waived": "Skipped."},
                    "processors": STATUS_FIELDS["processors"],
                },
            },
        }
    )
    validate_declarations(config).unwrap()
    with workspace.scope(construct_workspace(config)):
        yield


class TestResolveRecordSelection:
    def test_no_selection_intersects_check_and_relation_filters_without_filesets(self, mocker: MockerFixture) -> None:
        cache = mocker.patch("depmesh.check_records.listing.fileset_cache")
        checks, selections = resolve_record_selection(
            selection=None,
            check_names=[CheckName("coverage"), CheckName("review")],
            relation_filters=[RelationId("docs")],
        ).unwrap()

        assert list(checks) == ["review"]
        assert selections == {"review": CheckFileSelection(paths=None, policy=PairSelectionPolicy.target)}
        cache.get.assert_not_called()

    def test_empty_selections_participate_but_cannot_match(self, project: PathInput) -> None:
        (project / "changes.py").write_text("")
        checks, selections = resolve_record_selection(
            selection=RecordSelection(files=None, policy=None), check_names=(), relation_filters=()
        ).unwrap()

        assert list(checks) == ["documentation"]
        assert list(selections.items()) == [
            ("documentation", CheckFileSelection(paths=None, policy=PairSelectionPolicy.either)),
            ("review", CheckFileSelection(paths=frozenset(), policy=PairSelectionPolicy.target)),
            ("coverage", CheckFileSelection(paths=frozenset(), policy=PairSelectionPolicy.source)),
        ]

    def test_configured_filesets_share_eligible_paths_and_keep_each_checks_policy(self, project: PathInput) -> None:
        (project / "changes.py").write_text(
            "from pathlib import Path\nPath('ran').touch(exist_ok=False)\n"
            "print('tests')\nprint('tests/a.py')\nprint('src/missing.py')"
        )
        review, coverage = CheckName("review"), CheckName("coverage")
        request = RecordSelection(files=None, policy=None)

        checks, selections = resolve_record_selection(
            selection=request, check_names=[coverage, review], relation_filters=()
        ).unwrap()

        paths = frozenset({ProjectPathId("@/src/missing.py"), ProjectPathId("@/tests/a.py")})
        assert list(checks) == [review, coverage]
        assert list(selections.items()) == [
            (review, CheckFileSelection(paths=paths, policy=PairSelectionPolicy.target)),
            (coverage, CheckFileSelection(paths=paths, policy=PairSelectionPolicy.source)),
        ]
        first, second = selections[review], selections[coverage]
        assert isinstance(first, CheckFileSelection) and isinstance(second, CheckFileSelection)
        assert first.paths is second.paths

    def test_policy_override_preserves_configured_and_unrestricted_files(self, project: PathInput) -> None:
        (project / "changes.py").write_text("print('README.md')")
        request = RecordSelection(files=None, policy=PairSelectionPolicy.both)

        checks, selections = resolve_record_selection(
            selection=request, check_names=(), relation_filters=[RelationId("docs")]
        ).unwrap()

        assert list(checks) == ["documentation", "review"]
        assert selections == {
            "documentation": CheckFileSelection(paths=None, policy=PairSelectionPolicy.both),
            "review": CheckFileSelection(
                paths=frozenset({ProjectPathId("@/README.md")}), policy=PairSelectionPolicy.both
            ),
        }

    @pytest.mark.parametrize("files", [FilesetName("readme"), frozenset({ProjectPathId("@/README.md")})])
    def test_override_replaces_configured_files_before_evaluation_and_keeps_each_policy(
        self, files: FilesetName | frozenset[ProjectPathId]
    ) -> None:
        request = RecordSelection(files=files, policy=None)
        _, selections = resolve_record_selection(
            selection=request, check_names=[CheckName("review"), CheckName("coverage")], relation_filters=()
        ).unwrap()

        paths = frozenset({ProjectPathId("@/README.md")})
        assert selections == {
            "review": CheckFileSelection(paths=paths, policy=PairSelectionPolicy.target),
            "coverage": CheckFileSelection(paths=paths, policy=PairSelectionPolicy.source),
        }

    def test_directory_keeps_each_checks_policy_without_evaluating_configured_filesets(self) -> None:
        directory = ProjectPathId("@/src")
        request = RecordSelection(files=RecordDirectory(directory=directory), policy=None)

        _, selections = resolve_record_selection(
            selection=request, check_names=[CheckName("review"), CheckName("coverage")], relation_filters=()
        ).unwrap()

        assert selections == {
            "review": DirectorySelection(directory=directory, policy=PairSelectionPolicy.target),
            "coverage": DirectorySelection(directory=directory, policy=PairSelectionPolicy.source),
        }

    def test_applies_both_filters_before_resolving_paths_without_discovering_pairs(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        (project / "changes.py").write_text("print('README.md')")
        (project / "src").symlink_to(project / "tests")
        review = CheckName("review")

        checks, selections = resolve_record_selection(
            selection=RecordSelection(files=None, policy=None),
            check_names=[review, CheckName("coverage")],
            relation_filters=[RelationId("docs")],
        ).unwrap()

        assert list(checks) == [review]
        paths = frozenset({ProjectPathId("@/README.md")})
        assert selections == {review: CheckFileSelection(paths=paths, policy=PairSelectionPolicy.target)}
        assert collected_output.cells == []

    def test_uses_discovery_without_rendering_the_filesets_own_properties(self, project: PathInput) -> None:
        (project / "api.py").touch()
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"all": {"files": "@/{**package}/api.py", "properties": {"package": "{package}"}}},
                "relations": {"docs": {"reverse_id": "docs_for"}},
                "checks": {"review": {"relation": "docs", "files": "all", **STATUS_FIELDS}},
            }
        )
        validate_declarations(config).unwrap()

        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            _, selected = resolve_record_selection(
                selection=RecordSelection(files=None, policy=None), check_names=(), relation_filters=()
            ).unwrap()

        assert selected == {
            "review": CheckFileSelection(
                paths=frozenset({ProjectPathId("@/api.py")}), policy=PairSelectionPolicy.either
            )
        }

    def test_runs_only_requested_filesets_in_order_until_first_failure(self, project: PathInput) -> None:
        script = (
            "import sys\n"
            "with open('runs', 'a') as log:\n    print(sys.argv[1], file=log)\n"
            "sys.exit(int(sys.argv[2]))"
        )
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {
                    name: {"command": [sys.executable, "-c", script, name, code]}
                    for name, code in (("unused", "0"), ("later", "0"), ("failed", "7"), ("first", "0"))
                },
                "relations": {"docs": {"reverse_id": "docs_for"}},
                "checks": {
                    name: {"relation": "docs", "files": name, **STATUS_FIELDS} for name in ("first", "failed", "later")
                },
            }
        )
        validate_declarations(config).unwrap()
        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            result = resolve_record_selection(
                selection=RecordSelection(files=None, policy=None), check_names=(), relation_filters=()
            )

        assert result.unwrap_err() == [FilesetCommandFailed(scope=("fileset `failed`",), returncode=7, stderr="")]
        assert (project / "runs").read_text().splitlines() == ["first", "failed"]

    def test_direct_fileset_runs_once_for_participants_and_overrides_check_policies(self, project: PathInput) -> None:
        (project / "changes.py").write_text("from pathlib import Path\nPath('ran').touch(exist_ok=False)\nprint('a')")
        request = RecordSelection(files=FilesetName("changes"), policy=PairSelectionPolicy.both)
        checks, selections = resolve_record_selection(
            selection=request, check_names=(), relation_filters=[RelationId("docs_for")]
        ).unwrap()

        assert list(checks) == ["documentation", "review"]
        expected = CheckFileSelection(paths=frozenset({ProjectPathId("@/a")}), policy=PairSelectionPolicy.both)
        assert selections == {"documentation": expected, "review": expected}

    def test_skips_the_declared_fileset_when_no_checks_participate(self) -> None:
        request = RecordSelection(files=FilesetName("changes"), policy=PairSelectionPolicy.source)

        checks, selections = resolve_record_selection(
            selection=request, check_names=[CheckName("review")], relation_filters=[RelationId("tests")]
        ).unwrap()

        assert not checks
        assert selections == {}

    @pytest.mark.parametrize("name", ["unknown", "all"])
    def test_fileset_must_be_declared_even_without_participating_checks(self, name: str) -> None:
        request = RecordSelection(files=FilesetName(name), policy=PairSelectionPolicy.source)

        result = resolve_record_selection(
            selection=request, check_names=[CheckName("review")], relation_filters=[RelationId("tests")]
        )

        assert result.unwrap_err() == [UnknownFilesetArgument(fileset=FilesetName(name))]
        assert not runtime_config.get().cache_dir.exists()


class TestSummarizeRecords:
    def test_counts_only_visible_current_records_in_declaration_order_without_changing_them(self) -> None:
        _, review, obsolete, _ = queue(
            ("hidden", "@/a", "@/doc"),
            ("review", "@/a", "@/doc"),
            ("coverage", "@/a", "@/test"),
            ("documentation", "@/a", "@/doc"),
        )
        seed_completed_result(review.id, " old ", "details")
        seed_completed_result(obsolete.id, "passed", "retained")
        deactivate_records(obsolete.id)
        before = read_records()

        assert list(
            summarize_records(selection=unrestricted_selection(), filters=RecordFilters()).unwrap().items()
        ) == [
            ("documentation", {PENDING: 1}),
            ("review", {" old ": 1}),
            ("coverage", {}),
        ]
        filters = RecordFilters(statuses=frozenset({CheckStatus(" old ")}))
        assert summarize_records(selection=unrestricted_selection(), filters=filters).unwrap() == {
            "documentation": {},
            "review": {" old ": 1},
            "coverage": {},
        }
        assert read_records() == before

    def test_empty_fileset_retains_participants_without_opening_storage(self, project: PathInput) -> None:
        (project / "changes.py").write_text("")
        selection = resolve_record_selection(
            selection=RecordSelection(files=None, policy=None),
            check_names=[CheckName("coverage")],
            relation_filters=(),
        ).unwrap()

        assert summarize_records(selection=selection, filters=RecordFilters()).unwrap() == {"coverage": {}}
        assert not runtime_config.get().cache_dir.exists()

    def test_propagates_database_failure_without_returning_zero_counts(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        failure = CheckDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, "current_record_counts", return_value=Err([failure]))

        assert summarize_records(selection=unrestricted_selection(), filters=RecordFilters()).unwrap_err() == [failure]


class TestWithReports:
    def test_reads_only_completed_ids_and_preserves_empty_reports(self, mocker: MockerFixture) -> None:
        pending, empty, absent = queue(
            ("documentation", "@/a", "@/doc"),
            ("documentation", "@/b", "@/doc"),
            ("documentation", "@/c", "@/doc"),
        )
        seed_completed_result(empty.id, "passed", "")
        seed_completed_result(absent.id, "failed", None)
        details = storage.record_details(
            workspace.get().checks, filters=RecordFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()
        details.reverse()
        fetched = mocker.spy(storage, "record_reports")

        rows = _with_reports(details).unwrap()

        fetched.assert_called_once()
        assert set(fetched.call_args.args[0]) == {empty.id, absent.id}
        assert [(row.record_id, row.report) for row in rows] == [
            (absent.id, None),
            (empty.id, ""),
            (pending.id, None),
        ]

    @pytest.mark.parametrize("pending", [False, True])
    def test_skips_storage_without_completed_records(self, pending: bool, mocker: MockerFixture) -> None:
        if pending:
            queue(("documentation", "@/a", "@/doc"))
        details = storage.record_details(
            workspace.get().checks, filters=RecordFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()
        fetched = mocker.spy(storage, "record_reports")

        assert _with_reports(details).unwrap() == details
        fetched.assert_not_called()


class TestRestrictToFrontier:
    @pytest.mark.parametrize("single", [False, True])
    def test_skips_pair_reads_without_competing_records(self, single: bool, mocker: MockerFixture) -> None:
        if single:
            queue(("documentation", "@/a", "@/b"))
        checks = workspace.get().checks
        records = storage.record_details(
            checks, filters=RecordFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()
        fetched = mocker.spy(storage, "current_record_pairs")

        assert _restrict_to_frontier(records.copy(), checks).unwrap() == records
        fetched.assert_not_called()

    def test_preserves_input_order_of_ready_records(self) -> None:
        queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"), ("review", "@/d", "@/e"))
        checks = workspace.get().checks
        upstream, blocked, independent = storage.record_details(
            checks, filters=RecordFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()

        rows = _restrict_to_frontier([independent, blocked, upstream], checks).unwrap()

        assert rows == [independent, upstream]

    def test_propagates_pair_read_failure(self, project: PathInput, mocker: MockerFixture) -> None:
        queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        checks = workspace.get().checks
        records = storage.record_details(
            checks, filters=RecordFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()
        failure = CheckDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, "current_record_pairs", return_value=Err([failure]))

        assert _restrict_to_frontier(records, checks).unwrap_err() == [failure]


class TestQueryRecords:
    def test_skips_reports_when_neither_ordering_nor_output_requires_them(self, mocker: MockerFixture) -> None:
        (record,) = queue(("review", "@/a", "@/doc"))
        seed_completed_result(record.id, "failed", "details")
        fetched = mocker.spy(storage, "record_reports")

        rows = query_records(
            **ALL_CHECKS,
            filters=RecordFilters(),
            scope=RecordQueryScope.current,
            fields=(RecordField.record_id,),
            order_by=(RecordField.source,),
            limit=None,
        ).unwrap()

        assert [row.record_id for row in rows] == [record.id]
        fetched.assert_not_called()

    @pytest.mark.parametrize("fields", [None, (RecordField.report,)])
    def test_fetches_output_reports_only_for_rows_left_after_ordering_and_limit(
        self, fields: tuple[RecordField, ...] | None, mocker: MockerFixture
    ) -> None:
        first, selected = queue(("review", "@/z", "@/doc"), ("review", "@/a", "@/doc"))
        seed_completed_result(first.id, "passed", "excluded")
        seed_completed_result(selected.id, "failed", "selected")
        fetched = mocker.spy(storage, "record_reports")

        rows = query_records(
            **ALL_CHECKS,
            filters=RecordFilters(),
            scope=RecordQueryScope.current,
            fields=fields,
            order_by=(RecordField.source,),
            limit=RecordLimit(1),
        ).unwrap()

        assert [(row.record_id, row.report) for row in rows] == [(selected.id, "selected")]
        fetched.assert_called_once()
        assert set(fetched.call_args.args[0]) == {selected.id}

    @pytest.mark.parametrize("fields", [(RecordField.record_id,), (RecordField.record_id, RecordField.report)])
    def test_reads_reports_for_ordering_once_after_frontier_selection_and_before_limit(
        self, fields: tuple[RecordField, ...], mocker: MockerFixture
    ) -> None:
        first, blocked, selected = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/b", "@/c"),
            ("documentation", "@/d", "@/e"),
        )
        seed_completed_result(first.id, "failed", "z")
        seed_completed_result(blocked.id, "failed", "")
        seed_completed_result(selected.id, "failed", "a")
        fetched = mocker.spy(storage, "record_reports")

        rows = query_records(
            **ALL_CHECKS,
            filters=RecordFilters(),
            scope=RecordQueryScope.frontier,
            fields=fields,
            order_by=(RecordField.status, RecordField.report),
            limit=RecordLimit(1),
        ).unwrap()

        assert [row.record_id for row in rows] == [selected.id]
        if RecordField.report in fields:
            assert rows[0].report == "a"
        fetched.assert_called_once()
        assert set(fetched.call_args.args[0]) == {first.id, selected.id}

    @pytest.mark.parametrize("order_by", [None, (RecordField.report,)])
    def test_report_read_failure_returns_no_partial_results(
        self, order_by: tuple[RecordField, ...] | None, project: PathInput, mocker: MockerFixture
    ) -> None:
        completed, _ = queue(("review", "@/a", "@/doc"), ("review", "@/b", "@/doc"))
        seed_completed_result(completed.id, "failed", "details")
        before = read_records()
        error = CheckDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, "record_reports", return_value=Err([error]))

        assert query_records(
            **ALL_CHECKS,
            filters=RecordFilters(),
            scope=RecordQueryScope.current,
            fields=None,
            order_by=order_by,
            limit=None,
        ).unwrap_err() == [error]
        assert read_records() == before

    def test_orders_numeric_ids_across_statuses(self) -> None:
        records = queue(*[("documentation", f"@/{index}", "@/doc") for index in range(10)])
        seed_completed_result(records[-1].id, "passed", None)

        rows = query_records(
            **ALL_CHECKS,
            filters=RecordFilters(),
            scope=RecordQueryScope.current,
            fields=None,
            order_by=(RecordField.record_id,),
            limit=None,
        ).unwrap()

        assert [row.record_id for row in rows] == [record.id for record in records]

    def test_orders_raw_reports_then_paths_with_processing_order_for_ties(self) -> None:
        removed, failed, passed, empty, upper, lower = queue(
            ("review", "@/A", "@/removed"),
            ("review", "@/a", "@/failed"),
            ("review", "@/a", "@/passed"),
            ("review", "@/z", "@/empty"),
            ("review", "@/z", "@/upper"),
            ("review", "@/a", "@/lower"),
        )
        seed_completed_result(removed.id, "old", None)
        seed_completed_result(failed.id, "failed", None)
        seed_completed_result(passed.id, "passed", None)
        seed_completed_result(empty.id, "passed", "")
        seed_completed_result(upper.id, "failed", "Z\nreport")
        seed_completed_result(lower.id, "passed", "a")
        before = read_records()

        rows = query_records(
            **ALL_CHECKS,
            filters=RecordFilters(),
            scope=RecordQueryScope.current,
            fields=None,
            order_by=(RecordField.report, RecordField.source),
            limit=None,
        ).unwrap()

        assert [row.record_id for row in rows] == [empty.id, upper.id, lower.id, removed.id, passed.id, failed.id]
        assert read_records() == before

    @pytest.mark.parametrize(
        ("field", "expected"),
        [
            (RecordField.relation, ["review", "documentation", "coverage"]),
            (RecordField.relation_description, ["coverage", "review", "documentation"]),
            (RecordField.check_description, ["documentation", "review", "coverage"]),
        ],
    )
    def test_orders_by_active_context_for_both_relation_directions(
        self, field: RecordField, expected: list[str]
    ) -> None:
        queue(("review", "@/a", "@/doc"), ("coverage", "@/a", "@/test"), ("documentation", "@/a", "@/doc"))
        active = workspace.get()
        checks = dict(active.checks)
        docs = CheckName("documentation")
        checks[docs] = checks[docs].replace(description=CheckDescription("Check the docs."))

        with workspace.scope(active.replace(checks=checks)):
            rows = query_records(
                **ALL_CHECKS,
                filters=RecordFilters(),
                scope=RecordQueryScope.current,
                fields=None,
                order_by=(field,),
                limit=None,
            ).unwrap()

        assert [row.check for row in rows] == expected

    def test_limits_only_after_ordering_ready_pending_records(self) -> None:
        _, _, selected = queue(
            ("documentation", "@/z", "@/a"),
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/x", "@/y"),
        )

        rows = query_records(
            **ALL_CHECKS,
            filters=RecordFilters(statuses=frozenset({PENDING})),
            scope=RecordQueryScope.frontier,
            fields=None,
            order_by=(RecordField.source,),
            limit=RecordLimit(1),
        ).unwrap()

        assert [row.record_id for row in rows] == [selected.id]

    def test_obsolete_pending_matches_use_last_update_then_id_before_the_limit(self) -> None:
        reset, first, second = queue(
            ("review", "@/a", "@/doc"), ("review", "@/b", "@/doc"), ("review", "@/c", "@/doc")
        )
        seed_completed_result(reset.id, "failed", "details")
        storage.update_results({RecordId(reset.id): (PENDING, None)}).unwrap()
        deactivate_records(reset.id, second.id)
        deactivate_records(first.id)

        rows = query_records(
            **ALL_CHECKS,
            filters=RecordFilters(statuses=frozenset({PENDING})),
            scope=RecordQueryScope.obsolete,
            fields=None,
            order_by=None,
            limit=RecordLimit(2),
        ).unwrap()

        assert [row.record_id for row in rows] == [first.id, second.id]

    @pytest.mark.parametrize("order_by", [None, (RecordField.status,)])
    def test_orders_only_visible_obsolete_results_before_limiting(
        self, order_by: tuple[RecordField, ...] | None
    ) -> None:
        hidden, removed, failed, passed, _ = queue(
            ("hidden", "@/a", "@/doc"),
            ("documentation", "@/a", "@/doc"),
            ("review", "@/a", "@/doc"),
            ("coverage", "@/a", "@/test"),
            ("coverage", "@/b", "@/test"),
        )
        obsolete = [hidden, removed, failed, passed]
        for row, status in zip(obsolete, ["passed", " old ", "failed", "passed"], strict=True):
            seed_completed_result(row.id, status, row.check)
        deactivate_records(*(row.id for row in obsolete))
        before = read_records()

        rows = query_records(
            **ALL_CHECKS,
            filters=RecordFilters(),
            scope=RecordQueryScope.obsolete,
            fields=None,
            order_by=order_by,
            limit=None,
        ).unwrap()

        expected = [passed, failed, removed] if order_by is None else [removed, failed, passed]
        assert [row.record_id for row in rows] == [record.id for record in expected]
        assert {row.record_id: (row.status, row.report) for row in rows} == {
            passed.id: ("passed", "coverage"),
            failed.id: ("failed", "review"),
            removed.id: (" old ", "documentation"),
        }
        limited = query_records(
            **ALL_CHECKS,
            filters=RecordFilters(),
            scope=RecordQueryScope.obsolete,
            fields=None,
            order_by=order_by,
            limit=RecordLimit(1),
        ).unwrap()
        assert limited == rows[:1]
        assert read_records() == before

    def test_fetches_fileset_matches_before_ranking_across_checks_and_limiting(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        _, docs, review, coverage = queue(
            ("coverage", "@/src/b.py", "@/tests/b.py"),
            ("documentation", "@/src/b.py", "@/README.md"),
            ("review", "@/src/a.py", "@/README.md"),
            ("coverage", "@/src/a.py", "@/tests/a.py"),
        )
        seed_completed_result(coverage.id, "passed", "details")
        (project / "changes.py").write_text('print("src/a.py")\nprint("README.md")')
        fetched = mocker.spy(storage, "record_details")

        rows = query_records(
            selection=RecordSelection(files=FilesetName("changes"), policy=None),
            check_names=(),
            relation_filters=(),
            filters=RecordFilters(),
            scope=RecordQueryScope.current,
            fields=None,
            order_by=None,
            limit=RecordLimit(2),
        ).unwrap()

        assert sorted(row.record_id for row in fetched.spy_return.unwrap()) == sorted(
            [docs.id, review.id, coverage.id]
        )
        assert [row.record_id for row in rows] == [coverage.id, docs.id]

    def test_selects_configured_checks_without_running_filesets_or_discovering_pairs(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        (project / "src").symlink_to(project / "tests")
        before = queue(
            ("hidden", "@/src/a.py", "@/README.md"),
            ("coverage", "@/src/a.py", "@/tests/a.py"),
            ("review", "@/src/a.py", "@/README.md"),
            ("documentation", "@/src/a.py", "@/README.md"),
        )

        assert [
            row.record_id
            for row in query_records(
                **ALL_CHECKS, filters=RecordFilters(), scope=RecordQueryScope.current, **FULL_OUTPUT
            ).unwrap()
        ] == [row.id for row in before[1:]]
        selected = query_records(
            selection=None,
            check_names=[CheckName("coverage"), CheckName("review")],
            relation_filters=[RelationId("docs")],
            filters=RecordFilters(),
            scope=RecordQueryScope.current,
            **FULL_OUTPUT,
        ).unwrap()
        assert [row.record_id for row in selected] == [before[2].id]
        assert (
            query_records(
                **ALL_CHECKS,
                filters=RecordFilters(record_ids=frozenset({RecordId(before[0].id)})),
                scope=RecordQueryScope.current,
                **FULL_OUTPUT,
            ).unwrap()
            == []
        )
        assert read_records() == before
        assert not collected_output.cells

    @pytest.mark.parametrize("explicit", [True, False], ids=["status-filter", "only-pending-match"])
    @pytest.mark.parametrize("order_by", [None, (RecordField.target,)])
    def test_pending_matches_keep_fifo_across_status_positions_before_limit(
        self, status_order: None, explicit: bool, order_by: tuple[RecordField, ...] | None
    ) -> None:
        pending = queue(("review", "@/a", "@/doc"), ("audit", "@/a", "@/doc"), ("review", "@/b", "@/doc"))
        seed_completed_result(pending[2].id, "passed", None)
        filters = (
            RecordFilters(statuses=frozenset({PENDING}))
            if explicit
            else RecordFilters(sources=frozenset({ProjectPathId("@/a")}))
        )

        rows = query_records(
            **ALL_CHECKS,
            filters=filters,
            scope=RecordQueryScope.current,
            fields=None,
            order_by=order_by,
            limit=RecordLimit(1),
        ).unwrap()

        assert [row.record_id for row in rows] == [pending[0].id]

    @pytest.mark.parametrize("bridge", ["current", "obsolete", "hidden", "absent"])
    def test_pending_frontier_follows_only_visible_current_bridges(self, bridge: str) -> None:
        downstream, upstream = queue(("documentation", "@/c", "@/d"), ("documentation", "@/a", "@/b"))
        if bridge != "absent":
            check = "hidden" if bridge == "hidden" else "documentation"
            *_, middle = queue((check, "@/b", "@/c"))
            seed_completed_result(middle.id, "passed", "details")
            if bridge == "obsolete":
                deactivate_records(middle.id)
        before = read_records()
        filters = RecordFilters(statuses=frozenset({PENDING}))

        rows = query_records(**ALL_CHECKS, filters=filters, scope=RecordQueryScope.frontier, **FULL_OUTPUT).unwrap()
        limited = query_records(
            **ALL_CHECKS,
            filters=filters,
            scope=RecordQueryScope.frontier,
            fields=None,
            order_by=None,
            limit=RecordLimit(1),
        ).unwrap()

        expected = [upstream.id] if bridge == "current" else [downstream.id, upstream.id]
        assert [row.record_id for row in rows] == expected
        assert limited == rows[:1]
        assert read_records() == before

    def test_frontier_preserves_paths_through_pairs_excluded_by_fileset(self, project: PathInput) -> None:
        _, selected, _, _ = queue(
            ("coverage", "@/x", "@/a"),
            ("coverage", "@/a", "@/b"),
            ("coverage", "@/b", "@/c"),
            ("coverage", "@/c", "@/d"),
        )
        (project / "changes.py").write_text("print('a')\nprint('c')")

        rows = query_records(
            selection=RecordSelection(files=FilesetName("changes"), policy=None),
            check_names=[CheckName("coverage")],
            relation_filters=(),
            filters=RecordFilters(),
            scope=RecordQueryScope.frontier,
            **FULL_OUTPUT,
        ).unwrap()

        assert [row.record_id for row in rows] == [selected.id]

    def test_frontier_preserves_paths_through_checks_excluded_by_name(self) -> None:
        docs, review, coverage = map(CheckName, ("documentation", "review", "coverage"))
        active = workspace.get()
        checks = dict(active.checks)
        checks[review] = checks[review].replace(prerequisites=(docs,))
        checks[coverage] = checks[coverage].replace(prerequisites=(review,))
        first, _, _ = queue((docs, "@/a", "@/b"), (review, "@/b", "@/c"), (coverage, "@/c", "@/d"))

        with workspace.scope(active.replace(checks=checks)):
            rows = query_records(
                selection=None,
                check_names=[docs, coverage],
                relation_filters=(),
                filters=RecordFilters(),
                scope=RecordQueryScope.frontier,
                **FULL_OUTPUT,
            ).unwrap()

        assert [row.record_id for row in rows] == [first.id]

    def test_pending_only_frontier_keeps_fifo_when_a_blocked_record_has_a_result(self, status_order: None) -> None:
        oldest, newer, blocked = queue(("review", "@/a", "@/b"), ("audit", "@/x", "@/y"), ("review", "@/z", "@/a"))
        seed_completed_result(blocked.id, "passed", None)

        rows = query_records(
            **ALL_CHECKS, filters=RecordFilters(), scope=RecordQueryScope.frontier, **FULL_OUTPUT
        ).unwrap()

        assert [row.record_id for row in rows] == [oldest.id, newer.id]

    def test_frontier_read_failure_returns_no_partial_results(self, project: PathInput, mocker: MockerFixture) -> None:
        before = queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        failure = CheckDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, "current_record_pairs", return_value=Err([failure]))

        assert query_records(
            **ALL_CHECKS, filters=RecordFilters(), scope=RecordQueryScope.frontier, **FULL_OUTPUT
        ).unwrap_err() == [failure]
        assert read_records() == before

    def test_empty_check_selection_leaves_cache_untouched(self) -> None:
        assert (
            query_records(
                selection=None,
                check_names=[CheckName("coverage")],
                relation_filters=[RelationId("docs")],
                filters=RecordFilters(),
                scope=RecordQueryScope.current,
                **FULL_OUTPUT,
            ).unwrap()
            == []
        )
        assert not runtime_config.get().cache_dir.exists()

    def test_invalid_checks_and_relation_fail_before_storage(self) -> None:
        unknown = CheckName("unknown")
        relation = RelationId("invalid")
        errors = query_records(
            selection=None,
            check_names=[unknown],
            relation_filters=[relation],
            filters=RecordFilters(),
            scope=RecordQueryScope.current,
            **FULL_OUTPUT,
        ).unwrap_err()

        assert errors == [UnknownCheck(check=unknown), UnknownRelationFilter(relation=relation)]
        assert not runtime_config.get().cache_dir.exists()

    def test_rejects_an_undeclared_fileset_even_for_a_check_excluded_by_relation(self) -> None:
        missing = FilesetName("missing")
        result = query_records(
            selection=RecordSelection(files=missing, policy=None),
            check_names=[CheckName("review")],
            relation_filters=[RelationId("tests")],
            filters=RecordFilters(),
            scope=RecordQueryScope.current,
            **FULL_OUTPUT,
        )

        assert result.unwrap_err() == [UnknownFilesetArgument(fileset=missing)]
        assert not runtime_config.get().cache_dir.exists()

    def test_fileset_failure_precedes_opening_storage(self, project: PathInput) -> None:
        (project / "changes.py").write_text("raise SystemExit(7)")
        result = query_records(
            selection=RecordSelection(files=FilesetName("changes"), policy=None),
            check_names=(),
            relation_filters=(),
            filters=RecordFilters(),
            scope=RecordQueryScope.current,
            **FULL_OUTPUT,
        )

        assert result.unwrap_err() == [FilesetCommandFailed(scope=("fileset `changes`",), returncode=7, stderr="")]
        assert not runtime_config.get().cache_dir.exists()

    def test_propagates_database_failure(self, project: PathInput, mocker: MockerFixture) -> None:
        failure = CheckDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, "record_details", return_value=Err([failure]))

        assert query_records(
            **ALL_CHECKS, filters=RecordFilters(), scope=RecordQueryScope.current, **FULL_OUTPUT
        ).unwrap_err() == [failure]


class TestProcessingFrontier:
    @pytest.fixture(autouse=True)
    def processor_marker(self, workspace_scope: None, project: PathInput) -> Iterator[Path]:
        marker = project / "processor-ran"
        active = workspace.get()
        checks = dict(active.checks)
        checks[CheckName("documentation")] = CheckDefinition.model_validate(
            {
                "relation": "docs",
                "statuses": {
                    "failed": "Needs review.",
                    "pending": "No result.",
                    "decision": "Needs a decision.",
                    "passed": "OK.",
                },
                "processors": {
                    "review": {
                        "kind": "command",
                        "input": ["pending", "failed"],
                        "output": ["passed", "decision"],
                        "command": [sys.executable, "-c", f"from pathlib import Path\nPath({str(marker)!r}).touch()"],
                    },
                    "decide": {
                        "kind": "action_request",
                        "input": ["decision"],
                        "output": ["passed", "pending"],
                        "text": "Assess {report}",
                    },
                },
            }
        )
        with workspace.scope(active.replace(checks=checks)):
            yield marker

    def test_action_request_blocks_successors_but_keeps_independent_work_on_the_frontier(
        self, processor_marker: Path, mocker: MockerFixture
    ) -> None:
        request, _, blocked, pending, review, done = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/b", "@/c"),
            ("documentation", "@/b", "@/d"),
            ("documentation", "@/e", "@/f"),
            ("documentation", "@/g", "@/h"),
            ("review", "@/g", "@/h"),
        )
        seed_completed_result(request.id, "decision", "")
        seed_completed_result(blocked.id, "decision", "Wait.")
        seed_completed_result(review.id, "failed", " Review.\nDetails. ")
        seed_completed_result(done.id, "failed", "No processor for this check.")
        before = read_records()
        fetched = mocker.spy(storage, "record_reports")

        rows = processing_frontier(selection=unrestricted_selection()).unwrap()

        assert [(row.record_id, row.status, row.report, processor.kind) for row, processor in rows] == [
            (review.id, "failed", " Review.\nDetails. ", "command"),
            (pending.id, "pending", None, "command"),
            (request.id, "decision", "", "action_request"),
        ]
        fetched.assert_called_once()
        assert set(fetched.call_args.args[0]) == {review.id, request.id}
        assert not processor_marker.exists()
        assert read_records() == before

    def test_removed_status_blocks_processing_even_off_the_frontier_but_remains_queryable(self) -> None:
        first, removed = queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        seed_completed_result(removed.id, " Old ", "Retained.")
        before = read_records()

        errors = processing_frontier(selection=unrestricted_selection()).unwrap_err()

        assert errors == [StatusNotAllowed(check=CheckName("documentation"), status=CheckStatus(" Old "))]
        rows = query_records(
            **ALL_CHECKS, filters=RecordFilters(), scope=RecordQueryScope.current, **FULL_OUTPUT
        ).unwrap()
        assert [(row.record_id, row.status, row.report) for row in rows] == [
            (first.id, "pending", None),
            (removed.id, " Old ", "Retained."),
        ]
        assert read_records() == before

    def test_removed_status_outside_the_selection_does_not_prevent_processing(self) -> None:
        first, removed = queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        seed_completed_result(removed.id, "old", "Historical.")
        selection = resolve_record_selection(
            selection=RecordSelection(files=frozenset({ProjectPathId("@/a")}), policy=PairSelectionPolicy.source),
            check_names=(),
            relation_filters=(),
        ).unwrap()

        rows = processing_frontier(selection=selection).unwrap()

        assert [row.record_id for row, _ in rows] == [first.id]

    def test_predecessor_without_a_processor_blocks_an_unfiltered_query_but_allows_processing(self) -> None:
        first, next_record = queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        seed_completed_result(first.id, "passed", "Done.")

        ordinary = query_records(
            **ALL_CHECKS, filters=RecordFilters(), scope=RecordQueryScope.frontier, **FULL_OUTPUT
        ).unwrap()
        assert [row.record_id for row in ordinary] == [first.id]
        ((ready, processor),) = processing_frontier(selection=unrestricted_selection()).unwrap()
        assert (ready.record_id, processor.kind) == (next_record.id, "command")

    def test_pending_only_frontier_keeps_queue_order_after_removing_a_blocked_result(self) -> None:
        oldest, newer, blocked = queue(
            ("review", "@/a", "@/b"), ("documentation", "@/x", "@/y"), ("documentation", "@/y", "@/z")
        )
        seed_completed_result(blocked.id, "failed", "Blocked.")

        rows = processing_frontier(selection=unrestricted_selection()).unwrap()

        assert [(row.record_id, processor.kind) for row, processor in rows] == [
            (oldest.id, "action_request"),
            (newer.id, "command"),
        ]

    def test_direct_selection_retains_precedence_through_completed_and_excluded_records(self) -> None:
        _, selected, final, _, _ = queue(
            ("documentation", "@/x", "@/a"),
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/b", "@/c"),
            ("documentation", "@/c", "@/d"),
            ("documentation", "@/d", "@/e"),
        )
        seed_completed_result(final.id, "passed", None)
        selection = RecordSelection(
            files=frozenset({ProjectPathId("@/a"), ProjectPathId("@/b"), ProjectPathId("@/d")}),
            policy=PairSelectionPolicy.source,
        )

        rows = processing_frontier(
            selection=resolve_record_selection(selection=selection, check_names=(), relation_filters=()).unwrap(),
        ).unwrap()

        assert [row.record_id for row, _ in rows] == [selected.id]

    def test_applies_configured_selection_and_filters_to_stored_endpoints_after_a_file_change(
        self, project: PathInput
    ) -> None:
        _, _, selected, _ = queue(
            ("coverage", "@/a", "@/test"),
            ("documentation", "@/a", "@/doc"),
            ("review", "@/a", "@/doc"),
            ("review", "@/a", "@/other"),
        )
        (project / "doc").touch()
        (project / "changes.py").write_text("print('a')\nprint('doc')")
        selection = resolve_record_selection(
            selection=RecordSelection(files=None, policy=None),
            check_names=[CheckName("coverage"), CheckName("review")],
            relation_filters=[RelationId("docs")],
        ).unwrap()

        rows = processing_frontier(selection=selection).unwrap()

        ((record, processor),) = rows
        assert record.record_id == selected.id
        assert isinstance(processor, ActionRequestConfig)
        assert (record.source, record.target, record.target_state) == ("@/a", "@/doc", FileState.missing)

    def test_ignores_hidden_obsolete_and_foreign_work_when_no_selected_status_has_a_processor(self) -> None:
        final, obsolete, _ = queue(
            ("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"), ("hidden", "@/a", "@/b")
        )
        seed_completed_result(final.id, "passed", "Done.")
        deactivate_records(obsolete.id)
        with storage.record_context.scope(CheckContext("other")):
            queue(("documentation", "@/b", "@/c"))
        before = read_records()

        assert processing_frontier(selection=unrestricted_selection()).unwrap() == []
        assert read_records() == before

    def test_empty_selection_leaves_the_cache_untouched(self) -> None:
        selection = RecordSelection(files=frozenset(), policy=PairSelectionPolicy.either)

        assert (
            processing_frontier(
                selection=resolve_record_selection(selection=selection, check_names=(), relation_filters=()).unwrap(),
            ).unwrap()
            == []
        )
        assert not runtime_config.get().cache_dir.exists()

    @pytest.mark.parametrize("operation", ["record_details", "current_record_pairs", "record_reports"])
    def test_read_failure_returns_no_partial_results(
        self, project: PathInput, mocker: MockerFixture, operation: str
    ) -> None:
        first, _ = queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        seed_completed_result(first.id, "failed", "Retained.")
        before = read_records()
        failure = CheckDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, operation, return_value=Err([failure]))

        assert processing_frontier(selection=unrestricted_selection()).unwrap_err() == [failure]
        assert read_records() == before


class TestDeleteRecords:
    @pytest.mark.parametrize("obsolete", [False, True])
    def test_ignores_hidden_missing_and_wrong_scope_ids_without_changing_survivors(self, obsolete: bool) -> None:
        current, previous, hidden, hidden_previous, _ = queue(
            ("review", "@/a", "@/doc"),
            ("review", "@/b", "@/doc"),
            ("hidden", "@/a", "@/doc"),
            ("hidden", "@/b", "@/doc"),
            ("documentation", "@/b", "@/doc"),
        )
        for record in (previous, hidden_previous):
            seed_completed_result(record.id, "retired", "retained")
        inactive = [RecordId(previous.id), RecordId(hidden_previous.id)]
        deactivate_records(*inactive)
        before = read_records()
        ids = frozenset([RecordId(current.id), RecordId(hidden.id), RecordId(10**30), *inactive])
        filters = RecordFilters(record_ids=ids)
        selected = previous if obsolete else current

        for expected in [1, 0]:
            assert delete_records(**ALL_CHECKS, filters=filters, obsolete=obsolete).unwrap() == expected
            assert read_records() == [row for row in before if row.id != selected.id]

    def test_intersects_checks_and_each_check_policy_with_stored_filters(self, project: PathInput) -> None:
        _, selected, _, _ = queue(
            ("review", "@/a", "@/doc"),
            ("documentation", "@/a", "@/doc"),
            ("documentation", "@/b", "@/doc"),
            ("coverage", "@/a", "@/test"),
        )
        before = read_records()
        (project / "changes.py").write_text("print('a')")
        filters = RecordFilters(sources=frozenset({ProjectPathId("@/a")}))

        count = delete_records(
            selection=RecordSelection(files=FilesetName("changes"), policy=None),
            check_names=(),
            relation_filters=[RelationId("docs_for")],
            filters=filters,
            obsolete=False,
        ).unwrap()

        assert count == 1
        assert read_records() == [row for row in before if row.id != selected.id]

    def test_empty_selection_matches_nothing_without_opening_storage(self, project: PathInput) -> None:
        (project / "changes.py").touch()
        assert (
            delete_records(
                selection=RecordSelection(files=FilesetName("changes"), policy=None),
                check_names=(),
                relation_filters=(),
                filters=RecordFilters(),
                obsolete=False,
            ).unwrap()
            == 0
        )

        assert not runtime_config.get().cache_dir.exists()

    def test_fileset_failure_leaves_every_check_intact(self, project: PathInput) -> None:
        before = queue(("documentation", "@/a", "@/doc"), ("review", "@/a", "@/doc"))
        (project / "changes.py").write_text("raise SystemExit(7)")

        result = delete_records(
            selection=RecordSelection(files=FilesetName("changes"), policy=None),
            check_names=(),
            relation_filters=(),
            filters=RecordFilters(),
            obsolete=False,
        )

        assert result.is_err(FilesetCommandFailed)
        assert read_records() == before

    def test_failed_write_returns_no_count(self, project: PathInput, mocker: MockerFixture) -> None:
        before = queue(("documentation", "@/a", "@/doc"))
        failure = CheckDatabaseError(path=project / "db.sqlite3", reason="write failed")
        mocker.patch.object(storage, "delete_records", return_value=Err([failure]))

        assert delete_records(**ALL_CHECKS, filters=RecordFilters(), obsolete=False).unwrap_err() == [failure]
        assert read_records() == before


class TestDeleteUnconfiguredRecords:
    def test_preserves_configured_checks_even_when_their_stored_status_was_removed(self) -> None:
        hidden, configured, _ = queue(
            ("hidden", "@/a", "@/doc"), ("review", "@/a", "@/doc"), ("coverage", "@/b", "@/test")
        )
        seed_completed_result(configured.id, "retired", "details")
        before = read_records()

        assert delete_unconfigured_records().unwrap() == 1
        assert read_records() == [row for row in before if row.id != hidden.id]

    def test_no_configured_checks_removes_every_record(self) -> None:
        queue(("review", "@/a", "@/doc"), ("coverage", "@/b", "@/test"))

        with workspace.scope(construct_workspace(Config(version=3))):
            assert delete_unconfigured_records().unwrap() == 2
        assert read_records() == []


class TestListContexts:
    def test_orders_nonempty_contexts_by_exact_text(self) -> None:
        queue(("review", "@/a", "@/doc"))
        with storage.record_context.scope(CheckContext("Test")):
            queue(("hidden", "@/a", "@/doc"), ("review", "@/a", "@/doc"))
        with storage.record_context.scope(CheckContext(" test ")):
            queue(("review", "@/a", "@/doc"))

        assert list_contexts().unwrap() == [(" test ", 1), ("Test", 2), ("test", 1)]


class TestDeleteContext:
    def test_deletes_current_and_obsolete_records_even_for_hidden_checks(self) -> None:
        completed, pending, _, _ = queue(
            ("hidden", "@/a", "@/doc"),
            ("review", "@/a", "@/doc"),
            ("hidden", "@/b", "@/doc"),
            ("review", "@/b", "@/doc"),
        )
        seed_completed_result(completed.id, "failed", "details")
        deactivate_records(completed.id, pending.id)
        with storage.record_context.scope(CheckContext("Test")):
            *_, survivor = queue(("hidden", "@/a", "@/doc"))
            seed_completed_result(survivor.id, "passed", "retained")
        survivors = [row for row in read_records() if row.id == survivor.id]

        for expected in [4, 0]:
            assert delete_context().unwrap() == expected
            assert read_records() == survivors
            assert list_contexts().unwrap() == [("Test", 1)]


class TestSelectRecords:
    @pytest.mark.parametrize(
        "selection",
        [
            RecordSelection(
                files=RecordDirectory(directory=ProjectPathId("@/src")), policy=PairSelectionPolicy.source
            ),
            RecordSelection(files=frozenset({ProjectPathId("@/src/a.py")}), policy=PairSelectionPolicy.source),
        ],
    )
    def test_direct_selection_does_not_limit_pending_reads_before_filtering(self, selection: RecordSelection) -> None:
        before = queue(
            ("review", "@/other/a.py", "@/README.md"),
            ("review", "@/src/a.py", "@/README.md"),
            ("coverage", "@/src/a.py", "@/tests/a.py"),
        )

        rows = _select_records(
            selection=resolve_record_selection(selection=selection, check_names=(), relation_filters=()).unwrap(),
            filters=RecordFilters(statuses=frozenset({PENDING})),
            storage_limit=RecordLimit(1),
            obsolete=False,
        ).unwrap()

        assert [row.record_id for row in rows] == [record.id for record in before[1:]]
        assert read_records() == before

    def test_pending_filter_cannot_match_an_obsolete_result(self) -> None:
        _, obsolete = queue(("review", "@/a", "@/doc"), ("review", "@/b", "@/doc"))
        seed_completed_result(obsolete.id, "passed", None)
        deactivate_records(obsolete.id)
        before = read_records()

        rows = _select_records(
            selection=unrestricted_selection(),
            filters=RecordFilters(statuses=frozenset({PENDING})),
            storage_limit=RecordLimit(1),
            obsolete=True,
        ).unwrap()

        assert rows == []
        assert read_records() == before

    @pytest.mark.parametrize(
        ("policy", "paths", "expected"),
        [
            (None, [], ["documentation"]),
            (None, ["src/a.py"], ["coverage", "documentation"]),
            (None, ["README.md"], ["review", "documentation"]),
            (PairSelectionPolicy.both, ["src/a.py"], ["documentation"]),
            (PairSelectionPolicy.both, ["src/a.py", "tests/a.py"], ["coverage", "documentation"]),
        ],
    )
    def test_filters_stored_endpoints_with_configured_or_overridden_policy(
        self, project: PathInput, policy: PairSelectionPolicy | None, paths: list[str], expected: list[str]
    ) -> None:
        before = queue(
            ("review", "@/src/a.py", "@/README.md"),
            ("coverage", "@/src/a.py", "@/tests/a.py"),
            ("documentation", "@/src/a.py", "@/README.md"),
        )
        (project / "changes.py").write_text("\n".join(f"print({path!r})" for path in paths))

        result = _select_records(
            selection=resolve_record_selection(
                selection=RecordSelection(files=None, policy=policy), check_names=(), relation_filters=()
            ).unwrap(),
            filters=RecordFilters(statuses=frozenset({PENDING})),
            storage_limit=RecordLimit(1),
            obsolete=False,
        ).unwrap()

        assert [row.check for row in result] == expected
        assert read_records() == before

    @pytest.mark.parametrize("request_selection", [None, RecordSelection(files=None, policy=None)])
    @pytest.mark.parametrize("pending_only", [True, False])
    def test_limits_unrestricted_reads_only_for_a_pending_filter(
        self, request_selection: RecordSelection | None, pending_only: bool
    ) -> None:
        first, second = queue(("documentation", "@/a", "@/doc"), ("documentation", "@/b", "@/doc"))
        filters = RecordFilters(statuses=frozenset({PENDING})) if pending_only else RecordFilters()

        selection = resolve_record_selection(
            selection=request_selection,
            check_names=[CheckName("documentation")],
            relation_filters=[RelationId("docs")],
        ).unwrap()
        rows = _select_records(
            selection=selection, filters=filters, storage_limit=RecordLimit(1), obsolete=False
        ).unwrap()

        assert [row.record_id for row in rows] == ([first.id] if pending_only else [first.id, second.id])


@pytest.mark.usefixtures("status_order")
class TestOrderRecords:
    def test_pending_records_keep_queue_order_across_checks(self) -> None:
        pending = queue(("review", "@/a", "@/doc"), ("audit", "@/a", "@/doc"))
        checks = workspace.get().checks
        rows = storage.record_details(
            checks, filters=RecordFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()

        _order_records(rows, checks)

        assert [row.record_id for row in rows] == [item.id for item in pending]

    def test_orders_by_configured_status_position_then_time_and_id(self) -> None:
        assessments = [
            ("review", "passed"),
            ("audit", "old_z"),
            ("audit", "pending"),
            ("review", "pending"),
            ("review", "failed"),
            ("audit", "passed"),
            ("review", "old_a"),
            ("audit", "waived"),
        ]
        pending = queue(*[(name, f"@/{index}", "@/doc") for index, (name, _) in enumerate(assessments)])
        for row, (_, status) in zip(pending, assessments, strict=True):
            if status != PENDING:
                seed_completed_result(row.id, status, None)
        before = read_records()
        checks = workspace.get().checks
        rows = storage.record_details(
            checks, filters=RecordFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()

        _order_records(rows, checks)

        assert [(row.check, row.status) for row in rows] == [
            ("audit", "pending"),
            ("review", "passed"),
            ("review", "failed"),
            ("review", "pending"),
            ("audit", "passed"),
            ("audit", "waived"),
            ("audit", "old_z"),
            ("review", "old_a"),
        ]
        assert (
            query_records(
                **ALL_CHECKS, filters=RecordFilters(), scope=RecordQueryScope.current, **FULL_OUTPUT
            ).unwrap()
            == rows
        )
        assert (
            query_records(
                **ALL_CHECKS,
                filters=RecordFilters(),
                scope=RecordQueryScope.current,
                fields=None,
                order_by=None,
                limit=RecordLimit(2),
            ).unwrap()
            == rows[:2]
        )
        assert read_records() == before
