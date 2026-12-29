import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.paths.errors import InvalidProjectPath
from llm_tool_cli.tool_cache import errors
from pytest_mock import MockerFixture
from sqlite_utils import Database, Migrations

from depmesh.storage.database import Storage, _acquire, connect, get_database, selected_cache, storage
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.migrations import migrations

__all__ = ["runtime_settings"]


@pytest.mark.usefixtures("runtime_settings", "project_settings")
class TestGetDatabase:
    def test_reuses_one_connection_until_storage_closes(self) -> None:
        state = Storage()
        with storage.scope(state), closing(state):
            database = get_database().unwrap()
            assert get_database().unwrap() is database
            assert database.execute("SELECT 1").fetchone() == (1,)

        with pytest.raises(sqlite3.ProgrammingError):
            database.execute("SELECT 1")

    def test_failed_migration_can_only_be_retried_in_a_new_invocation(self, mocker: MockerFixture) -> None:
        migrate = mocker.patch.object(migrations, "apply", side_effect=sqlite3.OperationalError("migration failed"))
        with closing(Storage()) as first, storage.scope(first):
            failure = get_database().unwrap_err()
            mocker.stop(migrate)
            assert get_database().unwrap_err() == failure

        with closing(Storage()) as second, storage.scope(second):
            assert "check_records" in get_database().unwrap().table_names()


@pytest.mark.usefixtures("runtime_settings", "project_settings")
class TestAcquire:
    def test_retains_cache_failure(self) -> None:
        root = selected_cache().root
        root.write_text("unrelated")

        with closing(Storage()) as state, storage.scope(state):
            (error,) = _acquire().unwrap_err()

        assert isinstance(error, errors.AccessFailed)
        assert error.path == root
        assert root.read_text() == "unrelated"

    def test_rejects_linked_database_and_releases_lock(self, tmp_path: Path) -> None:
        cache = selected_cache()
        destination = tmp_path / "outside.sqlite3"
        project = project_config.get().project_dir
        with cache.project_entry(project) as entry:
            (entry.unwrap() / "db.sqlite3").symlink_to(destination)

        with closing(Storage()) as state, storage.scope(state):
            assert _acquire().is_err(InvalidProjectPath)

        assert not destination.exists()
        assert cache.clean_project(project).unwrap()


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

        assert isinstance(error, CheckDatabaseError)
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

        assert isinstance(error, CheckDatabaseError)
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
