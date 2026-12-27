# Check processing

## Goal of the document

This document describes how Depmesh selects and advances check records through automatic transitions.

## Scope

This specification covers the read-only processing frontier and the behavior of a processing invocation as observed by its caller.
Command syntax and output formatting are out of scope.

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

## Scheduling

A processing invocation MUST use the caller's selection and stopping statuses throughout.
It MUST use current records from earlier scans without discovering pairs or refreshing file versions.
It MUST compute the full processing frontier before the first batch and again after each committed batch.
It MUST apply the following rules in order on every frontier.

1. If the frontier is empty, return `completed`.
   This includes an empty selection and does not imply a favorable assessment.
2. If any record has action `stop`, return `stopped` with the IDs of all such records.
   This applies even when a bound prevents dispatching those records.
3. If all records have action `manual`, return `blocked` with their IDs.
4. If the work bounds exclude every record with action `process`, return `limited`.
5. Otherwise, dispatch the next batch.
   Manual records MUST NOT prevent independent work.

All four outcomes MUST be successful.
The result MUST include the counts of distinct record IDs processed, dispatches and batches in this invocation.
It MUST list IDs in frontier order for `stopped` and `blocked` and return no IDs for other outcomes.

### Work bounds

The caller MUST specify one or more bounds or explicitly allow unbounded work.
The bounds MUST apply together and only to this invocation.

- A positive record limit MUST cap the number of distinct IDs dispatched.
  Reaching it MUST leave previously dispatched IDs eligible for later transitions.
- A positive dispatch limit MUST cap the total number of dispatches.
  Each record in each batch MUST count once, including subsequent transitions of the same record.
- A restriction to the initial frontier MUST allow dispatch only for IDs on the first processing frontier.
  The restriction MUST allow IDs on that frontier to advance through several processors.

**Example:** Two records advance together from `pending` to `review`.
With a record limit of two and a dispatch limit of three, only the first eligible record can advance from `review` to a final status.
The outcome is `limited` with two distinct records, three dispatches and two batches.
A later invocation can resume the other record at `review`.

### Batch selection

Depmesh MUST choose the first record with action `process` allowed by the bounds, in frontier order.
It MUST fill the batch in that order with records from the same frontier, check and processor that fit the remaining bounds.
Records with different input statuses MAY share a batch if that processor accepts them.
Depmesh MUST skip ineligible records without excluding eligible records later in the order.
It MUST respect the configured [batch size and grouping](./config.md#processor-definitions).

- `pair` includes only the first record.
- `source` or `target` requires the same canonical source or target, respectively, as the first record.
- `frontier` imposes no additional grouping restriction.

### Execution and resumption

A `constant` processor MUST assign its sole output status to each record without assessing files, starting a program or supplying a report.
Depmesh MUST commit the batch together using the [result update rules](./check_records.md#recording-results) for current records.
A later invocation MUST resume from the stored statuses and reports under the active check definitions.

Selecting a `command` or `codex` processor for execution MUST fail with `unsupported_processor` before running it.
The failure MUST identify the check, processor name, kind and first record ID of the batch.
Merely declaring such a processor or encountering it outside the selected batch MUST NOT cause this failure.
Any failure MUST stop processing and propagate to the caller.
The failed batch MUST leave its records unchanged.
Earlier committed batches MUST remain available.
