# Task storage

## Goal of the document

This document describes the storage architecture for persistent tasks.

## Scope

This specification applies to the SQLite database in the selected Depmesh cache.
It covers the database lifecycle and the representation of [tasks](../behavior/tasks.md).

## Database lifecycle

Depmesh MUST store one SQLite database named `db.sqlite3` in each project's entry under the selected cache root.
Entry selection and locking MUST follow the Cache entries and Named locks contracts in `specs/behavior/cache.md` in `llm-tool-cli`.
Storage MUST defer entry access, locking and database setup until the first database request.
It MUST reuse the task connection through output finalization and close it on success or failure.
It MUST reject symbolic links at the database path.
Cache cleanup MUST follow the shared Cleanup contract without opening the database.

Storage MUST use SQLite write-ahead logging (WAL) so readers can observe committed data while a writer advances tasks.
A [writing command](../behavior/cli.md#concurrent-task-commands) MUST acquire the project's exclusive `write` lock without waiting before opening the database.
It MUST retain that lock until the connection closes, including between transactions and while processors run.
It MUST NOT hold a database transaction while waiting for a processor.
The lock file MUST be `write.lock` in the same project entry as `db.sqlite3`.

A read command MUST use a read-only connection and one transaction for all its task reads, including catalog and report lookups.
It MUST NOT take the writer lock for an initialized database.
If the database needs creation, conversion to WAL or migration, the command MUST close any existing read transaction and acquire the same writer lock without waiting.
It MUST check and apply any outstanding setup under the lock and release it before reading tasks.

Depmesh MUST use `sqlite-utils` for database access and migrations.
Generic database setup and migration execution MUST remain separate from the task schema and reconciliation logic.
Before using application tables, Depmesh MUST ensure that all migrations in one ordered set have been applied.
The set and each migration MUST have stable names.
New migrations MUST append forward steps independently of configuration versions.
Each migration MUST commit together with its entry in `_sqlite_migrations`.
A failed migration MUST remain pending and prevent further use in that invocation.

Storage MUST enforce foreign keys.
For [action request completion](../behavior/processing.md#action-requests), storage MUST resolve the current task by the outstanding request ID.
It MUST provide typed access to current and obsolete tasks, previously stored pairs and individual task identities.
For [task selection](../behavior/tasks.md#task-selection), storage MUST apply the same filters to task details, current task counts and filtered deletions.
It MUST restrict matches to the supplied policies and apply the supplied ID, status and endpoint filters.
For a [result age](../behavior/tasks.md#result-age) filter, storage MUST select only tasks with results whose `updated_at` is strictly earlier than the cutoff supplied by the caller.
Storage MUST support indexed lookups by task ID and by either canonical endpoint within a policy so that a narrow selection does not require scanning all of that policy's tasks.
A supplied status or endpoint filter with no values in the [catalog](#catalog) MUST match no tasks.
When the caller supplies [resolved file selections](../behavior/config.md#resolving-file-selections), storage MUST restrict the rows to matches for each policy's selection before counting, constructing task details or deleting tasks.
It MUST include each matching task once, even when both endpoints match the `either` matching mode.
For [task summaries](../behavior/tasks.md#task-summaries), storage MUST group counts by policy and stored status in the database without fetching individual task details or reports.
Storage MUST retrieve task details without reading reports.
It MUST derive the stored file states from the presence or absence of the corresponding digests.
It MUST return these details in ascending timestamp order, breaking ties by ascending task ID.
The timestamp MUST be [`queued_at`](#queue-order) for current pending tasks and `updated_at` for all other tasks.
When no further filtering or ordering is needed, the caller MAY request only the first matching tasks up to the query limit.
Storage MUST read reports separately for a supplied collection of task IDs.
It MUST return only existing reports keyed by the requested IDs, preserving the exact text of each report, including empty strings.
Storage MUST apply all requested task changes in one transaction and preserve the supplied order of new tasks.
Storage MUST perform [cleanup](../behavior/tasks.md#retention-of-obsolete-pending-tasks) in the same transaction after applying the other scan changes.
It MUST delete only obsolete pending tasks of the supplied policies with `updated_at` strictly before the supplied cutoff.
It MUST return the number of tasks deleted only after the transaction commits.
`depmesh.tasks` owns [invalidation and reuse decisions](../behavior/tasks.md#invalidation), [processing order](../behavior/tasks.md#processing-order) and [result changes](../behavior/tasks.md#recording-results).
Expected database failures MUST identify the database path and reason through the [error architecture](./errors.md).
Cache acquisition failures MUST retain their original diagnostics.

## Catalog

The single `catalog` table MUST assign a unique integer `id` to each distinct `word`.
Normalized project paths, policy names and status names MUST share this mapping.
Identical text MUST use the same ID in every role.
Different text, including differences in case or surrounding whitespace, MUST remain distinct.
Storage MUST load the mapping into memory on first use and share it across operations in the invocation.
After rollback, subsequent operations MUST see only committed IDs.
The active configuration determines visibility and status ordering independently of the catalog.

## Tasks

Each row of `check_records` MUST represent one [task identity](../behavior/config.md#task-identity).
Its integer primary key `id` MUST be database-assigned and never reused after deletion.
The following columns MUST reference `catalog.id`.

- `check_id` identifies the policy name.
- `source_id` and `target_id` identify the canonical paths.
- `status_id` identifies the status.

The database MUST enforce uniqueness across the policy ID, both ordered path IDs and their respective `source_digest` and `target_digest`.
Each digest MUST be a 32-byte value or SQL NULL for a missing file.
Two missing values at the same endpoint MUST compare equal for uniqueness.

## Current tasks and reports

A task is current exactly when `current_records` references it.
The primary key MUST be `(check_id, source_id, target_id)`.
The unique `record_id` MUST reference the matching task with the same policy and endpoints.
Invalidation MUST remove only the current mapping.
Reactivation MUST restore the mapping.
An unchanged match MUST leave the mapping in place.

The `check_reports` table MUST contain one row per result with a report, keyed by `record_id` and containing the text in `report`.
Pending tasks MUST have no report.
Storage MUST apply each supplied status and its resulting report to the existing task without creating or removing a current mapping.
One transaction MUST support different statuses and reports by task ID, including requeuing some tasks while assigning results to others.
Withdrawing a result MUST remove its report.
Deleting a task MUST remove its mapping and any report.
For [filtered deletion](../behavior/tasks.md#deleting-tasks), storage MUST distinguish current and obsolete tasks by the presence or absence of the mapping for that task ID.
Storage MUST also support deleting all tasks outside a supplied set of policy names regardless of their mappings.
It MUST count only deleted tasks and return the count only after the transaction commits.

## Action requests

The `action_requests` table MUST assign each new request a distinct integer ID that is never reused in the database.
Its unique `record_id` MUST reference `current_records.record_id` with cascading deletion so that a later reactivation cannot restore an old request.
Storage MUST retain the [processing inputs](../behavior/processing.md#action-requests) and enough information to verify the instructions and choices against the active configuration.
It MUST reuse an equivalent request or replace the existing request atomically.
Storage MUST remove the request in the same transaction as a result change or successful completion, including completion without a change.

## Queue order

Each row of `check_records` MUST store `created_at` and `updated_at` as integer microseconds since the Unix epoch.
Both MUST initially equal the creation timestamp.
`created_at` MUST remain fixed.
`updated_at` MUST represent the last update to that row.
Storage MUST advance `updated_at` on each [result change](../behavior/tasks.md#recording-results) even if the clock has moved backwards.
Invalidation and reactivation MUST leave the row unchanged.

For a pending task, `current_records.queued_at` MUST record when it most recently entered the queue, in integer microseconds since the Unix epoch.
For a task with a result, `queued_at` MUST be SQL NULL.
Current pending tasks MUST be ordered by ascending `(queued_at, record_id)`.
Newly queued and requeued tasks MUST use a timestamp later than every existing current pending timestamp, including those of hidden tasks.
Tasks created together MAY share a timestamp.
Tasks requeued together MUST share one timestamp so their IDs determine their relative order.
