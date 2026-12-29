import hashlib
import time
from datetime import timedelta
from pathlib import Path
from typing import IO, Any

import pytest
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Err
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath
from pytest_mock import MockerFixture

from depmesh import storage
from depmesh.check_records import scan
from depmesh.check_records.entities import ScanObservations
from depmesh.check_records.scan import _reconcile
from depmesh.checks.entities import CheckName, ModeName, RecordCutoff, RecordFilters
from depmesh.checks.tests.make import STATUS_FIELDS
from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest, RelationId
from depmesh.filesets import FilesetCache, fileset_cache
from depmesh.filesets.errors import FileReadFailed, FilesetCommandFailed
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.tests.helpers import database_path, read_records, seed_completed_result, storage_scope
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "runtime_settings", "storage_scope", "workspace_scope"]


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestScan:
    def test_persists_selected_identities_without_emitting_output(
        self, project: PathInput, collected_output: CollectingEmitter, mocker: MockerFixture
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").write_bytes(b"source")
        (project / "unrelated.txt").touch()
        (project / "changes.py").write_text("print('README.md')\nprint('unrelated.txt')")
        review = CheckName("review")
        opened = mocker.spy(Path, "open")

        result = scan(
            ModeName("default"),
            check_names=[review, CheckName("coverage")],
            relation_filters=[RelationId("docs")],
        ).unwrap()

        assert result.statuses_by_check == {review: {"pending": 1}}
        assert result.files_examined == 2
        assert result.records_created == 1
        assert result.records_removed == 0
        (row,) = read_records()
        assert row.check == review
        assert (row.source, row.target) == ("@/src/a.py", "@/README.md")
        assert row.source_digest == hashlib.sha256(b"source").digest()
        assert row.target_digest == hashlib.sha256(b"").digest()
        assert project / "unrelated.txt" not in [call.args[0] for call in opened.call_args_list]
        assert collected_output.cells == []

    def test_no_participating_checks_does_not_open_cache(self) -> None:
        result = scan(ModeName("feature"), check_names=(), relation_filters=[RelationId("docs")]).unwrap()

        assert result.statuses_by_check == {}
        assert result.files_examined == result.records_removed == result.records_created == 0
        assert not runtime_config.get().cache_dir.exists()

    def test_empty_selections_report_every_participating_check_without_opening_cache(self, project: PathInput) -> None:
        (project / "changes.py").touch()
        checks = [CheckName("review"), CheckName("coverage")]

        result = scan(ModeName("default"), check_names=checks, relation_filters=()).unwrap()

        assert list(result.statuses_by_check.items()) == [(name, {}) for name in checks]
        assert result.files_examined == result.records_removed == result.records_created == 0
        assert not runtime_config.get().cache_dir.exists()

    def test_empty_filesets_do_not_exclude_an_unrestricted_check(self, project: PathInput) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        (project / "changes.py").touch()

        result = scan(ModeName("default"), check_names=(), relation_filters=()).unwrap()

        assert result.statuses_by_check == {"documentation": {"pending": 1}, "review": {}, "coverage": {}}
        assert result.files_examined == 2
        assert result.records_created == 1
        assert result.records_removed == 0
        (row,) = read_records()
        assert (row.check, row.source, row.target) == ("documentation", "@/src/a.py", "@/README.md")

    @pytest.mark.parametrize(("mode", "count"), [("feature", 1), ("default", 2)], ids=["both", "shared-target"])
    def test_restricted_rescan_does_not_load_unrelated_pairs(
        self, project: PathInput, mocker: MockerFixture, mode: str, count: int
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        (project / "src/b.py").touch()
        command = project / "changes.py"
        command.write_text("print('src/a.py')\nprint('tests/a.py')\nprint('src/b.py')\nprint('tests/b.py')")
        checks = [CheckName("coverage")]
        scan(ModeName(mode), check_names=checks, relation_filters=()).unwrap()
        before = read_records()
        assert {row.source for row in before} == {"@/src/a.py", "@/src/b.py"}

        command.write_text("print('src/a.py')\nprint('tests/a.py')")
        current = mocker.spy(storage, "current_records")
        differing = mocker.spy(storage, "differing_current_records")
        known = mocker.spy(storage, "known_pairs")
        with fileset_cache.scope(FilesetCache()):
            result = scan(ModeName(mode), check_names=checks, relation_filters=()).unwrap()

        assert result.statuses_by_check == {"coverage": {"pending": count}}
        assert result.records_created == result.records_removed == 0
        assert {row.source for batch in current.spy_return_list for row in batch.unwrap()} == {"@/src/a.py"}
        assert [batch.unwrap() for batch in differing.spy_return_list] == ([{}] if mode == "default" else [])
        assert {pair.source for batch in known.spy_return_list for pair in batch.unwrap()} == {"@/src/a.py"}
        assert read_records() == before

    def test_fileset_failure_precedes_opening_the_cache(self, project: PathInput) -> None:
        (project / "changes.py").write_text("raise SystemExit(7)")

        result = scan(ModeName("default"), check_names=(), relation_filters=())

        assert result.unwrap_err() == [FilesetCommandFailed(scope=("fileset `changes`",), returncode=7, stderr="")]
        assert not runtime_config.get().cache_dir.exists()

    def test_propagates_discovery_failure_without_emitting_output(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        (project / "src").symlink_to(project / "tests")

        result = scan(ModeName("default"), check_names=[CheckName("documentation")], relation_filters=())

        assert result.is_err(InvalidProjectPath)
        assert collected_output.cells == []

    def test_unrestricted_scan_rechecks_missing_glob_members(self, project: PathInput) -> None:
        (project / "src").mkdir()
        module = project / "src/a.py"
        module.touch()
        documentation = CheckName("documentation")
        first = scan(ModeName("default"), check_names=[documentation], relation_filters=()).unwrap()
        module.unlink()

        with fileset_cache.scope(FilesetCache()):
            second = scan(ModeName("default"), check_names=[documentation], relation_filters=()).unwrap()

        assert first.statuses_by_check == second.statuses_by_check == {documentation: {"pending": 1}}
        assert second.files_examined == 2
        assert second.records_created == 1
        assert second.records_removed == 0
        assert {(row.current, row.source_digest) for row in read_records()} == {
            (False, hashlib.sha256(b"").digest()),
            (True, None),
        }

    @pytest.mark.parametrize("check", ["documentation", "review"], ids=["unrestricted", "target_only"])
    def test_directory_replacing_a_source_invalidates_both_checks_when_only_one_is_scanned(
        self, project: PathInput, check: str
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        (project / "changes.py").write_text("print('README.md')")
        checks = [CheckName("documentation"), CheckName("review")]
        scan(ModeName("default"), check_names=checks, relation_filters=()).unwrap()
        assert [(row.check, row.source, row.target, row.status) for row in read_records()] == [
            (name, "@/src/a.py", "@/README.md", "pending") for name in checks
        ]
        source.unlink()
        source.mkdir()

        with fileset_cache.scope(FilesetCache()):
            summary = scan(ModeName("default"), check_names=[CheckName(check)], relation_filters=()).unwrap()

        assert summary.statuses_by_check == {check: {}}
        assert summary.files_examined == 2
        assert summary.records_removed == 0
        assert summary.records_created == 0
        assert {(row.check, row.current) for row in read_records()} == {(name, False) for name in checks}

    def test_selected_source_can_invalidate_another_check_even_when_no_pair_is_selected(
        self, project: PathInput
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        scan(ModeName("default"), check_names=[CheckName("documentation")], relation_filters=()).unwrap()
        (original,) = read_records()
        assert original.source == "@/src/a.py"
        source.unlink()
        (project / "changes.py").write_text("print('src/a.py')\nprint('unrelated.txt')")
        review = CheckName("review")

        with fileset_cache.scope(FilesetCache()):
            result = scan(ModeName("default"), check_names=[review], relation_filters=()).unwrap()

        assert result.statuses_by_check == {review: {}}
        assert result.files_examined == 1
        assert result.records_removed == 0
        assert result.records_created == 0
        (obsolete,) = read_records()
        assert obsolete == original._replace(current=False, queued_at=None)

    @pytest.mark.parametrize("lost", [False, True], ids=["new-pair", "lost-pair"])
    def test_changed_counterpart_invalidates_filtered_checks_without_reading_their_other_endpoints(
        self, project: PathInput, mocker: MockerFixture, lost: bool
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        (project / "changes.py").write_text("print('src/a.py')\nprint('README.md')")
        review, coverage = CheckName("review"), CheckName("coverage")
        scan(ModeName("default"), check_names=[coverage, review] if lost else [coverage], relation_filters=()).unwrap()
        assert {row.target for row in read_records() if row.check == coverage} == {"@/tests/a.py", "@/tests/shared.py"}

        if lost:
            source.unlink()
            source.mkdir()
        else:
            source.write_text("changed")
        (project / "changes.py").write_text("print('README.md')")
        opened = mocker.spy(Path, "open")
        with fileset_cache.scope(FilesetCache()):
            result = scan(ModeName("default"), check_names=[review], relation_filters=()).unwrap()

        assert result.files_examined == 2
        assert not any(project / "tests" in call.args[0].parents for call in opened.call_args_list)
        assert result.records_removed == 0
        rows = read_records()
        assert [row.check for row in rows if not row.current] == ([review] if lost else []) + [coverage, coverage]
        if lost:
            assert result.statuses_by_check == {review: {}}
            assert result.records_created == 0
            assert not any(row.current for row in rows)
        else:
            assert result.statuses_by_check == {review: {"pending": 1}}
            assert result.records_created == 1
            (row,) = [row for row in rows if row.current]
            assert (row.check, row.source, row.target) == (review, "@/src/a.py", "@/README.md")

    def test_digest_failure_preserves_records_without_emitting_output(
        self, project: PathInput, collected_output: CollectingEmitter, mocker: MockerFixture
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        check = CheckName("documentation")
        scan(ModeName("default"), check_names=[check], relation_filters=()).unwrap()
        before = read_records()
        (project / "src/a.py").write_text("different")
        cause = PermissionError("read denied")
        original_open = Path.open

        def open_file(path: Path, *args: Any, **kwargs: Any) -> IO[Any]:
            if path == project / "README.md":
                raise cause
            stream: IO[Any] = original_open(path, *args, **kwargs)
            return stream

        mocker.patch.object(Path, "open", autospec=True, side_effect=open_file)

        with fileset_cache.scope(FilesetCache()):
            result = scan(ModeName("default"), check_names=[check], relation_filters=())

        error = FileReadFailed(path=ProjectPathId("@/README.md"), reason=str(cause)).with_cause(cause)
        assert result.unwrap_err() == [error]
        assert collected_output.cells == []
        assert read_records() == before

    @pytest.mark.parametrize("report", [None, "file differs\nsee line 4"])
    def test_restores_result_age_and_removed_status_after_revert(self, project: PathInput, report: str | None) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        check = CheckName("documentation")
        scan(ModeName("default"), check_names=[check], relation_filters=()).unwrap()
        (pending,) = read_records()
        seed_completed_result(pending.id, " needs review ", report)
        (original,) = read_records()
        assert original.status == " needs review "
        assert original.report == report

        source.unlink()
        with fileset_cache.scope(FilesetCache()):
            change = scan(ModeName("default"), check_names=[check], relation_filters=()).unwrap()

        assert change.records_created == 1
        assert change.records_removed == 0
        assert change.statuses_by_check == {check: {"pending": 1}}
        rows = read_records()
        assert len(rows) == 2
        assert original._replace(current=False) in rows
        (replacement,) = [row for row in rows if row.current]
        assert replacement.status == "pending"
        assert replacement.source_digest is None

        source.touch()
        with fileset_cache.scope(FilesetCache()):
            revert = scan(ModeName("default"), check_names=[check], relation_filters=()).unwrap()

        assert revert.records_created == 0
        assert revert.records_removed == 0
        assert revert.statuses_by_check == {check: {" needs review ": 1}}
        restored, obsolete = read_records()
        assert restored == original
        assert obsolete == replacement._replace(current=False, queued_at=None)

    @pytest.mark.parametrize("retention", [timedelta(days=1), timedelta(minutes=90)])
    def test_cleanup_is_strictly_after_retention_since_the_last_record_update(
        self, project: PathInput, mocker: MockerFixture, retention: timedelta
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        checks = [CheckName("documentation")]
        mode = ModeName("default")
        clock = mocker.patch.object(time, "time_ns", return_value=time.time_ns())
        with workspace.scope(workspace.get().replace(obsolete_pending_retention=retention)):
            scan(mode, check_names=checks, relation_filters=()).unwrap()
            (original,) = read_records()
            clock.return_value += (retention // timedelta(microseconds=1)) * 1000
            source.write_text("changed")
            with fileset_cache.scope(FilesetCache()):
                assert scan(mode, check_names=checks, relation_filters=()).unwrap().records_removed == 0
            obsolete, replacement = read_records()
            assert obsolete == original._replace(current=False, queued_at=None)
            assert replacement.current

            clock.return_value += 1000
            with fileset_cache.scope(FilesetCache()):
                result = scan(mode, check_names=checks, relation_filters=()).unwrap()

        assert result.records_removed == 1
        assert result.records_created == 0
        assert read_records() == [replacement]

    def test_reactivates_expired_pending_records_after_survivors_and_before_new_work(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        (project / "src/b.py").touch()
        checks = [CheckName("documentation")]
        mode = ModeName("default")
        scan(mode, check_names=checks, relation_filters=()).unwrap()
        original, survivor = read_records()
        source.write_text("changed")
        with fileset_cache.scope(FilesetCache()):
            scan(mode, check_names=checks, relation_filters=()).unwrap()
        mocker.patch.object(time, "time_ns", return_value=time.time_ns() + 2 * 86_400 * 1_000_000_000)
        source.write_text("")
        (project / "src/c.py").touch()

        with fileset_cache.scope(FilesetCache()):
            result = scan(mode, check_names=checks, relation_filters=()).unwrap()

        assert result.records_removed == 1
        assert result.records_created == 1
        assert result.statuses_by_check == {"documentation": {"pending": 3}}
        restored, first, fresh = read_records()
        assert first == survivor
        assert restored == original._replace(queued_at=restored.queued_at)
        assert fresh.source == "@/src/c.py"
        assert [
            row.record_id
            for row in storage.record_details(
                checks, filters=RecordFilters(), selections=None, obsolete=False, limit=None
            ).unwrap()
        ] == [
            survivor.id,
            original.id,
            fresh.id,
        ]

    def test_cleanup_includes_unselected_configured_checks_and_skips_hidden_checks(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        (project / "changes.py").write_text("print('README.md')")
        docs, review = CheckName("documentation"), CheckName("review")
        mode = ModeName("default")
        active = workspace.get()
        scan(mode, check_names=[docs, review], relation_filters=()).unwrap()
        source.write_text("changed")
        with fileset_cache.scope(FilesetCache()):
            scan(mode, check_names=[docs], relation_filters=()).unwrap()
        obsolete = {row.check: row for row in read_records() if not row.current}
        assert set(obsolete) == {docs, review}
        mocker.patch.object(time, "time_ns", return_value=time.time_ns() + 2 * 86_400 * 1_000_000_000)

        with workspace.scope(active.replace(checks={docs: active.checks[docs]})), fileset_cache.scope(FilesetCache()):
            assert scan(mode, check_names=[docs], relation_filters=()).unwrap().records_removed == 1
        assert [row for row in read_records() if not row.current] == [obsolete[review]]
        with fileset_cache.scope(FilesetCache()):
            assert scan(mode, check_names=[docs], relation_filters=()).unwrap().records_removed == 1
        assert all(row.current for row in read_records())

    def test_leaves_hidden_queue_positions_untouched_until_the_check_returns(self, project: PathInput) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        check = CheckName("documentation")
        scan(ModeName("default"), check_names=[check], relation_filters=()).unwrap()
        (original,) = read_records()
        source.write_text("changed")
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"code": "@/src/a.py", "docs": "@/README.md"},
                "relations": {"links": {"reverse_id": "linked_by", "rules": ["code => docs"]}},
                "checks": {"audit": {"relation": "links", **STATUS_FIELDS}},
            }
        )
        validate_declarations(config).unwrap()

        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            result = scan(ModeName("default"), check_names=(), relation_filters=()).unwrap()

        assert result.records_created == 1
        assert result.records_removed == 0
        hidden, latest = read_records()
        assert hidden == original
        assert latest.check == "audit"
        assert hidden.queued_at is not None and latest.queued_at is not None
        assert latest.queued_at > hidden.queued_at
        source.write_bytes(b"")
        with fileset_cache.scope(FilesetCache()):
            restored = scan(ModeName("default"), check_names=[check], relation_filters=()).unwrap()
        assert restored.records_removed == restored.records_created == 0
        assert read_records() == [original, latest]

    @pytest.mark.parametrize("name", ["documentation", "review"], ids=["unrestricted", "target-only"])
    def test_reuses_an_obsolete_result_for_a_missing_glob_path_when_the_rule_returns(
        self, project: PathInput, name: str
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        (project / "changes.py").write_text("print('README.md')")
        check = CheckName(name)
        scan(ModeName("default"), check_names=[check], relation_filters=()).unwrap()
        source.unlink()
        with fileset_cache.scope(FilesetCache()):
            scan(ModeName("default"), check_names=[check], relation_filters=()).unwrap()
        previous, pending = read_records()
        assert not previous.current and pending.current
        seed_completed_result(pending.id, "failed", "details")
        _, original = read_records()
        config = Config.model_validate(
            {
                "version": 3,
                "relations": {"docs": {"reverse_id": "docs_for"}},
                "checks": {name: {"relation": "docs", **STATUS_FIELDS}},
            }
        )
        validate_declarations(config).unwrap()

        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            removed = scan(ModeName("default"), check_names=(), relation_filters=()).unwrap()

        assert removed.statuses_by_check == {check: {}}
        assert removed.files_examined == 2
        assert removed.records_created == removed.records_removed == 0
        assert read_records() == [previous, original._replace(current=False)]

        with fileset_cache.scope(FilesetCache()):
            restored = scan(ModeName("default"), check_names=[check], relation_filters=()).unwrap()

        assert restored.statuses_by_check == {check: {"failed": 1}}
        assert restored.records_created == restored.records_removed == 0
        assert read_records() == [previous, original]

    def test_failed_write_preserves_the_previous_queue_and_returns_no_statistics(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        check = CheckName("documentation")
        scan(ModeName("default"), check_names=[check], relation_filters=()).unwrap()
        before = read_records()
        source.write_text("changed")
        failure = CheckDatabaseError(path=database_path(), reason="write failed")
        mocker.patch.object(storage, "apply", return_value=Err([failure]))

        with fileset_cache.scope(FilesetCache()):
            result = scan(ModeName("default"), check_names=[check], relation_filters=())

        assert result.unwrap_err() == [failure]
        assert read_records() == before


@pytest.mark.usefixtures("runtime_settings", "project_settings", "storage_scope")
class TestReconcile:
    def test_preserves_queue_order_and_appends_new_records_in_check_then_endpoint_order(self) -> None:
        review, audit = CheckName("review"), CheckName("audit")
        first = RelationPair(ProjectPathId("@/doc"), ProjectPathId("@/app"))
        second = RelationPair(first.source, ProjectPathId("@/worker"))
        third = RelationPair(ProjectPathId("@/rules"), first.target)
        pairs = {review: frozenset({third, second, first}), audit: frozenset({first})}
        observations = ScanObservations(
            pairs_by_check=pairs,
            digests={path: None for pair in pairs[review] for path in pair},
            ineligible=frozenset(),
        )

        result = _reconcile({}, set(), observations, checks=[review, audit], cutoff=RecordCutoff(0)).unwrap()

        assert result.records_created == 4
        assert result.records_removed == 0
        assert result.statuses_by_check == {review: {"pending": 3}, audit: {"pending": 1}}
        before = read_records()
        assert [(row.check, row.source, row.target) for row in before] == [
            (review, *first),
            (review, *second),
            (review, *third),
            (audit, *first),
        ]
        overlap = ScanObservations(
            pairs_by_check={review: frozenset({second})},
            digests={path: None for path in second},
            ineligible=frozenset(),
        )
        current = storage.current_records([review, audit], paths=None).unwrap()
        scope = {identity for identity in current if identity.target == second.target}
        unchanged = _reconcile(current, scope, overlap, checks=[review, audit], cutoff=RecordCutoff(0)).unwrap()

        assert unchanged.records_created == unchanged.records_removed == 0
        assert unchanged.statuses_by_check == {review: {"pending": 1}}
        assert read_records() == before

    def test_invalidates_shared_endpoint_across_checks_but_only_replaces_selected_pair(self) -> None:
        review, audit = CheckName("review"), CheckName("audit")
        first = RelationPair(ProjectPathId("@/rules.md"), ProjectPathId("@/app.py"))
        second = RelationPair(first.source, ProjectPathId("@/worker.py"))
        reverse = RelationPair(first.target, first.source)
        original = ScanObservations(
            pairs_by_check={review: frozenset({first, second}), audit: frozenset({reverse})},
            digests={first.source: None, first.target: None, second.target: None},
            ineligible=frozenset(),
        )
        _reconcile({}, set(), original, checks=[review, audit], cutoff=RecordCutoff(0)).unwrap()
        before = read_records()
        digest = FileDigest(hashlib.sha256(b"").digest())
        observed = ScanObservations(
            pairs_by_check={review: frozenset({first})},
            digests={first.source: digest, first.target: None},
            ineligible=frozenset(),
        )

        current = storage.current_records([review, audit], paths=None).unwrap()
        scope = {identity for identity in current if identity.target == first.target}
        result = _reconcile(current, scope, observed, checks=[review, audit], cutoff=RecordCutoff(0)).unwrap()

        assert result.records_removed == 0
        assert result.records_created == 1
        assert result.statuses_by_check == {review: {"pending": 1}}
        rows = read_records()
        assert {row.id for row in rows if not row.current} == {row.id for row in before}
        (replacement,) = [row for row in rows if row.current]
        assert replacement.id not in {row.id for row in before}
        assert replacement.check == review
        assert replacement.source_digest == digest
        assert replacement.target == first.target
