import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

import pytest
from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.paths import path_hash

from depmesh.storage import Storage, storage


@pytest.fixture
def storage_scope() -> Iterator[None]:
    state = Storage()
    with storage.scope(state), closing(state):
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
    report: str | None


def database_path() -> Path:
    return runtime_config.get().cache_dir / "projects" / path_hash(project_config.get().project_dir) / "db.sqlite3"


def read_records() -> list[StoredRecord]:
    with closing(sqlite3.connect(database_path())) as connection:
        rows = connection.execute("""
            SELECT r.id, name.word, src.word, dst.word, r.source_digest, r.target_digest,
                   status.word, r.created_at, r.updated_at, c.record_id IS NOT NULL, report.report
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


def seed_completed_result(record_id: int, status: str, report: str | None) -> None:
    # Approved fixture for completed assessments. Scan can only create pending records
    # until the mark operation is implemented.
    with closing(sqlite3.connect(database_path())) as connection, connection:
        connection.execute("INSERT OR IGNORE INTO catalog(word) VALUES (?)", (status,))
        connection.execute(
            "UPDATE check_records SET status_id = (SELECT id FROM catalog WHERE word = ?), "
            "updated_at = updated_at + 1 WHERE id = ?",
            (status, record_id),
        )
        if report is not None:
            connection.execute("INSERT INTO check_reports(record_id, report) VALUES (?, ?)", (record_id, report))
