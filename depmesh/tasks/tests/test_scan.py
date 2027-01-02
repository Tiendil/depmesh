import hashlib
import time
from datetime import timedelta
from pathlib import Path
from typing import IO, Any

import pytest
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Err
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectPathId
from llm_tool_cli.runtime import runtime_config
from pytest_mock import MockerFixture

from depmesh import storage
from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest
from depmesh.filesets import FilesetCache, fileset_cache
from depmesh.filesets.errors import FileReadFailed, RequiredPropertyBinding
from depmesh.policies.entities import (
    PENDING,
    FilesetExpression,
    PolicyName,
    TaskCutoff,
    TaskFilters,
    TaskId,
    TaskIdentity,
    TaskSelection,
    TaskStatus,
)
from depmesh.policies.tests.make import STATUS_DEFINITIONS, STATUS_FIELDS
from depmesh.storage.entities import StoredTask
from depmesh.storage.errors import TaskDatabaseError
from depmesh.storage.tests.helpers import database_path, read_tasks, seed_completed_result, storage_scope
from depmesh.tasks import resolve_task_selection, scan
from depmesh.tasks.entities import ScanObservations
from depmesh.tasks.scan import _match_current_tasks, _reconcile
from depmesh.tasks.tests.helpers import queue, resolve_policies, unrestricted_selection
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
        review = PolicyName("review")
        opened = mocker.spy(Path, "open")

        result = scan(selection=resolve_policies(review)).unwrap()

        assert result.statuses_by_policy == {review: {"pending": 1}}
        assert result.files_examined == 2
        assert result.tasks_created == 1
        assert result.tasks_removed == 0
        (row,) = read_tasks()
        assert row.policy == review
        assert (row.source, row.target) == ("@/src/a.py", "@/README.md")
        assert row.source_digest == hashlib.sha256(b"source").digest()
        assert row.target_digest == hashlib.sha256(b"").digest()
        assert project / "unrelated.txt" not in [call.args[0] for call in opened.call_args_list]
        assert collected_output.cells == []

    def test_skips_the_cache_when_no_policies_participate(self) -> None:
        result = scan(selection=((), {})).unwrap()

        assert result.statuses_by_policy == {}
        assert result.files_examined == result.tasks_removed == result.tasks_created == 0
        assert not runtime_config.get().cache.root.exists()

    def test_empty_filesets_still_scan_every_participating_policy(self, project: PathInput) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        (project / "changes.py").touch()
        policies = [PolicyName("review"), PolicyName("coverage")]

        result = scan(selection=resolve_policies(*policies)).unwrap()

        assert list(result.statuses_by_policy.items()) == [("review", {"pending": 1}), ("coverage", {"pending": 2})]
        assert result.files_examined == 4
        assert result.tasks_created == 3
        assert result.tasks_removed == 0
        assert [(row.policy, row.source, row.target) for row in read_tasks()] == [
            ("review", "@/src/a.py", "@/README.md"),
            ("coverage", "@/src/a.py", "@/tests/a.py"),
            ("coverage", "@/src/a.py", "@/tests/shared.py"),
        ]

    def test_additional_discovery_paths_apply_only_to_their_policies(self, project: PathInput) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        (project / "changes.py").write_text("print('src/missing.py')")

        result = scan(selection=resolve_policies()).unwrap()

        assert result.statuses_by_policy == {
            "documentation": {"pending": 1},
            "review": {"pending": 2},
            "coverage": {"pending": 3},
        }
        assert result.files_examined == 5
        assert result.tasks_created == 6
        assert result.tasks_removed == 0
        rows = read_tasks()
        assert len(rows) == 6
        assert [(row.policy, row.target, row.source_digest) for row in rows if row.source == "@/src/missing.py"] == [
            ("review", "@/README.md", None),
            ("coverage", "@/tests/shared.py", None),
        ]

    @pytest.mark.parametrize("expression", ["@/src/a.py", "@/src/*"], ids=["exact", "other-glob"])
    def test_keeps_a_selected_source_deleted_before_rule_discovery(self, project: PathInput, expression: str) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        policy = PolicyName("documentation")
        request = TaskSelection(files=FilesetExpression(expression), match=None)
        selection = resolve_task_selection(selection=request, policy_names=[policy]).unwrap()
        assert selection[1][policy].paths == frozenset({ProjectPathId("@/src/a.py")})
        source.unlink()

        result = scan(selection=selection).unwrap()

        assert result.statuses_by_policy == {policy: {"pending": 1}}
        assert result.tasks_created == 1
        (row,) = read_tasks()
        assert (row.source, row.target, row.source_digest) == ("@/src/a.py", "@/README.md", None)
        assert row.target_digest == hashlib.sha256(b"").digest()

    def test_rescan_refreshes_pairs_outside_the_new_fileset(self, project: PathInput, mocker: MockerFixture) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        second = project / "src/b.py"
        second.touch()
        command = project / "changes.py"
        command.write_text("print('src/a.py')\nprint('src/b.py')")
        coverage = PolicyName("coverage")
        scan(selection=resolve_policies(coverage)).unwrap()
        before = read_tasks()
        assert len(before) == 4

        second.unlink()
        command.write_text("print('src/a.py')")
        build = mocker.spy(ScanObservations, "identity_for")
        with fileset_cache.scope(FilesetCache()):
            result = scan(selection=resolve_policies(coverage)).unwrap()

        assert [call.args[1:] for call in build.call_args_list] == [
            (coverage, RelationPair(ProjectPathId("@/src/b.py"), ProjectPathId(target)))
            for target in ("@/tests/b.py", "@/tests/shared.py")
        ]
        assert result.statuses_by_policy == {"coverage": {"pending": 4}}
        assert result.tasks_created == 2
        assert result.tasks_removed == 0
        rows = read_tasks()
        assert len(rows) == 6
        assert [row for row in rows if row.source == "@/src/a.py"] == before[:2]
        assert [row for row in rows if not row.current] == [
            row._replace(current=False, queued_at=None) for row in before[2:]
        ]
        assert [(row.target, row.source_digest) for row in rows if row.current and row.source == "@/src/b.py"] == [
            ("@/tests/b.py", None),
            ("@/tests/shared.py", None),
        ]

    def test_discovery_failure_preserves_the_queue_without_emitting_output(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        before = queue(("documentation", "@/a", "@/doc"))
        (project / "tests/.py").touch()  # Coverage requires a nonempty module name.

        result = scan(selection=unrestricted_selection())

        assert result.is_err(RequiredPropertyBinding)
        assert collected_output.cells == []
        assert read_tasks() == before

    def test_scans_aliases_as_distinct_paths_with_the_same_contents(self, project: PathInput) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").write_bytes(b"source")
        (project / "src/alias.py").symlink_to("a.py")

        result = scan(selection=resolve_policies(PolicyName("documentation"))).unwrap()

        assert result.tasks_created == 2
        assert result.files_examined == 3
        assert [(row.source, row.target, row.source_digest) for row in read_tasks()] == [
            (path, "@/README.md", hashlib.sha256(b"source").digest()) for path in ("@/src/a.py", "@/src/alias.py")
        ]

    def test_unrestricted_scan_rechecks_missing_glob_members(self, project: PathInput) -> None:
        (project / "src").mkdir()
        module = project / "src/a.py"
        module.touch()
        documentation = PolicyName("documentation")
        first = scan(selection=resolve_policies(documentation)).unwrap()
        module.unlink()

        with fileset_cache.scope(FilesetCache()):
            second = scan(selection=resolve_policies(documentation)).unwrap()

        assert first.statuses_by_policy == second.statuses_by_policy == {documentation: {"pending": 1}}
        assert second.files_examined == 2
        assert second.tasks_created == 1
        assert second.tasks_removed == 0
        assert {(row.current, row.source_digest) for row in read_tasks()} == {
            (False, hashlib.sha256(b"").digest()),
            (True, None),
        }

    @pytest.mark.parametrize("policy", ["documentation", "review"], ids=["unrestricted", "target_only"])
    def test_directory_replacing_a_source_invalidates_tasks_of_both_policies_when_only_one_is_scanned(
        self, project: PathInput, policy: str
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        (project / "changes.py").write_text("print('README.md')")
        policies = [PolicyName("documentation"), PolicyName("review")]
        scan(selection=resolve_policies(*policies)).unwrap()
        assert [(row.policy, row.source, row.target, row.status) for row in read_tasks()] == [
            (name, "@/src/a.py", "@/README.md", "pending") for name in policies
        ]
        source.unlink()
        source.mkdir()

        with fileset_cache.scope(FilesetCache()):
            summary = scan(selection=resolve_policies(PolicyName(policy))).unwrap()

        assert summary.statuses_by_policy == {policy: {}}
        assert summary.files_examined == 2
        assert summary.tasks_removed == 0
        assert summary.tasks_created == 0
        assert {(row.policy, row.current) for row in read_tasks()} == {(name, False) for name in policies}

    def test_an_extra_path_invalidates_tasks_of_an_excluded_policy_even_without_new_pairs(
        self, project: PathInput
    ) -> None:
        command = project / "changes.py"
        command.write_text("print('src/a.py')")
        scan(selection=resolve_policies(PolicyName("coverage"))).unwrap()
        original, survivor = read_tasks()
        assert original.target == "@/tests/a.py"
        (project / "tests/a.py").unlink()
        command.write_text("print('tests/a.py')\nprint('unrelated.txt')")
        review = PolicyName("review")

        with fileset_cache.scope(FilesetCache()):
            result = scan(selection=resolve_policies(review)).unwrap()

        assert result.statuses_by_policy == {review: {}}
        assert result.files_examined == 1
        assert result.tasks_removed == 0
        assert result.tasks_created == 0
        assert read_tasks() == [original._replace(current=False, queued_at=None), survivor]

    @pytest.mark.parametrize("lost", [False, True], ids=["new-pair", "lost-pair"])
    def test_changed_counterpart_invalidates_tasks_of_excluded_policies_without_reading_other_endpoints(
        self, project: PathInput, mocker: MockerFixture, lost: bool
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        (project / "changes.py").write_text("print('src/a.py')\nprint('README.md')")
        review, coverage = PolicyName("review"), PolicyName("coverage")
        selection = resolve_policies(coverage, review) if lost else resolve_policies(coverage)
        scan(selection=selection).unwrap()
        assert {row.target for row in read_tasks() if row.policy == coverage} == {"@/tests/a.py", "@/tests/shared.py"}

        if lost:
            source.unlink()
            source.mkdir()
        else:
            source.write_text("changed")
        (project / "changes.py").write_text("print('README.md')")
        opened = mocker.spy(Path, "open")
        with fileset_cache.scope(FilesetCache()):
            result = scan(selection=resolve_policies(review)).unwrap()

        assert result.files_examined == 2
        assert not any(project / "tests" in call.args[0].parents for call in opened.call_args_list)
        assert result.tasks_removed == 0
        rows = read_tasks()
        assert [row.policy for row in rows if not row.current] == ([review] if lost else []) + [coverage, coverage]
        if lost:
            assert result.statuses_by_policy == {review: {}}
            assert result.tasks_created == 0
            assert not any(row.current for row in rows)
        else:
            assert result.statuses_by_policy == {review: {"pending": 1}}
            assert result.tasks_created == 1
            (row,) = [row for row in rows if row.current]
            assert (row.policy, row.source, row.target) == (review, "@/src/a.py", "@/README.md")

    def test_digest_failure_preserves_tasks_without_emitting_output(
        self, project: PathInput, collected_output: CollectingEmitter, mocker: MockerFixture
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        policy = PolicyName("documentation")
        scan(selection=resolve_policies(policy)).unwrap()
        before = read_tasks()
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
            result = scan(selection=resolve_policies(policy))

        error = FileReadFailed(path=ProjectPathId("@/README.md"), reason=str(cause)).with_cause(cause)
        assert result.unwrap_err() == [error]
        assert collected_output.cells == []
        assert read_tasks() == before

    @pytest.mark.parametrize("report", [None, "file differs\nsee line 4"])
    def test_restores_result_age_and_removed_status_after_revert(self, project: PathInput, report: str | None) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        policy = PolicyName("documentation")
        scan(selection=resolve_policies(policy)).unwrap()
        (pending,) = read_tasks()
        seed_completed_result(pending.id, " needs review ", report)
        (original,) = read_tasks()
        assert original.status == " needs review "
        assert original.report == report

        source.unlink()
        with fileset_cache.scope(FilesetCache()):
            change = scan(selection=resolve_policies(policy)).unwrap()

        assert change.tasks_created == 1
        assert change.tasks_removed == 0
        assert change.statuses_by_policy == {policy: {"pending": 1}}
        rows = read_tasks()
        assert len(rows) == 2
        assert original._replace(current=False) in rows
        (replacement,) = [row for row in rows if row.current]
        assert replacement.status == "pending"
        assert replacement.source_digest is None

        source.touch()
        with fileset_cache.scope(FilesetCache()):
            revert = scan(selection=resolve_policies(policy)).unwrap()

        assert revert.tasks_created == 0
        assert revert.tasks_removed == 0
        assert revert.statuses_by_policy == {policy: {" needs review ": 1}}
        restored, obsolete = read_tasks()
        assert restored == original
        assert obsolete == replacement._replace(current=False, queued_at=None)

    @pytest.mark.parametrize("retention", [timedelta(days=1), timedelta(minutes=90)])
    def test_cleanup_is_strictly_after_retention_since_the_last_task_update(
        self, project: PathInput, mocker: MockerFixture, retention: timedelta
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        policies = [PolicyName("documentation")]
        clock = mocker.patch.object(time, "time_ns", return_value=time.time_ns())
        with workspace.scope(workspace.get().replace(obsolete_pending_retention=retention)):
            scan(selection=resolve_policies(*policies)).unwrap()
            (original,) = read_tasks()
            clock.return_value += (retention // timedelta(microseconds=1)) * 1000
            source.write_text("changed")
            with fileset_cache.scope(FilesetCache()):
                assert scan(selection=resolve_policies(*policies)).unwrap().tasks_removed == 0
            obsolete, replacement = read_tasks()
            assert obsolete == original._replace(current=False, queued_at=None)
            assert replacement.current

            clock.return_value += 1000
            with fileset_cache.scope(FilesetCache()):
                result = scan(selection=resolve_policies(*policies)).unwrap()

        assert result.tasks_removed == 1
        assert result.tasks_created == 0
        assert read_tasks() == [replacement]

    def test_reactivates_expired_pending_tasks_after_survivors_and_before_new_work(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        (project / "src/b.py").touch()
        policies = [PolicyName("documentation")]
        scan(selection=resolve_policies(*policies)).unwrap()
        original, survivor = read_tasks()
        source.write_text("changed")
        with fileset_cache.scope(FilesetCache()):
            scan(selection=resolve_policies(*policies)).unwrap()
        mocker.patch.object(time, "time_ns", return_value=time.time_ns() + 2 * 86_400 * 1_000_000_000)
        source.write_text("")
        (project / "src/c.py").touch()

        with fileset_cache.scope(FilesetCache()):
            result = scan(selection=resolve_policies(*policies)).unwrap()

        assert result.tasks_removed == 1
        assert result.tasks_created == 1
        assert result.statuses_by_policy == {"documentation": {"pending": 3}}
        restored, first, fresh = read_tasks()
        assert first == survivor
        assert restored == original._replace(queued_at=restored.queued_at)
        assert fresh.source == "@/src/c.py"
        assert [
            row.task_id
            for row in storage.task_details(
                policies, filters=TaskFilters(), selections=None, obsolete=False, limit=None
            ).unwrap()
        ] == [
            survivor.id,
            original.id,
            fresh.id,
        ]

    def test_cleanup_includes_tasks_of_unselected_configured_policies_and_skips_hidden_tasks(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        (project / "changes.py").write_text("print('README.md')")
        docs, review = PolicyName("documentation"), PolicyName("review")
        active = workspace.get()
        scan(selection=resolve_policies(docs, review)).unwrap()
        source.write_text("changed")
        with fileset_cache.scope(FilesetCache()):
            scan(selection=resolve_policies(docs)).unwrap()
        obsolete = {row.policy: row for row in read_tasks() if not row.current}
        assert set(obsolete) == {docs, review}
        mocker.patch.object(time, "time_ns", return_value=time.time_ns() + 2 * 86_400 * 1_000_000_000)

        with (
            workspace.scope(active.replace(policies={docs: active.policies[docs]})),
            fileset_cache.scope(FilesetCache()),
        ):
            assert scan(selection=resolve_policies(docs)).unwrap().tasks_removed == 1
        assert [row for row in read_tasks() if not row.current] == [obsolete[review]]
        with fileset_cache.scope(FilesetCache()):
            assert scan(selection=resolve_policies(docs)).unwrap().tasks_removed == 1
        assert all(row.current for row in read_tasks())

    def test_leaves_hidden_queue_positions_untouched_until_the_policy_returns(self, project: PathInput) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        policy = PolicyName("documentation")
        scan(selection=resolve_policies(policy)).unwrap()
        (original,) = read_tasks()
        source.write_text("changed")
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"code": "@/src/a.py", "docs": "@/README.md"},
                "relations": {"links": {"reverse_id": "linked_by", "rules": ["code => docs"]}},
                "statuses": STATUS_DEFINITIONS,
                "policies": {"audit": {"relation": "links", **STATUS_FIELDS}},
            }
        )
        validate_declarations(config).unwrap()

        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            result = scan(selection=resolve_policies()).unwrap()

        assert result.tasks_created == 1
        assert result.tasks_removed == 0
        hidden, latest = read_tasks()
        assert hidden == original
        assert latest.policy == "audit"
        assert hidden.queued_at is not None and latest.queued_at is not None
        assert latest.queued_at > hidden.queued_at
        source.write_bytes(b"")
        with fileset_cache.scope(FilesetCache()):
            restored = scan(selection=resolve_policies(policy)).unwrap()
        assert restored.tasks_removed == restored.tasks_created == 0
        assert read_tasks() == [original, latest]

    @pytest.mark.parametrize("name", ["documentation", "review"], ids=["unrestricted", "target-only"])
    def test_reuses_an_obsolete_result_for_a_missing_glob_path_when_the_rule_returns(
        self, project: PathInput, name: str
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        (project / "changes.py").write_text("print('README.md')")
        policy = PolicyName(name)
        scan(selection=resolve_policies(policy)).unwrap()
        source.unlink()
        with fileset_cache.scope(FilesetCache()):
            scan(selection=resolve_policies(policy)).unwrap()
        previous, pending = read_tasks()
        assert not previous.current and pending.current
        seed_completed_result(pending.id, "failed", "details")
        _, original = read_tasks()
        config = Config.model_validate(
            {
                "version": 3,
                "relations": {"docs": {"reverse_id": "docs_for"}},
                "statuses": STATUS_DEFINITIONS,
                "policies": {name: {"relation": "docs", **STATUS_FIELDS}},
            }
        )
        validate_declarations(config).unwrap()

        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            removed = scan(selection=resolve_policies()).unwrap()

        assert removed.statuses_by_policy == {policy: {}}
        assert removed.files_examined == 2
        assert removed.tasks_created == removed.tasks_removed == 0
        assert read_tasks() == [previous, original._replace(current=False)]

        with fileset_cache.scope(FilesetCache()):
            restored = scan(selection=resolve_policies(policy)).unwrap()

        assert restored.statuses_by_policy == {policy: {"failed": 1}}
        assert restored.tasks_created == restored.tasks_removed == 0
        assert read_tasks() == [previous, original]

    def test_failed_write_preserves_the_previous_queue_and_returns_no_statistics(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        (project / "src").mkdir()
        source = project / "src/a.py"
        source.touch()
        policy = PolicyName("documentation")
        scan(selection=resolve_policies(policy)).unwrap()
        before = read_tasks()
        source.write_text("changed")
        failure = TaskDatabaseError(path=database_path(), reason="write failed")
        mocker.patch.object(storage, "apply", return_value=Err([failure]))

        with fileset_cache.scope(FilesetCache()):
            result = scan(selection=resolve_policies(policy))

        assert result.unwrap_err() == [failure]
        assert read_tasks() == before


class TestMatchCurrentTasks:
    def test_matches_each_policy_independently_when_they_share_discovered_pairs(self) -> None:
        review, audit = PolicyName("review"), PolicyName("audit")
        pair = RelationPair(ProjectPathId("@/source"), ProjectPathId("@/target"))
        shared = frozenset({pair})
        digest = FileDigest(b"x" * 32)
        observations = ScanObservations.model_construct(
            pairs_by_policy={review: shared, audit: shared},
            digests={pair.source: None, pair.target: digest},
            ineligible=frozenset(),
        )
        matched = TaskIdentity(
            policy=review, source=pair.source, source_digest=None, target=pair.target, target_digest=digest
        )
        current = {
            matched: StoredTask(id=TaskId(1), status=TaskStatus("passed")),
            matched.replace(policy=audit, target_digest=None): StoredTask(id=TaskId(2), status=PENDING),
        }

        result = _match_current_tasks(current, observations)

        assert result.deactivate == [2]
        assert list(result.unmatched_pairs.items()) == [(review, set()), (audit, {pair})]
        assert list(result.counts.items()) == [(review, {"passed": 1}), (audit, {})]

    def test_only_participating_policies_lose_unchanged_pairs_that_no_longer_match(self) -> None:
        review, audit = PolicyName("review"), PolicyName("audit")
        lost = TaskIdentity(
            policy=review,
            source=ProjectPathId("@/a"),
            source_digest=None,
            target=ProjectPathId("@/b"),
            target_digest=None,
        )
        changed = lost.replace(policy=audit, target=ProjectPathId("@/dir"))
        current = {
            lost: StoredTask(id=TaskId(1), status=PENDING),
            lost.replace(policy=audit): StoredTask(id=TaskId(2), status=PENDING),
            changed: StoredTask(id=TaskId(3), status=PENDING),
        }
        observations = ScanObservations(
            pairs_by_policy={review: frozenset()},
            digests={lost.source: None, lost.target: None},
            ineligible=frozenset({changed.target}),
        )

        result = _match_current_tasks(current, observations)

        assert set(result.deactivate) == {1, 3}
        assert result.unmatched_pairs == {review: set()}
        assert result.counts == {review: {}}


@pytest.mark.usefixtures("runtime_settings", "project_settings", "storage_scope")
class TestReconcile:
    def test_preserves_queue_order_and_appends_new_tasks_in_policy_then_endpoint_order(self) -> None:
        review, audit = PolicyName("review"), PolicyName("audit")
        first = RelationPair(ProjectPathId("@/doc"), ProjectPathId("@/app"))
        second = RelationPair(first.source, ProjectPathId("@/worker"))
        third = RelationPair(ProjectPathId("@/rules"), first.target)
        pairs = {review: frozenset({third, second, first}), audit: frozenset({first})}
        observations = ScanObservations(
            pairs_by_policy=pairs,
            digests={path: None for pair in pairs[review] for path in pair},
            ineligible=frozenset(),
        )

        result = _reconcile({}, observations, policies=[review, audit], cutoff=TaskCutoff(0)).unwrap()

        assert result.tasks_created == 4
        assert result.tasks_removed == 0
        assert result.statuses_by_policy == {review: {"pending": 3}, audit: {"pending": 1}}
        before = read_tasks()
        assert [(row.policy, row.source, row.target) for row in before] == [
            (review, *first),
            (review, *second),
            (review, *third),
            (audit, *first),
        ]
        seed_completed_result(before[1].id, "retired", "Retained report")
        before = read_tasks()
        overlap = ScanObservations(
            pairs_by_policy={review: frozenset({first, second, third})},
            digests={path: None for pair in pairs[review] for path in pair},
            ineligible=frozenset(),
        )
        current = storage.current_tasks([review, audit], paths=None).unwrap()
        unchanged = _reconcile(current, overlap, policies=[review, audit], cutoff=TaskCutoff(0)).unwrap()

        assert unchanged.tasks_created == unchanged.tasks_removed == 0
        assert unchanged.statuses_by_policy == {review: {"pending": 2, "retired": 1}}
        assert read_tasks() == before

    def test_invalidates_tasks_sharing_an_endpoint_and_replaces_only_tasks_for_remaining_pairs(self) -> None:
        review, audit = PolicyName("review"), PolicyName("audit")
        first = RelationPair(ProjectPathId("@/rules.md"), ProjectPathId("@/app.py"))
        second = RelationPair(first.source, ProjectPathId("@/worker.py"))
        reverse = RelationPair(first.target, first.source)
        original = ScanObservations(
            pairs_by_policy={review: frozenset({first, second}), audit: frozenset({reverse})},
            digests={first.source: None, first.target: None, second.target: None},
            ineligible=frozenset(),
        )
        _reconcile({}, original, policies=[review, audit], cutoff=TaskCutoff(0)).unwrap()
        before = read_tasks()
        digest = FileDigest(hashlib.sha256(b"").digest())
        observed = ScanObservations(
            pairs_by_policy={review: frozenset({first})},
            digests={first.source: digest, first.target: None},
            ineligible=frozenset(),
        )

        current = storage.current_tasks([review, audit], paths=None).unwrap()
        result = _reconcile(current, observed, policies=[review, audit], cutoff=TaskCutoff(0)).unwrap()

        assert result.tasks_removed == 0
        assert result.tasks_created == 1
        assert result.statuses_by_policy == {review: {"pending": 1}}
        rows = read_tasks()
        assert {row.id for row in rows if not row.current} == {row.id for row in before}
        (replacement,) = [row for row in rows if row.current]
        assert replacement.id not in {row.id for row in before}
        assert replacement.policy == review
        assert replacement.source_digest == digest
        assert replacement.target == first.target
