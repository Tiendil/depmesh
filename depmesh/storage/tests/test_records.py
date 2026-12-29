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

from depmesh.checks import record_context
from depmesh.checks.entities import (
    PENDING,
    ActionRequest,
    ActionRequestId,
    CheckContext,
    CheckFileSelection,
    CheckName,
    CheckReport,
    CheckStatus,
    DirectorySelection,
    DispatchCount,
    JobCount,
    PairSelectionPolicy,
    ProcessingLimits,
    ProcessingOptions,
    RecordCutoff,
    RecordDetails,
    RecordDirectory,
    RecordFilters,
    RecordId,
    RecordIdentity,
    RecordLimit,
    RecordSelection,
    RecordUpdate,
)
from depmesh.checks.tests.make import make_processing_options
from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest, FilesetName, FileState, RelationId
from depmesh.storage.database import Storage, get_database, storage
from depmesh.storage.entities import StoredRecord
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.records import (
    _catalog_ids,
    _delete_obsolete_pending,
    _enqueue,
    _id_for,
    _matching_records,
    _queue_timestamp,
    _read_current_records,
    _selection_parameters,
    _write,
    apply,
    context_record_counts,
    current_record_counts,
    current_record_pairs,
    current_records,
    delete_records,
    delete_records_except,
    differing_current_records,
    find,
    find_action_request,
    get_catalog,
    issue_action_request,
    known_pairs,
    record_details,
    record_reports,
    update_results,
)
from depmesh.storage.tests.helpers import (
    database_path,
    deactivate_records,
    read_records,
    seed_completed_result,
    storage_scope,
)

__all__ = ["runtime_settings", "storage_scope"]

pytestmark = pytest.mark.usefixtures("runtime_settings", "project_settings", "storage_scope")

REVIEW = CheckName("review")
AUDIT = CheckName("audit")
EMPTY = FileDigest(hashlib.sha256(b"").digest())
FIRST = RecordIdentity(
    check=REVIEW,
    source=ProjectPathId("@/rules.md"),
    source_digest=None,
    target=ProjectPathId("@/app.py"),
    target_digest=EMPTY,
)
SECOND = FIRST.replace(target=ProjectPathId("@/worker.py"), target_digest=None)


def queue(*identities: RecordIdentity) -> None:
    apply(checks=(), cutoff=RecordCutoff(0), deactivate=(), reactivate=(), enqueue=identities).unwrap()


def review(record_id: int) -> ActionRequest:
    return ActionRequest(
        record_id=RecordId(record_id),
        text="Review the changes.",
        transitions=(CheckStatus("passed"), CheckStatus("failed")),
    )


@pytest.fixture
def options(project_settings: None) -> ProcessingOptions:
    return make_processing_options(project_config.get().config_path)


@pytest.fixture
def unreadable_database() -> Iterator[None]:
    queue(FIRST)
    before = read_records()
    db = get_database().unwrap()
    db.conn.set_authorizer(
        lambda action, *_: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ else sqlite3.SQLITE_OK
    )
    yield
    db.conn.set_authorizer(None)
    assert read_records() == before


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
def single_record_statement(*, variable_limit: int) -> Iterator[None]:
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


class TestCurrentRecords:
    @pytest.mark.parametrize("restricted", [False, True], ids=["unrestricted", "restricted"])
    def test_reads_multiple_checks_in_one_statement(self, restricted: bool) -> None:
        audit = SECOND.replace(check=AUDIT, source=ProjectPathId("@/audit.md"))
        other = FIRST.replace(source=ProjectPathId("@/other"), target=ProjectPathId("@/unrelated"))
        queue(FIRST, SECOND, audit, other)
        paths = [FIRST.source, FIRST.target, SECOND.target, ProjectPathId("@/unknown")] if restricted else None

        with single_record_statement(variable_limit=4):
            rows = current_records([REVIEW, AUDIT, REVIEW, CheckName("unknown")], paths=paths).unwrap()

        assert set(rows) == ({FIRST, SECOND, audit} if restricted else {FIRST, SECOND, audit, other})

    def test_scopes_current_identities_by_either_endpoint_and_check(self) -> None:
        other = SECOND.replace(source=ProjectPathId("@/other"))
        audit = FIRST.replace(check=AUDIT)
        queue(FIRST, SECOND, other, audit)
        before = read_records()

        assert current_records([REVIEW], paths=[]).unwrap() == {}
        assert current_records([REVIEW], paths=[ProjectPathId("@/unknown")]).unwrap() == {}
        assert set(current_records([REVIEW], paths=[FIRST.source]).unwrap()) == {FIRST, SECOND}
        assert set(current_records([REVIEW, AUDIT], paths=[FIRST.target]).unwrap()) == {FIRST, audit}
        assert set(current_records([REVIEW], paths=[FIRST.source, FIRST.target]).unwrap()) == {FIRST, SECOND}
        assert read_records() == before

    def test_returns_only_requested_current_identities(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT))
        first, second, _ = read_records()
        seed_completed_result(first.id, "failed", "details")
        before = read_records()

        assert current_records([], paths=None).unwrap() == {}
        active = current_records([REVIEW, CheckName("unknown")], paths=None).unwrap()

        assert active == {
            FIRST: StoredRecord(id=RecordId(first.id), status=CheckStatus("failed")),
            SECOND: StoredRecord(id=RecordId(second.id), status=PENDING),
        }
        assert read_records() == before

    @pytest.mark.parametrize("paths", [None, [FIRST.target]])
    def test_reports_read_failure(self, unreadable_database: None, paths: list[ProjectPathId] | None) -> None:
        (error,) = current_records([REVIEW], paths=paths).unwrap_err()
        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert error.reason
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestDeleteObsoletePending:
    @pytest.mark.parametrize("checks", [[], [CheckName("unknown")]])
    def test_no_known_checks_preserve_old_pending_records(self, checks: list[CheckName]) -> None:
        queue(FIRST)
        (pending,) = read_records()
        deactivate_records(pending.id)
        before = read_records()
        db = get_database().unwrap()

        with db.atomic():
            assert _delete_obsolete_pending(db, checks, RecordCutoff(pending.updated_at + 1)) == 0

        assert read_records() == before

    def test_removes_only_obsolete_pending_records_of_supplied_checks_before_cutoff(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT), SECOND.replace(check=AUDIT))
        obsolete, completed, other, _ = [RecordId(row.id) for row in read_records()]
        seed_completed_result(completed, "failed", "retained")
        deactivate_records(obsolete, completed, other)
        before = read_records()
        later = RecordCutoff(max(row.updated_at for row in before) + 1)
        db = get_database().unwrap()

        with db.atomic():
            assert _delete_obsolete_pending(db, [REVIEW], later) == 1

        assert read_records() == [row for row in before if row.id != obsolete]
        with db.atomic():
            assert _delete_obsolete_pending(db, [REVIEW, AUDIT], later) == 1
        assert read_records() == [row for row in before if row.id not in {obsolete, other}]

    def test_uses_the_last_update_after_a_reset_and_keeps_an_exact_cutoff_match(self) -> None:
        queue(FIRST, SECOND)
        reset, untouched = read_records()
        seed_completed_result(reset.id, "failed", "details")
        update_results({RecordId(reset.id): (PENDING, None)}).unwrap()
        deactivate_records(reset.id, untouched.id)
        _, updated = read_records()
        db = get_database().unwrap()

        with db.atomic():
            assert _delete_obsolete_pending(db, [REVIEW], RecordCutoff(updated.updated_at)) == 1

        assert read_records() == [updated]


class TestCurrentRecordPairs:
    def test_excludes_pairs_in_other_contexts_from_frontier_inputs(self) -> None:
        queue(FIRST)
        (original,) = read_records()
        with record_context.scope(CheckContext("other")):
            queue(SECOND)

        assert current_record_pairs([REVIEW]).unwrap() == {
            REVIEW: {RecordId(original.id): RelationPair(FIRST.source, FIRST.target)}
        }

    def test_returns_current_ids_and_canonical_endpoints_only_for_requested_checks(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT), FIRST.replace(check=CheckName("hidden")))
        obsolete, pending, completed, _ = read_records()
        seed_completed_result(obsolete.id, "failed", "retained")
        seed_completed_result(completed.id, "passed", "details")
        deactivate_records(obsolete.id)
        before = read_records()

        assert current_record_pairs([]).unwrap() == {}
        pairs = current_record_pairs([REVIEW, AUDIT, REVIEW, CheckName("unknown")]).unwrap()

        assert pairs == {
            REVIEW: {RecordId(pending.id): RelationPair(SECOND.source, SECOND.target)},
            AUDIT: {RecordId(completed.id): RelationPair(FIRST.source, FIRST.target)},
        }
        assert read_records() == before

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = current_record_pairs([REVIEW]).unwrap_err()

        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestSelectionParameters:
    def test_omits_unrestricted_and_unknown_checks(self) -> None:
        queue(FIRST)
        selections = {
            REVIEW: CheckFileSelection(paths=None, policy=PairSelectionPolicy.both),
            AUDIT: CheckFileSelection(paths=frozenset({FIRST.source}), policy=PairSelectionPolicy.either),
        }

        assert _selection_parameters(selections) == _selection_parameters(None)

    def test_keeps_empty_selections_distinct_from_unrestricted_checks(self) -> None:
        queue(FIRST, FIRST.replace(check=AUDIT))
        ids = get_catalog().ids
        selections = {
            REVIEW: CheckFileSelection(paths=frozenset({FIRST.target}), policy=PairSelectionPolicy.target),
            AUDIT: CheckFileSelection(
                paths=frozenset({ProjectPathId("@/unknown")}), policy=PairSelectionPolicy.source
            ),
        }

        parameters = _selection_parameters(selections)

        assert json.loads(parameters["paths_by_check"] or "null") == {
            str(ids[REVIEW]): [ids[FIRST.target]],
            str(ids[AUDIT]): [],
        }
        assert json.loads(parameters["source_only"] or "null") == [ids[AUDIT]]
        assert json.loads(parameters["target_only"] or "null") == [ids[REVIEW]]

    def test_shared_directories_keep_each_checks_policy(self) -> None:
        nested = ProjectPathId("@/src/sub/a.py")
        queue(FIRST.replace(source=nested), SECOND.replace(check=AUDIT, target=nested))
        ids = get_catalog().ids
        directory = ProjectPathId("@/src")
        selections = {
            REVIEW: DirectorySelection(directory=directory, policy=PairSelectionPolicy.source),
            AUDIT: DirectorySelection(directory=directory, policy=PairSelectionPolicy.target),
        }

        parameters = _selection_parameters(selections)

        assert json.loads(parameters["paths_by_check"] or "null") == {
            str(ids[REVIEW]): [ids[nested]],
            str(ids[AUDIT]): [ids[nested]],
        }
        assert json.loads(parameters["source_only"] or "null") == [ids[REVIEW]]
        assert json.loads(parameters["target_only"] or "null") == [ids[AUDIT]]


class TestMatchingRecords:
    def test_only_completed_results_strictly_before_the_cutoff_match(self, mocker: MockerFixture) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT), SECOND.replace(check=AUDIT))
        older, equal, newer, pending = read_records()
        cutoff = RecordCutoff(pending.updated_at + 10)
        clock = mocker.patch("depmesh.storage.records.time.time_ns")
        for row, offset in [(older, -1), (equal, 0), (newer, 1)]:
            clock.return_value = (cutoff + offset) * 1000
            seed_completed_result(row.id, " retired ", None)

        query, parameters = _matching_records(
            [REVIEW, AUDIT],
            RecordFilters(updated_before=cutoff),
            None,
            obsolete=False,
            select="SELECT id FROM matches",
        )

        assert list(get_database().unwrap().execute(query, parameters)) == [(older.id,)]

    def test_intersects_checks_with_filters_and_each_checks_selection(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(source=ProjectPathId("@/other")), FIRST.replace(check=AUDIT))
        first = read_records()[0]
        selection = CheckFileSelection(paths=frozenset({FIRST.target}), policy=PairSelectionPolicy.target)
        filters = RecordFilters(sources=frozenset({FIRST.source}))

        query, parameters = _matching_records(
            [REVIEW], filters, {REVIEW: selection}, obsolete=False, select="SELECT id FROM matches"
        )

        assert list(get_database().unwrap().execute(query, parameters)) == [(first.id,)]


class TestContextRecordCounts:
    def test_counts_all_versions_across_contexts_without_reading_reports(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT))
        completed, pending, _ = read_records()
        seed_completed_result(completed.id, "failed", "details")
        deactivate_records(completed.id, pending.id)
        with record_context.scope(CheckContext("review")):
            queue(FIRST)
        before = read_records()

        with forbid_report_reads():
            assert context_record_counts().unwrap() == {"test": 3, "review": 1}

        assert read_records() == before

    def test_omits_catalog_words_after_the_last_record_is_deleted(self) -> None:
        queue(FIRST)
        delete_records_except(()).unwrap()

        assert context_record_counts().unwrap() == {}

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = context_record_counts().unwrap_err()

        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestIssueActionRequest:
    @pytest.mark.parametrize("change", ["text", "order", "config"])
    def test_reuses_identical_requests_and_permanently_retires_replaced_ids(
        self, options: ProcessingOptions, change: str
    ) -> None:
        queue(FIRST)
        before = read_records()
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
        assert read_records() == before

    def test_failure_during_replacement_preserves_the_original_request(self, options: ProcessingOptions) -> None:
        with closing(Storage()) as first, storage.scope(first):
            queue(FIRST)
            (record,) = read_records()
            request = review(record.id)
            original = issue_action_request(request, options).unwrap()

            with interrupt_after_first_change():
                result = issue_action_request(request, options.replace(scan=True))

        assert result.is_err(CheckDatabaseError)
        saved = find_action_request(original).unwrap()
        assert saved is not None
        assert (saved.record_id, saved.options) == (record.id, options)
        assert read_records() == [record]


class TestFindActionRequest:
    @pytest.mark.parametrize(
        "files",
        [
            None,
            FilesetName("changes"),
            RecordDirectory(directory=ProjectPathId("@/")),
            frozenset({FIRST.source, FIRST.target}),
        ],
        ids=["configured", "named-fileset", "directory", "paths"],
    )
    def test_round_trips_processing_options_across_invocations(
        self, files: FilesetName | RecordDirectory | frozenset[ProjectPathId] | None, options: ProcessingOptions
    ) -> None:
        settings = options.replace(
            check_names=(AUDIT, REVIEW),
            relation_filters=(RelationId("docs"), RelationId("tests")),
            selection=RecordSelection(files=files, policy=PairSelectionPolicy.target),
            scan=True,
            limits=ProcessingLimits(
                at_most=RecordLimit(2),
                max_dispatches=DispatchCount(5),
                frontier=True,
                jobs=JobCount(3),
                launch_window=timedelta(days=2, microseconds=1),
            ),
        )
        with closing(Storage()) as first, storage.scope(first):
            queue(FIRST)
            (record,) = read_records()
            request_id = issue_action_request(review(record.id), settings).unwrap()

        saved = find_action_request(request_id).unwrap()

        assert saved is not None
        assert saved.record_id == record.id
        assert saved.options == settings
        assert issue_action_request(review(record.id), settings).unwrap() == request_id

    def test_selects_current_ids_across_contexts_without_changing_the_active_context(
        self, options: ProcessingOptions
    ) -> None:
        queue(FIRST)
        (original,) = read_records()
        first = issue_action_request(review(original.id), options).unwrap()
        context = CheckContext(" Review:ci/α ")
        with record_context.scope(context):
            queue(FIRST)
            (other,) = current_records([REVIEW], paths=None).unwrap().values()
            seed_completed_result(other.id, "failed", "details")
            second = issue_action_request(review(other.id), options).unwrap()
        before = read_records()

        with forbid_report_reads():
            primary = find_action_request(first).unwrap()
            secondary = find_action_request(second).unwrap()

        assert first != second
        assert primary is not None and (primary.context, primary.record_id) == ("test", original.id)
        assert secondary is not None and (secondary.context, secondary.record_id) == (context, other.id)
        assert record_context.get() == "test"
        assert read_records() == before

    @pytest.mark.parametrize("number", [1, 2**63, 10**30])
    def test_absent_id_does_not_create_catalog_entries(self, number: int) -> None:
        assert find_action_request(ActionRequestId.build(number)).unwrap() is None
        assert get_catalog().ids == {}

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = find_action_request(ActionRequestId.build(1)).unwrap_err()

        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestCurrentRecordCounts:
    def test_fetches_one_row_per_check_and_exact_status_without_reading_reports(self, mocker: MockerFixture) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT), SECOND.replace(check=AUDIT))
        seed_completed_result(read_records()[-1].id, " needs review ", "details")
        before = read_records()
        connection = get_database().unwrap().conn
        fetched = mocker.patch.object(connection, "row_factory", side_effect=lambda _, row: row)
        with forbid_report_reads():
            counts = current_record_counts(
                [AUDIT, REVIEW, REVIEW, CheckName("unknown")], filters=RecordFilters(), selections=None
            ).unwrap()

        assert counts == {REVIEW: {PENDING: 2}, AUDIT: {PENDING: 1, " needs review ": 1}}
        assert fetched.call_count == 3
        assert read_records() == before

    def test_counts_each_matching_record_once_and_omits_empty_groups(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT))
        selection = CheckFileSelection(
            paths=frozenset({FIRST.source, FIRST.target}), policy=PairSelectionPolicy.either
        )
        filters = RecordFilters(targets=frozenset({FIRST.target}))
        selections = {REVIEW: selection, AUDIT: selection.replace(paths=frozenset())}

        assert current_record_counts([REVIEW, AUDIT], filters=filters, selections=selections).unwrap() == {
            REVIEW: {PENDING: 1}
        }
        assert current_record_counts([], filters=RecordFilters(), selections=None).unwrap() == {}

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = current_record_counts([REVIEW], filters=RecordFilters(), selections=None).unwrap_err()

        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestRecordDetails:
    @pytest.mark.parametrize(
        ("policy", "indices"),
        [
            (PairSelectionPolicy.source, [0, 1]),
            (PairSelectionPolicy.target, [0, 2]),
            (PairSelectionPolicy.both, [0]),
            (PairSelectionPolicy.either, [0, 1, 2]),
        ],
    )
    def test_directory_selects_only_literal_stored_descendants_including_missing_files(
        self, policy: PairSelectionPolicy, indices: list[int]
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
        before = read_records()
        selection = DirectorySelection(directory=directory, policy=policy)

        rows = record_details(
            [REVIEW], filters=RecordFilters(), selections={REVIEW: selection}, obsolete=False, limit=None
        ).unwrap()

        assert [row.record_id for row in rows] == [before[i].id for i in indices]
        assert read_records() == before

    @pytest.mark.parametrize("obsolete", [False, True])
    @pytest.mark.parametrize("lookup", ["record", "source", "target"])
    def test_selective_lookup_skips_unrelated_pairs_in_the_same_check(self, lookup: str, obsolete: bool) -> None:
        queue(FIRST)
        (first,) = read_records()
        if obsolete:
            seed_completed_result(first.id, "failed", "details")
            deactivate_records(first.id)
        filters = {
            "record": RecordFilters(record_ids=frozenset({RecordId(first.id)})),
            "source": RecordFilters(sources=frozenset({FIRST.source})),
            "target": RecordFilters(targets=frozenset({FIRST.target})),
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
                (row,) = record_details(
                    [REVIEW], filters=filters, selections=None, obsolete=obsolete, limit=None
                ).unwrap()
            finally:
                connection.set_progress_handler(None, 0)
            assert row.record_id == first.id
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
        ("policy", "indices"),
        [
            (PairSelectionPolicy.source, [0, 1, 4]),
            (PairSelectionPolicy.target, [0, 2, 4]),
            (PairSelectionPolicy.both, [0, 4]),
            (PairSelectionPolicy.either, [0, 1, 2, 4]),
        ],
    )
    def test_fetches_only_matching_pairs_once_per_record(
        self, policy: PairSelectionPolicy, indices: list[int], mocker: MockerFixture
    ) -> None:
        other = ProjectPathId("@/other.md")
        same = FIRST.replace(target=FIRST.source, target_digest=None)
        queue(FIRST, SECOND, FIRST.replace(source=other), SECOND.replace(source=other), same)
        before = read_records()
        selection = CheckFileSelection(paths=frozenset({FIRST.source, FIRST.target}), policy=policy)
        fetched = mocker.patch.object(get_database().unwrap().conn, "row_factory", side_effect=lambda _, row: row)

        rows = record_details(
            [REVIEW, REVIEW],
            filters=RecordFilters(),
            selections={REVIEW: selection},
            obsolete=False,
            limit=None,
        ).unwrap()

        assert [row.record_id for row in rows] == [before[i].id for i in indices]
        assert fetched.call_count == len(indices)
        assert read_records() == before

    @pytest.mark.parametrize("paths", [frozenset(), frozenset({ProjectPathId("@/unknown")})])
    def test_empty_or_unknown_paths_restrict_only_their_own_check(self, paths: frozenset[ProjectPathId]) -> None:
        third = CheckName("third")
        queue(FIRST, FIRST.replace(check=AUDIT), FIRST.replace(check=third))
        selections = {
            REVIEW: CheckFileSelection(paths=paths, policy=PairSelectionPolicy.either),
            AUDIT: CheckFileSelection(paths=None, policy=PairSelectionPolicy.both),
        }

        rows = record_details(
            [third, REVIEW, AUDIT], filters=RecordFilters(), selections=selections, obsolete=False, limit=None
        ).unwrap()

        assert [row.check for row in rows] == [AUDIT, third]

    def test_intersects_each_checks_paths_with_explicit_filters_before_the_queue_limit(
        self, mocker: MockerFixture
    ) -> None:
        audit = FIRST.replace(check=AUDIT)
        queue(FIRST, SECOND, SECOND.replace(source=ProjectPathId("@/other")), SECOND.replace(check=AUDIT), audit)
        before = read_records()
        selections = {
            REVIEW: CheckFileSelection(paths=frozenset({SECOND.target}), policy=PairSelectionPolicy.target),
            AUDIT: CheckFileSelection(paths=frozenset({FIRST.source, FIRST.target}), policy=PairSelectionPolicy.both),
        }
        filters = RecordFilters(sources=frozenset({FIRST.source}), statuses=frozenset({PENDING}))
        fetched = mocker.patch.object(get_database().unwrap().conn, "row_factory", side_effect=lambda _, row: row)

        rows = record_details(
            [AUDIT, REVIEW], filters=filters, selections=selections, obsolete=False, limit=RecordLimit(3)
        ).unwrap()

        assert [row.record_id for row in rows] == [before[1].id, before[4].id]
        assert fetched.call_count == 2

    @pytest.mark.parametrize(("limit", "expected"), [(1, [REVIEW]), (2**64, [REVIEW, AUDIT])])
    def test_fetches_only_the_first_matching_records_in_queue_order(
        self, limit: int, expected: list[CheckName], mocker: MockerFixture
    ) -> None:
        queue(FIRST, SECOND, SECOND.replace(check=AUDIT))
        before = read_records()
        filters = RecordFilters(statuses=frozenset({PENDING}), targets=frozenset({SECOND.target}))
        fetched = mocker.patch.object(get_database().unwrap().conn, "row_factory", side_effect=lambda _, row: row)

        rows = record_details(
            [AUDIT, REVIEW], filters=filters, selections=None, obsolete=False, limit=RecordLimit(limit)
        ).unwrap()

        assert [(row.check, row.target) for row in rows] == [(check, SECOND.target) for check in expected]
        assert fetched.call_count == len(expected)
        assert read_records() == before

    def test_reads_stored_states_in_update_then_id_order_without_reports(self) -> None:
        audit = FIRST.replace(check=AUDIT, source_digest=EMPTY, target_digest=None)
        queue(FIRST, SECOND, audit)
        first, second, third = read_records()
        seed_completed_result(first.id, " needs review ", "details")
        before = read_records()

        with forbid_report_reads():
            rows = record_details(
                [AUDIT, REVIEW, AUDIT, CheckName("unknown")],
                filters=RecordFilters(),
                selections=None,
                obsolete=False,
                limit=None,
            ).unwrap()

        assert rows == [
            RecordDetails(
                record_id=RecordId(second.id),
                check=REVIEW,
                source=SECOND.source,
                target=SECOND.target,
                source_state=FileState.missing,
                target_state=FileState.missing,
                status=PENDING,
                report=None,
            ),
            RecordDetails(
                record_id=RecordId(third.id),
                check=AUDIT,
                source=audit.source,
                target=audit.target,
                source_state=FileState.present,
                target_state=FileState.missing,
                status=PENDING,
                report=None,
            ),
            RecordDetails(
                record_id=RecordId(first.id),
                check=REVIEW,
                source=FIRST.source,
                target=FIRST.target,
                source_state=FileState.missing,
                target_state=FileState.present,
                status=CheckStatus(" needs review "),
                report=None,
            ),
        ]
        assert read_records() == before

    def test_selects_only_requested_checks_and_versions_even_for_explicit_ids(self) -> None:
        queue(FIRST, FIRST.replace(check=AUDIT))
        first, second = read_records()
        seed_completed_result(first.id, "failed", "retained")
        apply(
            checks=(),
            cutoff=RecordCutoff(0),
            deactivate=[RecordId(first.id)],
            reactivate=(),
            enqueue=[FIRST.replace(target_digest=None)],
        ).unwrap()
        filters = RecordFilters(record_ids=frozenset({RecordId(first.id), RecordId(second.id)}))
        before = read_records()

        assert record_details([], filters=RecordFilters(), selections=None, obsolete=False, limit=None).unwrap() == []
        assert record_details([REVIEW], filters=filters, selections=None, obsolete=False, limit=None).unwrap() == []
        with forbid_report_reads():
            (obsolete,) = record_details(
                [REVIEW], filters=filters, selections=None, obsolete=True, limit=None
            ).unwrap()
        assert (obsolete.record_id, obsolete.status, obsolete.report) == (first.id, "failed", None)
        assert (obsolete.source_state, obsolete.target_state) == (FileState.missing, FileState.present)
        (replacement,) = record_details(
            [REVIEW], filters=RecordFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()
        assert replacement.record_id not in {first.id, second.id}
        assert replacement.status == PENDING
        assert replacement.report is None
        assert read_records() == before

    def test_intersects_filters_and_matches_exact_values_within_each_filter(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(source=ProjectPathId("@/another.md")), FIRST.replace(check=AUDIT))
        first, second, other, audit = read_records()
        seed_completed_result(first.id, " REVIEW ", "details")
        filters = RecordFilters(
            record_ids=frozenset({RecordId(first.id), RecordId(second.id), RecordId(other.id)}),
            statuses=frozenset({PENDING, CheckStatus(" REVIEW ")}),
            sources=frozenset({FIRST.source, ProjectPathId("@/unknown")}),
            targets=frozenset({FIRST.target, SECOND.target}),
        )
        before = read_records()

        def ids(selected: RecordFilters) -> list[int]:
            return [
                row.record_id
                for row in record_details(
                    [REVIEW, AUDIT], filters=selected, selections=None, obsolete=False, limit=None
                ).unwrap()
            ]

        assert ids(filters) == [second.id, first.id]
        assert ids(filters.replace(statuses=frozenset({PENDING}))) == [second.id]
        assert ids(filters.replace(statuses=frozenset({CheckStatus("REVIEW"), CheckStatus(" review ")}))) == []
        assert ids(filters.replace(targets=frozenset({FIRST.target}))) == [first.id]
        assert ids(filters.replace(sources=frozenset({ProjectPathId(other.source)}))) == [other.id]
        assert ids(filters.replace(sources=frozenset({FIRST.target}))) == []
        assert ids(filters.replace(sources=frozenset({ProjectPathId("@/unknown")}))) == []
        assert ids(filters.replace(targets=frozenset({ProjectPathId("@/unknown")}))) == []
        assert ids(filters.replace(targets=frozenset({FIRST.source}))) == []
        assert ids(filters.replace(record_ids=frozenset({RecordId(audit.id)}))) == [audit.id]
        assert ids(filters.replace(record_ids=frozenset({RecordId(10**30)}))) == []
        assert read_records() == before

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = record_details(
            [REVIEW], filters=RecordFilters(), selections=None, obsolete=False, limit=None
        ).unwrap_err()

        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestRecordReports:
    def test_ignores_requested_ids_from_other_contexts(self) -> None:
        queue(FIRST)
        (first,) = read_records()
        seed_completed_result(first.id, "failed", "original")
        with record_context.scope(CheckContext("other")):
            queue(FIRST)
            (other,) = record_details(
                [REVIEW], filters=RecordFilters(), selections=None, obsolete=False, limit=None
            ).unwrap()
            seed_completed_result(other.record_id, "failed", "other")
        original = RecordId(first.id)

        assert record_reports([original, other.record_id]).unwrap() == {original: "original"}

    def test_fetches_only_existing_reports_for_requested_current_and_obsolete_ids(self, mocker: MockerFixture) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT), SECOND.replace(check=AUDIT))
        obsolete, empty, absent, excluded = [RecordId(row.id) for row in read_records()]
        seed_completed_result(obsolete, "failed", " details\nsecond line ")
        seed_completed_result(empty, "passed", "")
        seed_completed_result(absent, "passed", None)
        seed_completed_result(excluded, "failed", "excluded")
        deactivate_records(obsolete)
        before = read_records()
        fetched = mocker.patch.object(get_database().unwrap().conn, "row_factory", side_effect=lambda _, row: row)

        with single_record_statement(variable_limit=4):
            reports = record_reports([empty, absent, obsolete, empty, RecordId(10**30)]).unwrap()

        assert reports == {obsolete: " details\nsecond line ", empty: ""}
        assert fetched.call_count == 2
        assert read_records() == before

    def test_empty_batch_leaves_storage_unopened(self) -> None:
        assert record_reports([]).unwrap() == {}
        assert not database_path().exists()

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = record_reports([RecordId(read_records()[0].id)]).unwrap_err()

        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestReadCurrentRecords:
    def test_scopes_endpoints_by_the_versions_to_exclude(self) -> None:
        queue(FIRST, SECOND)
        paths = {FIRST.source: "", FIRST.target: EMPTY.hex().upper(), SECOND.target: None}

        assert set(_read_current_records([REVIEW], None).unwrap()) == {FIRST, SECOND}
        assert set(_read_current_records([REVIEW], paths).unwrap()) == {SECOND}


class TestDifferingCurrentRecords:
    def test_filters_and_deduplicates_before_fetching_rows(self, mocker: MockerFixture) -> None:
        audit = FIRST.replace(check=AUDIT, source_digest=EMPTY)
        unchanged = SECOND.replace(source_digest=EMPTY)
        queue(FIRST, audit, unchanged, FIRST.replace(check=CheckName("hidden")))
        first, second, _, _ = read_records()
        seed_completed_result(first.id, "failed", "details")
        before = read_records()
        digests = {FIRST.source: EMPTY, FIRST.target: None, SECOND.target: None, ProjectPathId("@/unknown"): None}
        fetched = mocker.patch.object(get_database().unwrap().conn, "row_factory", side_effect=lambda _, row: row)

        with single_record_statement(variable_limit=4):
            rows = differing_current_records(
                [REVIEW, AUDIT, REVIEW, CheckName("unknown")], digests=digests, ineligible=[]
            ).unwrap()

        assert rows == {
            FIRST: StoredRecord(id=RecordId(first.id), status=CheckStatus("failed")),
            audit: StoredRecord(id=RecordId(second.id), status=PENDING),
        }
        assert fetched.call_count == len(rows)
        assert read_records() == before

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
        expected: set[RecordIdentity],
    ) -> None:
        queue(FIRST, SECOND)

        rows = differing_current_records([REVIEW], digests=digests, ineligible=ineligible).unwrap()

        assert set(rows) == expected

    def test_ignores_obsolete_versions_and_unrequested_checks(self) -> None:
        queue(FIRST, FIRST.replace(check=AUDIT))
        first, _ = read_records()
        seed_completed_result(first.id, "passed", None)
        deactivate_records(first.id)

        assert differing_current_records([REVIEW], digests={FIRST.target: None}, ineligible=[]).unwrap() == {}
        assert differing_current_records([], digests={}, ineligible=[FIRST.source]).unwrap() == {}

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = differing_current_records([REVIEW], digests={FIRST.target: None}, ineligible=[]).unwrap_err()
        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert error.reason
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestKnownPairs:
    def test_excludes_history_from_other_contexts(self) -> None:
        queue(FIRST)
        (first,) = read_records()
        deactivate_records(first.id)
        with record_context.scope(CheckContext("other")):
            queue(SECOND)

            assert known_pairs(REVIEW, paths=None).unwrap() == {RelationPair(SECOND.source, SECOND.target)}
        assert known_pairs(REVIEW, paths=None).unwrap() == {RelationPair(FIRST.source, FIRST.target)}

    @pytest.mark.parametrize("restricted", [False, True], ids=["unrestricted", "restricted"])
    def test_reads_pairs_in_one_statement(self, restricted: bool) -> None:
        third = SECOND.replace(source=ProjectPathId("@/other"))
        queue(FIRST, SECOND, third)
        paths = (
            [FIRST.source, FIRST.target, SECOND.target, FIRST.source, ProjectPathId("@/unknown")]
            if restricted
            else None
        )

        with single_record_statement(variable_limit=4):
            pairs = known_pairs(REVIEW, paths=paths).unwrap()

        assert pairs == {RelationPair(row.source, row.target) for row in (FIRST, SECOND, third)}

    def test_includes_obsolete_pairs_and_deduplicates_distinct_versions(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT))
        first, second, _ = read_records()
        seed_completed_result(first.id, "failed", "details")
        seed_completed_result(second.id, "passed", None)
        apply(
            checks=(),
            cutoff=RecordCutoff(0),
            deactivate=[RecordId(first.id), RecordId(second.id)],
            reactivate=(),
            enqueue=[FIRST.replace(target_digest=None)],
        ).unwrap()
        before = read_records()

        assert known_pairs(CheckName("unknown"), paths=None).unwrap() == frozenset()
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
        assert read_records() == before

    @pytest.mark.parametrize("paths", [None, [FIRST.target]])
    def test_reports_read_failure(self, unreadable_database: None, paths: list[ProjectPathId] | None) -> None:
        (error,) = known_pairs(REVIEW, paths=paths).unwrap_err()
        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert error.reason
        assert isinstance(error.cause, sqlite3.DatabaseError)


class TestFind:
    def test_matches_exact_ordered_paths_check_and_digests(self) -> None:
        queue(FIRST)
        (original,) = read_records()

        with single_record_statement(variable_limit=6):
            assert find(FIRST).unwrap() == StoredRecord(id=RecordId(original.id), status=PENDING)
        assert find(FIRST.replace(check=AUDIT)).unwrap() is None
        assert find(FIRST.replace(source=FIRST.target, target=FIRST.source)).unwrap() is None
        assert find(FIRST.replace(source_digest=EMPTY)).unwrap() is None
        assert find(FIRST.replace(target_digest=None)).unwrap() is None
        assert read_records() == [original]

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = find(FIRST).unwrap_err()
        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert error.reason


class TestApply:
    def test_reactivating_a_record_does_not_restore_its_request(self, options: ProcessingOptions) -> None:
        queue(FIRST)
        (record,) = read_records()
        request = review(record.id)
        original = issue_action_request(request, options).unwrap()

        deactivate_records(record.id)
        assert find_action_request(original).unwrap() is None
        apply(checks=(), cutoff=RecordCutoff(0), deactivate=(), reactivate=[request.record_id], enqueue=()).unwrap()

        assert find_action_request(original).unwrap() is None
        assert issue_action_request(request, options).unwrap() != original

    def test_ignores_changes_to_current_mappings_from_other_contexts(self) -> None:
        queue(FIRST, SECOND)
        current, obsolete = read_records()
        deactivate_records(obsolete.id)
        with record_context.scope(CheckContext("other")):
            queue(FIRST.replace(check=AUDIT))
            before = read_records()

            apply(
                checks=(),
                cutoff=RecordCutoff(0),
                deactivate=[RecordId(current.id)],
                reactivate=[RecordId(obsolete.id)],
                enqueue=(),
            ).unwrap()

        assert read_records() == before

    def test_enqueues_in_supplied_order_with_one_catalog_for_all_words(self) -> None:
        pending = CheckName("pending")

        queue(SECOND, FIRST, FIRST.replace(check=pending))

        rows = read_records()
        assert [(row.check, row.source, row.target, row.source_digest, row.target_digest) for row in rows] == [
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
        (original,) = read_records()

        removed = apply(
            checks=[REVIEW],
            cutoff=RecordCutoff(original.updated_at + 1),
            deactivate=[RecordId(original.id)],
            reactivate=(),
            enqueue=(),
        ).unwrap()

        assert removed == 1
        assert read_records() == []
        queue(FIRST)
        (new,) = read_records()
        assert new.id != original.id

    @pytest.mark.parametrize("offset", [0, -1], ids=["same-time", "clock-moved-back"])
    def test_appends_reactivated_then_new_pending_records_after_hidden_survivors(
        self, mocker: MockerFixture, offset: int
    ) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT))
        first, second, survivor = read_records()
        ids = UserList([RecordId(second.id), RecordId(first.id)])
        deactivate_records(*ids)
        now = first.created_at + offset
        mocker.patch("depmesh.storage.records.time.time_ns", return_value=now * 1000)

        removed = apply(
            checks=[REVIEW],
            cutoff=RecordCutoff(first.updated_at + 1),
            deactivate=(),
            reactivate=ids,
            enqueue=[FIRST.replace(target=ProjectPathId("@/new.py"))],
        ).unwrap()

        assert removed == 0
        stored = {row.id: row for row in read_records()}
        assert stored[survivor.id] == survivor
        fresh = stored[max(stored)]
        assert fresh.created_at == fresh.updated_at == now
        assert survivor.queued_at is not None and fresh.queued_at is not None
        assert survivor.queued_at < fresh.queued_at
        assert stored[first.id] == first._replace(queued_at=fresh.queued_at)
        assert stored[second.id] == second._replace(queued_at=fresh.queued_at)
        assert [
            row.record_id
            for row in record_details(
                [REVIEW, AUDIT], filters=RecordFilters(), selections=None, obsolete=False, limit=None
            ).unwrap()
        ] == [
            survivor.id,
            first.id,
            second.id,
            fresh.id,
        ]

    def test_reactivates_completed_record_without_changing_its_data(self) -> None:
        queue(FIRST)
        (pending,) = read_records()
        seed_completed_result(pending.id, "failed", "details")
        (original,) = read_records()
        record_id = RecordId(original.id)

        deactivate_records(record_id)

        assert read_records() == [original._replace(current=False)]
        assert current_records([REVIEW], paths=None).unwrap() == {}
        assert find(FIRST).unwrap() == StoredRecord(id=record_id, status=CheckStatus("failed"))
        apply(checks=(), cutoff=RecordCutoff(0), deactivate=(), reactivate=[record_id], enqueue=()).unwrap()
        assert read_records() == [original]

    def test_failed_cleanup_rolls_back_mapping_changes_and_catalog_so_the_batch_can_be_retried(self) -> None:
        queue(FIRST)
        before = read_records()
        deactivate = [RecordId(before[0].id)]
        cutoff = RecordCutoff(before[0].updated_at + 1)
        db = get_database().unwrap()

        def authorize(action: int, table: str | None, *_: str | None) -> int:
            if action == sqlite3.SQLITE_DELETE and table == "check_records":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.conn.set_authorizer(authorize)
        try:
            result = apply(checks=[REVIEW], cutoff=cutoff, deactivate=deactivate, reactivate=(), enqueue=[SECOND])
        finally:
            db.conn.set_authorizer(None)

        (error,) = result.unwrap_err()
        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert error.reason
        assert read_records() == before
        catalog = get_catalog()
        assert SECOND.target not in catalog.ids
        assert SECOND.target not in catalog.words.values()
        with closing(sqlite3.connect(database_path())) as connection:
            assert connection.execute("SELECT id FROM catalog WHERE word = ?", (SECOND.target,)).fetchone() is None

        assert (
            apply(checks=[REVIEW], cutoff=cutoff, deactivate=deactivate, reactivate=(), enqueue=[SECOND]).unwrap() == 1
        )
        (replacement,) = read_records()
        assert replacement.id != before[0].id
        assert replacement.target == SECOND.target
        assert replacement.current
        assert replacement.status == "pending"
        assert catalog.words[catalog.ids[SECOND.target]] == SECOND.target

    def test_unexpected_failure_rolls_back_and_propagates(self, mocker: MockerFixture) -> None:
        def fail_after_insert(identities: Sequence[RecordIdentity], *, created_at: int, queued_at: int) -> None:
            _enqueue(identities, created_at=created_at, queued_at=queued_at)
            raise RuntimeError("interrupted")

        mocker.patch("depmesh.storage.records._enqueue", side_effect=fail_after_insert)

        with pytest.raises(RuntimeError, match="interrupted"):
            apply(checks=(), cutoff=RecordCutoff(0), deactivate=(), reactivate=(), enqueue=[FIRST])

        assert read_records() == []
        assert get_catalog().ids == {}
        assert get_catalog().words == {}


class TestDeleteRecords:
    def test_deletes_only_requests_for_removed_records(self, options: ProcessingOptions) -> None:
        queue(FIRST, SECOND)
        selected, other = read_records()
        removed = issue_action_request(review(selected.id), options).unwrap()
        retained = issue_action_request(review(other.id), options).unwrap()
        filters = RecordFilters(targets=frozenset({FIRST.target}))

        assert delete_records([REVIEW], filters=filters, selections=None, obsolete=False).unwrap() == 1

        assert find_action_request(removed).unwrap() is None
        assert find_action_request(retained).unwrap() is not None
        assert read_records() == [other]

    def test_counts_only_matching_records_and_removes_their_reports_and_mappings(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT), FIRST.replace(source=ProjectPathId("@/another")))
        first, _, _, _ = read_records()
        seed_completed_result(first.id, "failed", "details")
        before = read_records()
        selection = CheckFileSelection(
            paths=frozenset({FIRST.source, FIRST.target}), policy=PairSelectionPolicy.source
        )
        filters = RecordFilters(targets=frozenset({FIRST.target}))

        assert (
            delete_records([REVIEW, REVIEW], filters=filters, selections={REVIEW: selection}, obsolete=False).unwrap()
            == 1
        )

        assert read_records() == [row for row in before if row.id != first.id]
        with closing(sqlite3.connect(database_path())) as connection:
            assert connection.execute("SELECT record_id FROM check_reports").fetchall() == []
            mapping = connection.execute("SELECT * FROM current_records WHERE record_id = ?", (first.id,)).fetchone()
            assert mapping is None

    def test_deletes_multiple_obsolete_versions_for_one_pair_without_removing_the_replacement(self) -> None:
        queue(FIRST, SECOND)
        versions: list[RecordId] = []
        for replacement in [FIRST.replace(target_digest=None), FIRST.replace(source_digest=EMPTY)]:
            (record,) = current_records([REVIEW], paths=[FIRST.target]).unwrap().values()
            record_id = record.id
            versions.append(record_id)
            seed_completed_result(record_id, " retired ", "details")
            apply(
                checks=(), cutoff=RecordCutoff(0), deactivate=[record_id], reactivate=(), enqueue=[replacement]
            ).unwrap()
        before = read_records()
        filters = RecordFilters(statuses=frozenset({CheckStatus(" retired ")}))

        assert [
            row.record_id
            for row in record_details(
                [REVIEW], filters=RecordFilters(), selections=None, obsolete=True, limit=None
            ).unwrap()
        ] == versions
        assert delete_records([REVIEW], filters=filters, selections=None, obsolete=True).unwrap() == 2
        assert delete_records([REVIEW], filters=filters, selections=None, obsolete=True).unwrap() == 0
        assert read_records() == [row for row in before if row.id not in versions]

    @pytest.mark.parametrize(
        "filters",
        [
            RecordFilters(statuses=frozenset({CheckStatus("unknown")})),
            RecordFilters(sources=frozenset({ProjectPathId("@/unknown")})),
            RecordFilters(targets=frozenset({ProjectPathId("@/unknown")})),
        ],
    )
    def test_unknown_values_do_not_widen_a_selection(self, filters: RecordFilters) -> None:
        queue(FIRST)
        before = read_records()

        assert delete_records([REVIEW], filters=filters, selections=None, obsolete=False).unwrap() == 0
        assert read_records() == before

    def test_interrupted_deletion_rolls_back_changes_and_can_be_retried(self) -> None:
        queue(FIRST, SECOND)
        seed_completed_result(read_records()[0].id, "failed", "details")
        before = read_records()
        with interrupt_after_first_change():
            result = delete_records([REVIEW], filters=RecordFilters(), selections=None, obsolete=False)

        (error,) = result.unwrap_err()
        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)
        assert read_records() == before
        assert delete_records([REVIEW], filters=RecordFilters(), selections=None, obsolete=False).unwrap() == 2
        assert read_records() == []


class TestDeleteRecordsExcept:
    def test_interrupted_context_deletion_rolls_back_reports_and_queue_entries(self) -> None:
        queue(FIRST, SECOND)
        seed_completed_result(read_records()[0].id, "failed", "details")
        before = read_records()
        with interrupt_after_first_change():
            result = delete_records_except(())

        assert result.is_err(CheckDatabaseError)
        assert read_records() == before
        assert delete_records_except(()).unwrap() == 2
        assert read_records() == []
        with closing(sqlite3.connect(database_path())) as persisted:
            assert persisted.execute("SELECT record_id FROM check_reports").fetchall() == []
            assert persisted.execute("SELECT record_id FROM current_records").fetchall() == []

    def test_removes_current_and_obsolete_records_only_for_checks_outside_the_set(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT), SECOND.replace(check=AUDIT))
        obsolete, completed, retained, _ = read_records()
        for row in [obsolete, completed, retained]:
            seed_completed_result(row.id, "failed", "details")
        apply(
            checks=(),
            cutoff=RecordCutoff(0),
            deactivate=[RecordId(obsolete.id), RecordId(retained.id)],
            reactivate=(),
            enqueue=[FIRST.replace(target_digest=None)],
        ).unwrap()
        before = read_records()

        assert delete_records_except([AUDIT, CheckName("unknown")]).unwrap() == 3
        assert read_records() == [row for row in before if row.check == AUDIT]
        assert delete_records_except([]).unwrap() == 2
        assert read_records() == []
        assert delete_records_except([]).unwrap() == 0

    def test_reports_database_failure(self, unreadable_database: None) -> None:
        (error,) = delete_records_except([]).unwrap_err()

        assert isinstance(error, CheckDatabaseError)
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
            assert isinstance(error, CheckDatabaseError)
            assert error.reason == "write rejected"
        assert not get_catalog().ids
        with closing(sqlite3.connect(database_path())) as connection:
            assert not list(connection.execute("SELECT word FROM catalog"))


class TestQueueTimestamp:
    def test_ignores_pending_records_in_other_contexts(self) -> None:
        queue(FIRST)
        (pending,) = read_records()
        now = pending.created_at - 1
        with record_context.scope(CheckContext("other")):
            queue(SECOND)
            (other,) = record_details(
                [REVIEW], filters=RecordFilters(), selections=None, obsolete=False, limit=None
            ).unwrap()
            seed_completed_result(other.record_id, "passed", None)
            assert _queue_timestamp(get_database().unwrap(), now) == now

    def test_ignores_obsolete_pending_and_current_completed_records(self) -> None:
        queue(FIRST, SECOND)
        obsolete, completed = read_records()
        seed_completed_result(completed.id, "passed", None)
        deactivate_records(obsolete.id)
        now = obsolete.updated_at - 1

        assert _queue_timestamp(get_database().unwrap(), now) == now

    @pytest.mark.parametrize(("offset", "expected"), [(-1, 1), (0, 1), (10, 10)])
    def test_appends_after_current_pending_records_or_uses_a_later_clock(self, offset: int, expected: int) -> None:
        queue(FIRST)
        (pending,) = read_records()
        assert pending.queued_at is not None
        now = pending.queued_at + offset

        assert _queue_timestamp(get_database().unwrap(), now) == pending.queued_at + expected


class TestUpdateResults:
    @pytest.mark.parametrize(("status", "report"), [("passed", "original"), ("failed", "replacement")])
    def test_status_or_report_changes_retire_only_the_affected_requests(
        self, options: ProcessingOptions, status: str, report: str
    ) -> None:
        queue(FIRST, SECOND)
        selected, other = read_records()
        seed_completed_result(selected.id, "failed", "original")
        removed = issue_action_request(review(selected.id), options).unwrap()
        retained = issue_action_request(review(other.id), options).unwrap()

        update_results({RecordId(selected.id): (CheckStatus(status), CheckReport(report))}).unwrap()

        assert find_action_request(removed).unwrap() is None
        assert find_action_request(retained).unwrap() is not None
        assert other in read_records()

    def test_completing_without_changes_consumes_only_a_request_in_the_active_context(
        self, options: ProcessingOptions
    ) -> None:
        queue(FIRST)
        (record,) = read_records()
        request = review(record.id)
        original = issue_action_request(request, options).unwrap()

        with record_context.scope(CheckContext("other")):
            update_results({}, completed_record=request.record_id).unwrap()
        assert find_action_request(original).unwrap() is not None
        update_results({}, completed_record=request.record_id).unwrap()

        assert find_action_request(original).unwrap() is None
        assert issue_action_request(request, options).unwrap() != original
        assert read_records() == [record]

    @pytest.mark.parametrize(
        ("status", "report"), [(PENDING, None), (CheckStatus("passed"), CheckReport("replacement"))]
    )
    def test_preserves_other_contexts_even_when_addressed_by_id(
        self, status: CheckStatus, report: CheckReport | None
    ) -> None:
        queue(FIRST)
        (pending,) = read_records()
        seed_completed_result(pending.id, "failed", "original")
        (original,) = read_records()
        with record_context.scope(CheckContext("other")):
            queue(FIRST)
            (other,) = record_details(
                [REVIEW], filters=RecordFilters(), selections=None, obsolete=False, limit=None
            ).unwrap()
            seed_completed_result(other.record_id, "failed", "other")

            update_results({RecordId(original.id): (status, report), other.record_id: (status, report)}).unwrap()

        stored = {row.id: row for row in read_records()}
        assert stored[original.id] == original
        changed = stored[other.record_id]
        assert (changed.status, changed.report) == (status, report)
        assert (changed.queued_at is not None) == (status == PENDING)

    def test_empty_batch_leaves_storage_unopened(self) -> None:
        update_results({}).unwrap()

        assert not database_path().exists()

    def test_persists_each_report_and_preserves_input_versions_and_creation_times(self) -> None:
        queue(FIRST, SECOND)
        first, second = read_records()
        changes = {
            RecordId(first.id): (CheckStatus(" needs review "), CheckReport("")),
            RecordId(second.id): (CheckStatus("failed"), CheckReport(" first\nsecond\n")),
        }

        update_results(changes).unwrap()

        stored = {row.id: row for row in read_records()}
        assert stored.keys() == changes.keys()
        for original in (first, second):
            row = stored[original.id]
            assert row.updated_at > original.updated_at
            status, report = changes[RecordId(row.id)]
            assert row == original._replace(status=status, report=report, updated_at=row.updated_at, queued_at=None)

    def test_replaces_a_report_and_advances_the_timestamp_even_if_the_clock_moves_back(
        self, mocker: MockerFixture
    ) -> None:
        queue(FIRST)
        (pending,) = read_records()
        seed_completed_result(pending.id, "failed", "original")
        (before,) = read_records()
        mocker.patch("depmesh.storage.records.time.time_ns", return_value=(before.updated_at - 1) * 1000)

        update_results({RecordId(before.id): (CheckStatus("failed"), CheckReport("new"))}).unwrap()

        (after,) = read_records()
        assert after.updated_at > before.updated_at
        assert after == before._replace(report="new", updated_at=after.updated_at)

    def test_requeues_in_id_order_after_all_survivors_even_when_the_clock_moves_back(
        self, mocker: MockerFixture
    ) -> None:
        queue(FIRST, SECOND)
        first, second = read_records()
        clock = mocker.patch("depmesh.storage.records.time.time_ns", return_value=(first.created_at + 10) * 1000)
        seed_completed_result(second.id, "failed", None)
        clock.return_value += 10_000
        seed_completed_result(first.id, "passed", "details")
        clock.return_value += 10_000
        queue(FIRST.replace(check=AUDIT), SECOND.replace(check=CheckName("hidden")))
        before = {row.id: row for row in read_records()}
        survivors = [row for row in before.values() if row.status == PENDING]
        clock.return_value = (first.created_at - 1) * 1000

        update_results({RecordId(second.id): (PENDING, None), RecordId(first.id): (PENDING, None)}).unwrap()

        rows = {row.id: row for row in read_records()}
        assert [rows[row.id] for row in survivors] == survivors
        queued_at = rows[first.id].queued_at
        last_survivor = survivors[-1].queued_at
        assert queued_at is not None and last_survivor is not None
        assert queued_at > last_survivor
        for original in (first, second):
            assert rows[original.id] == original._replace(
                updated_at=before[original.id].updated_at + 1, queued_at=queued_at
            )
        ordered = record_details(
            [REVIEW, AUDIT, CheckName("hidden")],
            filters=RecordFilters(),
            selections=None,
            obsolete=False,
            limit=None,
        ).unwrap()
        assert [row.record_id for row in ordered] == [survivors[0].id, survivors[1].id, first.id, second.id]

    def test_rolls_back_results_reports_requests_and_catalog_on_failure_and_can_retry(
        self, options: ProcessingOptions
    ) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT))
        first, second, reset = read_records()
        seed_completed_result(reset.id, "failed", "old")
        request_id = issue_action_request(review(first.id), options).unwrap()
        before = read_records()
        changes: dict[RecordId, RecordUpdate] = {
            RecordId(reset.id): (PENDING, None),
            RecordId(first.id): (CheckStatus("waived"), None),
            RecordId(second.id): (CheckStatus("reviewed"), CheckReport("details")),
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
            result = update_results(changes, completed_record=RecordId(first.id))
        finally:
            connection.set_authorizer(None)

        (error,) = result.unwrap_err()
        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert isinstance(error.cause, sqlite3.DatabaseError)
        assert read_records() == before
        assert find_action_request(request_id).unwrap() is not None
        for status in ("waived", "reviewed"):
            assert status not in get_catalog().ids
            assert status not in get_catalog().words.values()
        update_results(changes, completed_record=RecordId(first.id)).unwrap()
        assert find_action_request(request_id).unwrap() is None
        rows = read_records()
        assert {row.id: (row.status, row.report) for row in rows} == changes
        assert [row.id for row in rows if row.queued_at is not None] == [reset.id]


class TestEnqueue:
    def test_persists_separate_creation_and_queue_times_in_input_order(self) -> None:
        queue(FIRST)
        (original,) = read_records()
        assert original.queued_at is not None
        created_at = original.created_at - 1
        queued_at = original.queued_at + 1

        with get_database().unwrap().atomic():
            _enqueue(
                [SECOND.replace(check=AUDIT), FIRST.replace(check=AUDIT)], created_at=created_at, queued_at=queued_at
            )

        first, second, hidden = read_records()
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
            (pending,) = read_records()
            seed_completed_result(pending.id, " needs review ", None)
            original = get_catalog()
            assert set(original.ids) == {
                record_context.get(),
                FIRST.check,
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
        assert find(FIRST).unwrap() == StoredRecord(id=RecordId(pending.id), status=CheckStatus(" needs review "))
