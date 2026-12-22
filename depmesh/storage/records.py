from __future__ import annotations

import sqlite3
import time
from collections.abc import Collection, Sequence

import pydantic
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh.checks.entities import PENDING, CheckName, RecordId, RecordIdentity
from depmesh.discovery.entities import RelationPair
from depmesh.storage.database import get_database, storage
from depmesh.storage.entities import StoredRecord
from depmesh.storage.errors import CheckDatabaseError

_pairs = pydantic.TypeAdapter(frozenset[RelationPair])


@unwrap_to_error
def known_pairs(check: CheckName) -> Result[frozenset[RelationPair]]:
    """Return distinct endpoints across current and obsolete records of one check."""
    db = get_database().unwrap()
    try:
        rows = db.execute(
            """
            SELECT source.word, target.word
            FROM check_records AS r
            JOIN catalog AS source ON source.id = r.source_id
            JOIN catalog AS target ON target.id = r.target_id
            WHERE r.check_id = ?
            GROUP BY r.source_id, r.target_id
            """,
            (catalog_ids().get(check),),
        )
        return Ok(_pairs.validate_python(rows))
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


@unwrap_to_error
def current_records(checks: Collection[CheckName]) -> Result[dict[RecordIdentity, StoredRecord]]:
    """Read only the current versions for the supplied check names."""
    db = get_database().unwrap()
    current = {}
    try:
        for check in checks:
            rows = db.execute(
                """
                SELECT r.id, status.word, source.word, r.source_digest, target.word, r.target_digest
                FROM current_records AS c
                JOIN check_records AS r ON r.id = c.record_id
                JOIN catalog AS status ON status.id = r.status_id
                JOIN catalog AS source ON source.id = c.source_id
                JOIN catalog AS target ON target.id = c.target_id
                WHERE c.check_id = ?
                """,
                (catalog_ids().get(check),),
            )
            for record_id, status, source, source_digest, target, target_digest in rows:
                identity = RecordIdentity(
                    check=check,
                    source=source,
                    source_digest=source_digest,
                    target=target,
                    target_digest=target_digest,
                )
                current[identity] = StoredRecord(id=record_id, status=status)
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])
    return Ok(current)


@unwrap_to_error
def find(identity: RecordIdentity) -> Result[StoredRecord | None]:
    """Look up one exact identity, including a retained obsolete version."""
    db = get_database().unwrap()
    try:
        ids = catalog_ids()
        row = db.execute(
            """
            SELECT r.id, status.word
            FROM check_records AS r
            JOIN catalog AS status ON status.id = r.status_id
            WHERE r.check_id = ?
              AND r.source_id = ?
              AND r.target_id = ?
              AND r.source_digest IS ? AND r.target_digest IS ?
            """,
            (
                ids.get(identity.check),
                ids.get(identity.source),
                ids.get(identity.target),
                identity.source_digest,
                identity.target_digest,
            ),
        ).fetchone()
        if row is None:
            return Ok(None)
        return Ok(StoredRecord(id=row[0], status=row[1]))
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


@unwrap_to_error
def apply(
    *,
    delete: Sequence[RecordId],
    deactivate: Sequence[RecordId],
    reactivate: Sequence[RecordId],
    enqueue: Sequence[RecordIdentity],
) -> Result[None]:
    """Commit explicit record changes together, freeing current mappings before replacing them."""
    db = get_database().unwrap()
    try:
        with db.atomic():
            db.conn.executemany("DELETE FROM current_records WHERE record_id = ?", ((i,) for i in deactivate))
            db.conn.executemany("DELETE FROM check_records WHERE id = ?", ((i,) for i in delete))
            db.conn.executemany(
                """
                INSERT INTO current_records (check_id, source_id, target_id, record_id)
                SELECT check_id, source_id, target_id, id FROM check_records WHERE id = ?
                """,
                ((i,) for i in reactivate),
            )
            if enqueue:
                _enqueue(enqueue)
    except BaseException as error:
        storage.get().catalog = None
        if not isinstance(error, sqlite3.DatabaseError):
            raise
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])
    return Ok(None)


def _enqueue(identities: Sequence[RecordIdentity]) -> None:
    """Encode append order as the batch timestamp followed by the assigned record IDs."""
    db = get_database().unwrap()
    pending = _id_for(PENDING)
    (latest,) = db.execute(
        """
        SELECT max(updated_at) FROM check_records
        WHERE status_id = ?
        """,
        (pending,),
    ).fetchone()
    timestamp = max(time.time_ns() // 1000, (latest or 0) + 1)
    for identity in identities:
        pair = (_id_for(identity.check), _id_for(identity.source), _id_for(identity.target))
        (record_id,) = db.execute(
            """
            INSERT INTO check_records (
                check_id, source_id, target_id, source_digest, target_digest, status_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
            """,
            (*pair, identity.source_digest, identity.target_digest, pending, timestamp, timestamp),
        ).fetchone()
        db.execute(
            "INSERT INTO current_records (check_id, source_id, target_id, record_id) VALUES (?, ?, ?, ?)",
            (*pair, record_id),
        )


def catalog_ids() -> dict[str, int]:
    state = storage.get()
    if state.catalog is None:
        state.catalog = dict(get_database().unwrap().execute("SELECT word, id FROM catalog"))
    return state.catalog


def _id_for(word: str) -> int:
    ids = catalog_ids()
    if word not in ids:
        (ids[word],) = (
            get_database().unwrap().execute("INSERT INTO catalog (word) VALUES (?) RETURNING id", (word,)).fetchone()
        )
    return ids[word]
