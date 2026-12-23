from collections.abc import Iterator

import pytest
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Err
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectPathId
from pytest_mock import MockerFixture

from depmesh import storage
from depmesh.check_records.listing import query_records
from depmesh.check_records.tests.helpers import queue
from depmesh.checks import FileSelectorCache, file_selector_cache
from depmesh.checks.entities import PENDING, CheckName, ModeName, RecordFilters, RecordId, RecordLimit
from depmesh.checks.errors import FileSelectorFailed, MissingCheckMode, UnknownCheck, UnknownRelationFilter
from depmesh.domain.entities import RelationId
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.tests.helpers import read_records, seed_completed_result, storage_scope
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "runtime_settings", "storage_scope", "workspace_scope"]


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestQueryRecords:
    def test_fetches_mode_matches_before_ranking_across_checks_and_limiting(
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
        fetched = mocker.spy(storage, "current_record_details")

        with file_selector_cache.scope(FileSelectorCache(workspace.get().file_selectors)):
            rows = query_records(mode=ModeName("default"), limit=RecordLimit(2)).unwrap()

        assert [row.record_id for row in fetched.spy_return.unwrap()] == [docs.id, review.id, coverage.id]
        assert [row.record_id for row in rows] == [coverage.id, docs.id]

    def test_selects_configured_checks_without_running_selectors_or_discovering_pairs(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        (project / "src").symlink_to(project / "tests")
        before = queue(
            ("hidden", "@/src/a.py", "@/README.md"),
            ("coverage", "@/src/a.py", "@/tests/a.py"),
            ("review", "@/src/a.py", "@/README.md"),
            ("documentation", "@/src/a.py", "@/README.md"),
        )

        assert [row.record_id for row in query_records().unwrap()] == [row.id for row in before[1:]]
        selected = query_records(
            check_names=[CheckName("coverage"), CheckName("review")],
            relation_filters=[RelationId("docs")],
        ).unwrap()
        assert [row.record_id for row in selected] == [before[2].id]
        assert query_records(filters=RecordFilters(record_ids=frozenset({RecordId(before[0].id)}))).unwrap() == []
        assert read_records() == before
        assert not collected_output.cells

    @pytest.mark.parametrize(
        ("mode", "paths", "expected"),
        [
            ("default", [], ["documentation"]),
            ("default", ["src/a.py"], ["coverage", "documentation"]),
            ("default", ["README.md"], ["review", "documentation"]),
            ("feature", ["src/a.py"], []),
            ("feature", ["src/a.py", "tests/a.py"], ["coverage"]),
        ],
    )
    def test_explicit_mode_filters_stored_endpoints_with_each_checks_policy(
        self, project: PathInput, mode: str, paths: list[str], expected: list[str]
    ) -> None:
        before = queue(
            ("review", "@/src/a.py", "@/README.md"),
            ("coverage", "@/src/a.py", "@/tests/a.py"),
            ("documentation", "@/src/a.py", "@/README.md"),
        )
        (project / "changes.py").write_text("\n".join(f"print({path!r})" for path in paths))

        with file_selector_cache.scope(FileSelectorCache(workspace.get().file_selectors)):
            result = query_records(mode=ModeName(mode), limit=RecordLimit(2)).unwrap()

        assert [row.check for row in result] == expected
        assert read_records() == before

    @pytest.fixture
    def status_order(self, workspace_scope: None) -> Iterator[None]:
        config = Config.model_validate(
            {
                "version": 3,
                "relations": {"docs": {"reverse_id": "docs_for"}},
                "checks": {
                    "review": {"relation": "docs_for"},
                    "audit": {"relation": "docs", "statuses": ["pending", "failed", "passed", "waived"]},
                },
            }
        )
        validate_declarations(config).unwrap()
        with workspace.scope(construct_workspace(config)):
            yield

    def test_orders_by_configured_status_position_then_time_and_id(self, status_order: None) -> None:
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

        rows = query_records().unwrap()
        limited = query_records(limit=RecordLimit(2)).unwrap()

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
        assert limited == rows[:2]
        assert read_records() == before

    @pytest.mark.parametrize("explicit", [True, False], ids=["status-filter", "only-pending-match"])
    def test_pending_matches_keep_fifo_across_status_positions_before_limit(
        self, status_order: None, explicit: bool
    ) -> None:
        pending = queue(("review", "@/a", "@/doc"), ("audit", "@/a", "@/doc"), ("review", "@/b", "@/doc"))
        seed_completed_result(pending[2].id, "passed", None)
        filters = (
            RecordFilters(statuses=frozenset({PENDING}))
            if explicit
            else RecordFilters(sources=frozenset({ProjectPathId("@/a")}))
        )

        rows = query_records(filters=filters, limit=RecordLimit(1)).unwrap()

        assert [row.record_id for row in rows] == [pending[0].id]

    def test_empty_check_selection_leaves_cache_untouched(self) -> None:
        assert query_records(check_names=[CheckName("coverage")], relation_filters=[RelationId("docs")]).unwrap() == []
        assert not runtime_config.get().cache_dir.exists()

    def test_invalid_checks_and_relation_fail_before_storage(self) -> None:
        unknown = CheckName("unknown")
        relation = RelationId("invalid")
        errors = query_records(check_names=[unknown], relation_filters=[relation]).unwrap_err()

        assert errors == [UnknownCheck(check=unknown), UnknownRelationFilter(relation=relation)]
        assert not runtime_config.get().cache_dir.exists()

    def test_requested_mode_must_exist_even_for_check_excluded_by_relation(self) -> None:
        mode, review = ModeName("feature"), CheckName("review")
        result = query_records(mode=mode, check_names=[review], relation_filters=[RelationId("tests")])

        assert result.unwrap_err() == [MissingCheckMode(check=review, mode=mode)]
        assert not runtime_config.get().cache_dir.exists()

    def test_selector_failure_precedes_opening_storage(self, project: PathInput) -> None:
        (project / "changes.py").write_text("raise SystemExit(7)")
        with file_selector_cache.scope(FileSelectorCache(workspace.get().file_selectors)):
            result = query_records(mode=ModeName("default"))

        assert result.unwrap_err() == [FileSelectorFailed(scope=("file selector `changes`",), returncode=7, stderr="")]
        assert not runtime_config.get().cache_dir.exists()

    def test_propagates_database_failure(self, project: PathInput, mocker: MockerFixture) -> None:
        failure = CheckDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, "current_record_details", return_value=Err([failure]))

        assert query_records().unwrap_err() == [failure]
