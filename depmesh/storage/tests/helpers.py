import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

import pytest
from llm_tool_cli.config.project import project_config
from llm_tool_cli.paths import path_hash
from llm_tool_cli.runtime import runtime_config

from depmesh.policies.entities import TaskCutoff, TaskId, TaskReport, TaskStatus
from depmesh.storage import Storage, storage
from depmesh.storage.records import apply, update_results


@pytest.fixture
def storage_scope() -> Iterator[None]:
    state = Storage(writing=True)
    with storage.scope(state), closing(state):
        yield


class StoredTask(NamedTuple):
    id: int
    policy: str
    source: str
    target: str
    source_digest: bytes | None
    target_digest: bytes | None
    status: str
    created_at: int
    updated_at: int
    current: bool
    queued_at: int | None
    report: str | None


def database_path() -> Path:
    return runtime_config.get().cache.root / "projects" / path_hash(project_config.get().project_dir) / "db.sqlite3"


def read_tasks() -> list[StoredTask]:
    with closing(sqlite3.connect(database_path())) as connection:
        rows = connection.execute("""
            SELECT r.id, name.word, src.word, dst.word, r.source_digest, r.target_digest,
                   status.word, r.created_at, r.updated_at, c.record_id IS NOT NULL, c.queued_at, report.report
            FROM check_records AS r
            JOIN catalog AS name ON r.check_id = name.id
            JOIN catalog AS src ON r.source_id = src.id
            JOIN catalog AS dst ON r.target_id = dst.id
            JOIN catalog AS status ON r.status_id = status.id
            LEFT JOIN current_records AS c ON c.record_id = r.id
            LEFT JOIN check_reports AS report ON report.record_id = r.id
            ORDER BY r.updated_at, r.id
            """)
        return [StoredTask(*row) for row in rows]


def deactivate_tasks(*task_ids: int) -> None:
    """Mark these tasks obsolete without deleting any pending tasks."""
    apply(
        deactivate=[TaskId(task_id) for task_id in task_ids],
        reactivate=(),
        enqueue=(),
        policies=(),
        cutoff=TaskCutoff(0),
    ).unwrap()


def seed_completed_result(task_id: int, status: str, report: str | None) -> None:
    """Prepare a result, including one whose status the active configuration no longer accepts."""
    result = TaskReport(report) if report is not None else None
    update_results({TaskId(task_id): (TaskStatus(status), result)}).unwrap()
