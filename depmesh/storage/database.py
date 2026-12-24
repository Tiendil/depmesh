"""Invocation resources and SQLite setup."""

import sqlite3
from contextlib import ExitStack
from pathlib import Path

from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.core.context import ContextValue
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectRootPath, resolve_inside_project
from llm_tool_cli.tool_cache import ToolCache
from sqlite_utils import Database, Migrations

from depmesh.checks.entities import CheckContext
from depmesh.storage.entities import Catalog
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.migrations import migrations


class Storage:
    """Resources shared by database operations in one invocation."""

    __slots__ = ("catalog", "database", "path", "resources")

    path: Path

    def __init__(self) -> None:
        self.resources = ExitStack()
        self.database: Result[Database] | None = None
        self.catalog: Catalog | None = None

    def close(self) -> None:
        self.resources.close()


storage = ContextValue[Storage]("storage")
record_context = ContextValue[CheckContext]("record_context")


def selected_cache() -> ToolCache:
    """Use one locking and cleanup policy across all invocations."""
    return ToolCache(root=runtime_config.get().cache_dir, timeout=10.0)


def get_database() -> Result[Database]:
    """Remember setup failures so a failed migration cannot be retried in this invocation."""
    state = storage.get()
    if state.database is None:
        state.database = _acquire()
    return state.database


@unwrap_to_error
def _acquire() -> Result[Database]:
    state = storage.get()
    root = state.resources.enter_context(selected_cache().project_entry(project_config.get().project_dir)).unwrap()
    state.path = resolve_inside_project(root / "db.sqlite3", ProjectRootPath(root)).unwrap()
    database = connect(state.path, migrations).unwrap()
    state.resources.callback(database.conn.close)
    return Ok(database)


def connect(path: Path, migrations: Migrations) -> Result[Database]:
    """Transfer ownership of the connection only after migrations succeed."""
    with ExitStack() as cleanup:
        try:
            connection = sqlite3.connect(path)
            cleanup.callback(connection.close)
            database = Database(connection, execute_plugins=False)
            database.execute("PRAGMA foreign_keys = ON")
            migrations.apply(database)
        except sqlite3.DatabaseError as error:
            return Err([CheckDatabaseError(path=path, reason=str(error)).with_cause(error)])
        cleanup.pop_all()
        return Ok(database)
