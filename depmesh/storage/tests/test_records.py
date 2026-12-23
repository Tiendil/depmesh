from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager

import pytest
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.paths import ProjectPathId
from pytest_mock import MockerFixture

from depmesh.checks.entities import (
    PENDING,
    CheckName,
    CheckReport,
    CheckStatus,
    RecordDetails,
    RecordFilters,
    RecordId,
    RecordIdentity,
    RecordLimit,
)
from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest, FileState
from depmesh.storage.database import Storage, get_database, storage
from depmesh.storage.entities import StoredRecord
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.records import (
    _catalog_ids,
    _enqueue,
    _id_for,
    _read_current_records,
    apply,
    current_record_details,
    current_records,
    differing_current_records,
    find,
    get_catalog,
    known_pairs,
)
from depmesh.storage.tests.helpers import database_path, read_records, seed_completed_result, storage_scope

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
    apply(delete=(), deactivate=(), reactivate=(), enqueue=identities).unwrap()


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
def single_record_statement(*, variable_limit: int = 3) -> Iterator[None]:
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

        with single_record_statement():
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

        assert current_records([]).unwrap() == {}
        active = current_records([REVIEW, CheckName("unknown")]).unwrap()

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


class TestCurrentRecordDetails:
    @pytest.mark.parametrize(("limit", "expected"), [(1, [REVIEW]), (2**64, [REVIEW, AUDIT])])
    def test_fetches_only_the_first_matching_records_in_queue_order(
        self, limit: int, expected: list[CheckName], mocker: MockerFixture
    ) -> None:
        queue(FIRST, SECOND, SECOND.replace(check=AUDIT))
        before = read_records()
        filters = RecordFilters(statuses=frozenset({PENDING}), targets=frozenset({SECOND.target}))
        fetched = mocker.patch.object(get_database().unwrap().conn, "row_factory", side_effect=lambda _, row: row)

        rows = current_record_details([AUDIT, REVIEW], filters=filters, limit=RecordLimit(limit)).unwrap()

        assert [(row.check, row.target) for row in rows] == [(check, SECOND.target) for check in expected]
        assert fetched.call_count == len(expected)
        assert read_records() == before

    @pytest.mark.parametrize("report", [None, "", " details\nsecond line "])
    def test_reads_stored_states_and_optional_report_in_update_then_id_order(self, report: str | None) -> None:
        audit = FIRST.replace(check=AUDIT, source_digest=EMPTY, target_digest=None)
        queue(FIRST, SECOND, audit)
        first, second, third = read_records()
        seed_completed_result(first.id, " needs review ", report)
        before = read_records()

        rows = current_record_details([AUDIT, REVIEW, AUDIT, CheckName("unknown")]).unwrap()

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
                report=CheckReport(report) if report is not None else None,
            ),
        ]
        assert read_records() == before

    def test_excludes_obsolete_results_and_other_checks_even_for_explicit_ids(self) -> None:
        queue(FIRST, FIRST.replace(check=AUDIT))
        first, second = read_records()
        seed_completed_result(first.id, "failed", "retained")
        apply(
            delete=(), deactivate=[RecordId(first.id)], reactivate=(), enqueue=[FIRST.replace(target_digest=None)]
        ).unwrap()
        filters = RecordFilters(record_ids=frozenset({RecordId(first.id), RecordId(second.id)}))
        before = read_records()

        assert current_record_details([]).unwrap() == []
        assert current_record_details([REVIEW], filters=filters).unwrap() == []
        (replacement,) = current_record_details([REVIEW]).unwrap()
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
            return [row.record_id for row in current_record_details([REVIEW, AUDIT], filters=selected).unwrap()]

        assert ids(filters) == [second.id, first.id]
        assert ids(filters.replace(statuses=frozenset({PENDING}))) == [second.id]
        assert ids(filters.replace(statuses=frozenset({CheckStatus("REVIEW"), CheckStatus(" review ")}))) == []
        assert ids(filters.replace(targets=frozenset({FIRST.target}))) == [first.id]
        assert ids(filters.replace(sources=frozenset({ProjectPathId(other.source)}))) == [other.id]
        assert ids(filters.replace(sources=frozenset({FIRST.target}))) == []
        assert ids(filters.replace(targets=frozenset({FIRST.source}))) == []
        assert ids(filters.replace(record_ids=frozenset({RecordId(audit.id)}))) == [audit.id]
        assert ids(filters.replace(record_ids=frozenset({RecordId(10**30)}))) == []
        assert read_records() == before

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = current_record_details([REVIEW]).unwrap_err()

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

        with single_record_statement():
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
        apply(delete=(), deactivate=[RecordId(first.id)], reactivate=(), enqueue=()).unwrap()

        assert differing_current_records([REVIEW], digests={FIRST.target: None}, ineligible=[]).unwrap() == {}
        assert differing_current_records([], digests={}, ineligible=[FIRST.source]).unwrap() == {}

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = differing_current_records([REVIEW], digests={FIRST.target: None}, ineligible=[]).unwrap_err()
        assert isinstance(error, CheckDatabaseError)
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

        with single_record_statement():
            pairs = known_pairs(REVIEW, paths=paths).unwrap()

        assert pairs == {RelationPair(row.source, row.target) for row in (FIRST, SECOND, third)}

    def test_includes_obsolete_pairs_and_deduplicates_distinct_versions(self) -> None:
        queue(FIRST, SECOND, FIRST.replace(check=AUDIT))
        first, second, _ = read_records()
        seed_completed_result(first.id, "failed", "details")
        seed_completed_result(second.id, "passed", None)
        apply(
            delete=(),
            deactivate=[RecordId(first.id), RecordId(second.id)],
            reactivate=(),
            enqueue=[FIRST.replace(target_digest=None)],
        ).unwrap()
        before = read_records()

        assert known_pairs(CheckName("unknown")).unwrap() == frozenset()
        assert known_pairs(REVIEW).unwrap() == {
            RelationPair(FIRST.source, FIRST.target),
            RelationPair(SECOND.source, SECOND.target),
        }
        assert known_pairs(AUDIT).unwrap() == {RelationPair(FIRST.source, FIRST.target)}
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

        with single_record_statement(variable_limit=5):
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
            assert row.created_at == row.updated_at
        with closing(sqlite3.connect(database_path())) as connection:
            (count,) = connection.execute("SELECT COUNT(*) FROM check_records WHERE check_id = status_id").fetchone()
            assert count == 1

    def test_never_reuses_deleted_id_for_same_inputs(self) -> None:
        queue(FIRST)
        (original,) = read_records()

        apply(delete=[RecordId(original.id)], deactivate=(), reactivate=(), enqueue=()).unwrap()

        assert read_records() == []
        queue(FIRST)
        (new,) = read_records()
        assert new.id != original.id

    def test_reactivates_completed_record_without_changing_its_data(self) -> None:
        queue(FIRST)
        (pending,) = read_records()
        seed_completed_result(pending.id, "failed", "details")
        (original,) = read_records()
        record_id = RecordId(original.id)

        apply(delete=(), deactivate=[record_id], reactivate=(), enqueue=()).unwrap()

        assert read_records() == [original._replace(current=False)]
        assert current_records([REVIEW]).unwrap() == {}
        assert find(FIRST).unwrap() == StoredRecord(id=record_id, status=CheckStatus("failed"))
        apply(delete=(), deactivate=(), reactivate=[record_id], enqueue=()).unwrap()
        assert read_records() == [original]

    def test_rolls_back_removals_and_catalog_so_the_same_batch_can_be_retried(self) -> None:
        queue(FIRST)
        before = read_records()
        delete = [RecordId(before[0].id)]
        db = get_database().unwrap()

        def authorize(action: int, table: str | None, *_: str | None) -> int:
            if action == sqlite3.SQLITE_INSERT and table == "current_records":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.conn.set_authorizer(authorize)
        result = apply(delete=delete, deactivate=(), reactivate=(), enqueue=[SECOND])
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

        apply(delete=delete, deactivate=(), reactivate=(), enqueue=[SECOND]).unwrap()
        (replacement,) = read_records()
        assert replacement.id != before[0].id
        assert replacement.target == SECOND.target
        assert replacement.current
        assert replacement.status == "pending"
        assert catalog.words[catalog.ids[SECOND.target]] == SECOND.target

    def test_unexpected_failure_rolls_back_and_propagates(self, mocker: MockerFixture) -> None:
        def fail_after_insert(identities: Sequence[RecordIdentity]) -> None:
            _enqueue(identities)
            raise RuntimeError("interrupted")

        mocker.patch("depmesh.storage.records._enqueue", side_effect=fail_after_insert)

        with pytest.raises(RuntimeError, match="interrupted"):
            apply(delete=(), deactivate=(), reactivate=(), enqueue=[FIRST])

        assert read_records() == []
        assert get_catalog().ids == {}
        assert get_catalog().words == {}


class TestEnqueue:
    def test_appends_after_existing_pending_records_even_if_clock_moves_back(self, mocker: MockerFixture) -> None:
        queue(FIRST)
        (original,) = read_records()
        mocker.patch("depmesh.storage.records.time.time_ns", return_value=(original.updated_at - 1) * 1000)

        with get_database().unwrap().atomic():
            _enqueue([FIRST.replace(check=AUDIT)])

        hidden, latest = read_records()
        assert hidden == original
        assert latest.updated_at > hidden.updated_at
        assert latest.check == AUDIT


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
            assert set(original.ids) == {FIRST.check, FIRST.source, FIRST.target, PENDING, " needs review "}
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
