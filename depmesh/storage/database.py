"""Invocation resources and SQLite setup."""

import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from llm_tool_cli.core.context import ContextValue
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import PathSegment, ProjectRootPath, resolve_inside_project
from llm_tool_cli.runtime import runtime_config
from sqlite_utils import Database, Migrations

from depmesh.storage.entities import Catalog
from depmesh.storage.errors import TaskDatabaseError
from depmesh.storage.migrations import migrations


class Storage:
    """Resources shared by database operations in one invocation."""

    __slots__ = ("catalog", "database", "path", "resources", "writing")

    path: Path

    def __init__(self, *, writing: bool) -> None:
        self.writing = writing
        self.resources = ExitStack()
        self.database: Result[Database] | None = None
        self.catalog: Catalog | None = None

    def close(self) -> None:
        self.resources.close()


storage = ContextValue[Storage]("storage")


def get_database() -> Result[Database]:
    """Remember setup failures so a failed migration cannot be retried in this invocation."""
    state = storage.get()
    if state.database is None:
        state.database = _acquire()
    return state.database


@unwrap_to_error
def _acquire() -> Result[Database]:
    state = storage.get()
    root = runtime_config.get().cache.project_entry().unwrap()
    state.path = resolve_inside_project(root / "db.sqlite3", ProjectRootPath(root)).unwrap()
    try:
        return Ok(state.resources.enter_context(_open_database(state.path, writing=state.writing)))
    except (OSError, sqlite3.DatabaseError) as error:
        return Err([TaskDatabaseError(path=state.path, reason=str(error)).with_cause(error)])


@contextmanager
def _open_database(path: Path, *, writing: bool) -> Iterator[Database]:
    """Keep the writer lock across all operations, including reads before a change."""
    if not writing and path.exists():
        with _snapshot(path) as database:
            if database.execute("PRAGMA journal_mode").fetchone()[0] == "wal" and not migrations.pending(database):
                yield database
                return

    # A reader may need to initialize the database. Close the old snapshot before
    # taking the writer lock and check migrations again on the writable connection.
    with runtime_config.get().cache.project_lock(name=PathSegment("write"), timeout=0) as locked:
        locked.unwrap()
        database = connect(path, migrations).unwrap()
        with closing(database.conn):
            if writing:
                yield database
                return

    with _snapshot(path) as database:
        yield database


@contextmanager
def _snapshot(path: Path) -> Iterator[Database]:
    """Read the catalog, task rows and reports from one committed version."""
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
        database = Database(connection, execute_plugins=False)
        database.execute("PRAGMA foreign_keys = ON")
        database.execute("BEGIN")
        yield database


def connect(path: Path, migrations: Migrations) -> Result[Database]:
    """Transfer ownership of the connection only after migrations succeed."""
    with ExitStack() as cleanup:
        try:
            connection = sqlite3.connect(path)
            cleanup.callback(connection.close)
            database = Database(connection, execute_plugins=False)
            database.execute("PRAGMA foreign_keys = ON")
            if database.execute("PRAGMA journal_mode = WAL").fetchone()[0] != "wal":
                return Err([TaskDatabaseError(path=path, reason="SQLite could not enable write-ahead logging.")])
            migrations.apply(database)
        except sqlite3.DatabaseError as error:
            return Err([TaskDatabaseError(path=path, reason=str(error)).with_cause(error)])
        cleanup.pop_all()
        return Ok(database)
