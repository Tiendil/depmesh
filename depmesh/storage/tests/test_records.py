from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing

import pytest
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.paths import ProjectPathId
from pytest_mock import MockerFixture

from depmesh.checks.entities import PENDING, CheckName, CheckStatus, RecordId, RecordIdentity
from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest
from depmesh.storage.database import Storage, get_database, storage
from depmesh.storage.entities import StoredRecord
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.records import _enqueue, _id_for, apply, catalog_ids, current_records, find, known_pairs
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


class TestCurrentRecords:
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

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = current_records([REVIEW]).unwrap_err()
        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert error.reason


class TestKnownPairs:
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
        assert read_records() == before

    def test_reports_read_failure(self, unreadable_database: None) -> None:
        (error,) = known_pairs(REVIEW).unwrap_err()
        assert isinstance(error, CheckDatabaseError)
        assert error.path == database_path()
        assert error.reason


class TestFind:
    def test_matches_exact_ordered_paths_check_and_digests(self) -> None:
        queue(FIRST)
        (original,) = read_records()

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
        assert SECOND.target not in catalog_ids()
        with closing(sqlite3.connect(database_path())) as connection:
            assert connection.execute("SELECT id FROM catalog WHERE word = ?", (SECOND.target,)).fetchone() is None

        apply(delete=delete, deactivate=(), reactivate=(), enqueue=[SECOND]).unwrap()
        (replacement,) = read_records()
        assert replacement.id != before[0].id
        assert replacement.target == SECOND.target
        assert replacement.current
        assert replacement.status == "pending"

    def test_unexpected_failure_rolls_back_and_propagates(self, mocker: MockerFixture) -> None:
        def fail_after_insert(identities: Sequence[RecordIdentity]) -> None:
            _enqueue(identities)
            raise RuntimeError("interrupted")

        mocker.patch("depmesh.storage.records._enqueue", side_effect=fail_after_insert)

        with pytest.raises(RuntimeError, match="interrupted"):
            apply(delete=(), deactivate=(), reactivate=(), enqueue=[FIRST])

        assert read_records() == []
        assert catalog_ids() == {}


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

        with db.atomic():
            assert {word: _id_for(word) for word in words} == ids
        assert dict(db.execute("SELECT word, id FROM catalog")) == ids


class TestCatalogIds:
    def test_reuses_the_mapping_only_in_the_current_invocation(self) -> None:
        with closing(Storage()) as first, storage.scope(first):
            queue(FIRST)
            original = catalog_ids()
            assert set(original) == {FIRST.check, FIRST.source, FIRST.target, PENDING}
            assert catalog_ids() is original

        restored = catalog_ids()
        assert restored == original
        assert restored is not original
        assert catalog_ids() is restored
