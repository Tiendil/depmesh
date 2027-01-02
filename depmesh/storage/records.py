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

from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest, FileState
from depmesh.policies.entities import (
    PENDING,
    ActionRequest,
    ActionRequestId,
    PolicyFileSelection,
    PolicyName,
    ProcessingOptions,
    TaskCount,
    TaskCounts,
    TaskCutoff,
    TaskDetails,
    TaskFilters,
    TaskId,
    TaskIdentity,
    TaskLimit,
    TaskReport,
    TaskStatus,
    TaskUpdate,
)
from depmesh.storage.database import get_database, storage
from depmesh.storage.entities import Catalog, CurrentTaskPairs, StoredActionRequest, StoredTask, TaskOrderTime
from depmesh.storage.errors import TaskDatabaseError

_pairs = pydantic.TypeAdapter(frozenset[RelationPair])
_current_pair = pydantic.TypeAdapter(tuple[PolicyName, TaskId, RelationPair])
_count_group = pydantic.TypeAdapter(tuple[PolicyName, TaskStatus])
_reports = pydantic.TypeAdapter(dict[TaskId, TaskReport])
_order_times = pydantic.TypeAdapter(dict[TaskId, TaskOrderTime])


def issue_action_request(request: ActionRequest, options: ProcessingOptions) -> Result[ActionRequestId]:
    """Reuse the outstanding ID for an equivalent decision or replace it atomically."""

    def write(db: Database) -> ActionRequestId:
        row = db.execute(
            "SELECT id, digest, processing_options FROM action_requests WHERE record_id = ?",
            (request.task_id,),
        ).fetchone()
        digest = request.digest
        if row is not None:
            request_id, saved_digest, options_json = row
            if saved_digest == digest and options.is_equivalent_to(
                ProcessingOptions.model_validate_json(options_json)
            ):
                return ActionRequestId.build(request_id)

        (request_id,) = db.execute(
            """
            INSERT OR REPLACE INTO action_requests (record_id, digest, processing_options)
            VALUES (?, ?, ?) RETURNING id
            """,
            (request.task_id, digest, options.model_dump_json()),
        ).fetchone()
        return ActionRequestId.build(request_id)

    try:
        return _write(write)
    except pydantic.ValidationError as error:
        return Err([TaskDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


@unwrap_to_error
def find_action_request(action_request_id: ActionRequestId) -> Result[StoredActionRequest | None]:
    """Resolve the current task and processing inputs by project-wide request ID."""
    db = get_database().unwrap()
    try:
        # Bind decimal text so a checked ID outside SQLite's integer range simply matches nothing.
        row = db.execute(
            "SELECT record_id, digest, processing_options FROM action_requests WHERE id = ?",
            (str(action_request_id.number),),
        ).fetchone()
        if row is None:
            return Ok(None)
        task_id, digest, options = row
        return Ok(
            StoredActionRequest.model_validate(
                {
                    "task_id": task_id,
                    "digest": digest,
                    "options": ProcessingOptions.model_validate_json(options),
                }
            )
        )
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([TaskDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


def _catalog_ids(words: Collection[str] | None) -> str | None:
    """Bind known catalog IDs as a JSON array, reserving SQL NULL for unrestricted reads."""
    if words is None:
        return None
    ids = get_catalog().ids
    return json.dumps([ids[word] for word in words if word in ids])


@unwrap_to_error
def known_pairs(policy: PolicyName, *, paths: Collection[ProjectPathId] | None) -> Result[frozenset[RelationPair]]:
    """Return distinct current and obsolete pairs, optionally touching the given paths."""
    db = get_database().unwrap()
    try:
        catalog = get_catalog()
        rows = db.execute(
            """
            WITH selected_paths AS (SELECT value FROM json_each(:paths))
            SELECT source_id, target_id FROM check_records
            WHERE check_id = :policy AND source_id IN selected_paths
            UNION
            SELECT source_id, target_id FROM check_records
            WHERE check_id = :policy AND target_id IN selected_paths
            UNION ALL
            SELECT DISTINCT source_id, target_id FROM check_records
            WHERE :paths IS NULL AND check_id = :policy
            """,
            {"policy": catalog.ids.get(policy), "paths": _catalog_ids(paths)},
        )
        pairs = ((catalog.words.get(source_id), catalog.words.get(target_id)) for source_id, target_id in rows)
        return Ok(_pairs.validate_python(pairs))
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([TaskDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


def current_tasks(
    policies: Collection[PolicyName], *, paths: Collection[ProjectPathId] | None
) -> Result[dict[TaskIdentity, StoredTask]]:
    """Read current tasks for the supplied policies, optionally touching the given paths."""
    return _read_current_tasks(policies, None if paths is None else dict.fromkeys(paths))


@unwrap_to_error
def current_task_pairs(policies: Collection[PolicyName]) -> Result[CurrentTaskPairs]:
    """Read only the IDs and canonical endpoints of current tasks, grouped by policy."""
    db = get_database().unwrap()
    try:
        words = get_catalog().words
        rows = db.execute(
            """
            SELECT check_id, record_id, source_id, target_id FROM current_records
            WHERE check_id IN (SELECT value FROM json_each(:policies))
            """,
            {"policies": _catalog_ids(policies)},
        )
        pairs: CurrentTaskPairs = {}
        for policy, task, source, target in rows:
            name, task_id, pair = _current_pair.validate_python(
                (words.get(policy), task, (words.get(source), words.get(target)))
            )
            pairs.setdefault(name, {})[task_id] = pair
        return Ok(pairs)
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([TaskDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


def _selection_parameters(selections: Mapping[PolicyName, PolicyFileSelection] | None) -> dict[str, str | None]:
    """Bind path IDs per restricted policy and identify when a single endpoint suffices."""
    ids = get_catalog().ids
    paths: dict[int, list[int]] = {}
    source_only = []
    target_only = []
    for name, selection in (selections or {}).items():
        if name not in ids or selection.paths is None:
            continue
        policy = ids[name]
        paths[policy] = [ids[path] for path in selection.paths if path in ids]
        if selection.match.matches(source_selected=True, target_selected=False):
            source_only.append(policy)
        if selection.match.matches(source_selected=False, target_selected=True):
            target_only.append(policy)
    return {
        "paths_by_policy": json.dumps(paths) if paths else None,
        "source_only": json.dumps(source_only),
        "target_only": json.dumps(target_only),
    }


def _matching_tasks(
    policies: Collection[PolicyName],
    filters: TaskFilters,
    selections: Mapping[PolicyName, PolicyFileSelection] | None,
    *,
    obsolete: bool,
    select: LiteralString,
) -> tuple[str, dict[str, str | int | None]]:
    """Share the exact set of matches between task details, counts and deletion."""
    query = ["""
        WITH selected_paths AS (
            SELECT CAST(s.key AS INTEGER) AS check_id, p.value AS path_id
            FROM json_each(:paths_by_policy) AS s, json_each(s.value) AS p
        ), eligible AS (
        """]
    if obsolete:
        query.append("""
            SELECT *, NULL AS queued_at FROM check_records
            WHERE id NOT IN (SELECT record_id FROM current_records)
            """)
    else:
        # Use the current mapping's indexes even when a pair has many retained versions.
        query.append("""
            SELECT c.record_id AS id, c.check_id, c.source_id, c.target_id,
                   r.source_digest, r.target_digest, r.status_id, r.updated_at, c.queued_at
            FROM current_records AS c
            JOIN check_records AS r ON r.id = c.record_id
            """)
    query.append("), matches AS (SELECT c.* FROM")
    parameters: dict[str, str | int | None] = {
        **_selection_parameters(selections),
        "policies": _catalog_ids(policies),
    }
    if filters.task_ids:
        # Look up each requested ID directly before applying the policy filters.
        query.append("json_each(:tasks) AS requested CROSS JOIN eligible AS c ON c.id = requested.value")
        parameters["tasks"] = json.dumps(list(filters.task_ids))
    else:
        query.append("eligible AS c")
    query.append("WHERE c.check_id IN (SELECT value FROM json_each(:policies))")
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
                  :paths_by_policy IS NULL
                  OR c.check_id NOT IN (SELECT CAST(key AS INTEGER) FROM json_each(:paths_by_policy))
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
def current_task_counts(
    policies: Collection[PolicyName],
    *,
    filters: TaskFilters,
    selections: Mapping[PolicyName, PolicyFileSelection] | None,
) -> Result[TaskCounts]:
    """Count matching current tasks by policy and stored status, omitting empty groups."""
    db = get_database().unwrap()
    try:
        query, parameters = _matching_tasks(
            policies,
            filters,
            selections,
            obsolete=False,
            select="SELECT check_id, status_id, count(*) FROM matches GROUP BY check_id, status_id",
        )
        rows = db.execute(query, parameters)
        words = get_catalog().words
        counts: TaskCounts = {}
        for policy_id, status_id, count in rows:
            policy, status = _count_group.validate_python((words.get(policy_id), words.get(status_id)))
            counts.setdefault(policy, {})[status] = TaskCount(count)
        return Ok(counts)
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([TaskDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


@unwrap_to_error
def task_details(
    policies: Collection[PolicyName],
    *,
    filters: TaskFilters,
    selections: Mapping[PolicyName, PolicyFileSelection] | None,
    obsolete: bool,
    limit: TaskLimit | None,
) -> Result[list[TaskDetails]]:
    """Order by queue entry time for queued work or last update otherwise, then by ID. Omit reports."""
    db = get_database().unwrap()
    try:
        words = get_catalog().words
        query, parameters = _matching_tasks(
            policies,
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
                TaskDetails.model_validate(
                    {
                        "task_id": task_id,
                        "policy": words.get(policy),
                        "source": words.get(source),
                        "source_state": FileState.missing if source_missing else FileState.present,
                        "target": words.get(target),
                        "target_state": FileState.missing if target_missing else FileState.present,
                        "status": words.get(status),
                        "report": None,
                    }
                )
                for task_id, policy, source, source_missing, target, target_missing, status in rows
            ]
        )
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([TaskDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


@unwrap_to_error
def task_order_times(task_ids: Collection[TaskId]) -> Result[dict[TaskId, TaskOrderTime]]:
    """Return each current task's queue entry or result update time in microseconds."""
    if not task_ids:
        return Ok({})
    db = get_database().unwrap()
    try:
        rows = db.execute(
            """
            SELECT c.record_id, coalesce(c.queued_at, r.updated_at)
            FROM current_records AS c JOIN check_records AS r ON r.id = c.record_id
            WHERE c.record_id IN (SELECT value FROM json_each(?))
            """,
            (json.dumps(list(task_ids)),),
        )
        return Ok(_order_times.validate_python(dict(rows)))
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([TaskDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


@unwrap_to_error
def task_reports(task_ids: Collection[TaskId]) -> Result[dict[TaskId, TaskReport]]:
    """Read the stored reports for the supplied IDs, omitting IDs without reports."""
    if not task_ids:
        return Ok({})
    db = get_database().unwrap()
    try:
        rows = db.execute(
            """
            SELECT record_id, report FROM check_reports
            WHERE record_id IN (SELECT value FROM json_each(?))
            """,
            (json.dumps(list(task_ids)),),
        )
        return Ok(_reports.validate_python(dict(rows)))
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([TaskDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


def differing_current_tasks(
    policies: Collection[PolicyName],
    *,
    digests: Mapping[ProjectPathId, FileDigest | None],
    ineligible: Collection[ProjectPathId],
) -> Result[dict[TaskIdentity, StoredTask]]:
    """Read current tasks with a different version at either observed endpoint."""
    # SQLite hex(NULL) is the empty string, distinct from every 32-byte digest.
    # An ineligible path differs from every stored version, including a missing file.
    paths: dict[ProjectPathId, str | None] = {
        path: digest.hex().upper() if digest is not None else "" for path, digest in digests.items()
    }
    paths.update(dict.fromkeys(ineligible))
    return _read_current_tasks(policies, paths)


@unwrap_to_error
def _read_current_tasks(
    policies: Collection[PolicyName], paths: Mapping[ProjectPathId, str | None] | None
) -> Result[dict[TaskIdentity, StoredTask]]:
    """Read all paths or those whose stored digest differs from the supplied hex value.

    A null filter accepts any current version of that path.
    """
    db = get_database().unwrap()
    current = {}
    try:
        catalog = get_catalog()
        # Reuse the requested policy names without parsing the same name for every row.
        policies_by_id = {catalog.ids[policy]: policy for policy in policies if policy in catalog.ids}
        selected_paths = None
        if paths is not None:
            selected_paths = json.dumps(
                {catalog.ids[path]: digest for path, digest in paths.items() if path in catalog.ids}
            )
        # CROSS JOIN makes SQLite iterate paths first so each index lookup
        # uses both the policy and the endpoint path.
        rows = db.execute(
            """
            WITH selected_policies AS (SELECT value FROM json_each(:policies)),
                 selected_paths AS (SELECT CAST(key AS INTEGER) AS path_id, value AS digest FROM json_each(:paths)),
                 records AS (
                     SELECT c.record_id FROM selected_paths AS p
                     CROSS JOIN current_records AS c
                     JOIN check_records AS r ON r.id = c.record_id
                     WHERE c.check_id IN selected_policies AND c.source_id = p.path_id
                       AND hex(r.source_digest) IS NOT p.digest
                     UNION
                     SELECT c.record_id FROM selected_paths AS p
                     CROSS JOIN current_records AS c
                     JOIN check_records AS r ON r.id = c.record_id
                     WHERE c.check_id IN selected_policies AND c.target_id = p.path_id
                       AND hex(r.target_digest) IS NOT p.digest
                     UNION ALL
                     SELECT record_id FROM current_records
                     WHERE :paths IS NULL AND check_id IN selected_policies
                 )
            SELECT r.check_id, r.id, r.status_id, r.source_id, r.source_digest, r.target_id, r.target_digest
            FROM records
            JOIN check_records AS r ON r.id = records.record_id
            """,
            {"policies": json.dumps(list(policies_by_id)), "paths": selected_paths},
        )
        for policy_id, task_id, status_id, source_id, source_digest, target_id, target_digest in rows:
            identity = TaskIdentity.model_validate(
                {
                    "policy": policies_by_id[policy_id],
                    "source": catalog.words.get(source_id),
                    "source_digest": source_digest,
                    "target": catalog.words.get(target_id),
                    "target_digest": target_digest,
                }
            )
            current[identity] = StoredTask.model_validate({"id": task_id, "status": catalog.words.get(status_id)})
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([TaskDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])
    return Ok(current)


@unwrap_to_error
def find(identity: TaskIdentity) -> Result[StoredTask | None]:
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
                catalog.ids.get(identity.policy),
                catalog.ids.get(identity.source),
                catalog.ids.get(identity.target),
                identity.source_digest,
                identity.target_digest,
            ),
        ).fetchone()
        if row is None:
            return Ok(None)
        task_id, status_id = row
        return Ok(StoredTask.model_validate({"id": task_id, "status": catalog.words.get(status_id)}))
    except (sqlite3.DatabaseError, pydantic.ValidationError) as error:
        return Err([TaskDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])


def apply(
    *,
    deactivate: Sequence[TaskId],
    reactivate: Sequence[TaskId],
    enqueue: Sequence[TaskIdentity],
    policies: Collection[PolicyName],
    cutoff: TaskCutoff,
) -> Result[TaskCount]:
    """Apply a scan and count obsolete pending tasks of the supplied policies removed by the cutoff."""

    def write(db: Database) -> TaskCount:
        db.conn.executemany("DELETE FROM current_records WHERE record_id = ?", ((i,) for i in deactivate))
        if reactivate or enqueue:
            now = time.time_ns() // 1000
            # New IDs follow every retained ID, so one timestamp orders both groups.
            queued_at = _queue_timestamp(db, now)
            pending = get_catalog().ids.get(PENDING)
            db.conn.executemany(
                """
                INSERT INTO current_records (check_id, source_id, target_id, record_id, queued_at)
                SELECT check_id, source_id, target_id, id, CASE WHEN status_id = ? THEN ? END
                FROM check_records WHERE id = ?
                """,
                ((pending, queued_at, i) for i in reactivate),
            )
            if enqueue:
                _enqueue(enqueue, created_at=now, queued_at=queued_at)
        return _delete_obsolete_pending(db, policies, cutoff)

    return _write(write)


def _delete_obsolete_pending(db: Database, policies: Collection[PolicyName], cutoff: TaskCutoff) -> TaskCount:
    """Use the final current mappings to cover new and previously obsolete tasks together."""
    cursor = db.execute(
        """
        DELETE FROM check_records
        WHERE status_id = :pending AND updated_at < :cutoff
          AND check_id IN (SELECT value FROM json_each(:policies))
          AND id NOT IN (SELECT record_id FROM current_records)
        """,
        {
            "pending": get_catalog().ids.get(PENDING),
            "cutoff": max(cutoff, -(2**63)),
            "policies": _catalog_ids(policies),
        },
    )
    return TaskCount(cursor.rowcount)


def delete_tasks(
    policies: Collection[PolicyName],
    *,
    filters: TaskFilters,
    selections: Mapping[PolicyName, PolicyFileSelection] | None,
    obsolete: bool,
) -> Result[TaskCount]:
    """Delete the matching versions and let their mappings and reports cascade."""

    def write(db: Database) -> TaskCount:
        query, parameters = _matching_tasks(
            policies,
            filters,
            selections,
            obsolete=obsolete,
            select="DELETE FROM check_records WHERE id IN (SELECT id FROM matches)",
        )
        db.execute(query, parameters)
        # A statement starting with WITH has no cursor row count. Exclude cascaded deletions.
        (removed,) = db.execute("SELECT changes()").fetchone()
        return TaskCount(removed)

    return _write(write)


def delete_tasks_except(policies: Collection[PolicyName]) -> Result[TaskCount]:
    """Keep all versions for the supplied policy names and delete every other task."""

    def write(db: Database) -> TaskCount:
        cursor = db.execute(
            """
            DELETE FROM check_records
            WHERE check_id NOT IN (SELECT value FROM json_each(:policies))
            """,
            {"policies": _catalog_ids(policies)},
        )
        return TaskCount(cursor.rowcount)

    return _write(write)


def update_results(changes: Mapping[TaskId, TaskUpdate], *, completed_task: TaskId | None = None) -> Result[None]:
    """Retire requests and save changed results together, including completions with no result change."""
    if not changes and completed_task is None:
        return Ok(None)

    def write(db: Database) -> None:
        affected = set(changes)
        if completed_task is not None:
            affected.add(completed_task)
        db.execute(
            "DELETE FROM action_requests WHERE record_id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(affected)),),
        )
        if not changes:
            return
        timestamp = time.time_ns() // 1000
        requeue = any(status == PENDING for status, _ in changes.values())
        queued_at = _queue_timestamp(db, timestamp) if requeue else None
        db.conn.executemany(
            "UPDATE check_records SET status_id = ?, updated_at = max(updated_at + 1, ?) WHERE id = ?",
            ((_id_for(status), timestamp, task_id) for task_id, (status, _) in changes.items()),
        )
        db.conn.executemany(
            "UPDATE current_records SET queued_at = ?1 WHERE record_id = ?2 AND queued_at IS NOT ?1",
            ((queued_at if status == PENDING else None, task_id) for task_id, (status, _) in changes.items()),
        )
        db.conn.executemany(
            "DELETE FROM check_reports WHERE record_id = ?",
            ((task_id,) for task_id, (_, report) in changes.items() if report is None),
        )
        db.conn.executemany(
            """
            INSERT INTO check_reports (record_id, report) VALUES (?, ?)
            ON CONFLICT (record_id) DO UPDATE SET report = excluded.report
            """,
            ((task_id, report) for task_id, (_, report) in changes.items() if report is not None),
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
        return Err([TaskDatabaseError(path=storage.get().path, reason=str(error)).with_cause(error)])
    return Ok(result)


def _queue_timestamp(db: Database, now: int) -> int:
    """Append after all current pending tasks, including hidden ones, even if the clock moves back."""
    (latest,) = db.execute("SELECT max(queued_at) FROM current_records").fetchone()
    return now if latest is None else max(now, latest + 1)


def _enqueue(identities: Sequence[TaskIdentity], *, created_at: int, queued_at: int) -> None:
    """Create pending tasks in the supplied order and add them to the queue."""
    db = get_database().unwrap()
    pending = _id_for(PENDING)
    for identity in identities:
        pair = (_id_for(identity.policy), _id_for(identity.source), _id_for(identity.target))
        (task_id,) = db.execute(
            """
            INSERT INTO check_records (
                check_id, source_id, target_id, source_digest, target_digest,
                status_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
            """,
            (*pair, identity.source_digest, identity.target_digest, pending, created_at, created_at),
        ).fetchone()
        db.execute(
            """
            INSERT INTO current_records (check_id, source_id, target_id, record_id, queued_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (*pair, task_id, queued_at),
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
