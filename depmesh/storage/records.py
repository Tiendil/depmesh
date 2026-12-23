from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Collection, Mapping, Sequence

import pydantic
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.checks.entities import (
    PENDING,
    CheckName,
    RecordDetails,
    RecordFilters,
    RecordId,
    RecordIdentity,
    RecordLimit,
)
from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest, FileState
from depmesh.storage.database import get_database, storage
from depmesh.storage.entities import Catalog, StoredRecord
from depmesh.storage.errors import CheckDatabaseError

_pairs = pydantic.TypeAdapter(frozenset[RelationPair])


def _catalog_ids(words: Collection[str] | None) -> str | None:
    """Bind known catalog IDs as a JSON array, reserving SQL NULL for unrestricted reads."""
    if words is None:
        return None
    ids = get_catalog().ids
    return json.dumps([ids[word] for word in words if word in ids])


@unwrap_to_error
def known_pairs(
    check: CheckName, *, paths: Collection[ProjectPathId] | None = None
) -> Result[frozenset[RelationPair]]:
    """Return distinct current and obsolete pairs, optionally touching the given paths."""
    db = get_database().unwrap()
    try:
        catalog = get_catalog()
        rows = db.execute(
            """
            WITH selected_paths AS (SELECT value FROM json_each(:paths))
            SELECT source_id, target_id FROM check_records
            WHERE check_id = :check AND source_id IN selected_paths
            UNION
            SELECT source_id, target_id FROM check_records
            WHERE check_id = :check AND target_id IN selected_paths
            UNION ALL
            SELECT DISTINCT source_id, target_id FROM check_records
            WHERE :paths IS NULL AND check_id = :check
            """,
            {"check": catalog.ids.get(check), "paths": _catalog_ids(paths)},
        )
        pairs = ((catalog.words.get(source_id), catalog.words.get(target_id)) for source_id, target_id in rows)
        return Ok(_pairs.validate_python(pairs))
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


def current_records(
    checks: Collection[CheckName], *, paths: Collection[ProjectPathId] | None = None
) -> Result[dict[RecordIdentity, StoredRecord]]:
    """Read current records for the supplied checks, optionally touching the given paths."""
    return _read_current_records(checks, None if paths is None else dict.fromkeys(paths))


@unwrap_to_error
def current_record_details(
    checks: Collection[CheckName], *, filters: RecordFilters = RecordFilters(), limit: RecordLimit | None = None
) -> Result[list[RecordDetails]]:
    """Read matching current records in queue order, including reports and stored file states."""
    db = get_database().unwrap()
    try:
        words = get_catalog().words
        rows = db.execute(
            """
            SELECT r.id, c.check_id, c.source_id, r.source_digest IS NULL,
                   c.target_id, r.target_digest IS NULL, r.status_id, p.report
            FROM current_records AS c
            JOIN check_records AS r ON r.id = c.record_id
            LEFT JOIN check_reports AS p ON p.record_id = r.id
            WHERE c.check_id IN (SELECT value FROM json_each(:checks))
              AND (:sources IS NULL OR c.source_id IN (SELECT value FROM json_each(:sources)))
              AND (:targets IS NULL OR c.target_id IN (SELECT value FROM json_each(:targets)))
              AND (:statuses IS NULL OR r.status_id IN (SELECT value FROM json_each(:statuses)))
              AND (:records IS NULL OR c.record_id IN (SELECT value FROM json_each(:records)))
            ORDER BY r.updated_at, r.id
            LIMIT :limit
            """,
            {
                "checks": _catalog_ids(checks),
                "sources": _catalog_ids(filters.sources or None),
                "targets": _catalog_ids(filters.targets or None),
                "statuses": _catalog_ids(filters.statuses or None),
                "records": json.dumps(list(filters.record_ids)) if filters.record_ids else None,
                # SQLite binds signed 64-bit integers. A negative LIMIT means no bound.
                "limit": -1 if limit is None else min(limit, 2**63 - 1),
            },
        )
        return Ok(
            [
                RecordDetails.model_validate(
                    {
                        "record_id": record_id,
                        "check": words.get(check),
                        "source": words.get(source),
                        "source_state": FileState.missing if source_missing else FileState.present,
                        "target": words.get(target),
                        "target_state": FileState.missing if target_missing else FileState.present,
                        "status": words.get(status),
                        "report": report,
                    }
                )
                for record_id, check, source, source_missing, target, target_missing, status, report in rows
            ]
        )
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


def differing_current_records(
    checks: Collection[CheckName],
    *,
    digests: Mapping[ProjectPathId, FileDigest | None],
    ineligible: Collection[ProjectPathId],
) -> Result[dict[RecordIdentity, StoredRecord]]:
    """Read current records with a different version at either observed endpoint."""
    # SQLite hex(NULL) is the empty string, distinct from every 32-byte digest.
    # An ineligible path differs from every stored version, including a missing file.
    paths: dict[ProjectPathId, str | None] = {
        path: digest.hex().upper() if digest is not None else "" for path, digest in digests.items()
    }
    paths.update(dict.fromkeys(ineligible))
    return _read_current_records(checks, paths)


@unwrap_to_error
def _read_current_records(
    checks: Collection[CheckName], paths: Mapping[ProjectPathId, str | None] | None
) -> Result[dict[RecordIdentity, StoredRecord]]:
    """Read all paths or those whose stored digest differs from the supplied hex value.

    A null filter accepts any current version of that path.
    """
    db = get_database().unwrap()
    current = {}
    try:
        catalog = get_catalog()
        # Reuse the requested check names without parsing the same name for every row.
        checks_by_id = {catalog.ids[check]: check for check in checks if check in catalog.ids}
        selected_paths = None
        if paths is not None:
            selected_paths = json.dumps(
                {catalog.ids[path]: digest for path, digest in paths.items() if path in catalog.ids}
            )
        # CROSS JOIN makes SQLite iterate paths first so each index lookup
        # uses both the check and the endpoint path.
        rows = db.execute(
            """
            WITH selected_checks AS (SELECT value FROM json_each(:checks)),
                 selected_paths AS (SELECT CAST(key AS INTEGER) AS path_id, value AS digest FROM json_each(:paths)),
                 records AS (
                     SELECT c.record_id FROM selected_paths AS p
                     CROSS JOIN current_records AS c
                     JOIN check_records AS r ON r.id = c.record_id
                     WHERE c.check_id IN selected_checks AND c.source_id = p.path_id
                       AND hex(r.source_digest) IS NOT p.digest
                     UNION
                     SELECT c.record_id FROM selected_paths AS p
                     CROSS JOIN current_records AS c
                     JOIN check_records AS r ON r.id = c.record_id
                     WHERE c.check_id IN selected_checks AND c.target_id = p.path_id
                       AND hex(r.target_digest) IS NOT p.digest
                     UNION ALL
                     SELECT record_id FROM current_records
                     WHERE :paths IS NULL AND check_id IN selected_checks
                 )
            SELECT r.check_id, r.id, r.status_id, r.source_id, r.source_digest, r.target_id, r.target_digest
            FROM records
            JOIN check_records AS r ON r.id = records.record_id
            """,
            {"checks": json.dumps(list(checks_by_id)), "paths": selected_paths},
        )
        for check_id, record_id, status_id, source_id, source_digest, target_id, target_digest in rows:
            identity = RecordIdentity.model_validate(
                {
                    "check": checks_by_id[check_id],
                    "source": catalog.words.get(source_id),
                    "source_digest": source_digest,
                    "target": catalog.words.get(target_id),
                    "target_digest": target_digest,
                }
            )
            current[identity] = StoredRecord.model_validate({"id": record_id, "status": catalog.words.get(status_id)})
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])
    return Ok(current)


@unwrap_to_error
def find(identity: RecordIdentity) -> Result[StoredRecord | None]:
    """Look up one exact identity, including a retained obsolete version."""
    db = get_database().unwrap()
    try:
        catalog = get_catalog()
        row = db.execute(
            """
            SELECT id, status_id
            FROM check_records
            WHERE check_id = ?
              AND source_id = ?
              AND target_id = ?
              AND source_digest IS ? AND target_digest IS ?
            """,
            (
                catalog.ids.get(identity.check),
                catalog.ids.get(identity.source),
                catalog.ids.get(identity.target),
                identity.source_digest,
                identity.target_digest,
            ),
        ).fetchone()
        if row is None:
            return Ok(None)
        record_id, status_id = row
        return Ok(StoredRecord.model_validate({"id": record_id, "status": catalog.words.get(status_id)}))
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


def get_catalog() -> Catalog:
    state = storage.get()
    if state.catalog is None:
        catalog = Catalog(ids={}, words={})
        for word_id, word in get_database().unwrap().execute("SELECT id, word FROM catalog"):
            catalog.ids[word] = word_id
            catalog.words[word_id] = word
        state.catalog = catalog
    return state.catalog


def _id_for(word: str) -> int:
    catalog = get_catalog()
    if word not in catalog.ids:
        (word_id,) = (
            get_database().unwrap().execute("INSERT INTO catalog (word) VALUES (?) RETURNING id", (word,)).fetchone()
        )
        catalog.ids[word] = word_id
        catalog.words[word_id] = word
    return catalog.ids[word]
