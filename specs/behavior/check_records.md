# Check records

## Goal of the document

This document describes how Depmesh maintains check records and their results across scans.

## Scope

This specification covers the lifecycle and selection of check records in the selected project's cache.
Running checkers and deciding the outcome of an assessment are out of scope.

## Check contexts

Each check context MUST have an independent set of records and queue within the selected project's cache.
Invocations MUST share those records exactly when their resolved configuration root, cache root and check context match.
Depmesh MUST compare context values as exact text, including case and surrounding whitespace.
An unused context MUST behave as an empty set of records without prior registration.

All operations in this specification except [listing contexts](#managing-contexts) MUST apply only to the selected context.
[Action request completion](./processing.md#action-requests) selects the context through the outstanding request's record before applying the update.
The context restriction includes discovery of previously stored pairs, invalidation across checks and cleanup of obsolete pending records.
Only records in that context MAY contribute to the frontier, including connections through nonmatching records.
An ID belonging to another context MUST behave like an absent ID, including during validation of late results.
Deleting records of unconfigured checks MUST leave every other context unchanged.

For example, scanning the same pair and file versions in two contexts creates two records with distinct IDs.
Marking one record as passed leaves the other pending.
Changing a file and rescanning the first context leaves the second context's record current until a scan there observes the change.

### Managing contexts

The context list MUST include exactly the contexts with at least one stored record in the selected project's cache.
It MUST give the total number of records that deleting each context would remove.
Listing MUST leave records and queue order unchanged.
A context MUST disappear from the list when its last record is deleted.

Deleting a context MUST remove every record in that context, including its report and any place in the queue.
It MUST preserve every other context.
The [deletion guarantees](#deleting-records) for atomicity, counts and subsequent scans apply.
Deleting an unused context MUST succeed with zero removals.

Both operations MUST include current and obsolete records, even for checks absent from the configuration.
Neither operation depends on the active check definitions.

## Visibility and currency

Only records whose check name appears in the active configuration are visible.
A scan MUST leave hidden records unchanged, including their queue positions.
Restoring a check definition MUST make its retained records visible again.
Filtering out a configured check MUST NOT hide its records.

For each check name and ordered pair of paths, at most one record MAY be current.
A current record represents the versions last matched by a scan until another scan invalidates it.
Pending records and records with results MAY each be current or obsolete.
The queue MUST contain exactly the visible current pending records.
Removing a status from a check definition MUST preserve results with that status.

Every status other than `pending` represents a result, including a result that needs further assessment.
Changing status declarations, descriptions or processors MUST leave record identities, stored results and queue positions unchanged.

**Example:** A record marked `suspected` can carry a report and await review outside the queue.
A scan of the same file versions reuses the result and report.
An `inconsistent` result can prompt an action request for a repair.

## Scan scope

A scan MUST [resolve the file selections](./config.md#resolving-file-selections) before accessing records.
With no participating checks, the scan MUST leave the cache untouched.
The scan MUST cover every pair of each participating check, even when its file selection is empty.
A standalone scan MUST use each check's configured fileset for additional discovery paths.
A scan requested with processing MUST use the effective processing selection for those paths.

The scan MUST [discover pairs](./config.md#discovering-pairs-for-a-check) including previously stored pairs in scope and [observe their versions](./config.md#observing-check-pairs).
It MUST examine both endpoints of each previously current pair in scope, even if the pair no longer matches a rule.
For explicit file lists and filesets, the scan MUST also examine selected paths referenced by any visible current record, even when the policy matches no pair.
A directory filter MUST supply no additional paths for discovery or invalidation.
It MUST NOT examine an out-of-scope counterpart solely to invalidate a record.

## Invalidation

A scan MUST invalidate a visible current record when either condition holds.

- An examined endpoint has become ineligible or its observed digest differs from the stored value, including a change to or from the missing value.
  This applies to either endpoint across all configured checks, even outside the scan scope.
- The record's pair is in scope and the relation's rules no longer connect the two endpoints.
  Omission by a filter or policy alone MUST NOT invalidate a record.

The scan MUST make each invalidated record obsolete.
It MUST remove invalidated pending records from the queue.
It MUST retain every existing result.
It MUST NOT replace a record outside the scan scope.

**Example:** A specification governs two implementations.
When the specification changes, a scan refreshes both pairs even if the check selects only one implementation as a target for processing.

## Matching and reuse

For each discovered pair in scope, the scan MUST use [record identity](./config.md#check-record-identity) to determine the current record.

| Match | Effect |
|---|---|
| Current pending record | Preserve the record and its queue position. |
| Obsolete pending record | Make it current and append it to the queue. |
| Record with a result | Make it current and reuse its result, including after a file revert. |
| No match | Create a current pending record with a fresh record ID and append it to the queue. |

A scan MUST preserve the record ID, creation time and last update time of every retained record, including records it invalidates or reactivates.
It MUST preserve each result's original status and optional report, even when the status is no longer configured.
It MUST NOT delete records with results or run checkers.

The queue MUST preserve the relative order of all surviving pending records across checks and scans.
The scan MUST append reactivated pending records in ascending record ID order after all surviving current pending records, including hidden ones.
New records MUST follow these records in check declaration order and then lexicographic source and target order.

All record changes from a scan MUST take effect together.
If selection, observation or reconciliation fails, the records and queue order MUST remain unchanged.
Repeating a successful scan with unchanged inputs MUST preserve the records and queue order except for cleanup.

### Retention of obsolete pending records

After matching and reuse, the scan MUST delete every visible obsolete pending record whose age exceeds the [configured retention period](./config.md#obsolete-pending-retention).
Age MUST be measured from the record's last update, which for a pending record is its creation or the most recent withdrawal of a result.
Cleanup MUST cover all configured checks, even outside the scan filters, and take effect together with the other scan changes.
The period MUST govern cleanup only.
Until deletion, a record MUST remain eligible for reactivation and [late results](#recording-results).

**Example:** With a one-day retention period, a scan that invalidates a record pending for three days deletes it in that same scan.
If the scan instead reactivates a three-day-old pending record, the record returns to the end of the queue and survives cleanup.

## Scan statistics

The scan MUST count the current records matched in this scan by check and status, including unchanged and reactivated records.
It MUST distinguish participating checks with no matches from checks that did not participate.
It MUST count each distinct path examined for its version once across all checks.
It MUST report the number of new records and the number of obsolete pending records deleted during cleanup across the entire scan.
A change between current and obsolete MUST NOT count as a removal or creation on its own.

## Record selection

Record filters MUST select each matching [visible record](#visibility-and-currency) once, including records from earlier scans.
Summaries and [automatic processing](./processing.md#scheduling) MUST select only current records.
Manual result updates MUST select current records and, by default, allow [late results by record ID](#recording-results).
Queries and filtered deletions MUST select current records by default and only obsolete records when explicitly requested.
An obsolete selection MAY match several records for the same check and canonical pair, each with a different record identity.
Selection MUST NOT discover relation pairs, observe file versions or run checkers.

Depmesh MUST [filter configured checks by name and relation](./config.md#filtering-checks-by-name-and-relation) and resolve any file selections before accessing records.
Automatic processing MUST use the [check's file selection](./config.md#check-file-selection) unless the caller overrides it.
Other record operations MUST leave files unrestricted unless the caller supplies a [direct file selection](#direct-file-selection).
They MUST NOT evaluate a check's default fileset or inherit a previous scan's file selection.
Depmesh MUST match stored endpoints against [each check's resolved selection](./config.md#matching-a-pair-against-a-file-selection).
If selection or a database read fails, Depmesh MUST propagate the failure without returning partial results.

Each supplied filter MUST match.
A repeated filter MUST match when any of its values matches.
The source and target filters MUST compare normalized paths in canonical rule order, regardless of the requested or configured relation direction.
The record ID filter MUST match the database-assigned [record ID](./config.md#check-record-identity).
The status filter MUST compare the exact stored status, including case and surrounding whitespace.
Results with statuses removed from the check definition MUST remain visible and filterable.
A valid filter that matches no records MUST select no records.

**Example:** A scan queues 500 records in an empty cache.
A check's fileset includes the targets of 20 records.
With policy `target`, processing selects those 20 records.
An unfiltered summary counts all 500 and an unfiltered query returns all 500.

### Direct file selection

A direct selection MUST supply the same files to every participating check.
Depmesh MUST use each check's [pair selection policy](./config.md#check-file-selection) unless the caller supplies a policy for all checks.
The selection MUST match the stored endpoints in canonical order and combine with all other record filters.
It MUST take effect before [frontier selection](#frontier), ordering and limits.
Both matching endpoints or duplicate paths MUST NOT cause the same record to match more than once.

Explicit file lists MUST match by normalized path, including missing paths.
An empty list MUST match no records.
For a named fileset, Depmesh MUST validate the name against the active configuration and [resolve the selection](./config.md#resolving-file-selections) only if at least one check participates.
It MUST match stored endpoints against these discovered paths without changing the recorded file states.
Selection failure MUST leave records and queue order unchanged.

A directory MUST match exactly the stored paths strictly below it at any depth, using literal, case-sensitive path components.
Directory matching MUST include missing paths and work even when the directory no longer exists.
It MUST NOT enumerate the filesystem.
The project root selects every stored file path.

**Example:** For a directory selection of `@/src` with policy `target`, a record targeting `@/src/lib/old.py` matches even after the file is deleted.
Records targeting `@/src` or `@/src2/old.py` do not match.

### Result age

An age filter MUST match a record with a result exactly when the time elapsed since its [status or report last changed](#recording-results) exceeds the supplied duration.
Depmesh MUST use one reference time for all records in an invocation.
Pending records MUST NOT match an age filter.

A scan MUST preserve the age of a retained result, including when it becomes obsolete or current again.
An identical result update MUST preserve its age.
The passage of time MUST NOT change records or queue order.

## Record summaries

A summary MUST count the [selected records](#record-selection) by check and stored status, including statuses removed from the check definition.
It MUST include every check selected by name and relation, even when its file selection is empty or no records match the other filters.
It MUST report the total number of matches and totals by status across checks.
When several checks assess the same pair, each matching record MUST contribute separately to the totals.
The summary MUST leave records, reports and queue order unchanged.

## Frontier

[Record queries](#record-queries) and the [processing frontier](./processing.md#processing-frontier) each define which records count as unresolved.
In both cases, Depmesh MUST determine precedence using all [visible current records](#visibility-and-currency), including records outside the selection.
An obsolete record, a hidden record or a pair with no current record MUST NOT contribute a dependency.

Depmesh MUST compare normalized endpoint paths and apply the following rules for direct precedence between records.

- Within a check that declares the canonical relation ID, a record precedes another when its target is the other's source.
- Within a check that declares the reverse ID, a record precedes another when its source is the other's target.
- Between checks, record A precedes record B when B's check lists A's check as a [prerequisite](./config.md#check-definitions) and the records share any endpoint.

Precedence MUST extend through records outside the unresolved set.
Depmesh MUST treat mutually reachable records as one group for precedence.
An unresolved record belongs to the frontier exactly when no unresolved record in another group precedes it directly or transitively.

**Example:** A check in the canonical direction has three pending records `(a, b)`, `(b, c)` and `(x, c)`.
The pending frontier includes `(a, b)` and `(x, c)`.
Only `(b, c)` depends on `(a, b)`, even though two records share target `c`.

**Example:** In the chain `(a, b)`, `(b, c)`, `(c, d)`, the middle record has passed and the others are pending.
In the canonical direction the pending frontier contains only `(a, b)`.
Even if `(c, d)` entered the queue first, a pending frontier query with a limit of one returns `(a, b)`.
If the middle pair has no current record, both pending records are on the frontier.

**Example:** A check in the canonical direction allows the custom result status `skipped`.
The pending pairs are `(a, b)` and `(b, c)`, and file `a` was missing at scan time.
The pending frontier contains only `(a, b)`.
If the caller marks that record `skipped`, the pending frontier advances to `(b, c)`.
A query that includes both `pending` and `skipped` still returns only `(a, b)` on its frontier.

## Record queries

A query MUST return the [selected records](#record-selection), restricted to the [frontier](#frontier) only when requested.
Only a query of current records MAY request the frontier.
The query filters determine which records count as unresolved for this query, independently of processor availability.
Requesting the frontier MUST NOT imply a status filter.
The query MUST apply [ordering and the limit](#processing-order) after any frontier restriction and before [field selection](#record-contents).
It MUST leave the records, reports and queue order unchanged.

### Processing order

The default processing order depends on the records remaining after selection and any frontier restriction.
When all remaining records are pending, the default MUST be [queue order](#matching-and-reuse) for current records and last update time, oldest first, for obsolete records.
Depmesh MUST break ties by ascending record ID.
This order MUST apply across checks regardless of the position of `pending` in each check's status table.
Otherwise, the default MUST order records by the declaration position of their status in their own check's [status table](./config.md#status-definitions), earliest first.
All records with removed statuses MUST form a final group after every configured position.
Within each position and within the final group, Depmesh MUST order records by time, earliest first, breaking ties by ascending record ID.
It MUST use the most recent queue entry time for current pending records and the last update time for all other records.

An explicit ordering MUST compare [record fields](#record-contents) in the requested sequence, using each successive field only to break ties.
It MUST compare record IDs numerically.
It MUST compare all other values lexicographically by their exact text, including status names and file states.
Each field MUST sort in ascending order with absent values last.
An empty report MUST compare as an empty string.
Records equal on all requested fields MUST retain their default processing order.
A limit MUST take the first requested number of records in the resulting order.

### Record contents

Each full record MUST identify its check, record ID and canonical relation ID.
It MUST include both canonical endpoint paths with their file states at scan time, its stored status and any report.
The query MUST use the active configuration for the check description and the canonical relation description, keeping the two descriptions separate.
File edits alone MUST NOT change the stored file states returned by a query.

When the caller selects fields, each returned record MUST include exactly those record fields.
The query MUST preserve every matching row within the limit, even when several rows have identical selected values.
Omitting a field from the output MUST NOT prevent filtering or ordering by that field.

## Recording results

A manual result update MUST apply one requested status and any supplied report to all [selected records](#record-selection).
It MUST determine the matches using the stored values before the update.
An update MUST preserve whether each record is current or obsolete.

By default, a manual update MUST consider an obsolete record only when the caller explicitly supplies its record ID, the record is pending and the requested status is a result.
Every explicitly requested ID MUST identify a visible record eligible under these rules, even when other filters exclude it.
An ineligible ID MUST fail the entire default update.

The caller MAY restrict an update by ID to current records.
In that case, the update MUST select exactly the records a query of current records with the same filters would return.
An absent, hidden or obsolete ID MUST match nothing without preventing other matches.
The update MUST succeed with zero changes if no IDs match.

Manual updates through `checks mark` MUST remain independent of [processor transitions](./config.md#processor-transitions).
[Action request completion](./processing.md#action-requests) MUST restrict the new status to the accepting processor's outputs.
An [automatic update](./processing.md#execution-and-resumption) MUST apply each decision to its own dispatched current record, excluding [stale records](./processing.md#verifying-processor-decisions).
Decisions in one batch MAY assign different statuses and reports.
Each batch is a separate update.

For every update, each requested status MUST belong to the [configured statuses](./config.md#status-definitions) of the record's check.
A disallowed status MUST fail the entire update.
When assigning a result, a supplied report MUST replace that record's report, including when the supplied text is empty.
Omitting the report MUST preserve each record's own report, even when the status changes.
A [Codex decision](./processing.md#codex-processors) with a `null` report MUST have the same effect as omitting the report.
A queued record MUST leave the queue when it receives a result.
Replacing a result MUST NOT retain the previous result for the same record.

Setting a current record with a result to `pending` MUST withdraw its result and report.
The update MUST append these records in ascending record ID order after all current pending records, including hidden ones.
Records already pending MUST keep their positions relative to one another.

An update MUST preserve record identities, record IDs and creation times.
An update MUST advance the record's update time and count the record as changed if and only if its status or report changes.
All changes MUST take effect together.
If selection, validation or persistence fails, the records, reports and queue order MUST remain unchanged.

**Example:** A checker starts assessing record 17.
A scan observes a new target version, retains record 17 as obsolete and queues record 18.
By default, recording a result for 17 leaves 18 pending and removes 17 from consideration for automatic cleanup.
A scan that observes the original inputs again reuses 17 and its result.
If the checker restricts the update for 17 to current records instead, the update changes zero records and both remain pending.

**Example:** Records 1 and 2 have results and records 3 and 4 are pending in that order.
Marking records 2, 3 and 1 as pending changes two records and produces the queue 3, 4, 1, 2.
Repeating the update changes zero records.

## Deleting records

Filtered deletion MUST remove exactly the records a query with the same [record filters](#record-selection) would select at the time of deletion.
An explicit record ID that is absent, hidden or outside the selected set MUST match nothing without preventing other matches.
Deleting a current record MUST leave any obsolete records for the same pair unchanged.
Deleting an obsolete record MUST leave the current record unchanged.

A separate request to delete records of unconfigured checks MUST remove every record whose check name is absent from the active configuration.
It MUST include hidden pending records and both current and obsolete results.
It MUST preserve every record of configured checks, including results with removed statuses.

Either operation MUST remove each selected record together with its report and any place in the queue.
It MUST preserve all other records and the relative order of surviving pending records.
All removals MUST take effect together.
If selection or persistence fails, the records, reports and queue order MUST remain unchanged.
On success, the operation MUST return the number of records removed, including zero when nothing matched.

If a later scan discovers a deleted [record identity](./config.md#check-record-identity), it MUST queue a new pending record with a fresh record ID.
It MUST NOT reuse the deleted result.
