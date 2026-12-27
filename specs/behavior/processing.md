# Check processing

## Goal of the document

This document describes how Depmesh determines which check records can advance and what action each requires.

## Scope

This specification covers the read-only processing frontier returned to application callers.
Scheduling, processor execution and result updates are out of scope.

## Processing frontier

The caller MAY select checks by name and relation and supply either a mode or a direct file selection.
Depmesh MUST apply the [record selection](./check_records.md#record-selection) rules to visible current records in the selected [check context](./check_records.md#check-contexts).
The caller MAY supply a set of stopping statuses.
Omitting the set MUST be equivalent to supplying an empty set.
Depmesh MUST compare stopping statuses with stored statuses by exact text, independently of which checks declare them.

A selected record MUST count as unresolved exactly when its status is a stopping status or is absent from its own check's [final statuses](./config.md#status-definitions).
Depmesh MUST determine the [frontier](./check_records.md#frontier) of all unresolved records before considering whether a processor accepts each status.
Depmesh MUST return exactly the records on that frontier, once each, in the default [processing order](./check_records.md#processing-order).
Each record MUST include its check name, record ID and stored status.
It MUST include both canonical paths with their file states at scan time and any stored report.
An empty frontier MUST produce an empty result.

Each returned record MUST have exactly one action, determined by the first applicable rule.

1. `stop` if the stored status matches a stopping status, even if it is final or has a processor.
2. `process` if a [processor](./config.md#processor-definitions) of this check accepts the stored status.
3. `manual` otherwise, including when the check no longer declares the stored status.

Selection MUST leave records, reports and queue order unchanged.
It MUST NOT scan files or run processors.
If selection or a storage read fails, Depmesh MUST propagate the failure without returning partial results.

**Example:** In the canonical direction, `(a, b)` awaits a manual decision and `(b, c)` is pending.
An independent pending pair `(x, y)` has a processor.
The frontier includes `(a, b)` with `manual` and `(x, y)` with `process`.
After `(a, b)` receives a final `failed` result, `(b, c)` can advance.
If `failed` is a stopping status, `(a, b)` instead appears with `stop` and still blocks `(b, c)`.
