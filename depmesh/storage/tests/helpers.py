import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

import pytest
from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.paths import path_hash

from depmesh.checks.entities import CheckContext, CheckReport, CheckStatus, RecordCutoff, RecordId
from depmesh.storage import Storage, storage
from depmesh.storage.database import record_context
from depmesh.storage.records import apply, update_results


@pytest.fixture
def storage_scope() -> Iterator[None]:
    state = Storage()
    with storage.scope(state), record_context.scope(CheckContext("test")), closing(state):
        yield


class StoredRecord(NamedTuple):
    id: int
    check: str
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
    return runtime_config.get().cache_dir / "projects" / path_hash(project_config.get().project_dir) / "db.sqlite3"


def read_records() -> list[StoredRecord]:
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
        return [StoredRecord(*row) for row in rows]


def deactivate_records(*record_ids: int) -> None:
    """Keep these records available as obsolete versions without cleaning up any checks."""
    apply(
        deactivate=[RecordId(record_id) for record_id in record_ids],
        reactivate=(),
        enqueue=(),
        checks=(),
        cutoff=RecordCutoff(0),
    ).unwrap()


def seed_completed_result(record_id: int, status: str, report: str | None) -> None:
    """Prepare a result, including one whose status the active configuration no longer accepts."""
    result = CheckReport(report) if report is not None else None
    update_results({RecordId(record_id): (CheckStatus(status), result)}).unwrap()
