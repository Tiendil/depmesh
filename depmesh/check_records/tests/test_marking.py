import pytest
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Err
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectPathId
from pytest_mock import MockerFixture

from depmesh import storage
from depmesh.check_records.errors import RecordNotCurrent, StatusNotAllowed
from depmesh.check_records.marking import mark_records
from depmesh.check_records.tests.helpers import queue
from depmesh.checks import FileSelectorCache, file_selector_cache
from depmesh.checks.entities import (
    PENDING,
    CheckFileSelection,
    CheckName,
    CheckReport,
    CheckStatus,
    ModeName,
    PairSelectionPolicy,
    RecordFilters,
    RecordId,
)
from depmesh.checks.errors import FileSelectorFailed, MissingCheckMode
from depmesh.domain.entities import RelationId
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.tests.helpers import database_path, read_records, seed_completed_result, storage_scope
from depmesh.workspace import workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "runtime_settings", "storage_scope", "workspace_scope"]

REVIEW = ("review", "@/src/a.py", "@/README.md")
DOCUMENTATION = ("documentation", "@/src/a.py", "@/README.md")
COVERAGE = ("coverage", "@/src/a.py", "@/tests/a.py")
HIDDEN = ("hidden", "@/src/a.py", "@/README.md")


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestMarkRecords:
    @pytest.mark.parametrize(
        "selection",
        [
            ModeName("feature"),
            CheckFileSelection(paths=frozenset({ProjectPathId("@/tests/a.py")}), policy=PairSelectionPolicy.target),
        ],
    )
    @pytest.mark.parametrize("obsolete", [False, True])
    def test_only_a_current_id_can_be_excluded_by_file_selection_without_failing_the_batch(
        self, project: PathInput, obsolete: bool, selection: ModeName | CheckFileSelection
    ) -> None:
        match, excluded = queue(COVERAGE, ("coverage", "@/src/b.py", "@/tests/b.py"))
        seed_completed_result(excluded.id, "failed", "keep")
        if obsolete:
            storage.apply(delete=(), deactivate=[RecordId(excluded.id)], reactivate=(), enqueue=()).unwrap()
        before = read_records()
        (project / "changes.py").write_text('print("src/a.py")\nprint("tests/a.py")')
        filters = RecordFilters(record_ids=frozenset({RecordId(match.id), RecordId(excluded.id)}))

        with file_selector_cache.scope(FileSelectorCache(workspace.get().file_selectors)):
            result = mark_records(CheckStatus("passed"), selection=selection, filters=filters)

        if obsolete:
            assert result.unwrap_err() == [RecordNotCurrent(record_id=RecordId(excluded.id))]
            assert read_records() == before
        else:
            assert result.unwrap() == 1
            by_id = {row.id: row for row in read_records()}
            assert by_id[match.id].status == "passed"
            assert by_id[excluded.id] == before[1]

    def test_only_updates_visible_current_records_without_running_selectors_or_rediscovering_pairs(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        (project / "src").symlink_to(project / "tests")
        hidden, obsolete, current = queue(HIDDEN, DOCUMENTATION, REVIEW)
        seed_completed_result(obsolete.id, "passed", "earlier")
        storage.apply(delete=(), deactivate=[RecordId(obsolete.id)], reactivate=(), enqueue=()).unwrap()
        before = {row.id: row for row in read_records()}

        assert mark_records(CheckStatus("failed"), report=CheckReport("details")).unwrap() == 1

        stored = {row.id: row for row in read_records()}
        assert stored.keys() == before.keys()
        assert stored[hidden.id] == before[hidden.id]
        assert stored[obsolete.id] == before[obsolete.id]
        assert (stored[current.id].status, stored[current.id].report) == ("failed", "details")
        assert not collected_output.cells

    def test_combines_mode_policy_with_canonical_endpoints_and_current_status(self, project: PathInput) -> None:
        review, docs, coverage, other = queue(REVIEW, DOCUMENTATION, COVERAGE, ("review", "@/b", "@/README.md"))
        seed_completed_result(docs.id, "failed", "existing")
        (project / "changes.py").write_text("print('README.md')")
        filters = RecordFilters(sources=frozenset({ProjectPathId("@/src/a.py")}), statuses=frozenset({PENDING}))

        with file_selector_cache.scope(FileSelectorCache(workspace.get().file_selectors)):
            count = mark_records(
                CheckStatus("passed"),
                selection=ModeName("default"),
                relation_filters=[RelationId("docs")],
                filters=filters,
            ).unwrap()

        assert count == 1
        assert {row.id: row.status for row in read_records()} == {
            review.id: "passed",
            docs.id: "failed",
            coverage.id: PENDING,
            other.id: PENDING,
        }

    def test_explicit_mode_alone_matches_each_checks_own_pair_policy(self, project: PathInput) -> None:
        review, docs, coverage = queue(REVIEW, DOCUMENTATION, COVERAGE)
        (project / "changes.py").write_text("print('src/a.py')")

        with file_selector_cache.scope(FileSelectorCache(workspace.get().file_selectors)):
            count = mark_records(CheckStatus("passed"), selection=ModeName("default")).unwrap()

        assert count == 2
        assert {row.id: row.status for row in read_records()} == {
            review.id: PENDING,
            docs.id: "passed",
            coverage.id: "passed",
        }

    @pytest.mark.parametrize("kind", ["hidden", "obsolete", "missing"])
    def test_rejects_an_ineligible_id_without_updating_its_valid_peer(self, kind: str) -> None:
        valid, hidden, obsolete = queue(REVIEW, HIDDEN, DOCUMENTATION)
        seed_completed_result(obsolete.id, "passed", "retained")
        storage.apply(delete=(), deactivate=[RecordId(obsolete.id)], reactivate=(), enqueue=()).unwrap()
        before = read_records()
        invalid = RecordId({"hidden": hidden.id, "obsolete": obsolete.id, "missing": 10**30}[kind])
        filters = RecordFilters(record_ids=frozenset({RecordId(valid.id), invalid}))

        result = mark_records(CheckStatus("failed"), filters=filters, check_names=[CheckName("review")])

        assert result.unwrap_err() == [RecordNotCurrent(record_id=invalid)]
        assert read_records() == before

    def test_valid_id_excluded_by_a_filter_matches_nothing(self) -> None:
        before = queue(REVIEW, DOCUMENTATION)
        filters = RecordFilters(record_ids=frozenset({RecordId(before[0].id)}))

        result = mark_records(CheckStatus("passed"), filters=filters, check_names=[CheckName("documentation")])

        assert result.unwrap() == 0
        assert read_records() == before

    def test_enforces_id_eligibility_even_with_an_empty_mode_selection(self, project: PathInput) -> None:
        before = queue(COVERAGE)
        (project / "changes.py").touch()
        missing = RecordId(before[0].id + 1)
        filters = RecordFilters(record_ids=frozenset({missing}))

        with file_selector_cache.scope(FileSelectorCache(workspace.get().file_selectors)):
            result = mark_records(CheckStatus("passed"), filters=filters, selection=ModeName("feature"))

        assert result.unwrap_err() == [RecordNotCurrent(record_id=missing)]
        assert read_records() == before

    def test_disallowed_status_on_one_matching_check_rejects_the_entire_batch(self) -> None:
        before = queue(REVIEW, COVERAGE)
        check = CheckName("coverage")
        active = workspace.get()
        restricted = active.checks[check].replace(statuses=(PENDING, CheckStatus("Passed")))
        with workspace.scope(active.replace(checks={**active.checks, check: restricted})):
            result = mark_records(CheckStatus("passed"))

        assert result.unwrap_err() == [StatusNotAllowed(check=check, status=CheckStatus("passed"))]
        assert read_records() == before

    def test_removed_status_is_still_filterable_but_cannot_be_assigned_again(self) -> None:
        (row,) = queue(REVIEW)
        seed_completed_result(row.id, " old ", "details")
        before = read_records()
        removed = CheckStatus(" old ")
        filters = RecordFilters(statuses=frozenset({removed}))

        result = mark_records(removed, filters=filters)

        assert result.unwrap_err() == [StatusNotAllowed(check=CheckName("review"), status=removed)]
        assert read_records() == before
        assert mark_records(CheckStatus("passed"), filters=filters).unwrap() == 1
        (updated,) = read_records()
        assert (updated.id, updated.status, updated.report) == (row.id, "passed", "details")

    def test_omitting_report_keeps_each_result_text_and_only_counts_changed_records(self) -> None:
        first, second, third = queue(REVIEW, DOCUMENTATION, COVERAGE)
        seed_completed_result(first.id, "passed", "one")
        seed_completed_result(second.id, "failed", "two")
        before = {row.id: row for row in read_records()}

        assert mark_records(CheckStatus("failed")).unwrap() == 2

        after = {row.id: row for row in read_records()}
        assert after[second.id] == before[second.id]
        assert {key: (row.status, row.report) for key, row in after.items()} == {
            first.id: ("failed", "one"),
            second.id: ("failed", "two"),
            third.id: ("failed", None),
        }

    @pytest.mark.parametrize("report", ["", "details\n"])
    def test_report_only_change_advances_age_once(self, report: str) -> None:
        (row,) = queue(REVIEW)
        seed_completed_result(row.id, "failed", None)
        (before,) = read_records()

        assert mark_records(CheckStatus("failed"), report=CheckReport(report)).unwrap() == 1

        (changed,) = read_records()
        assert changed.report == report
        assert changed.updated_at > before.updated_at
        assert mark_records(CheckStatus("failed"), report=CheckReport(report)).unwrap() == 0
        assert read_records() == [changed]

    def test_requeues_completed_results_once_in_id_order_after_existing_pending_records(self) -> None:
        first, second, survivor = queue(REVIEW, DOCUMENTATION, COVERAGE)
        seed_completed_result(second.id, "passed", None)
        seed_completed_result(first.id, "failed", "details")

        assert mark_records(PENDING).unwrap() == 2

        after = read_records()
        assert after[0] == survivor
        assert [(row.id, row.status, row.report) for row in after[1:]] == [
            (first.id, PENDING, None),
            (second.id, PENDING, None),
        ]
        assert mark_records(PENDING).unwrap() == 0
        assert read_records() == after

    def test_mode_errors_precede_relation_exclusion(self) -> None:
        review, mode = CheckName("review"), ModeName("feature")
        result = mark_records(PENDING, selection=mode, check_names=[review], relation_filters=[RelationId("tests")])

        assert result.unwrap_err() == [MissingCheckMode(check=review, mode=mode)]
        assert not runtime_config.get().cache_dir.exists()

    def test_propagates_selector_failure_before_opening_storage(self, project: PathInput) -> None:
        (project / "changes.py").write_text("raise SystemExit(7)")
        with file_selector_cache.scope(FileSelectorCache(workspace.get().file_selectors)):
            result = mark_records(PENDING, selection=ModeName("feature"))

        assert result.unwrap_err() == [FileSelectorFailed(scope=("file selector `changes`",), returncode=7, stderr="")]
        assert not runtime_config.get().cache_dir.exists()

    def test_report_read_failure_leaves_the_entire_batch_unchanged(self, mocker: MockerFixture) -> None:
        completed, _ = queue(REVIEW, DOCUMENTATION)
        seed_completed_result(completed.id, "failed", "preserve")
        before = read_records()
        error = CheckDatabaseError(path=database_path(), reason="read failed")
        mocker.patch.object(storage, "record_reports", return_value=Err([error]))

        assert mark_records(CheckStatus("passed")).unwrap_err() == [error]
        assert read_records() == before

    def test_propagates_write_failure_without_returning_a_count(self, mocker: MockerFixture) -> None:
        before = queue(REVIEW)
        error = CheckDatabaseError(path=database_path(), reason="write failed")
        mocker.patch.object(storage, "update_results", return_value=Err([error]))

        result = mark_records(CheckStatus("failed"))

        assert result.unwrap_err() == [error]
        assert read_records() == before
