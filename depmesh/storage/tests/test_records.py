from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import UserList
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import timedelta

import pytest
from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.paths import ProjectConfigPath, ProjectPathId
from pytest_mock import MockerFixture
from sqlite_utils import Database

from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest, FilesetName, FileState, RelationId
from depmesh.policies.entities import (
    PENDING,
    ActionRequest,
    ActionRequestId,
    DirectorySelection,
    DispatchCount,
    EndpointMatch,
    JobCount,
    PolicyFileSelection,
    PolicyName,
    ProcessingLimits,
    ProcessingOptions,
    TaskCutoff,
    TaskDetails,
    TaskDirectory,
    TaskFilters,
    TaskId,
    TaskIdentity,
    TaskLimit,
    TaskReport,
    TaskSelection,
    TaskStatus,
    TaskUpdate,
)
from depmesh.policies.tests.make import make_processing_options
from depmesh.storage.database import Storage, get_database, storage
from depmesh.storage.entities import StoredTask
from depmesh.storage.errors import TaskDatabaseError
from depmesh.storage.records import (
    _catalog_ids,
    _delete_obsolete_pending,
    _enqueue,
    _id_for,
    _matching_tasks,
    _queue_timestamp,
    _read_current_tasks,
    _selection_parameters,
    _write,
    apply,
    current_task_counts,
    current_task_pairs,
    current_tasks,
    delete_tasks,
    delete_tasks_except,
    differing_current_tasks,
    find,
    find_action_request,
    get_catalog,
    issue_action_request,
    known_pairs,
    task_details,
    task_reports,
    update_results,
)
from depmesh.storage.tests.helpers import (
    database_path,
    deactivate_tasks,
    read_tasks,
    seed_completed_result,
    storage_scope,
)

__all__ = ["runtime_settings", "storage_scope"]

pytestmark = pytest.mark.usefixtures("runtime_settings", "project_settings", "storage_scope")

REVIEW = PolicyName("review")
AUDIT = PolicyName("audit")
EMPTY = FileDigest(hashlib.sha256(b"").digest())
FIRST = TaskIdentity(
    policy=REVIEW,
    source=ProjectPathId("@/rules.md"),
    source_digest=None,
    target=ProjectPathId("@/app.py"),
    target_digest=EMPTY,
)
SECOND = FIRST.replace(target=ProjectPathId("@/worker.py"), target_digest=None)


def queue(*identities: TaskIdentity) -> None:
    apply(policies=(), cutoff=TaskCutoff(0), deactivate=(), reactivate=(), enqueue=identities).unwrap()


def review(task_id: int) -> ActionRequest:
    return ActionRequest(
        task_id=TaskId(task_id),
        text="Review the changes.",
        transitions=(TaskStatus("passed"), TaskStatus("failed")),
    )


@pytest.fixture
def options(project_settings: None) -> ProcessingOptions:
    return make_processing_options(project_config.get().config_path)


@pytest.fixture
def unreadable_database() -> Iterator[None]:
    queue(FIRST)
    before = read_tasks()
    db = get_database().unwrap()
    db.conn.set_authorizer(
        lambda action, *_: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ else sqlite3.SQLITE_OK
    )
    yield
    db.conn.set_authorizer(None)
    assert read_tasks() == before


@contextmanager
def interrupt_after_first_change() -> Iterator[None]:
    connection = get_database().unwrap().conn
    initial = connection.total_changes
    connection.set_progress_handler(lambda: int(connection.total_changes > initial), 1)
    try:
        yield
    finally:
        connection.set_progress_handler(None, 0)


@contextmanager
def forbid_report_reads() -> Iterator[None]:
    connection = get_database().unwrap().conn
    connection.set_authorizer(
        lambda action, table, *_: (
            sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == "check_reports" else sqlite3.SQLITE_OK
        )
    )
    try:
        yield
    finally:
        connection.set_authorizer(None)


@contextmanager
def single_task_statement(*, variable_limit: int) -> Iterator[None]:
    get_catalog()
    connection = get_database().unwrap().conn
    statements: list[str] = []
    original = connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, variable_limit)
    connection.set_trace_callback(statements.append)
    connection.set_authorizer(
        lambda action, table, *_: (
            sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == "catalog" else sqlite3.SQLITE_OK
        )
    )
    try:
        yield
    finally:
        connection.set_authorizer(None)
        connection.set_trace_callback(None)
        connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, original)
    assert len(statements) == 1


class TestCatalogIds:
    def test_unrestricted_selection(self) -> None:
        assert _catalog_ids(None) is None

    @pytest.mark.parametrize("paths", [[], [ProjectPathId("@/unknown")]])
    def test_explicit_selection_without_known_paths(self, paths: list[ProjectPathId]) -> None:
        encoded = _catalog_ids(paths)

        assert encoded is not None
        assert json.loads(encoded) == []

    def test_encodes_only_existing_catalog_ids(self) -> None:
        queue(FIRST)
        ids = get_catalog().ids
        encoded = _catalog_ids([REVIEW, FIRST.source, ProjectPathId("@/unknown"), PENDING, FIRST.target])

        assert encoded is not None
        assert json.loads(encoded) == [ids[REVIEW], ids[FIRST.source], ids[PENDING], ids[FIRST.target]]


class TestCurrentTasks:
    @pytest.mark.parametrize("restricted", [False, True], ids=["unrestricted", "restricted"])
    def test_reads_multiple_policies_in_one_statement(self, restricted: bool) -> None:
        audit = SECOND.replace(policy=AUDIT, source=ProjectPathId("@/audit.md"))
        other = FIRST.replace(source=ProjectPathId("@/other"), target=ProjectPathId("@/unrelated"))
        queue(FIRST, SECOND, audit, other)
        paths = [FIRST.source, FIRST.target, SECOND.target, ProjectPathId("@/unknown")] if restricted else None

        with single_task_statement(variable_limit=4):
            rows = current_tasks([REVIEW, AUDIT, REVIEW, PolicyName("unknown")], paths=paths).unwrap()

        assert set(rows) == ({FIRST, SECOND, audit} if restricted else {FIRST, SECOND, audit, other})

    def test_scopes_current_identities_by_either_endpoint_and_policy(self) -> None:
        other = SECOND.replace(source=ProjectPathId("@/other"))
        audit = FIRST.replace(policy=AUDIT)
        queue(FIRST, SECOND, other, audit)
        before = read_tasks()

        assert current_tasks([REVIEW], paths=[]).unwrap() == {}
        assert current_tasks([REVIEW], paths=[ProjectPathId("@/unknown")]).unwrap() == {}
        assert set(current_tasks([REVIEW], paths=[FIRST.source]).unwrap()) == {FIRST, SECOND}
        assert set(current_tasks([REVIEW, AUDIT], paths=[FIRST.target]).unwrap()) == {FIRST, audit}
        assert set(current_tasks([REVIEW], paths=[FIRST.source, FIRST.target]).unwrap()) == {FIRST, SECOND}
        assert read_tasks() == before

    def test_returns_only_requested_current_identities(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(policy=AUDIT))
        first, second, _ = read_tasks()
        seed_completed_result(first.id, "failed", "details")
        before = read_tasks()

        assert current_tasks([], paths=None).unwrap() == {}
        active = current_tasks([REVIEW, PolicyName("unknown")], paths=None).unwrap()

        assert active == {
            FIRST: StoredTask(id=TaskId(first.id), status=TaskStatus("failed")),
            SECOND: StoredTask(id=TaskId(second.id), status=PENDING),
        }
        assert read_tasks() == before

    @pytest.mark.parametrize("paths", [None, [FIRST.target]])
    def test_reports_read_failure(self, unreadable_database: None, paths: list[ProjectPathId] | None) -> None:
        (error,) = current_tasks([REVIEW], paths=paths).unwrap_err()
        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert error.reason
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestDeleteObsoletePending:
    @pytest.mark.parametrize("policies", [[], [PolicyName("unknown")]])
    def test_no_known_policies_preserve_old_pending_tasks(self, policies: list[PolicyName]) -> None:
        queue(FIRST)
        (pending,) = read_tasks()
        deactivate_tasks(pending.id)
        before = read_tasks()
        db = get_database().unwrap()

        with db.atomic():
            assert _delete_obsolete_pending(db, policies, TaskCutoff(pending.updated_at + 1)) == 0

        assert read_tasks() == before

    def test_removes_only_obsolete_pending_tasks_of_supplied_policies_before_cutoff(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(policy=AUDIT), SECOND.replace(policy=AUDIT))
        obsolete, completed, other, _ = [TaskId(row.id) for row in read_tasks()]
        seed_completed_result(completed, "failed", "retained")
        deactivate_tasks(obsolete, completed, other)
        before = read_tasks()
        later = TaskCutoff(max(row.updated_at for row in before) + 1)
        db = get_database().unwrap()

        with db.atomic():
            assert _delete_obsolete_pending(db, [REVIEW], later) == 1

        assert read_tasks() == [row for row in before if row.id != obsolete]
        with db.atomic():
            assert _delete_obsolete_pending(db, [REVIEW, AUDIT], later) == 1
        assert read_tasks() == [row for row in before if row.id not in {obsolete, other}]

    def test_uses_the_last_update_after_a_reset_and_keeps_an_exact_cutoff_match(self) -> None:
        queue(FIRST, SECOND)
        reset, untouched = read_tasks()
        seed_completed_result(reset.id, "failed", "details")
        update_results({TaskId(reset.id): (PENDING, None)}).unwrap()
        deactivate_tasks(reset.id, untouched.id)
        _, updated = read_tasks()
        db = get_database().unwrap()

        with db.atomic():
            assert _delete_obsolete_pending(db, [REVIEW], TaskCutoff(updated.updated_at)) == 1

        assert read_tasks() == [updated]


class TestCurrentTaskPairs:
    def test_returns_current_ids_and_canonical_endpoints_only_for_requested_policies(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(policy=AUDIT), FIRST.replace(policy=PolicyName("hidden")))
        obsolete, pending, completed, _ = read_tasks()
        seed_completed_result(obsolete.id, "failed", "retained")
        seed_completed_result(completed.id, "passed", "details")
        deactivate_tasks(obsolete.id)
        before = read_tasks()

        assert current_task_pairs([]).unwrap() == {}
        pairs = current_task_pairs([REVIEW, AUDIT, REVIEW, PolicyName("unknown")]).unwrap()

        assert pairs == {
            REVIEW: {TaskId(pending.id): RelationPair(SECOND.source, SECOND.target)},
            AUDIT: {TaskId(completed.id): RelationPair(FIRST.source, FIRST.target)},
        }
        assert read_tasks() == before

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = current_task_pairs([REVIEW]).unwrap_err()

        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestSelectionParameters:
    def test_omits_unrestricted_and_unknown_policies(self) -> None:
        queue(FIRST)
        selections = {
            REVIEW: PolicyFileSelection(paths=None, match=EndpointMatch.both),
            AUDIT: PolicyFileSelection(paths=frozenset({FIRST.source}), match=EndpointMatch.either),
        }

        assert _selection_parameters(selections) == _selection_parameters(None)

    def test_keeps_empty_selections_distinct_from_unrestricted_policies(self) -> None:
        queue(FIRST, FIRST.replace(policy=AUDIT))
        ids = get_catalog().ids
        selections = {
            REVIEW: PolicyFileSelection(paths=frozenset({FIRST.target}), match=EndpointMatch.target),
            AUDIT: PolicyFileSelection(paths=frozenset({ProjectPathId("@/unknown")}), match=EndpointMatch.source),
        }

        parameters = _selection_parameters(selections)

        assert json.loads(parameters["paths_by_policy"] or "null") == {
            str(ids[REVIEW]): [ids[FIRST.target]],
            str(ids[AUDIT]): [],
        }
        assert json.loads(parameters["source_only"] or "null") == [ids[AUDIT]]
        assert json.loads(parameters["target_only"] or "null") == [ids[REVIEW]]

    def test_shared_directories_preserve_the_match_mode_per_policy(self) -> None:
        nested = ProjectPathId("@/src/sub/a.py")
        queue(FIRST.replace(source=nested), SECOND.replace(policy=AUDIT, target=nested))
        ids = get_catalog().ids
        directory = ProjectPathId("@/src")
        selections = {
            REVIEW: DirectorySelection(directory=directory, match=EndpointMatch.source),
            AUDIT: DirectorySelection(directory=directory, match=EndpointMatch.target),
        }

        parameters = _selection_parameters(selections)

        assert json.loads(parameters["paths_by_policy"] or "null") == {
            str(ids[REVIEW]): [ids[nested]],
            str(ids[AUDIT]): [ids[nested]],
        }
        assert json.loads(parameters["source_only"] or "null") == [ids[REVIEW]]
        assert json.loads(parameters["target_only"] or "null") == [ids[AUDIT]]


class TestMatchingTasks:
    def test_only_completed_results_strictly_before_the_cutoff_match(self, mocker: MockerFixture) -> None:
        queue(FIRST, SECOND, FIRST.replace(policy=AUDIT), SECOND.replace(policy=AUDIT))
        older, equal, newer, pending = read_tasks()
        cutoff = TaskCutoff(pending.updated_at + 10)
        clock = mocker.patch("depmesh.storage.records.time.time_ns")
        for row, offset in [(older, -1), (equal, 0), (newer, 1)]:
            clock.return_value = (cutoff + offset) * 1000
            seed_completed_result(row.id, " retired ", None)

        query, parameters = _matching_tasks(
            [REVIEW, AUDIT],
            TaskFilters(updated_before=cutoff),
            None,
            obsolete=False,
            select="SELECT id FROM matches",
        )

        assert list(get_database().unwrap().execute(query, parameters)) == [(older.id,)]

    def test_intersects_policies_with_filters_and_each_policy_selection(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(source=ProjectPathId("@/other")), FIRST.replace(policy=AUDIT))
        first = read_tasks()[0]
        selection = PolicyFileSelection(paths=frozenset({FIRST.target}), match=EndpointMatch.target)
        filters = TaskFilters(sources=frozenset({FIRST.source}))

        query, parameters = _matching_tasks(
            [REVIEW], filters, {REVIEW: selection}, obsolete=False, select="SELECT id FROM matches"
        )

        assert list(get_database().unwrap().execute(query, parameters)) == [(first.id,)]


class TestIssueActionRequest:
    @pytest.mark.parametrize("change", ["text", "order", "config"])
    def test_reuses_identical_requests_and_permanently_retires_replaced_ids(
        self, options: ProcessingOptions, change: str
    ) -> None:
        queue(FIRST)
        before = read_tasks()
        request = review(before[0].id)
        original = issue_action_request(request, options).unwrap()
        assert issue_action_request(request, options).unwrap() == original
        updated = request
        inputs = options
        if change == "text":
            updated = request.replace(text="Explain the changes.")
        elif change == "order":
            updated = request.replace(transitions=request.transitions[::-1])
        elif change == "config":
            inputs = options.replace(config_path=ProjectConfigPath(options.config_path.with_name("other.toml")))

        replacement = issue_action_request(updated, inputs).unwrap()

        assert replacement != original
        assert find_action_request(original).unwrap() is None
        assert issue_action_request(updated, inputs).unwrap() == replacement
        restored = issue_action_request(request, options).unwrap()
        assert restored not in {original, replacement}
        assert find_action_request(replacement).unwrap() is None
        assert read_tasks() == before

    def test_failure_during_replacement_preserves_the_original_request(self, options: ProcessingOptions) -> None:
        with closing(Storage()) as first, storage.scope(first):
            queue(FIRST)
            (task,) = read_tasks()
            request = review(task.id)
            original = issue_action_request(request, options).unwrap()

            with interrupt_after_first_change():
                result = issue_action_request(request, options.replace(scan=True))

        assert result.is_err(TaskDatabaseError)
        saved = find_action_request(original).unwrap()
        assert saved is not None
        assert (saved.task_id, saved.options) == (task.id, options)
        assert read_tasks() == [task]


class TestFindActionRequest:
    @pytest.mark.parametrize(
        "files",
        [
            None,
            FilesetName("changes"),
            TaskDirectory(directory=ProjectPathId("@/")),
            frozenset({FIRST.source, FIRST.target}),
        ],
        ids=["configured", "named-fileset", "directory", "paths"],
    )
    def test_round_trips_processing_options_across_invocations(
        self, files: FilesetName | TaskDirectory | frozenset[ProjectPathId] | None, options: ProcessingOptions
    ) -> None:
        settings = options.replace(
            policy_names=(AUDIT, REVIEW),
            relation_filters=(RelationId("docs"), RelationId("tests")),
            selection=TaskSelection(files=files, match=EndpointMatch.target),
            scan=True,
            limits=ProcessingLimits(
                at_most=TaskLimit(2),
                max_dispatches=DispatchCount(5),
                frontier=True,
                jobs=JobCount(3),
                launch_window=timedelta(days=2, microseconds=1),
            ),
        )
        with closing(Storage()) as first, storage.scope(first):
            queue(FIRST)
            (task,) = read_tasks()
            request_id = issue_action_request(review(task.id), settings).unwrap()

        saved = find_action_request(request_id).unwrap()

        assert saved is not None
        assert saved.task_id == task.id
        assert saved.options == settings
        assert issue_action_request(review(task.id), settings).unwrap() == request_id

    def test_selects_current_ids_across_policies_without_reading_reports(self, options: ProcessingOptions) -> None:
        queue(FIRST, FIRST.replace(policy=AUDIT))
        original, other = read_tasks()
        first = issue_action_request(review(original.id), options).unwrap()
        seed_completed_result(other.id, "failed", "details")
        second = issue_action_request(review(other.id), options).unwrap()
        before = read_tasks()

        with forbid_report_reads():
            primary = find_action_request(first).unwrap()
            secondary = find_action_request(second).unwrap()

        assert first != second
        assert primary is not None and primary.task_id == original.id
        assert secondary is not None and secondary.task_id == other.id
        assert read_tasks() == before

    @pytest.mark.parametrize("number", [1, 2**63, 10**30])
    def test_absent_id_does_not_create_catalog_entries(self, number: int) -> None:
        assert find_action_request(ActionRequestId.build(number)).unwrap() is None
        assert get_catalog().ids == {}

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = find_action_request(ActionRequestId.build(1)).unwrap_err()

        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestCurrentTaskCounts:
    def test_fetches_one_row_per_policy_and_exact_status_without_reading_reports(self, mocker: MockerFixture) -> None:
        queue(FIRST, SECOND, FIRST.replace(policy=AUDIT), SECOND.replace(policy=AUDIT))
        seed_completed_result(read_tasks()[-1].id, " needs review ", "details")
        before = read_tasks()
        connection = get_database().unwrap().conn
        fetched = mocker.patch.object(connection, "row_factory", side_effect=lambda _, row: row)
        with forbid_report_reads():
            counts = current_task_counts(
                [AUDIT, REVIEW, REVIEW, PolicyName("unknown")], filters=TaskFilters(), selections=None
            ).unwrap()

        assert counts == {REVIEW: {PENDING: 2}, AUDIT: {PENDING: 1, " needs review ": 1}}
        assert fetched.call_count == 3
        assert read_tasks() == before

    def test_counts_each_matching_task_once_and_omits_empty_groups(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(policy=AUDIT))
        selection = PolicyFileSelection(paths=frozenset({FIRST.source, FIRST.target}), match=EndpointMatch.either)
        filters = TaskFilters(targets=frozenset({FIRST.target}))
        selections = {REVIEW: selection, AUDIT: selection.replace(paths=frozenset())}

        assert current_task_counts([REVIEW, AUDIT], filters=filters, selections=selections).unwrap() == {
            REVIEW: {PENDING: 1}
        }
        assert current_task_counts([], filters=TaskFilters(), selections=None).unwrap() == {}

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = current_task_counts([REVIEW], filters=TaskFilters(), selections=None).unwrap_err()

        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestTaskDetails:
    @pytest.mark.parametrize(
        ("match", "indices"),
        [
            (EndpointMatch.source, [0, 1]),
            (EndpointMatch.target, [0, 2]),
            (EndpointMatch.both, [0]),
            (EndpointMatch.either, [0, 1, 2]),
        ],
    )
    def test_directory_selects_only_literal_stored_descendants_including_missing_files(
        self, match: EndpointMatch, indices: list[int]
    ) -> None:
        directory = ProjectPathId("@/src_%[a]")
        source = ProjectPathId("@/src_%[a]/sub/module")
        target = ProjectPathId("@/src_%[a]/test")
        queue(
            SECOND.replace(source=source, target=target),
            SECOND.replace(source=source),
            SECOND.replace(target=target),
            SECOND.replace(source=directory),
            SECOND.replace(source=ProjectPathId("@/src_%[a]2/module")),
            SECOND.replace(source=ProjectPathId("@/SRC_%[a]/module")),
            SECOND.replace(source=ProjectPathId("@/src_X[a]/module")),
            SECOND.replace(source=ProjectPathId("@/src_%a/module")),
        )
        before = read_tasks()
        selection = DirectorySelection(directory=directory, match=match)

        rows = task_details(
            [REVIEW], filters=TaskFilters(), selections={REVIEW: selection}, obsolete=False, limit=None
        ).unwrap()

        assert [row.task_id for row in rows] == [before[i].id for i in indices]
        assert read_tasks() == before

    @pytest.mark.parametrize("obsolete", [False, True])
    @pytest.mark.parametrize("lookup", ["task", "source", "target"])
    def test_selective_lookup_skips_unrelated_pairs_in_the_same_policy(self, lookup: str, obsolete: bool) -> None:
        queue(FIRST)
        (first,) = read_tasks()
        if obsolete:
            seed_completed_result(first.id, "failed", "details")
            deactivate_tasks(first.id)
        filters = {
            "task": TaskFilters(task_ids=frozenset({TaskId(first.id)})),
            "source": TaskFilters(sources=frozenset({FIRST.source})),
            "target": TaskFilters(targets=frozenset({FIRST.target})),
        }[lookup]
        connection = get_database().unwrap().conn

        def lookup_steps() -> int:
            steps = 0

            def count_step() -> int:
                nonlocal steps
                steps += 1
                return 0

            connection.set_progress_handler(count_step, 1)
            try:
                (row,) = task_details(
                    [REVIEW], filters=filters, selections=None, obsolete=obsolete, limit=None
                ).unwrap()
            finally:
                connection.set_progress_handler(None, 0)
            assert row.task_id == first.id
            return steps

        baseline = lookup_steps()
        queue(
            *(
                FIRST.replace(source=ProjectPathId(f"@/docs/{i}"), target=ProjectPathId(f"@/src/{i}"))
                for i in range(256)
            )
        )

        # A scan grows with every pair. Allow extra SQLite instructions for an indexed lookup.
        assert lookup_steps() < 2 * baseline

    @pytest.mark.parametrize(
        ("match", "indices"),
        [
            (EndpointMatch.source, [0, 1, 4]),
            (EndpointMatch.target, [0, 2, 4]),
            (EndpointMatch.both, [0, 4]),
            (EndpointMatch.either, [0, 1, 2, 4]),
        ],
    )
    def test_fetches_only_matching_pairs_once_per_task(
        self, match: EndpointMatch, indices: list[int], mocker: MockerFixture
    ) -> None:
        other = ProjectPathId("@/other.md")
        same = FIRST.replace(target=FIRST.source, target_digest=None)
        queue(FIRST, SECOND, FIRST.replace(source=other), SECOND.replace(source=other), same)
        before = read_tasks()
        selection = PolicyFileSelection(paths=frozenset({FIRST.source, FIRST.target}), match=match)
        fetched = mocker.patch.object(get_database().unwrap().conn, "row_factory", side_effect=lambda _, row: row)

        rows = task_details(
            [REVIEW, REVIEW],
            filters=TaskFilters(),
            selections={REVIEW: selection},
            obsolete=False,
            limit=None,
        ).unwrap()

        assert [row.task_id for row in rows] == [before[i].id for i in indices]
        assert fetched.call_count == len(indices)
        assert read_tasks() == before

    @pytest.mark.parametrize("paths", [frozenset(), frozenset({ProjectPathId("@/unknown")})])
    def test_empty_or_unknown_paths_restrict_only_their_own_policy(self, paths: frozenset[ProjectPathId]) -> None:
        third = PolicyName("third")
        queue(FIRST, FIRST.replace(policy=AUDIT), FIRST.replace(policy=third))
        selections = {
            REVIEW: PolicyFileSelection(paths=paths, match=EndpointMatch.either),
            AUDIT: PolicyFileSelection(paths=None, match=EndpointMatch.both),
        }

        rows = task_details(
            [third, REVIEW, AUDIT], filters=TaskFilters(), selections=selections, obsolete=False, limit=None
        ).unwrap()

        assert [row.policy for row in rows] == [AUDIT, third]

    def test_intersects_paths_per_policy_with_explicit_filters_before_the_queue_limit(
        self, mocker: MockerFixture
    ) -> None:
        audit = FIRST.replace(policy=AUDIT)
        queue(FIRST, SECOND, SECOND.replace(source=ProjectPathId("@/other")), SECOND.replace(policy=AUDIT), audit)
        before = read_tasks()
        selections = {
            REVIEW: PolicyFileSelection(paths=frozenset({SECOND.target}), match=EndpointMatch.target),
            AUDIT: PolicyFileSelection(paths=frozenset({FIRST.source, FIRST.target}), match=EndpointMatch.both),
        }
        filters = TaskFilters(sources=frozenset({FIRST.source}), statuses=frozenset({PENDING}))
        fetched = mocker.patch.object(get_database().unwrap().conn, "row_factory", side_effect=lambda _, row: row)

        rows = task_details(
            [AUDIT, REVIEW], filters=filters, selections=selections, obsolete=False, limit=TaskLimit(3)
        ).unwrap()

        assert [row.task_id for row in rows] == [before[1].id, before[4].id]
        assert fetched.call_count == 2

    @pytest.mark.parametrize(("limit", "expected"), [(1, [REVIEW]), (2**64, [REVIEW, AUDIT])])
    def test_fetches_only_the_first_matching_tasks_in_queue_order(
        self, limit: int, expected: list[PolicyName], mocker: MockerFixture
    ) -> None:
        queue(FIRST, SECOND, SECOND.replace(policy=AUDIT))
        before = read_tasks()
        filters = TaskFilters(statuses=frozenset({PENDING}), targets=frozenset({SECOND.target}))
        fetched = mocker.patch.object(get_database().unwrap().conn, "row_factory", side_effect=lambda _, row: row)

        rows = task_details(
            [AUDIT, REVIEW], filters=filters, selections=None, obsolete=False, limit=TaskLimit(limit)
        ).unwrap()

        assert [(row.policy, row.target) for row in rows] == [(policy, SECOND.target) for policy in expected]
        assert fetched.call_count == len(expected)
        assert read_tasks() == before

    def test_reads_stored_states_in_update_then_id_order_without_reports(self) -> None:
        audit = FIRST.replace(policy=AUDIT, source_digest=EMPTY, target_digest=None)
        queue(FIRST, SECOND, audit)
        first, second, third = read_tasks()
        seed_completed_result(first.id, " needs review ", "details")
        before = read_tasks()

        with forbid_report_reads():
            rows = task_details(
                [AUDIT, REVIEW, AUDIT, PolicyName("unknown")],
                filters=TaskFilters(),
                selections=None,
                obsolete=False,
                limit=None,
            ).unwrap()

        assert rows == [
            TaskDetails(
                task_id=TaskId(second.id),
                policy=REVIEW,
                source=SECOND.source,
                target=SECOND.target,
                source_state=FileState.missing,
                target_state=FileState.missing,
                status=PENDING,
                report=None,
            ),
            TaskDetails(
                task_id=TaskId(third.id),
                policy=AUDIT,
                source=audit.source,
                target=audit.target,
                source_state=FileState.present,
                target_state=FileState.missing,
                status=PENDING,
                report=None,
            ),
            TaskDetails(
                task_id=TaskId(first.id),
                policy=REVIEW,
                source=FIRST.source,
                target=FIRST.target,
                source_state=FileState.missing,
                target_state=FileState.present,
                status=TaskStatus(" needs review "),
                report=None,
            ),
        ]
        assert read_tasks() == before

    def test_selects_only_requested_policies_and_versions_even_for_explicit_ids(self) -> None:
        queue(FIRST, FIRST.replace(policy=AUDIT))
        first, second = read_tasks()
        seed_completed_result(first.id, "failed", "retained")
        apply(
            policies=(),
            cutoff=TaskCutoff(0),
            deactivate=[TaskId(first.id)],
            reactivate=(),
            enqueue=[FIRST.replace(target_digest=None)],
        ).unwrap()
        filters = TaskFilters(task_ids=frozenset({TaskId(first.id), TaskId(second.id)}))
        before = read_tasks()

        assert task_details([], filters=TaskFilters(), selections=None, obsolete=False, limit=None).unwrap() == []
        assert task_details([REVIEW], filters=filters, selections=None, obsolete=False, limit=None).unwrap() == []
        with forbid_report_reads():
            (obsolete,) = task_details([REVIEW], filters=filters, selections=None, obsolete=True, limit=None).unwrap()
        assert (obsolete.task_id, obsolete.status, obsolete.report) == (first.id, "failed", None)
        assert (obsolete.source_state, obsolete.target_state) == (FileState.missing, FileState.present)
        (replacement,) = task_details(
            [REVIEW], filters=TaskFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()
        assert replacement.task_id not in {first.id, second.id}
        assert replacement.status == PENDING
        assert replacement.report is None
        assert read_tasks() == before

    def test_intersects_filters_and_matches_exact_values_within_each_filter(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(source=ProjectPathId("@/another.md")), FIRST.replace(policy=AUDIT))
        first, second, other, audit = read_tasks()
        seed_completed_result(first.id, " REVIEW ", "details")
        filters = TaskFilters(
            task_ids=frozenset({TaskId(first.id), TaskId(second.id), TaskId(other.id)}),
            statuses=frozenset({PENDING, TaskStatus(" REVIEW ")}),
            sources=frozenset({FIRST.source, ProjectPathId("@/unknown")}),
            targets=frozenset({FIRST.target, SECOND.target}),
        )
        before = read_tasks()

        def ids(selected: TaskFilters) -> list[int]:
            return [
                row.task_id
                for row in task_details(
                    [REVIEW, AUDIT], filters=selected, selections=None, obsolete=False, limit=None
                ).unwrap()
            ]

        assert ids(filters) == [second.id, first.id]
        assert ids(filters.replace(statuses=frozenset({PENDING}))) == [second.id]
        assert ids(filters.replace(statuses=frozenset({TaskStatus("REVIEW"), TaskStatus(" review ")}))) == []
        assert ids(filters.replace(targets=frozenset({FIRST.target}))) == [first.id]
        assert ids(filters.replace(sources=frozenset({ProjectPathId(other.source)}))) == [other.id]
        assert ids(filters.replace(sources=frozenset({FIRST.target}))) == []
        assert ids(filters.replace(sources=frozenset({ProjectPathId("@/unknown")}))) == []
        assert ids(filters.replace(targets=frozenset({ProjectPathId("@/unknown")}))) == []
        assert ids(filters.replace(targets=frozenset({FIRST.source}))) == []
        assert ids(filters.replace(task_ids=frozenset({TaskId(audit.id)}))) == [audit.id]
        assert ids(filters.replace(task_ids=frozenset({TaskId(10**30)}))) == []
        assert read_tasks() == before

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = task_details(
            [REVIEW], filters=TaskFilters(), selections=None, obsolete=False, limit=None
        ).unwrap_err()

        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestTaskReports:
    def test_fetches_only_existing_reports_for_requested_current_and_obsolete_ids(self, mocker: MockerFixture) -> None:
        queue(FIRST, SECOND, FIRST.replace(policy=AUDIT), SECOND.replace(policy=AUDIT))
        obsolete, empty, absent, excluded = [TaskId(row.id) for row in read_tasks()]
        seed_completed_result(obsolete, "failed", " details\nsecond line ")
        seed_completed_result(empty, "passed", "")
        seed_completed_result(absent, "passed", None)
        seed_completed_result(excluded, "failed", "excluded")
        deactivate_tasks(obsolete)
        before = read_tasks()
        fetched = mocker.patch.object(get_database().unwrap().conn, "row_factory", side_effect=lambda _, row: row)

        with single_task_statement(variable_limit=4):
            reports = task_reports([empty, absent, obsolete, empty, TaskId(10**30)]).unwrap()

        assert reports == {obsolete: " details\nsecond line ", empty: ""}
        assert fetched.call_count == 2
        assert read_tasks() == before

    def test_empty_batch_leaves_storage_unopened(self) -> None:
        assert task_reports([]).unwrap() == {}
        assert not database_path().exists()

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = task_reports([TaskId(read_tasks()[0].id)]).unwrap_err()

        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestReadCurrentTasks:
    def test_scopes_endpoints_by_the_versions_to_exclude(self) -> None:
        queue(FIRST, SECOND)
        paths = {FIRST.source: "", FIRST.target: EMPTY.hex().upper(), SECOND.target: None}

        assert set(_read_current_tasks([REVIEW], None).unwrap()) == {FIRST, SECOND}
        assert set(_read_current_tasks([REVIEW], paths).unwrap()) == {SECOND}


class TestDifferingCurrentTasks:
    def test_filters_and_deduplicates_before_fetching_rows(self, mocker: MockerFixture) -> None:
        audit = FIRST.replace(policy=AUDIT, source_digest=EMPTY)
        unchanged = SECOND.replace(source_digest=EMPTY)
        queue(FIRST, audit, unchanged, FIRST.replace(policy=PolicyName("hidden")))
        first, second, _, _ = read_tasks()
        seed_completed_result(first.id, "failed", "details")
        before = read_tasks()
        digests = {FIRST.source: EMPTY, FIRST.target: None, SECOND.target: None, ProjectPathId("@/unknown"): None}
        fetched = mocker.patch.object(get_database().unwrap().conn, "row_factory", side_effect=lambda _, row: row)

        with single_task_statement(variable_limit=4):
            rows = differing_current_tasks(
                [REVIEW, AUDIT, REVIEW, PolicyName("unknown")], digests=digests, ineligible=[]
            ).unwrap()

        assert rows == {
            FIRST: StoredTask(id=TaskId(first.id), status=TaskStatus("failed")),
            audit: StoredTask(id=TaskId(second.id), status=PENDING),
        }
        assert fetched.call_count == len(rows)
        assert read_tasks() == before

    @pytest.mark.parametrize(
        ("digests", "ineligible", "expected"),
        [
            ({}, [], set()),
            ({FIRST.source: None, FIRST.target: EMPTY}, [], set()),
            ({FIRST.source: EMPTY}, [], {FIRST, SECOND}),
            ({FIRST.target: FileDigest(hashlib.sha256(b"changed").digest())}, [], {FIRST}),
            ({}, [FIRST.source], {FIRST, SECOND}),
            ({}, [SECOND.target, SECOND.target], {SECOND}),
        ],
        ids=["empty", "equal", "appeared", "modified", "ineligible-source", "ineligible-target"],
    )
    def test_distinguishes_missing_digests_from_ineligible_paths(
        self,
        digests: dict[ProjectPathId, FileDigest | None],
        ineligible: list[ProjectPathId],
        expected: set[TaskIdentity],
    ) -> None:
        queue(FIRST, SECOND)

        rows = differing_current_tasks([REVIEW], digests=digests, ineligible=ineligible).unwrap()

        assert set(rows) == expected

    def test_ignores_obsolete_versions_and_unrequested_policies(self) -> None:
        queue(FIRST, FIRST.replace(policy=AUDIT))
        first, _ = read_tasks()
        seed_completed_result(first.id, "passed", None)
        deactivate_tasks(first.id)

        assert differing_current_tasks([REVIEW], digests={FIRST.target: None}, ineligible=[]).unwrap() == {}
        assert differing_current_tasks([], digests={}, ineligible=[FIRST.source]).unwrap() == {}

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = differing_current_tasks([REVIEW], digests={FIRST.target: None}, ineligible=[]).unwrap_err()
        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert error.reason
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestKnownPairs:
    @pytest.mark.parametrize("restricted", [False, True], ids=["unrestricted", "restricted"])
    def test_reads_pairs_in_one_statement(self, restricted: bool) -> None:
        third = SECOND.replace(source=ProjectPathId("@/other"))
        queue(FIRST, SECOND, third)
        paths = (
            [FIRST.source, FIRST.target, SECOND.target, FIRST.source, ProjectPathId("@/unknown")]
            if restricted
            else None
        )

        with single_task_statement(variable_limit=4):
            pairs = known_pairs(REVIEW, paths=paths).unwrap()

        assert pairs == {RelationPair(row.source, row.target) for row in (FIRST, SECOND, third)}

    def test_includes_obsolete_pairs_and_deduplicates_distinct_versions(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(policy=AUDIT))
        first, second, _ = read_tasks()
        seed_completed_result(first.id, "failed", "details")
        seed_completed_result(second.id, "passed", None)
        apply(
            policies=(),
            cutoff=TaskCutoff(0),
            deactivate=[TaskId(first.id), TaskId(second.id)],
            reactivate=(),
            enqueue=[FIRST.replace(target_digest=None)],
        ).unwrap()
        before = read_tasks()

        assert known_pairs(PolicyName("unknown"), paths=None).unwrap() == frozenset()
        assert known_pairs(REVIEW, paths=None).unwrap() == {
            RelationPair(FIRST.source, FIRST.target),
            RelationPair(SECOND.source, SECOND.target),
        }
        assert known_pairs(AUDIT, paths=None).unwrap() == {RelationPair(FIRST.source, FIRST.target)}
        assert known_pairs(REVIEW, paths=[]).unwrap() == frozenset()
        assert known_pairs(REVIEW, paths=[ProjectPathId("@/unknown")]).unwrap() == frozenset()
        assert known_pairs(REVIEW, paths=[SECOND.target]).unwrap() == {RelationPair(SECOND.source, SECOND.target)}
        assert known_pairs(REVIEW, paths=[FIRST.source, FIRST.target]).unwrap() == {
            RelationPair(FIRST.source, FIRST.target),
            RelationPair(SECOND.source, SECOND.target),
        }
        assert read_tasks() == before

    @pytest.mark.parametrize("paths", [None, [FIRST.target]])
    def test_reports_read_failure(self, unreadable_database: None, paths: list[ProjectPathId] | None) -> None:
        (error,) = known_pairs(REVIEW, paths=paths).unwrap_err()
        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert error.reason
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestFind:
    def test_matches_exact_ordered_paths_policy_and_digests(self) -> None:
        queue(FIRST)
        (original,) = read_tasks()

        with single_task_statement(variable_limit=6):
            assert find(FIRST).unwrap() == StoredTask(id=TaskId(original.id), status=PENDING)
        assert find(FIRST.replace(policy=AUDIT)).unwrap() is None
        assert find(FIRST.replace(source=FIRST.target, target=FIRST.source)).unwrap() is None
        assert find(FIRST.replace(source_digest=EMPTY)).unwrap() is None
        assert find(FIRST.replace(target_digest=None)).unwrap() is None
        assert read_tasks() == [original]

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = find(FIRST).unwrap_err()
        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert error.reason


class TestApply:
    def test_reactivating_a_task_does_not_restore_its_request(self, options: ProcessingOptions) -> None:
        queue(FIRST)
        (task,) = read_tasks()
        request = review(task.id)
        original = issue_action_request(request, options).unwrap()

        deactivate_tasks(task.id)
        assert find_action_request(original).unwrap() is None
        apply(policies=(), cutoff=TaskCutoff(0), deactivate=(), reactivate=[request.task_id], enqueue=()).unwrap()

        assert find_action_request(original).unwrap() is None
        assert issue_action_request(request, options).unwrap() != original

    def test_enqueues_in_supplied_order_with_one_catalog_for_all_words(self) -> None:
        pending = PolicyName("pending")

        queue(SECOND, FIRST, FIRST.replace(policy=pending))

        rows = read_tasks()
        assert [(row.policy, row.source, row.target, row.source_digest, row.target_digest) for row in rows] == [
            (REVIEW, SECOND.source, SECOND.target, None, None),
            (REVIEW, FIRST.source, FIRST.target, None, EMPTY),
            (pending, FIRST.source, FIRST.target, None, EMPTY),
        ]
        for row in rows:
            assert row.status == "pending"
            assert row.current
            assert row.report is None
            assert row.created_at == row.updated_at == row.queued_at
        with closing(sqlite3.connect(database_path())) as connection:
            (count,) = connection.execute("SELECT COUNT(*) FROM check_records WHERE check_id = status_id").fetchone()
            assert count == 1

    def test_never_reuses_deleted_id_for_same_inputs(self) -> None:
        queue(FIRST)
        (original,) = read_tasks()

        removed = apply(
            policies=[REVIEW],
            cutoff=TaskCutoff(original.updated_at + 1),
            deactivate=[TaskId(original.id)],
            reactivate=(),
            enqueue=(),
        ).unwrap()

        assert removed == 1
        assert read_tasks() == []
        queue(FIRST)
        (new,) = read_tasks()
        assert new.id != original.id

    @pytest.mark.parametrize("offset", [0, -1], ids=["same-time", "clock-moved-back"])
    def test_appends_reactivated_then_new_pending_tasks_after_hidden_survivors(
        self, mocker: MockerFixture, offset: int
    ) -> None:
        queue(FIRST, SECOND, FIRST.replace(policy=AUDIT))
        first, second, survivor = read_tasks()
        ids = UserList([TaskId(second.id), TaskId(first.id)])
        deactivate_tasks(*ids)
        now = first.created_at + offset
        mocker.patch("depmesh.storage.records.time.time_ns", return_value=now * 1000)

        removed = apply(
            policies=[REVIEW],
            cutoff=TaskCutoff(first.updated_at + 1),
            deactivate=(),
            reactivate=ids,
            enqueue=[FIRST.replace(target=ProjectPathId("@/new.py"))],
        ).unwrap()

        assert removed == 0
        stored = {row.id: row for row in read_tasks()}
        assert stored[survivor.id] == survivor
        fresh = stored[max(stored)]
        assert fresh.created_at == fresh.updated_at == now
        assert survivor.queued_at is not None and fresh.queued_at is not None
        assert survivor.queued_at < fresh.queued_at
        assert stored[first.id] == first._replace(queued_at=fresh.queued_at)
        assert stored[second.id] == second._replace(queued_at=fresh.queued_at)
        assert [
            row.task_id
            for row in task_details(
                [REVIEW, AUDIT], filters=TaskFilters(), selections=None, obsolete=False, limit=None
            ).unwrap()
        ] == [
            survivor.id,
            first.id,
            second.id,
            fresh.id,
        ]

    def test_reactivates_completed_task_without_changing_its_data(self) -> None:
        queue(FIRST)
        (pending,) = read_tasks()
        seed_completed_result(pending.id, "failed", "details")
        (original,) = read_tasks()
        task_id = TaskId(original.id)

        deactivate_tasks(task_id)

        assert read_tasks() == [original._replace(current=False)]
        assert current_tasks([REVIEW], paths=None).unwrap() == {}
        assert find(FIRST).unwrap() == StoredTask(id=task_id, status=TaskStatus("failed"))
        apply(policies=(), cutoff=TaskCutoff(0), deactivate=(), reactivate=[task_id], enqueue=()).unwrap()
        assert read_tasks() == [original]

    def test_failed_cleanup_rolls_back_mapping_changes_and_catalog_so_the_batch_can_be_retried(self) -> None:
        queue(FIRST)
        before = read_tasks()
        deactivate = [TaskId(before[0].id)]
        cutoff = TaskCutoff(before[0].updated_at + 1)
        db = get_database().unwrap()

        def authorize(action: int, table: str | None, *_: str | None) -> int:
            if action == sqlite3.SQLITE_DELETE and table == "check_records":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.conn.set_authorizer(authorize)
        try:
            result = apply(policies=[REVIEW], cutoff=cutoff, deactivate=deactivate, reactivate=(), enqueue=[SECOND])
        finally:
            db.conn.set_authorizer(None)

        (error,) = result.unwrap_err()
        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert error.reason
        assert read_tasks() == before
        catalog = get_catalog()
        assert SECOND.target not in catalog.ids
        assert SECOND.target not in catalog.words.values()
        with closing(sqlite3.connect(database_path())) as connection:
            assert connection.execute("SELECT id FROM catalog WHERE word = ?", (SECOND.target,)).fetchone() is None

        assert (
            apply(policies=[REVIEW], cutoff=cutoff, deactivate=deactivate, reactivate=(), enqueue=[SECOND]).unwrap()
            == 1
        )
        (replacement,) = read_tasks()
        assert replacement.id != before[0].id
        assert replacement.target == SECOND.target
        assert replacement.current
        assert replacement.status == "pending"
        assert catalog.words[catalog.ids[SECOND.target]] == SECOND.target

    def test_unexpected_failure_rolls_back_and_propagates(self, mocker: MockerFixture) -> None:
        def fail_after_insert(identities: Sequence[TaskIdentity], *, created_at: int, queued_at: int) -> None:
            _enqueue(identities, created_at=created_at, queued_at=queued_at)
            raise RuntimeError("interrupted")

        mocker.patch("depmesh.storage.records._enqueue", side_effect=fail_after_insert)

        with pytest.raises(RuntimeError, match="interrupted"):
            apply(policies=(), cutoff=TaskCutoff(0), deactivate=(), reactivate=(), enqueue=[FIRST])

        assert read_tasks() == []
        assert get_catalog().ids == {}
        assert get_catalog().words == {}


class TestDeleteTasks:
    def test_deletes_only_requests_for_removed_tasks(self, options: ProcessingOptions) -> None:
        queue(FIRST, SECOND)
        selected, other = read_tasks()
        removed = issue_action_request(review(selected.id), options).unwrap()
        retained = issue_action_request(review(other.id), options).unwrap()
        filters = TaskFilters(targets=frozenset({FIRST.target}))

        assert delete_tasks([REVIEW], filters=filters, selections=None, obsolete=False).unwrap() == 1

        assert find_action_request(removed).unwrap() is None
        assert find_action_request(retained).unwrap() is not None
        assert read_tasks() == [other]

    def test_counts_only_matching_tasks_and_removes_their_reports_and_mappings(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(policy=AUDIT), FIRST.replace(source=ProjectPathId("@/another")))
        first, _, _, _ = read_tasks()
        seed_completed_result(first.id, "failed", "details")
        before = read_tasks()
        selection = PolicyFileSelection(paths=frozenset({FIRST.source, FIRST.target}), match=EndpointMatch.source)
        filters = TaskFilters(targets=frozenset({FIRST.target}))

        assert (
            delete_tasks([REVIEW, REVIEW], filters=filters, selections={REVIEW: selection}, obsolete=False).unwrap()
            == 1
        )

        assert read_tasks() == [row for row in before if row.id != first.id]
        with closing(sqlite3.connect(database_path())) as connection:
            assert connection.execute("SELECT record_id FROM check_reports").fetchall() == []
            mapping = connection.execute("SELECT * FROM current_records WHERE record_id = ?", (first.id,)).fetchone()
            assert mapping is None

    def test_deletes_multiple_obsolete_versions_for_one_pair_without_removing_the_replacement(self) -> None:
        queue(FIRST, SECOND)
        versions: list[TaskId] = []
        for replacement in [FIRST.replace(target_digest=None), FIRST.replace(source_digest=EMPTY)]:
            (task,) = current_tasks([REVIEW], paths=[FIRST.target]).unwrap().values()
            task_id = task.id
            versions.append(task_id)
            seed_completed_result(task_id, " retired ", "details")
            apply(
                policies=(), cutoff=TaskCutoff(0), deactivate=[task_id], reactivate=(), enqueue=[replacement]
            ).unwrap()
        before = read_tasks()
        filters = TaskFilters(statuses=frozenset({TaskStatus(" retired ")}))

        assert [
            row.task_id
            for row in task_details(
                [REVIEW], filters=TaskFilters(), selections=None, obsolete=True, limit=None
            ).unwrap()
        ] == versions
        assert delete_tasks([REVIEW], filters=filters, selections=None, obsolete=True).unwrap() == 2
        assert delete_tasks([REVIEW], filters=filters, selections=None, obsolete=True).unwrap() == 0
        assert read_tasks() == [row for row in before if row.id not in versions]

    @pytest.mark.parametrize(
        "filters",
        [
            TaskFilters(statuses=frozenset({TaskStatus("unknown")})),
            TaskFilters(sources=frozenset({ProjectPathId("@/unknown")})),
            TaskFilters(targets=frozenset({ProjectPathId("@/unknown")})),
        ],
    )
    def test_unknown_values_do_not_widen_a_selection(self, filters: TaskFilters) -> None:
        queue(FIRST)
        before = read_tasks()

        assert delete_tasks([REVIEW], filters=filters, selections=None, obsolete=False).unwrap() == 0
        assert read_tasks() == before

    def test_interrupted_deletion_rolls_back_changes_and_can_be_retried(self) -> None:
        queue(FIRST, SECOND)
        seed_completed_result(read_tasks()[0].id, "failed", "details")
        before = read_tasks()
        with interrupt_after_first_change():
            result = delete_tasks([REVIEW], filters=TaskFilters(), selections=None, obsolete=False)

        (error,) = result.unwrap_err()
        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)
        assert read_tasks() == before
        assert delete_tasks([REVIEW], filters=TaskFilters(), selections=None, obsolete=False).unwrap() == 2
        assert read_tasks() == []


class TestDeleteTasksExcept:
    def test_interrupted_deletion_rolls_back_reports_and_queue_entries(self) -> None:
        queue(FIRST, SECOND)
        seed_completed_result(read_tasks()[0].id, "failed", "details")
        before = read_tasks()
        with interrupt_after_first_change():
            result = delete_tasks_except(())

        assert result.is_err(TaskDatabaseError)
        assert read_tasks() == before
        assert delete_tasks_except(()).unwrap() == 2
        assert read_tasks() == []
        with closing(sqlite3.connect(database_path())) as persisted:
            assert persisted.execute("SELECT record_id FROM check_reports").fetchall() == []
            assert persisted.execute("SELECT record_id FROM current_records").fetchall() == []

    def test_removes_current_and_obsolete_tasks_only_for_policies_outside_the_set(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(policy=AUDIT), SECOND.replace(policy=AUDIT))
        obsolete, completed, retained, _ = read_tasks()
        for row in [obsolete, completed, retained]:
            seed_completed_result(row.id, "failed", "details")
        apply(
            policies=(),
            cutoff=TaskCutoff(0),
            deactivate=[TaskId(obsolete.id), TaskId(retained.id)],
            reactivate=(),
            enqueue=[FIRST.replace(target_digest=None)],
        ).unwrap()
        before = read_tasks()

        assert delete_tasks_except([AUDIT, PolicyName("unknown")]).unwrap() == 3
        assert read_tasks() == [row for row in before if row.policy == AUDIT]
        assert delete_tasks_except([]).unwrap() == 2
        assert read_tasks() == []
        assert delete_tasks_except([]).unwrap() == 0

    def test_reports_database_failure(self, unreadable_database: None) -> None:
        (error,) = delete_tasks_except([]).unwrap_err()

        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestWrite:
    def test_commits_new_catalog_entries(self) -> None:
        def remember(db: Database) -> None:
            _id_for("result")

        _write(remember).unwrap()

        with closing(sqlite3.connect(database_path())) as connection:
            assert dict(connection.execute("SELECT word, id FROM catalog")) == get_catalog().ids
        assert "result" in get_catalog().ids

    @pytest.mark.parametrize("unexpected", [False, True])
    def test_rolls_back_uncommitted_catalog_entries(self, unexpected: bool) -> None:
        def interrupted(db: Database) -> None:
            _id_for("unsaved")
            if unexpected:
                raise RuntimeError("interrupted")
            raise sqlite3.DatabaseError("write rejected")

        if unexpected:
            with pytest.raises(RuntimeError, match="interrupted"):
                _write(interrupted)
        else:
            (error,) = _write(interrupted).unwrap_err()
            assert isinstance(error, TaskDatabaseError)
            assert error.reason == "write rejected"
        assert not get_catalog().ids
        with closing(sqlite3.connect(database_path())) as connection:
            assert not list(connection.execute("SELECT word FROM catalog"))


class TestQueueTimestamp:
    def test_ignores_obsolete_pending_and_current_completed_tasks(self) -> None:
        queue(FIRST, SECOND)
        obsolete, completed = read_tasks()
        seed_completed_result(completed.id, "passed", None)
        deactivate_tasks(obsolete.id)
        now = obsolete.updated_at - 1

        assert _queue_timestamp(get_database().unwrap(), now) == now

    @pytest.mark.parametrize(("offset", "expected"), [(-1, 1), (0, 1), (10, 10)])
    def test_appends_after_current_pending_tasks_or_uses_a_later_clock(self, offset: int, expected: int) -> None:
        queue(FIRST)
        (pending,) = read_tasks()
        assert pending.queued_at is not None
        now = pending.queued_at + offset

        assert _queue_timestamp(get_database().unwrap(), now) == pending.queued_at + expected


class TestUpdateResults:
    @pytest.mark.parametrize(("status", "report"), [("passed", "original"), ("failed", "replacement")])
    def test_status_or_report_changes_retire_only_the_affected_requests(
        self, options: ProcessingOptions, status: str, report: str
    ) -> None:
        queue(FIRST, SECOND)
        selected, other = read_tasks()
        seed_completed_result(selected.id, "failed", "original")
        removed = issue_action_request(review(selected.id), options).unwrap()
        retained = issue_action_request(review(other.id), options).unwrap()

        update_results({TaskId(selected.id): (TaskStatus(status), TaskReport(report))}).unwrap()

        assert find_action_request(removed).unwrap() is None
        assert find_action_request(retained).unwrap() is not None
        assert other in read_tasks()

    def test_completing_without_changes_consumes_only_the_selected_request(self, options: ProcessingOptions) -> None:
        queue(FIRST, FIRST.replace(policy=AUDIT))
        task, other = read_tasks()
        request = review(task.id)
        original = issue_action_request(request, options).unwrap()
        retained = issue_action_request(review(other.id), options).unwrap()

        update_results({}, completed_task=request.task_id).unwrap()

        assert find_action_request(retained).unwrap() is not None
        assert find_action_request(original).unwrap() is None
        assert issue_action_request(request, options).unwrap() != original
        assert read_tasks() == [task, other]

    def test_empty_batch_leaves_storage_unopened(self) -> None:
        update_results({}).unwrap()

        assert not database_path().exists()

    def test_persists_each_report_and_preserves_input_versions_and_creation_times(self) -> None:
        queue(FIRST, SECOND)
        first, second = read_tasks()
        changes = {
            TaskId(first.id): (TaskStatus(" needs review "), TaskReport("")),
            TaskId(second.id): (TaskStatus("failed"), TaskReport(" first\nsecond\n")),
        }

        update_results(changes).unwrap()

        stored = {row.id: row for row in read_tasks()}
        assert stored.keys() == changes.keys()
        for original in (first, second):
            row = stored[original.id]
            assert row.updated_at > original.updated_at
            status, report = changes[TaskId(row.id)]
            assert row == original._replace(status=status, report=report, updated_at=row.updated_at, queued_at=None)

    def test_replaces_a_report_and_advances_the_timestamp_even_if_the_clock_moves_back(
        self, mocker: MockerFixture
    ) -> None:
        queue(FIRST)
        (pending,) = read_tasks()
        seed_completed_result(pending.id, "failed", "original")
        (before,) = read_tasks()
        mocker.patch("depmesh.storage.records.time.time_ns", return_value=(before.updated_at - 1) * 1000)

        update_results({TaskId(before.id): (TaskStatus("failed"), TaskReport("new"))}).unwrap()

        (after,) = read_tasks()
        assert after.updated_at > before.updated_at
        assert after == before._replace(report="new", updated_at=after.updated_at)

    def test_requeues_in_id_order_after_all_survivors_even_when_the_clock_moves_back(
        self, mocker: MockerFixture
    ) -> None:
        queue(FIRST, SECOND)
        first, second = read_tasks()
        clock = mocker.patch("depmesh.storage.records.time.time_ns", return_value=(first.created_at + 10) * 1000)
        seed_completed_result(second.id, "failed", None)
        clock.return_value += 10_000
        seed_completed_result(first.id, "passed", "details")
        clock.return_value += 10_000
        queue(FIRST.replace(policy=AUDIT), SECOND.replace(policy=PolicyName("hidden")))
        before = {row.id: row for row in read_tasks()}
        survivors = [row for row in before.values() if row.status == PENDING]
        clock.return_value = (first.created_at - 1) * 1000

        update_results({TaskId(second.id): (PENDING, None), TaskId(first.id): (PENDING, None)}).unwrap()

        rows = {row.id: row for row in read_tasks()}
        assert [rows[row.id] for row in survivors] == survivors
        queued_at = rows[first.id].queued_at
        last_survivor = survivors[-1].queued_at
        assert queued_at is not None and last_survivor is not None
        assert queued_at > last_survivor
        for original in (first, second):
            assert rows[original.id] == original._replace(
                updated_at=before[original.id].updated_at + 1, queued_at=queued_at
            )
        ordered = task_details(
            [REVIEW, AUDIT, PolicyName("hidden")],
            filters=TaskFilters(),
            selections=None,
            obsolete=False,
            limit=None,
        ).unwrap()
        assert [row.task_id for row in ordered] == [survivors[0].id, survivors[1].id, first.id, second.id]

    def test_rolls_back_results_reports_requests_and_catalog_on_failure_and_can_retry(
        self, options: ProcessingOptions
    ) -> None:
        queue(FIRST, SECOND, FIRST.replace(policy=AUDIT))
        first, second, reset = read_tasks()
        seed_completed_result(reset.id, "failed", "old")
        request_id = issue_action_request(review(first.id), options).unwrap()
        before = read_tasks()
        changes: dict[TaskId, TaskUpdate] = {
            TaskId(reset.id): (PENDING, None),
            TaskId(first.id): (TaskStatus("waived"), None),
            TaskId(second.id): (TaskStatus("reviewed"), TaskReport("details")),
        }
        connection = get_database().unwrap().conn
        connection.set_authorizer(
            lambda action, table, *_: (
                sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_INSERT and table == "check_reports"
                else sqlite3.SQLITE_OK
            )
        )
        try:
            result = update_results(changes, completed_task=TaskId(first.id))
        finally:
            connection.set_authorizer(None)

        (error,) = result.unwrap_err()
        assert isinstance(error, TaskDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)
        assert read_tasks() == before
        assert find_action_request(request_id).unwrap() is not None
        for status in ("waived", "reviewed"):
            assert status not in get_catalog().ids
            assert status not in get_catalog().words.values()
        update_results(changes, completed_task=TaskId(first.id)).unwrap()
        assert find_action_request(request_id).unwrap() is None
        rows = read_tasks()
        assert {row.id: (row.status, row.report) for row in rows} == changes
        assert [row.id for row in rows if row.queued_at is not None] == [reset.id]


class TestEnqueue:
    def test_persists_separate_creation_and_queue_times_in_input_order(self) -> None:
        queue(FIRST)
        (original,) = read_tasks()
        assert original.queued_at is not None
        created_at = original.created_at - 1
        queued_at = original.queued_at + 1

        with get_database().unwrap().atomic():
            _enqueue(
                [SECOND.replace(policy=AUDIT), FIRST.replace(policy=AUDIT)], created_at=created_at, queued_at=queued_at
            )

        first, second, hidden = read_tasks()
        assert hidden == original
        assert [(row.target, row.created_at, row.updated_at, row.queued_at) for row in (first, second)] == [
            (SECOND.target, created_at, created_at, queued_at),
            (FIRST.target, created_at, created_at, queued_at),
        ]


class TestIdFor:
    def test_reuses_exact_words_within_and_across_transactions(self) -> None:
        words = ["review", "Review", " review ", "@/review"]
        db = get_database().unwrap()
        with db.atomic():
            ids = {word: _id_for(word) for word in words}
            assert len(set(ids.values())) == len(words)
            assert _id_for("review") == ids["review"]
            assert get_catalog().ids == ids
            assert get_catalog().words == {number: word for word, number in ids.items()}

        with db.atomic():
            assert {word: _id_for(word) for word in words} == ids
        assert dict(db.execute("SELECT word, id FROM catalog")) == ids


class TestGetCatalog:
    def test_loads_both_mappings_once_per_invocation(self) -> None:
        with closing(Storage()) as first, storage.scope(first):
            queue(FIRST)
            (pending,) = read_tasks()
            seed_completed_result(pending.id, " needs review ", None)
            original = get_catalog()
            assert set(original.ids) == {
                FIRST.policy,
                FIRST.source,
                FIRST.target,
                PENDING,
                " needs review ",
            }
            assert original.words == {number: word for word, number in original.ids.items()}
            assert get_catalog() is original

        connection = get_database().unwrap().conn
        statements: list[str] = []
        connection.set_trace_callback(statements.append)
        try:
            restored = get_catalog()
            assert get_catalog() is restored
        finally:
            connection.set_trace_callback(None)

        assert len(statements) == 1
        assert restored.ids == original.ids
        assert restored.words == original.words
        assert restored is not original
        assert find(FIRST).unwrap() == StoredTask(id=TaskId(pending.id), status=TaskStatus(" needs review "))
