from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import LiteralString

import pydantic
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId
from sqlite_utils import Database

from depmesh.checks import record_context
from depmesh.checks.entities import (
    PENDING,
    ActionRequest,
    ActionRequestId,
    CheckContext,
    CheckName,
    CheckReport,
    CheckStatus,
    DirectorySelection,
    ProcessingOptions,
    RecordCount,
    RecordCounts,
    RecordCutoff,
    RecordDetails,
    RecordFileSelection,
    RecordFilters,
    RecordId,
    RecordIdentity,
    RecordLimit,
    RecordUpdate,
)
from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest, FileState
from depmesh.storage.database import get_database, storage
from depmesh.storage.entities import Catalog, CurrentRecordPairs, StoredActionRequest, StoredRecord
from depmesh.storage.errors import CheckDatabaseError

_pairs = pydantic.TypeAdapter(frozenset[RelationPair])
_current_pair = pydantic.TypeAdapter(tuple[CheckName, RecordId, RelationPair])
_count_group = pydantic.TypeAdapter(tuple[CheckName, CheckStatus])
_reports = pydantic.TypeAdapter(dict[RecordId, CheckReport])
_context_counts = pydantic.TypeAdapter(dict[CheckContext, RecordCount])


@unwrap_to_error
def context_record_counts() -> Result[dict[CheckContext, RecordCount]]:
    """Count all stored versions per context, independently of check visibility."""
    db = get_database().unwrap()
    try:
        words = get_catalog().words
        rows = db.execute("SELECT context_id, count(*) FROM check_records GROUP BY context_id")
        return Ok(_context_counts.validate_python({words.get(context_id): count for context_id, count in rows}))
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


def issue_action_request(request: ActionRequest, options: ProcessingOptions) -> Result[ActionRequestId]:
    """Reuse the outstanding ID for an equivalent decision or replace it atomically."""

    def write(db: Database) -> ActionRequestId:
        row = db.execute(
            """
            SELECT a.id, a.digest, a.processing_options
            FROM current_records LEFT JOIN action_requests AS a USING (record_id)
            WHERE context_id = ? AND record_id = ?
            """,
            (_context_id(), request.record_id),
        ).fetchone()
        assert row is not None  # The scheduler selected a current record under this cache lock.
        request_id, saved_digest, saved_options = row
        digest = request.digest
        if saved_digest == digest and options.is_equivalent_to(ProcessingOptions.model_validate_json(saved_options)):
            return ActionRequestId.build(request_id)

        (request_id,) = db.execute(
            """
            INSERT OR REPLACE INTO action_requests (record_id, digest, processing_options)
            VALUES (?, ?, ?) RETURNING id
            """,
            (request.record_id, digest, options.model_dump_json()),
        ).fetchone()
        return ActionRequestId.build(request_id)

    try:
        return _write(write)
    except pydantic.ValidationError as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


@unwrap_to_error
def find_action_request(action_request_id: ActionRequestId) -> Result[StoredActionRequest | None]:
    """Resolve the current record, context and processing inputs by project-wide request ID."""
    db = get_database().unwrap()
    try:
        # Bind decimal text so a checked ID outside SQLite's integer range simply matches nothing.
        row = db.execute(
            """
            SELECT context_id, record_id, digest, processing_options
            FROM action_requests JOIN current_records USING (record_id) WHERE id = ?
            """,
            (str(action_request_id.number),),
        ).fetchone()
        if row is None:
            return Ok(None)
        context_id, record_id, digest, options = row
        return Ok(
            StoredActionRequest.model_validate(
                {
                    "context": get_catalog().words.get(context_id),
                    "record_id": record_id,
                    "digest": digest,
                    "options": ProcessingOptions.model_validate_json(options),
                }
            )
        )
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


def _context_id() -> int | None:
    """An unknown context has no records. Allocate its catalog ID only on enqueue."""
    return get_catalog().ids.get(record_context.get())


def _catalog_ids(words: Collection[str] | None) -> str | None:
    """Bind known catalog IDs as a JSON array, reserving SQL NULL for unrestricted reads."""
    if words is None:
        return None
    ids = get_catalog().ids
    return json.dumps([ids[word] for word in words if word in ids])


@unwrap_to_error
def known_pairs(check: CheckName, *, paths: Collection[ProjectPathId] | None) -> Result[frozenset[RelationPair]]:
    """Return distinct current and obsolete pairs, optionally touching the given paths."""
    db = get_database().unwrap()
    try:
        catalog = get_catalog()
        rows = db.execute(
            """
            WITH selected_paths AS (SELECT value FROM json_each(:paths))
            SELECT source_id, target_id FROM check_records
            WHERE context_id = :context AND check_id = :check AND source_id IN selected_paths
            UNION
            SELECT source_id, target_id FROM check_records
            WHERE context_id = :context AND check_id = :check AND target_id IN selected_paths
            UNION ALL
            SELECT DISTINCT source_id, target_id FROM check_records
            WHERE :paths IS NULL AND context_id = :context AND check_id = :check
            """,
            {"context": _context_id(), "check": catalog.ids.get(check), "paths": _catalog_ids(paths)},
        )
        pairs = ((catalog.words.get(source_id), catalog.words.get(target_id)) for source_id, target_id in rows)
        return Ok(_pairs.validate_python(pairs))
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


def current_records(
    checks: Collection[CheckName], *, paths: Collection[ProjectPathId] | None
) -> Result[dict[RecordIdentity, StoredRecord]]:
    """Read current records for the supplied checks, optionally touching the given paths."""
    return _read_current_records(checks, None if paths is None else dict.fromkeys(paths))


@unwrap_to_error
def current_record_pairs(checks: Collection[CheckName]) -> Result[CurrentRecordPairs]:
    """Read only the IDs and canonical endpoints of current records, grouped by check."""
    db = get_database().unwrap()
    try:
        words = get_catalog().words
        rows = db.execute(
            """
            SELECT check_id, record_id, source_id, target_id FROM current_records
            WHERE context_id = :context AND check_id IN (SELECT value FROM json_each(:checks))
            """,
            {"context": _context_id(), "checks": _catalog_ids(checks)},
        )
        pairs: CurrentRecordPairs = {}
        for check, record, source, target in rows:
            name, record_id, pair = _current_pair.validate_python(
                (words.get(check), record, (words.get(source), words.get(target)))
            )
            pairs.setdefault(name, {})[record_id] = pair
        return Ok(pairs)
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


def _selection_parameters(selections: Mapping[CheckName, RecordFileSelection] | None) -> dict[str, str | None]:
    """Bind path IDs per restricted check and identify when a single endpoint suffices."""
    ids = get_catalog().ids
    paths: dict[int, list[int]] = {}
    directories: dict[ProjectPathId, list[int]] = {}
    source_only = []
    target_only = []
    for name, selection in (selections or {}).items():
        if name not in ids:
            continue
        check = ids[name]
        if isinstance(selection, DirectorySelection):
            directory = selection.directory
            if directory not in directories:
                # Only endpoint IDs can match. Keep missing and obsolete paths, and treat glob characters literally.
                prefix = directory.removesuffix("/") + "/"
                directories[directory] = [
                    key for path, key in ids.items() if path.startswith(prefix) and path != prefix
                ]
            paths[check] = directories[directory]
        elif selection.paths is None:
            continue
        else:
            paths[check] = [ids[path] for path in selection.paths if path in ids]
        if selection.policy.matches(source_selected=True, target_selected=False):
            source_only.append(check)
        if selection.policy.matches(source_selected=False, target_selected=True):
            target_only.append(check)
    return {
        "paths_by_check": json.dumps(paths) if paths else None,
        "source_only": json.dumps(source_only),
        "target_only": json.dumps(target_only),
    }


def _matching_records(
    checks: Collection[CheckName],
    filters: RecordFilters,
    selections: Mapping[CheckName, RecordFileSelection] | None,
    *,
    obsolete: bool,
    select: LiteralString,
) -> tuple[str, dict[str, str | int | None]]:
    """Share the exact set of matches between record details, counts and deletion."""
    query = ["""
        WITH selected_paths AS (
            SELECT CAST(s.key AS INTEGER) AS check_id, p.value AS path_id
            FROM json_each(:paths_by_check) AS s, json_each(s.value) AS p
        ), eligible AS (
        """]
    if obsolete:
        query.append("""
            SELECT *, NULL AS queued_at FROM check_records
            WHERE context_id = :context AND id NOT IN (SELECT record_id FROM current_records)
            """)
    else:
        # Use the current mapping's indexes even when a pair has many retained versions.
        query.append("""
            SELECT c.record_id AS id, c.check_id, c.source_id, c.target_id,
                   r.source_digest, r.target_digest, r.status_id, r.updated_at, c.queued_at
            FROM current_records AS c
            JOIN check_records AS r ON r.id = c.record_id
            WHERE c.context_id = :context
            """)
    query.append("), matches AS (SELECT c.* FROM")
    parameters: dict[str, str | int | None] = {
        **_selection_parameters(selections),
        "context": _context_id(),
        "checks": _catalog_ids(checks),
    }
    if filters.record_ids:
        # Look up each requested ID directly before applying the context and check filters.
        query.append("json_each(:records) AS requested CROSS JOIN eligible AS c ON c.id = requested.value")
        parameters["records"] = json.dumps(list(filters.record_ids))
    else:
        query.append("eligible AS c")
    query.append("WHERE c.check_id IN (SELECT value FROM json_each(:checks))")
    if filters.sources:
        query.append("AND c.source_id IN (SELECT value FROM json_each(:sources))")
        parameters["sources"] = _catalog_ids(filters.sources)
    if filters.targets:
        query.append("AND c.target_id IN (SELECT value FROM json_each(:targets))")
        parameters["targets"] = _catalog_ids(filters.targets)
    if filters.statuses:
        query.append("AND c.status_id IN (SELECT value FROM json_each(:statuses))")
        parameters["statuses"] = _catalog_ids(filters.statuses)
    if filters.updated_before is not None:
        query.append("AND c.status_id IS NOT :pending AND c.updated_at < :updated_before")
        parameters["pending"] = get_catalog().ids.get(PENDING)
        # A cutoff below SQLite's signed integer range also excludes every stored timestamp.
        parameters["updated_before"] = max(filters.updated_before, -(2**63))
    query.append("""
              AND (
                  :paths_by_check IS NULL
                  OR c.check_id NOT IN (SELECT CAST(key AS INTEGER) FROM json_each(:paths_by_check))
                  OR ((c.check_id, c.source_id) IN selected_paths
                      AND (c.check_id, c.target_id) IN selected_paths)
                  OR (c.check_id IN (SELECT value FROM json_each(:source_only))
                      AND (c.check_id, c.source_id) IN selected_paths)
                  OR (c.check_id IN (SELECT value FROM json_each(:target_only))
                      AND (c.check_id, c.target_id) IN selected_paths)
              )
        )
        """)
    query.append(select)
    return "\n".join(query), parameters


@unwrap_to_error
def current_record_counts(
    checks: Collection[CheckName],
    *,
    filters: RecordFilters,
    selections: Mapping[CheckName, RecordFileSelection] | None,
) -> Result[RecordCounts]:
    """Count matching current records by check and stored status, omitting empty groups."""
    db = get_database().unwrap()
    try:
        query, parameters = _matching_records(
            checks,
            filters,
            selections,
            obsolete=False,
            select="SELECT check_id, status_id, count(*) FROM matches GROUP BY check_id, status_id",
        )
        rows = db.execute(query, parameters)
        words = get_catalog().words
        counts: RecordCounts = {}
        for check_id, status_id, count in rows:
            check, status = _count_group.validate_python((words.get(check_id), words.get(status_id)))
            counts.setdefault(check, {})[status] = RecordCount(count)
        return Ok(counts)
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


@unwrap_to_error
def record_details(
    checks: Collection[CheckName],
    *,
    filters: RecordFilters,
    selections: Mapping[CheckName, RecordFileSelection] | None,
    obsolete: bool,
    limit: RecordLimit | None,
) -> Result[list[RecordDetails]]:
    """Order by queue entry time for queued work or last update otherwise, then by ID. Omit reports."""
    db = get_database().unwrap()
    try:
        words = get_catalog().words
        query, parameters = _matching_records(
            checks,
            filters,
            selections,
            obsolete=obsolete,
            select="""
            SELECT r.id, r.check_id, r.source_id, r.source_digest IS NULL,
                   r.target_id, r.target_digest IS NULL, r.status_id
            FROM matches AS r
            ORDER BY coalesce(r.queued_at, r.updated_at), r.id
            LIMIT :limit
            """,
        )
        rows = db.execute(
            query,
            {
                **parameters,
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
                        "report": None,
                    }
                )
                for record_id, check, source, source_missing, target, target_missing, status in rows
            ]
        )
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


@unwrap_to_error
def record_reports(record_ids: Collection[RecordId]) -> Result[dict[RecordId, CheckReport]]:
    """Read the stored reports for the supplied IDs, omitting IDs without reports."""
    if not record_ids:
        return Ok({})
    db = get_database().unwrap()
    try:
        rows = db.execute(
            """
            SELECT record_id, report FROM check_reports JOIN check_records ON id = record_id
            WHERE context_id = ? AND record_id IN (SELECT value FROM json_each(?))
            """,
            (_context_id(), json.dumps(list(record_ids))),
        )
        return Ok(_reports.validate_python(dict(rows)))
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
                     WHERE c.context_id = :context AND c.check_id IN selected_checks AND c.source_id = p.path_id
                       AND hex(r.source_digest) IS NOT p.digest
                     UNION
                     SELECT c.record_id FROM selected_paths AS p
                     CROSS JOIN current_records AS c
                     JOIN check_records AS r ON r.id = c.record_id
                     WHERE c.context_id = :context AND c.check_id IN selected_checks AND c.target_id = p.path_id
                       AND hex(r.target_digest) IS NOT p.digest
                     UNION ALL
                     SELECT record_id FROM current_records
                     WHERE :paths IS NULL AND context_id = :context AND check_id IN selected_checks
                 )
            SELECT r.check_id, r.id, r.status_id, r.source_id, r.source_digest, r.target_id, r.target_digest
            FROM records
            JOIN check_records AS r ON r.id = records.record_id
            """,
            {"context": _context_id(), "checks": json.dumps(list(checks_by_id)), "paths": selected_paths},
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
            WHERE context_id = ?
              AND check_id = ?
              AND source_id = ?
              AND target_id = ?
              AND source_digest IS ? AND target_digest IS ?
            """,
            (
                _context_id(),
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


def apply(
    *,
    deactivate: Sequence[RecordId],
    reactivate: Sequence[RecordId],
    enqueue: Sequence[RecordIdentity],
    checks: Collection[CheckName],
    cutoff: RecordCutoff,
) -> Result[RecordCount]:
    """Apply a scan and count obsolete pending records of the supplied checks removed by the cutoff."""

    def write(db: Database) -> RecordCount:
        context_id = _context_id()
        db.conn.executemany(
            "DELETE FROM current_records WHERE context_id = ? AND record_id = ?", ((context_id, i) for i in deactivate)
        )
        if reactivate or enqueue:
            now = time.time_ns() // 1000
            # New IDs follow every retained ID, so one timestamp orders both groups.
            queued_at = _queue_timestamp(db, now)
            pending = get_catalog().ids.get(PENDING)
            db.conn.executemany(
                """
                INSERT INTO current_records (context_id, check_id, source_id, target_id, record_id, queued_at)
                SELECT context_id, check_id, source_id, target_id, id, CASE WHEN status_id = ? THEN ? END
                FROM check_records WHERE context_id = ? AND id = ?
                """,
                ((pending, queued_at, context_id, i) for i in reactivate),
            )
            if enqueue:
                _enqueue(enqueue, created_at=now, queued_at=queued_at)
        return _delete_obsolete_pending(db, checks, cutoff)

    return _write(write)


def _delete_obsolete_pending(db: Database, checks: Collection[CheckName], cutoff: RecordCutoff) -> RecordCount:
    """Use the final current mappings to cover new and previously obsolete records together."""
    cursor = db.execute(
        """
        DELETE FROM check_records
        WHERE context_id = :context AND status_id = :pending AND updated_at < :cutoff
          AND check_id IN (SELECT value FROM json_each(:checks))
          AND id NOT IN (SELECT record_id FROM current_records)
        """,
        {
            "context": _context_id(),
            "pending": get_catalog().ids.get(PENDING),
            "cutoff": max(cutoff, -(2**63)),
            "checks": _catalog_ids(checks),
        },
    )
    return RecordCount(cursor.rowcount)


def delete_records(
    checks: Collection[CheckName],
    *,
    filters: RecordFilters,
    selections: Mapping[CheckName, RecordFileSelection] | None,
    obsolete: bool,
) -> Result[RecordCount]:
    """Delete the matching versions and let their mappings and reports cascade."""

    def write(db: Database) -> RecordCount:
        query, parameters = _matching_records(
            checks,
            filters,
            selections,
            obsolete=obsolete,
            select="DELETE FROM check_records WHERE id IN (SELECT id FROM matches)",
        )
        db.execute(query, parameters)
        # A statement starting with WITH has no cursor row count. Exclude cascaded deletions.
        (removed,) = db.execute("SELECT changes()").fetchone()
        return RecordCount(removed)

    return _write(write)


def delete_records_except(checks: Collection[CheckName]) -> Result[RecordCount]:
    """Keep all versions for the supplied check names and delete every other record."""

    def write(db: Database) -> RecordCount:
        cursor = db.execute(
            """
            DELETE FROM check_records
            WHERE context_id = :context AND check_id NOT IN (SELECT value FROM json_each(:checks))
            """,
            {"context": _context_id(), "checks": _catalog_ids(checks)},
        )
        return RecordCount(cursor.rowcount)

    return _write(write)


def update_results(
    changes: Mapping[RecordId, RecordUpdate], *, completed_record: RecordId | None = None
) -> Result[None]:
    """Retire requests and save changed results together, including completions with no result change."""
    if not changes and completed_record is None:
        return Ok(None)

    def write(db: Database) -> None:
        # Restrict the entire batch once, including report writes keyed only by database-wide record ID.
        affected = set(changes)
        if completed_record is not None:
            affected.add(completed_record)
        rows = db.execute(
            "SELECT id FROM check_records WHERE context_id = ? AND id IN (SELECT value FROM json_each(?))",
            (_context_id(), json.dumps(list(affected))),
        )
        record_ids = [key for (key,) in rows]
        db.execute(
            "DELETE FROM action_requests WHERE record_id IN (SELECT value FROM json_each(?))",
            (json.dumps(record_ids),),
        )
        selected = {key: changes[key] for key in record_ids if key in changes}
        if not selected:
            return
        timestamp = time.time_ns() // 1000
        requeue = any(status == PENDING for status, _ in selected.values())
        queued_at = _queue_timestamp(db, timestamp) if requeue else None
        db.conn.executemany(
            "UPDATE check_records SET status_id = ?, updated_at = max(updated_at + 1, ?) WHERE id = ?",
            ((_id_for(status), timestamp, record_id) for record_id, (status, _) in selected.items()),
        )
        db.conn.executemany(
            "UPDATE current_records SET queued_at = ?1 WHERE record_id = ?2 AND queued_at IS NOT ?1",
            ((queued_at if status == PENDING else None, record_id) for record_id, (status, _) in selected.items()),
        )
        db.conn.executemany(
            "DELETE FROM check_reports WHERE record_id = ?",
            ((record_id,) for record_id, (_, report) in selected.items() if report is None),
        )
        db.conn.executemany(
            """
            INSERT INTO check_reports (record_id, report) VALUES (?, ?)
            ON CONFLICT (record_id) DO UPDATE SET report = excluded.report
            """,
            ((record_id, report) for record_id, (_, report) in selected.items() if report is not None),
        )

    return _write(write)


@unwrap_to_error
def _write[T](operation: Callable[[Database], T]) -> Result[T]:
    """Discard cached catalog IDs on rollback, including after an unexpected failure."""
    db = get_database().unwrap()
    try:
        with db.atomic():
            result = operation(db)
    except BaseException as error:
        storage.get().catalog = None
        if not isinstance(error, sqlite3.DatabaseError):
            raise
        return Err([CheckDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])
    return Ok(result)


def _queue_timestamp(db: Database, now: int) -> int:
    """Append after all current pending records, including hidden ones, even if the clock moves back."""
    (latest,) = db.execute(
        "SELECT max(queued_at) FROM current_records WHERE context_id = ?", (_context_id(),)
    ).fetchone()
    return now if latest is None else max(now, latest + 1)


def _enqueue(identities: Sequence[RecordIdentity], *, created_at: int, queued_at: int) -> None:
    """Create pending records in the supplied order and add them to the queue."""
    db = get_database().unwrap()
    context_id = _id_for(record_context.get())
    pending = _id_for(PENDING)
    for identity in identities:
        pair = (context_id, _id_for(identity.check), _id_for(identity.source), _id_for(identity.target))
        (record_id,) = db.execute(
            """
            INSERT INTO check_records (
                context_id, check_id, source_id, target_id, source_digest, target_digest,
                status_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
            """,
            (*pair, identity.source_digest, identity.target_digest, pending, created_at, created_at),
        ).fetchone()
        db.execute(
            """
                INSERT INTO current_records (context_id, check_id, source_id, target_id, record_id, queued_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
            (*pair, record_id, queued_at),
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
