import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import copy_context
from pathlib import Path

import pytest
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.file_locks.errors import Timeout
from llm_tool_cli.paths import PathSegment, ProjectPathId
from llm_tool_cli.runtime import runtime_config
from llm_tool_cli.tool_cache import errors
from pytest_mock import MockerFixture
from sqlite_utils import Database, Migrations

from depmesh.policies.entities import PolicyName, TaskCutoff, TaskIdentity
from depmesh.storage.database import Storage, _acquire, _open_database, _snapshot, connect, get_database, storage
from depmesh.storage.errors import TaskDatabaseError
from depmesh.storage.migrations import migrations
from depmesh.storage.records import apply

__all__ = ["runtime_settings"]


@pytest.mark.usefixtures("runtime_settings", "project_settings")
class TestGetDatabase:
    @pytest.mark.parametrize("writing", [False, True])
    def test_reuses_one_connection_until_storage_closes(self, writing: bool) -> None:
        state = Storage(writing=writing)
        with storage.scope(state), closing(state):
            database = get_database().unwrap()
            assert get_database().unwrap() is database
            assert database.execute("SELECT 1").fetchone() == (1,)
            assert database.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert database.execute("PRAGMA foreign_keys").fetchone() == (1,)

        with pytest.raises(sqlite3.ProgrammingError):
            database.execute("SELECT 1")

    def test_reader_keeps_one_snapshot_while_writer_commits(self) -> None:
        identity = TaskIdentity(
            policy=PolicyName("review"),
            source=ProjectPathId("@/src"),
            source_digest=None,
            target=ProjectPathId("@/dst"),
            target_digest=None,
        )
        query = "SELECT count(*) FROM check_records"
        with closing(Storage(writing=False)) as reader, storage.scope(reader):
            db = get_database().unwrap()
            assert db.execute(query).fetchone() == (0,)
            with closing(Storage(writing=True)) as writer, storage.scope(writer):
                apply(policies=(), cutoff=TaskCutoff(0), deactivate=(), reactivate=(), enqueue=[identity]).unwrap()
            assert db.execute(query).fetchone() == (0,)
        with closing(Storage(writing=False)) as fresh, storage.scope(fresh):
            assert get_database().unwrap().execute(query).fetchone() == (1,)

    @pytest.mark.parametrize("writing", [False, True])
    def test_failed_migration_can_only_be_retried_in_a_new_invocation(
        self, mocker: MockerFixture, writing: bool
    ) -> None:
        migrate = mocker.patch.object(migrations, "apply", side_effect=sqlite3.OperationalError("migration failed"))
        with closing(Storage(writing=writing)) as first, storage.scope(first):
            failure = get_database().unwrap_err()
            mocker.stop(migrate)
            assert get_database().unwrap_err() == failure

        with closing(Storage(writing=writing)) as second, storage.scope(second):
            assert "check_records" in get_database().unwrap().table_names()


@pytest.mark.usefixtures("runtime_settings", "project_settings")
class TestAcquire:
    def test_reader_requires_the_writer_lock_to_create_the_database(self) -> None:
        cache = runtime_config.get().cache
        path = cache.project_entry().unwrap() / "db.sqlite3"

        def initialize() -> None:
            with closing(Storage(writing=False)) as state, storage.scope(state):
                assert _acquire().is_err(Timeout)

        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            cache.project_lock(name=PathSegment("write"), timeout=0) as lock,
        ):
            lock.unwrap()
            pool.submit(copy_context().run, initialize).result()
            assert not path.exists()

    def test_retains_cache_failure(self) -> None:
        root = runtime_config.get().cache.root
        root.write_text("unrelated")

        with closing(Storage(writing=True)) as state, storage.scope(state):
            (error,) = _acquire().unwrap_err()

        assert isinstance(error, errors.AccessFailed)
        assert error.path == root
        assert root.read_text() == "unrelated"

    @pytest.mark.parametrize("writing", [False, True])
    @pytest.mark.parametrize("initialized", [False, True])
    def test_follows_linked_database(self, tmp_path: Path, writing: bool, initialized: bool) -> None:
        cache = runtime_config.get().cache
        destination = tmp_path / "outside.sqlite3"
        if initialized:
            connect(destination, migrations).unwrap().conn.close()
        link = cache.project_entry().unwrap() / "db.sqlite3"
        link.symlink_to(destination)

        with closing(Storage(writing=writing)) as state, storage.scope(state):
            assert "check_records" in _acquire().unwrap().table_names()

        assert link.is_symlink()
        assert destination.is_file()
        with closing(sqlite3.connect(destination)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM check_records").fetchone() == (0,)


@pytest.mark.usefixtures("runtime_settings", "project_settings")
class TestOpenDatabase:
    @pytest.mark.parametrize("wal", [False, True])
    def test_reader_completes_setup_of_an_existing_database(self, tmp_path: Path, wal: bool) -> None:
        path = tmp_path / "existing.sqlite3"
        if wal:
            connect(path, Migrations("empty")).unwrap().conn.close()
        else:
            with closing(sqlite3.connect(path)) as connection:
                assert connection.execute("PRAGMA journal_mode").fetchone() == ("delete",)

        with _open_database(path, writing=False) as database:
            assert database.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert "check_records" in database.table_names()
            assert database.conn.in_transaction


class TestSnapshot:
    def test_reader_rejects_writes_and_closes_the_transaction(self, tmp_path: Path) -> None:
        path = tmp_path / "snapshot.sqlite3"
        sqlite3.connect(path).close()

        with _snapshot(path) as database:
            assert database.conn.in_transaction
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                database.execute("CREATE TABLE example (id INTEGER PRIMARY KEY)")

        with pytest.raises(sqlite3.ProgrammingError):
            database.execute("SELECT 1")


class TestConnect:
    def test_applies_migrations_once_and_enables_foreign_keys_each_time(self, tmp_path: Path) -> None:
        path = tmp_path / "data.sqlite3"
        for _ in range(2):
            database = connect(path, migrations).unwrap()
            with closing(database.conn):
                assert database.execute("PRAGMA foreign_keys").fetchone() == (1,)
                assert database.execute("SELECT migration_set, name FROM _sqlite_migrations").fetchall() == [
                    ("depmesh", "create_check_records"),
                ]

    def test_reports_database_open_failure(self, tmp_path: Path) -> None:
        (error,) = connect(tmp_path, migrations).unwrap_err()

        assert isinstance(error, TaskDatabaseError)
        assert error.path == tmp_path
        assert error.reason
        assert isinstance(error.cause, sqlite3.DatabaseError)

    def test_commits_successful_migrations_and_keeps_failed_step_pending(self, tmp_path: Path) -> None:
        path = tmp_path / "data.sqlite3"
        steps = Migrations("test")
        opened: list[Database] = []

        @steps()
        def first(db: Database) -> None:
            db.execute("CREATE TABLE first (id INTEGER PRIMARY KEY)")

        @steps()
        def second(db: Database) -> None:
            opened.append(db)
            db.execute("CREATE TABLE second (id INTEGER PRIMARY KEY)")
            raise sqlite3.OperationalError("migration failed")

        (error,) = connect(path, steps).unwrap_err()

        assert isinstance(error, TaskDatabaseError)
        assert error.reason == "migration failed"
        assert error.path == path
        with pytest.raises(sqlite3.ProgrammingError):
            opened[0].execute("SELECT 1")
        with closing(sqlite3.connect(path)) as connection:
            database = Database(connection, execute_plugins=False)
            assert "first" in database.table_names()
            assert "second" not in database.table_names()
            assert [step.name for step in steps.applied(database)] == ["first"]
            assert [step.name for step in steps.pending(database)] == ["second"]
