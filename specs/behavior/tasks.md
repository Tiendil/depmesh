# Tasks

## Goal of the document

This document describes how Depmesh maintains tasks and their results across scans.

## Scope

This specification covers the lifecycle and selection of tasks in the selected project's cache.
Running processors and deciding a task's next status are out of scope.

## Visibility and currency

A task applies one policy to specific versions of a link's source and target.
The same link can have tasks for several policies or several versions of its endpoints.
Invocations MUST share one set of tasks and one queue exactly when their resolved configuration root and cache root match.

Only tasks whose policy name appears in the active configuration are visible.
A scan MUST leave hidden tasks unchanged, including their queue positions.
Restoring a policy definition MUST make its retained tasks visible again.
Filtering out a configured policy MUST NOT hide its tasks.

For each policy name and ordered pair of paths, at most one task MAY be current.
A current task represents the versions last matched by a scan until another scan invalidates it.
Pending tasks and tasks with results MAY each be current or obsolete.
The queue MUST contain exactly the visible current pending tasks.
Removing a status from a policy definition MUST preserve results with that status.

Every status other than `pending` represents a result, including a result that needs further processing.
Changing status declarations, descriptions or processors MUST leave task identities, stored results and queue positions unchanged.

**Example:** A task marked `suspected` can carry a report and await review outside the queue.
A scan of the same file versions reuses the result and report.
An `inconsistent` result can prompt an action request for a repair.

## Scan scope

A scan MUST [resolve the file selections](./config.md#resolving-file-selections) before accessing tasks.
With no participating policies, the scan MUST leave the cache untouched.
The scan MUST cover every pair of each participating policy, even when its file selection is empty.
A standalone scan MUST use each policy's configured fileset for additional discovery paths.
A scan requested with processing MUST use the effective processing selection for those paths.

The scan MUST [discover pairs](./config.md#discovering-pairs-for-a-policy) including previously stored pairs in scope and [observe their versions](./config.md#observing-policy-pairs).
It MUST examine both endpoints of each previously current pair in scope, even if the pair no longer matches a rule.
For explicit file lists and filesets, the scan MUST also examine selected paths referenced by any visible current task, even when the policy matches no pair.
A directory filter MUST supply no additional paths for discovery or invalidation.
It MUST NOT examine an out-of-scope counterpart solely to invalidate a task.

## Invalidation

A scan MUST invalidate a visible current task when either condition holds.

- An examined endpoint has become ineligible or its observed digest differs from the stored value, including a change to or from the missing value.
  This applies to either endpoint across all configured policies, even outside the scan scope.
- The task's pair is in scope and the relation's rules no longer connect the two endpoints.
  Omission by a filter or matching mode alone MUST NOT invalidate a task.

The scan MUST make each invalidated task obsolete.
It MUST remove invalidated pending tasks from the queue.
It MUST retain every existing result.
It MUST NOT replace a task outside the scan scope.

**Example:** A specification governs two implementations.
When the specification changes, a scan refreshes both pairs even if the policy selects only one implementation as a target for processing.

**Example:** Two policies apply to the same link and store separate results.
After the target changes, scanning just the first policy makes both tasks obsolete.
Only the first policy gets a replacement task.
The second policy gets its replacement when a scan includes it.

## Matching and reuse

For each discovered pair in scope, the scan MUST use [task identity](./config.md#task-identity) to determine the current task.

| Match | Effect |
|---|---|
| Current pending task | Preserve the task and its queue position. |
| Obsolete pending task | Make it current and append it to the queue. |
| Task with a result | Make it current and reuse its result, including after a file revert. |
| No match | Create a current pending task with a fresh task ID and append it to the queue. |

A scan MUST preserve the task ID, creation time and last update time of every retained task, including tasks it invalidates or reactivates.
It MUST preserve each result's original status and optional report, even when the status is no longer configured.
It MUST NOT delete tasks with results or run processors.

The queue MUST preserve the relative order of all surviving pending tasks across policies and scans.
The scan MUST append reactivated pending tasks in ascending task ID order after all surviving current pending tasks, including hidden ones.
New tasks MUST follow these tasks in policy declaration order and then lexicographic source and target order.

All task changes from a scan MUST take effect together.
If selection, observation or reconciliation fails, the tasks and queue order MUST remain unchanged.
Repeating a successful scan with unchanged inputs MUST preserve the tasks and queue order except for cleanup.

### Retention of obsolete pending tasks

After matching and reuse, the scan MUST delete every visible obsolete pending task whose age exceeds the [configured retention period](./config.md#obsolete-pending-retention).
Age MUST be measured from the task's last update, which for a pending task is its creation or the most recent withdrawal of a result.
Cleanup MUST cover all configured policies, even outside the scan filters, and take effect together with the other scan changes.
The period MUST govern cleanup only.
Until deletion, a task MUST remain eligible for reactivation and [late results](#recording-results).

**Example:** With a one-day retention period, a scan that invalidates a task pending for three days deletes it in that same scan.
If the scan instead reactivates a three-day-old pending task, the task returns to the end of the queue and survives cleanup.

## Scan statistics

The scan MUST count the current tasks matched in this scan by policy and status, including unchanged and reactivated tasks.
It MUST distinguish participating policies with no matches from policies that did not participate.
It MUST count each distinct path examined for its version once across all policies.
It MUST report the number of new tasks and the number of obsolete pending tasks deleted during cleanup across the entire scan.
A change between current and obsolete MUST NOT count as a removal or creation on its own.

## Task selection

Task filters MUST select each matching [visible task](#visibility-and-currency) once, including tasks from earlier scans.
Summaries and [automatic processing](./processing.md#scheduling) MUST select only current tasks.
Manual result updates MUST select current tasks and, by default, allow [late results by task ID](#recording-results).
Queries and filtered deletions MUST select current tasks by default and only obsolete tasks when explicitly requested.
An obsolete selection MAY match several tasks for the same policy and canonical pair, each with a different task identity.
Selection MUST NOT discover relation pairs, observe file versions or run processors.

Depmesh MUST [filter configured policies by name and relation](./config.md#filtering-policies-by-name-and-relation) and resolve any file selections before accessing tasks.
Automatic processing MUST use the [policy's configured fileset](./config.md#policy-file-selection) unless the caller supplies a direct file selection.
Other task operations MUST leave files unrestricted unless the caller supplies a [direct file selection](#direct-file-selection).
They MUST NOT evaluate a policy's default fileset or inherit a previous scan's file selection.
Depmesh MUST match stored endpoints against [each policy's resolved selection](./config.md#matching-a-pair-against-a-file-selection).
If selection or a database read fails, Depmesh MUST propagate the failure without returning partial results.

Each supplied filter MUST match.
A repeated filter MUST match when any of its values matches.
The source and target filters MUST compare normalized paths in canonical rule order, regardless of the requested or configured relation direction.
The task ID filter MUST match the database-assigned [task ID](./config.md#task-identity).
The status filter MUST compare the exact stored status, including case and surrounding whitespace.
Results with statuses removed from the policy definition MUST remain visible and filterable.
A valid filter that matches no tasks MUST select no tasks.

**Example:** A scan queues 500 tasks in an empty cache.
A policy's fileset includes the targets of 20 tasks.
With `match = "target"`, processing selects those 20 tasks.
An unfiltered summary counts all 500 and an unfiltered query returns all 500.

### Direct file selection

A direct selection MUST supply the same files to every participating policy.
Depmesh MUST use each policy's [endpoint matching mode](./config.md#policy-file-selection) by default.
For queries, summaries, manual result updates and filtered deletions, a caller-supplied mode MUST override the matching mode for all participating policies.
The selection MUST match the stored endpoints in canonical order and combine with all other task filters.
It MUST take effect before [frontier selection](#frontier), ordering and limits.
Both matching endpoints or duplicate paths MUST NOT cause the same task to match more than once.

Explicit file lists MUST match by normalized path, including missing paths.
An empty list MUST match no tasks.
For a named fileset, Depmesh MUST validate the name against the active configuration and [resolve the selection](./config.md#resolving-file-selections) only if at least one policy participates.
It MUST match stored endpoints against these discovered paths without changing the recorded file states.
Selection failure MUST leave tasks and queue order unchanged.

A directory MUST match exactly the stored paths strictly below it at any depth, using literal, case-sensitive path components.
Directory matching MUST include missing paths and work even when the directory no longer exists.
It MUST NOT enumerate the filesystem.
The project root selects every stored file path.

**Example:** For a directory selection of `@/src` with `--match target`, a task targeting `@/src/lib/old.py` matches even after the file is deleted.
Tasks targeting `@/src` or `@/src2/old.py` do not match.

### Result age

An age filter MUST match a task with a result exactly when the time elapsed since its [status or report last changed](#recording-results) exceeds the supplied duration.
Depmesh MUST use one reference time for all tasks in an invocation.
Pending tasks MUST NOT match an age filter.

A scan MUST preserve the age of a retained result, including when it becomes obsolete or current again.
An identical result update MUST preserve its age.
The passage of time MUST NOT change tasks or queue order.

## Task summaries

A summary MUST count the [selected tasks](#task-selection) by policy and stored status, including statuses removed from the policy definition.
It MUST include every policy selected by name and relation, even when its file selection is empty or no tasks match the other filters.
It MUST report the total number of matches and totals by status across policies.
When several policies apply to the same link, each matching task MUST contribute separately to the totals.
The summary MUST leave tasks, reports and queue order unchanged.

## Frontier

[Task queries](#task-queries) and the [processing frontier](./processing.md#processing-frontier) each define which tasks count as unresolved.
In both cases, Depmesh MUST determine precedence using all [visible current tasks](#visibility-and-currency), including tasks outside the selection.
An obsolete task, a hidden task or a pair with no current task MUST NOT contribute a dependency.

Depmesh MUST compare normalized endpoint paths and apply the following rules for direct precedence between tasks.

- Within a policy that declares the canonical relation ID, a task precedes another when its target is the other's source.
- Within a policy that declares the reverse ID, a task precedes another when its source is the other's target.
- Between policies, task A precedes task B when B's policy lists A's policy as a [prerequisite](./config.md#policy-definitions) and the tasks share any endpoint.

Precedence MUST extend through tasks outside the unresolved set.
Depmesh MUST treat mutually reachable tasks as one group for precedence.
An unresolved task belongs to the frontier exactly when no unresolved task in another group precedes it directly or transitively.

**Example:** A policy in the canonical direction has three pending tasks `(a, b)`, `(b, c)` and `(x, c)`.
The pending frontier includes `(a, b)` and `(x, c)`.
Only `(b, c)` depends on `(a, b)`, even though two tasks share target `c`.

**Example:** In the chain `(a, b)`, `(b, c)`, `(c, d)`, the middle task has passed and the others are pending.
In the canonical direction the pending frontier contains only `(a, b)`.
Even if `(c, d)` entered the queue first, a pending frontier query with a limit of one returns `(a, b)`.
If the middle pair has no current task, both pending tasks are on the frontier.

**Example:** A policy in the canonical direction allows the custom result status `skipped`.
The tasks for `(a, b)` and `(b, c)` are pending, and file `a` was missing at scan time.
The pending frontier contains only `(a, b)`.
If the caller marks that task `skipped`, the pending frontier advances to `(b, c)`.
A query that includes both `pending` and `skipped` still returns only `(a, b)` on its frontier.

## Task queries

A query MUST return the [selected tasks](#task-selection), restricted to the [frontier](#frontier) only when requested.
Only a query of current tasks MAY request the frontier.
The query filters determine which tasks count as unresolved for this query, independently of processor availability.
Requesting the frontier MUST NOT imply a status filter.
The query MUST apply [ordering and the limit](#processing-order) after any frontier restriction and before [field selection](#task-contents).
It MUST leave the tasks, reports and queue order unchanged.

### Processing order

The default processing order depends on the tasks remaining after selection and any frontier restriction.
When all remaining tasks are pending, the default MUST be [queue order](#matching-and-reuse) for current tasks and last update time, oldest first, for obsolete tasks.
Depmesh MUST break ties by ascending task ID.
This order MUST apply across policies regardless of the position of `pending` in each policy's status list.
Otherwise, the default MUST order tasks by the position of their status in their own [policy's status list](./config.md#policy-statuses), earliest first.
All tasks with removed statuses MUST form a final group after every configured position.
Within each position and within the final group, Depmesh MUST order tasks by time, earliest first, breaking ties by ascending task ID.
It MUST use the most recent queue entry time for current pending tasks and the last update time for all other tasks.

An explicit ordering MUST compare [task fields](#task-contents) in the requested sequence, using each successive field only to break ties.
It MUST compare task IDs numerically.
It MUST compare all other values lexicographically by their exact text, including status names and file states.
Each field MUST sort in ascending order with absent values last.
An empty report MUST compare as an empty string.
Tasks equal on all requested fields MUST retain their default processing order.
A limit MUST take the first requested number of tasks in the resulting order.

### Task contents

Each full task MUST identify its policy, task ID and canonical relation ID.
It MUST include both canonical endpoint paths with their file states at scan time, its stored status and any report.
The query MUST use the active configuration for the policy description and the canonical relation description, keeping the two descriptions separate.
File edits alone MUST NOT change the stored file states returned by a query.

When the caller selects fields, each returned task MUST include exactly those task fields.
The query MUST preserve every matching row within the limit, even when several rows have identical selected values.
Omitting a field from the output MUST NOT prevent filtering or ordering by that field.

## Recording results

A manual result update MUST apply one requested status and any supplied report to all [selected tasks](#task-selection).
It MUST determine the matches using the stored values before the update.
An update MUST preserve whether each task is current or obsolete.

By default, a manual update MUST consider an obsolete task only when the caller explicitly supplies its task ID, the task is pending and the requested status is a result.
Every explicitly requested ID MUST identify a visible task eligible under these rules, even when other filters exclude it.
An ineligible ID MUST fail the entire default update.

The caller MAY restrict an update by ID to current tasks.
In that case, the update MUST select exactly the tasks a query of current tasks with the same filters would return.
An absent, hidden or obsolete ID MUST match nothing without preventing other matches.
The update MUST succeed with zero changes if no IDs match.

Manual updates through `tasks mark` MUST remain independent of [processor transitions](./config.md#processor-transitions).
[Action request completion](./processing.md#action-requests) MUST restrict the new status to the accepting processor's outputs.
An [automatic update](./processing.md#execution-and-resumption) MUST apply each decision to its own dispatched current task, excluding [stale tasks](./processing.md#verifying-processor-decisions).
Decisions in one batch MAY assign different statuses and reports.
Each batch is a separate update.

For every update, each requested status MUST belong to the [status list](./config.md#policy-statuses) of the task's policy.
A disallowed status MUST fail the entire update.
When assigning a result, a supplied report MUST replace that task's report, including when the supplied text is empty.
Omitting the report MUST preserve each task's own report, even when the status changes.
A [Codex decision](./processing.md#codex-processors) with a `null` report MUST have the same effect as omitting the report.
A queued task MUST leave the queue when it receives a result.
Replacing a result MUST NOT retain the previous result for the same task.

Setting a current task with a result to `pending` MUST withdraw its result and report.
The update MUST append these tasks in ascending task ID order after all current pending tasks, including hidden ones.
Tasks already pending MUST keep their positions relative to one another.

An update MUST preserve task identities, task IDs and creation times.
An update MUST advance the task's update time and count the task as changed if and only if its status or report changes.
All changes MUST take effect together.
If selection, validation or persistence fails, the tasks, reports and queue order MUST remain unchanged.

**Example:** A processor starts assessing task 17.
A scan observes a new target version, retains task 17 as obsolete and queues task 18.
By default, recording a result for 17 leaves 18 pending and removes 17 from consideration for automatic cleanup.
A scan that observes the original inputs again reuses 17 and its result.
If the processor restricts the update for 17 to current tasks instead, the update changes zero tasks and both remain pending.

**Example:** Tasks 1 and 2 have results and tasks 3 and 4 are pending in that order.
Marking tasks 2, 3 and 1 as pending changes two tasks and produces the queue 3, 4, 1, 2.
Repeating the update changes zero tasks.

## Deleting tasks

Filtered deletion MUST remove exactly the tasks a query with the same [task filters](#task-selection) would select at the time of deletion.
An explicit task ID that is absent, hidden or outside the selected set MUST match nothing without preventing other matches.
Deleting a current task MUST leave any obsolete tasks for the same pair unchanged.
Deleting an obsolete task MUST leave the current task unchanged.

A separate request to delete tasks of unconfigured policies MUST remove every task whose policy name is absent from the active configuration.
It MUST include hidden pending tasks and both current and obsolete results.
It MUST preserve every task of configured policies, including results with removed statuses.

Either operation MUST remove each selected task together with its report and any place in the queue.
It MUST preserve all other tasks and the relative order of surviving pending tasks.
All removals MUST take effect together.
If selection or persistence fails, the tasks, reports and queue order MUST remain unchanged.
On success, the operation MUST return the number of tasks removed, including zero when nothing matched.

If a later scan discovers a deleted [task identity](./config.md#task-identity), it MUST queue a new pending task with a fresh task ID.
It MUST NOT reuse the deleted result.
