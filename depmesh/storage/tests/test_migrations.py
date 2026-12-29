import sqlite3

import pytest
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.paths import ProjectPathId

from depmesh.checks.entities import CheckName, RecordCutoff, RecordIdentity
from depmesh.domain.entities import FileDigest
from depmesh.storage.database import get_database
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.records import apply, find
from depmesh.storage.tests.helpers import read_records, storage_scope

__all__ = ["runtime_settings", "storage_scope"]


@pytest.mark.usefixtures("runtime_settings", "project_settings", "storage_scope")
class TestCreateCheckRecords:
    @pytest.mark.parametrize(
        ("source_digest", "target_digest"),
        [(None, None), (FileDigest(b"x" * 32), None), (None, FileDigest(b"x" * 32))],
    )
    def test_missing_digests_are_equal_for_identity_uniqueness(
        self, source_digest: FileDigest | None, target_digest: FileDigest | None
    ) -> None:
        identity = RecordIdentity(
            check=CheckName("review"),
            source=ProjectPathId("@/src"),
            source_digest=source_digest,
            target=ProjectPathId("@/dst"),
            target_digest=target_digest,
        )
        apply(checks=(), cutoff=RecordCutoff(0), deactivate=(), reactivate=(), enqueue=[identity]).unwrap()
        original = find(identity).unwrap()
        assert original is not None
        before = read_records()

        # Release the current mapping so only record identity can reject the duplicate.
        result = apply(checks=(), cutoff=RecordCutoff(0), deactivate=[original.id], reactivate=(), enqueue=[identity])

        (error,) = result.unwrap_err()
        assert isinstance(error, CheckDatabaseError)
        assert isinstance(error.cause, sqlite3.IntegrityError)
        assert "UNIQUE" in error.reason
        assert read_records() == before

    def test_indexes_records_by_context_check_and_target(self) -> None:
        database = get_database().unwrap()

        for table in ("check_records", "current_records"):
            columns = [index.columns for index in database.table(table).indexes]
            assert ["context_id", "check_id", "target_id", "source_id"] in columns

    def test_current_records_have_a_nullable_queue_timestamp(self) -> None:
        db = get_database().unwrap()

        assert db.execute("""
            SELECT type, "notnull" FROM pragma_table_info('current_records') WHERE name = 'queued_at'
            """).fetchone() == ("INTEGER", 0)

    def test_action_requests_require_a_unique_current_record_with_cascading_deletion(self) -> None:
        db = get_database().unwrap()

        assert db.execute("""
            SELECT "table", "from", "to", on_delete FROM pragma_foreign_key_list('action_requests')
            """).fetchall() == [("current_records", "record_id", "record_id", "CASCADE")]
        assert ["record_id"] in [index.columns for index in db.table("action_requests").indexes if index.unique]
