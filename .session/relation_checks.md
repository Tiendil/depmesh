# Relation checks

## Goal of the document

This document describes how Depmesh discovers checks of related artifacts and exposes their status to an external coordinator.

## Scope

This session draft covers the first version of relation checks through project configuration, the CLI and the local cache.
It describes proposed behavior and supersedes the earlier interface sketches in [the discussion record](./relation_states.md).
For decisions already implemented, follow the working tree and the [check record](../specs/behavior/check_records.md), [configuration](../specs/behavior/config.md), [CLI](../specs/behavior/cli.md) and [storage](../specs/architecture/storage.md) specifications.

Depmesh owns discovery, record identity, result reuse and storage.
Only individual check records have statuses.
Depmesh does not assign an aggregate status to a relation pair.
The coordinator chooses what to process, runs checkers and decides how to handle findings or execution failures.
A checker can be a program, an agent or a person.
Check composition, managing child agents, concurrent edits during a check and database recovery are outside this version.

## Dictionary

- `relation pair` — one configured relation connecting a particular source and target in the order established by its rule.
- `check definition` — a named assessment of one relation, called a `check` in configuration.
- `check context` — a caller-supplied text value that identifies an independent set of records and queue in the project's cache.
- `check record` — one named check applied to a canonical source and target with their observed file digests.
- `record identity` — the combination of check name, ordered paths, and file digests used to match a check record.
- `record ID` — the integer a database assigns to a stored check record.
- `check result` — a completed assessment consisting of a result status and an optional report.
- `status` — `pending` for a record without a result, or the result status for a completed assessment.
- `file selector` — a named command that supplies project paths.
- `mode` — a named file selection and pair selection policy supported by a check.
- `queue` — the current pending records of configured checks in the selected context, in processing order.
- `frontier` — the matching records that can be processed first according to the dependencies between records.

## Temporary integration

The [inconsistency checker](../bin/inconsistency-check.py), its [configuration](../consistency.toml) and the [Donna workflow](../workflows/inconsistency-check.donna.md) exercise relation checking in this repository while the `checks` commands are under development.
The [`check:consistency` mise task](../.mise/tasks/checks.toml) runs the checker on the host.
The checker MUST invoke Depmesh through `mise run depmesh:cli --` so it uses the working tree in the development container.

The checker is a temporary external consumer of Depmesh.
Keep the script, its configuration and its behavior out of `./specs/`.
If Depmesh takes over a responsibility, specify the resulting Depmesh behavior independently of this integration.

While developing Depmesh, contributors MUST keep the script, configuration and workflow in sync with the working tree.
Each change that affects these tools MUST include the corresponding updates to them.
As the CLI takes over discovery, queue management and result storage, the checker MUST use the available commands and retire the corresponding local logic.
The script continues to coordinate external agents and Donna manages the loop for resolving findings and checking the changes again.

### Selecting and assessing the frontier

Use one cache for both consistency checks. Supply `--context strict` for strict mode and `--context incremental:<merge-base>` for incremental mode on every check command.
Keep the original context in the dismissal command and skip the dismissal if the context has changed.
Scan the full check and request the frontier with `checks query --context CONTEXT --status pending --status inconsistent --frontier` for that check.
In strict mode, include all pairs and assess the current files in full, independently of Git.
In incremental mode, add `--files-from - --match target` to the query and supply the targets changed since the Git comparison base.
Records outside those targets still connect related pairs.
Previewing the frontier refreshes the cache without recording results or starting agents.

The coordinator marks a pending record `skipped` with an explanation if either file was missing at scan time.
Both consistency checks declare this custom result status.
The coordinator runs agents only for pending records with both files present.
Agents read live files, so the script cannot tell which versions they assessed if a file changes during the assessment.
Before recording decisions, the script checks the comparison base for incremental checks, rescans and verifies that the check and relation information in the prompt still applies.
It submits the original IDs with `checks mark`, `--if-current` and `--status pending`.
If Depmesh skips any IDs, keep the results for matching records and repeat the cycle.
Dismissals use `--if-current --status inconsistent` after the coordinator verifies the finding on the selected frontier.
A new prerequisite can move an unchanged record off the frontier. Save the result and consult the selected frontier again before presenting a finding.

## CLI

```text
depmesh checks scan --context TEXT [--mode NAME] [--check NAME]... [--relation ID]...
depmesh checks summary --context TEXT [FILTERS]
depmesh checks query --context TEXT [FILTERS] [--frontier] [PROJECTION] [ORDERING] [LIMIT]
depmesh checks mark STATUS --context TEXT FILTERS [--if-current] [--report TEXT]
depmesh checks delete --context TEXT FILTERS
depmesh checks delete --context TEXT --unconfigured
depmesh context list
depmesh context delete TEXT
depmesh cache clean [--global | --all]
```

The [general CLI contract](../specs/behavior/cli.md) applies to global options, path handling, output protocols, diagnostics and exit statuses.
Each `checks` command requires exactly one nonempty `--context TEXT` and operates only on that [check context](../specs/behavior/check_records.md#check-contexts) in the [selected project's database](#database-lifecycle).
The context is independent of the record filters. The examples below use `local`.
[`context list`](../specs/behavior/cli.md#list-contexts) shows every context with stored records and counts all records in each.
[`context delete local`](../specs/behavior/cli.md#delete-a-context) deletes all records in `local`, including obsolete and hidden records, without confirmation.
[`cache clean`](../specs/behavior/cli.md#cache-command) clears only the selected project's cache by default.

For `scan`, each participating check's [mode](#scan-modes-and-filters) determines which pairs Depmesh examines.
The other `checks` commands apply [filters to stored records](#record-filters) of configured checks.
For all `checks` commands, repeated values within one filter are alternatives.
Different filters MUST all match.
`mark` and filtered `delete` each require at least one filter or an explicit `--all`.
Use [`delete --unconfigured`](#deleting-records-of-unconfigured-checks) to remove records of checks missing from the configuration.

A coordinator MUST be able to manage the check queue and submit results using only the Depmesh CLI.
It can scan once and then request successive batches of pending records.
Depmesh handles SQLite access, relation discovery and record lookup.

```sh
depmesh checks scan --context local --mode feature
depmesh checks summary --context local
depmesh -p automation checks query --context local --status pending --limit 10
depmesh checks mark passed --context local --record 17
depmesh checks mark failed --context local --record 18 --report "The timeout is 30 seconds. The specification requires 60."
depmesh checks query --context local --status failed
```

Here `17` and `18` are record IDs returned by the pending query, which can include records from earlier scans.
This query uses queue order. Add [`--frontier`](#frontier) to respect dependencies between records before taking a batch.

## Configuration

The optional `file_selectors` and `checks` tables extend the [Depmesh configuration](../specs/behavior/config.md#toml-structure).
Each entry in `checks` MUST name one check definition using a nonempty name with the same permitted characters as [relation IDs](../specs/behavior/config.md#relations).

```toml
version = 3

[filesets]
specification = "@/rules.md"
application = "@/app.py"
worker = "@/worker.py"
application_tests = "@/test_app.py"

[relations.governs]
reverse_id = "governed_by"
description = "Artifacts governed by the specification."
rules = ["specification => application", "specification => worker"]

[relations.tests]
reverse_id = "tested_by"
rules = ["application_tests => application"]

[file_selectors]
branch_changes = ["./bin/changed-files", "branch"]
uncommitted_changes = ["./bin/changed-files", "uncommitted"]

[checks.conformance]
relation = "governs"
description = "Checks whether the implementation conforms to its specification."

[checks.conformance.modes.feature]
files = "branch_changes"
policy = "target"

[checks.conformance.modes.grooming]
files = "branch_changes"
policy = "either"

[checks.test_coverage]
relation = "tested_by"
prerequisites = ["conformance"]
```

- `relation` MUST name one existing relation by its canonical or reverse ID.
  The chosen direction determines [processing order within the check](#dependencies-between-records).
- `prerequisites` MAY list the names of other checks that take precedence when their records share an artifact with this check's records.
  Each name MUST refer to a declared check.
  The list defaults to `[]`.
- `description` explains what the check assesses.
  When present, it MUST be a nonempty string.
  Checker instructions are specified separately.
- `statuses` MAY specify the allowed record statuses and their [default query order](#query).
- `modes` MAY define named modes local to this check.
  Each mode MUST supply `files` and `policy`.
  `files` MUST be `"all"` or the name of a configured file selector.

Several checks MAY assess the same relation independently.
A project can define a more specific relation when different rules determine which pairs qualify.
Checking only newly introduced conflicts and checking the entire implementation require separate check definitions in this version.
Modes MUST affect selection only.

### Check statuses

Every check MUST use the reserved status `pending` for a record without a result.
Projects MUST NOT rename or remove `pending`.
New records start as `pending`.

The default `statuses` list is `["passed", "failed", "pending"]`.
An explicit list replaces the entire default list for that check.
It MUST consist of distinct, nonempty strings.
It MUST contain `pending` exactly once and at least one status for a completed assessment.
Every value except `pending` is a result status.

For example, `statuses = ["inconsistent", "pending", "consistent", "waived"]` places pending work after inconsistencies and before consistent or waived results.
The position of `pending` affects ordering only.
The coordinator decides which results need further action.

Removing a result status from a check definition MUST preserve existing results with that status.
Those results MUST remain readable, countable and filterable.
Depmesh MUST reject new assignments of the removed status for that check.

### Record visibility

A record is visible only when it belongs to the selected context and the selected configuration defines its check name.
Removing a check definition MUST leave its pending records and completed results in the project's database.
Depmesh MUST exclude those records from scans, the queue, summaries, queries, frontier calculation, marking and ordinary deletion.
This includes `query --outdated` and `delete --all`.
Selecting another mode or filtering out a check does not remove its definition.

Restoring the definition makes the records visible again.
Pending records MUST keep their original queue positions relative to other surviving pending records.
The coordinator SHOULD scan the restored check before processing its queue because its files may have changed while it was hidden.
A scan covering the restored check MUST reuse retained results for matching inputs under the [record identity rules](#record-identity-and-reuse).
The caller can explicitly [delete records of unconfigured checks](#deleting-records-of-unconfigured-checks).

### File selectors

Each entry in `file_selectors` maps a selector name to a nonempty array of strings containing the executable followed by its arguments.
The name `all` is reserved for the built-in selection.
Depmesh MUST run the command with the configuration root as its working directory.
It MUST run each requested selector only once per invocation and reuse the resulting set across checks.
It MUST leave unused selectors unexecuted.

The project supplies the example `./bin/changed-files` script.
The script determines the Git comparison base, which changes to include and how to handle untracked files, deletions and renames.
Depmesh applies its configured relation rules and pair selection policies to the paths the script returns.

Selector standard output and the [record filter](#record-filters) `--files-from -` MUST use the same path format.

- The stream MUST contain one UTF-8 path per line, without quoting or escaping.
- Paths MUST be relative to the configuration root or start with `@/`.
- Spaces in a path are literal, including leading and trailing spaces. For example, `src/worker jobs.py` is one path.
- An empty stream selects no files.
- This format cannot represent paths containing line breaks.

For example, the selector can return the specification and one implementation from the configuration above.

```text
@/rules.md
app.py
```

Depmesh MUST normalize and deduplicate paths before applying the selection policy.
If a selector cannot run, exits unsuccessfully or supplies invalid input, the command MUST fail without changing records or queue order.
The same failure guarantee applies to invalid input from `--files-from -`.

## Selecting pairs

A file selection produces a set of project paths.
The pair selection policy tests membership in that original set.
The source and target MUST always follow the [canonical rule](../specs/behavior/config.md#rules), including when discovery starts at the target.

| Policy | Source alone selected | Target alone selected | Both selected |
|---|---|---|---|
| `source` | Yes | No | Yes |
| `target` | No | Yes | Yes |
| `both` | No | No | Yes |
| `either` | Yes | Yes | Yes |

No policy selects a pair when neither endpoint is selected.
Discovering a counterpart MUST NOT expand the original selection.
Multiple matching rules or discovery from both endpoints MUST contribute only one record per check for the same pair and file versions.

### Scan modes and filters

`scan` MUST use `--mode default` when the caller omits `--mode`.
Only the selected [check mode](../specs/behavior/config.md#check-modes) determines the files and pair selection policy for each check.
`scan` MUST reject `--all`, direct file selections and policy overrides.

A check with no declared modes has an implicit `default` with `files = "all"` and `policy = "either"`.
A check that declares any modes supports only those modes.
To include that check in a default scan, declare its `default` mode explicitly.

Depmesh MUST [resolve the requested mode](../specs/behavior/config.md#selecting-check-modes-with-filters) before applying the relation filter.

- Without `--check`, Depmesh MUST skip checks that lack the mode.
  If no check supports the mode, `default` succeeds with an empty selection and any other mode is an argument error.
- With `--check`, Depmesh MUST report an argument error if any named check is unknown or lacks the mode, even if `--relation` would exclude it.

`--check NAME` and `--relation ID` restrict the participating checks.
Either relation ID identifies the same relation for filtering.
Changing the filter MUST NOT swap the endpoints.

In the [example configuration](#configuration), a default scan covers only `test_coverage`.
The other two scans cover only `conformance`.

```sh
depmesh checks scan --context local
depmesh checks scan --context local --mode feature
depmesh checks scan --context local --mode grooming
```

`depmesh checks scan --context local --check conformance` fails because `conformance` has no `default` mode.
If `branch_changes` returns `rules.md` and `app.py`, feature mode selects the pair for `app.py`.
Grooming also includes `worker.py` because the specification changed.
If only `rules.md` changes, feature mode selects neither pair.
Observing its changed digest still [invalidates records referencing the old version](#changes-to-file-versions), but this scan queues no replacements.

## Record identity and reuse

The canonical relation ID and the normalized source and target paths uniquely identify a relation pair.
File edits and reverse lookups preserve this identity.

Depmesh MUST match records by [check record identity](../specs/behavior/config.md#check-record-identity) within the selected context.
Every record MUST retain the check name, both normalized paths in canonical rule order and both [file digests](../specs/behavior/config.md#file-digests) at scan time.
The [file existence rules](../specs/behavior/config.md#file-existence) determine eligibility.
Depmesh MUST accept any pair established by discovery, including eligible missing paths.
Creating an empty file at a missing path changes the record identity.

The database MUST assign each new record a unique integer ID.
When a scan matches a retained record, it MUST reuse that record's ID and any result, including after a file revert.
If the record was deleted, a new record for the same identity MUST receive a fresh ID.
Record IDs are local to the selected database and unique across its contexts.
The caller MUST be able to select an [eligible record](#record-filters) by its ID with `--record RECORD_ID`.
`mark` also accepts [late results](#recording-results) by ID for visible obsolete pending records.

Changing only the check description, selection policy, mode or direction of discovery MUST preserve record IDs and cached results.
Changing `prerequisites` or switching between the two IDs of the same relation MUST also preserve record IDs and results.
Neither change swaps the canonical source and target for selection, filtering or output.
Developers are responsible for existing records when reassigning a check name to another relation.
Changes to an external checker or the Git comparison base alone do not invalidate a result within a context.
The coordinator can select a different context when the comparison base changes.
The coordinator can request reassessment of one record with `depmesh checks mark pending --context local --record RECORD_ID` or [invalidate results for a whole check](#invalidating-results-after-a-checker-change).

## Incremental scanning

`scan` MUST discover pairs and create or reactivate records only for checks and pairs that match the requested scope.
The scope depends on the check and relation filters and each participating check's resolved mode.
For every pair in scope, Depmesh MUST check both file versions, even when only one file was selected.
For a file subset, Depmesh MUST also check selected paths already referenced by visible current records, even if the policy selects no pair for those paths.

### Changes to file versions

When a scan observes a file version, Depmesh MUST compare it with the version stored for that path in every visible current record.
This comparison applies across checks and to either endpoint, including records outside the scan scope.
A change between a digest and the [missing value](../specs/behavior/config.md#file-digests) also counts as a version change.

For each record referencing a different version of the observed file, Depmesh MUST do the following.

- If the record is pending, remove it from the queue and make it obsolete. It can receive a late result until deletion.
- If the record has a result, classify it as obsolete and retain its original file versions, status, report and result age.

Depmesh MUST NOT read the other files of out-of-scope pairs solely to perform this comparison.
It MUST NOT queue replacements for those pairs.
An unchanged file version alone MUST NOT affect any record.
Only a scan covering the check and pair can make a retained obsolete record current again.

### Reconciling pairs in scope

A record is current when a scan has matched it to a pair and neither a file version change nor loss of that pair has since invalidated it.
For each discovered pair in scope, Depmesh MUST match the check name and both endpoint paths and versions.

| Match for the scanned inputs | Required effect |
|---|---|
| A current pending record | Preserve the record and its queue position. |
| An obsolete pending record | Make it current and append it to the queue with its original ID. |
| A retained result, including one from before a file revert | Make the record current and reuse its result. |
| No record | Create a pending record at the end of the queue. |

A scan MUST distinguish loss of a relation from omission by the selection.
For each participating check that selects all files, Depmesh MUST cover every stored pair of that check as well as newly discovered pairs.
This applies to modes with `files = "all"`, including the implicit default.
To establish whether a stored pair still exists, Depmesh MUST consider its paths as explicit inputs.
A missing path can still match a glob when supplied explicitly even if enumeration omits it.
If the rules no longer connect the endpoints of a pair in scope, Depmesh MUST make its current record obsolete.

A scan MUST NOT delete a completed record.
The scan MUST preserve the relative order of pending records that remain valid.
Repeating a successful scan with unchanged inputs MUST leave the records, results and queue order unchanged except for cleanup.
The optional top-level setting `obsolete_pending_retention` defaults to `"1d"` and sets a cleanup threshold measured from the record's last update.
After matching and reuse, a scan [deletes](../specs/behavior/check_records.md#retention-of-obsolete-pending-records) obsolete pending records older than that threshold across all configured checks.
Until deletion, an obsolete pending record can still receive a result or become current again.
For example, with the default threshold, a scan deletes a three-day-old pending record as soon as it becomes obsolete.
If the scan instead matches an already obsolete pending record of the same age, that record returns to the end of the queue without resetting its age.
All scan changes take effect together.

Running the checker and choosing when to process the queue belong to the coordinator.

### A shared file changes

Suppose `rules.md` governs three implementations under the `conformance` check.
After `rules.md` changes from version 1 to version 2, suppose `branch_changes` lists only `app.py`.
The coordinator scans in feature mode.

```sh
depmesh checks scan --context local --check conformance --mode feature
```

| Target | Record for version 1 before the scan | Effect of the scan |
|---|---|---|
| `app.py` | Pending | Make the old record obsolete and queue a record for version 2. |
| `worker.py` | Pending | Make the old record obsolete. |
| `server.py` | Failed with a report | Retain the obsolete result and its report. |

If both pending records are younger than the cleanup threshold, the scan creates one record and removes none.
If `rules.md` reverts to version 1 and `server.py` is unchanged, a scan covering that pair reuses the failed result and its report.

### Scan statistics

`scan` MUST report the same counts by check and status as [`summary`](#summary), restricted to current records covered by this scan after reconciliation.
The counts MUST include reused results and previously queued records in that scope.
The scan MUST also report the following totals.

- Files examined — distinct endpoint paths examined by the scan, including counterparts outside the original file selection.
- Records created — new records added to the queue.
- Records removed — obsolete pending records the scan deleted during cleanup across all configured checks.

Retaining an obsolete result for reuse does not count as a removal.

### Overlapping scans

Suppose a grooming scan queues 500 records.
A feature scan then encounters 20 of the same records, with no changed inputs.
All 500 MUST remain pending in their original order.
A second feature scan MUST have the same effect.

```sh
depmesh checks scan --context local --mode grooming
depmesh checks scan --context local --mode feature
depmesh checks query --context local --status pending
depmesh checks query --context local --status pending --mode feature
```

The second scan reports 20 pending records, zero records created and zero removed.
The first query returns all 500 records.
With the same files selected, the second returns 20.
Neither query removes or reorders the other 480.

If one of those 20 pairs changes, a scan covering it makes the previous record obsolete and queues the new inputs.
Restoring the original inputs and scanning again reuses the retained record and any result.

## Record filters

Depmesh MUST apply the same matching rules to [visible records](#record-visibility) for each command.
The command determines which records are eligible before the filters apply.

| Command | Eligible records | Without filters |
|---|---|---|
| `summary` | Current | Summarize all current records |
| `query` | Current by default, obsolete with `--outdated` | Return all eligible records |
| `mark` | Current, plus obsolete pending records explicitly named by ID for a result unless `--if-current` is set | Reject the command |
| `delete` | Current by default, obsolete with `--outdated` | Reject the command |

- `--check NAME` and `--relation ID` match the check and relation of a record.
- `--source PATH` and `--target PATH` match the canonical endpoint paths.
- `--status STATUS` matches the record's existing status.
- `--record RECORD_ID` selects a particular record.
- `--older-than DURATION` matches results whose ages exceed the supplied duration.
  Pending records have no result and do not match this filter.

The filter `--status pending` matches records without a result across all checks, regardless of their configured result statuses.
`--outdated` selects retained obsolete records for `query` and `delete` and counts as an explicit filter.

Stored records MUST NOT inherit the default scan mode or the most recent scan's selection.
The caller MAY supply `--mode NAME` to apply the [mode and filter rules](#scan-modes-and-filters) to stored endpoints.
Alternatively, the caller MAY supply one direct file selection and choose the [pair selection policy](#selecting-pairs) with `--match POLICY`.

| Direct selection | Meaning for stored records |
|---|---|
| `--all` | Every eligible record, subject to the other filters |
| `--selector NAME` | Paths returned by the configured [file selector](#file-selectors) |
| `ARTIFACT...` | Explicit paths under the [artifact argument rules](../specs/behavior/cli.md#dependencies-command) |
| `--directory PATH` | Files recursively under the given project directory |
| `--files-from -` | Paths read from standard input in the [selector output format](#file-selectors) |

A direct subset MUST include `--match`.
The policy MAY be omitted for `--all`.
Depmesh MUST reject conflicting selections, unknown selectors or policies, and `--match` alone.
It MUST reject any use of `--mode` together with a direct selection or `--match`.
Only an explicit selector or named mode can invoke a selector script when filtering stored records.
Filtering MUST NOT trigger relation discovery or recompute file digests.
An empty selection MUST leave the records and queue order unchanged.

Each `mark` or `delete` invocation MUST select its matches before changing any record and apply all changes in one transaction.
If validation or any update fails, the command MUST leave all records and the queue unchanged.
On success, `mark` MUST report the number of records actually changed and `delete` MUST report the number removed.
Both commands MUST report zero when no records are affected.

## Reading records

`summary` and `query` MUST read the accumulated state in the selected context without reserving records or changing queue order.
A record can reflect an older version of a file until a scan observes the change.
By default, both commands MUST include all visible current records across scans and check definitions.

### Summary

`summary` MUST summarize matching records by check name and status and report totals across the selection.
It MUST count each record once under its current status, including custom result statuses.
It MUST distinguish an empty set from completed work by reporting the total.

For a project with two checks using the default result statuses, a summary can look like this.

```text
Check          Passed  Failed  Pending  Total
conformance       120       3       12    135
test_coverage      85       0        5     90
Total             205       3       17    225
```

### Query

`query` MUST support filtering, field selection, ordering and a result limit.
The caller can request pending records for execution and completed assessments for review independently.
`query --status pending` MUST return every current pending record when used without other options.

The following options apply only to `query`.

- `--frontier` selects the [frontier](#frontier) of the matching current records.
- `--fields FIELD,...` selects the returned fields.
- `--order-by FIELD,...` orders the matching records by the requested fields.
- `--limit N` returns the first `N` records after filtering and ordering, for a positive integer `N`.

When the query selects only current pending records, the default order MUST be first in, first out (FIFO) across checks.
For obsolete pending records, the default order is by last update, oldest first, with record ID breaking ties.
If a single `scan` or `mark` appends several records, it MUST append them in a deterministic order.
For mixed statuses, Depmesh MUST order records by the position of each status in its own check's `statuses` list, earlier positions first.
Current pending records at the same position MUST retain FIFO order.
Records with removed statuses MUST follow records with configured statuses.
An explicit `--order-by` overrides the default ordering and MUST leave the queue unchanged.
Ordering MUST be deterministic, including ties.
Projection MUST NOT prevent filtering or ordering by omitted fields.

A full record MUST include the check name and `record_id`.
It MUST identify the canonical relation and both paths with their file states at scan time.
For a current record, the caller MUST receive the check description and the relation description separately when defined.
The record MUST include its `status` and any report.
This lets the coordinator invoke the checker without reading the database or reconstructing the pair.

```sh
depmesh -p automation checks query --context local --check conformance --source @/rules.md --status pending \
    --fields record_id,target --order-by target --limit 10

depmesh checks query --context local --status failed --target @/app.py \
    --fields record_id,check,source,report
```

The first query requests up to ten implementations awaiting assessment under `rules.md`.
The second lists failed records involving `app.py` as the target, including any reports.

To retrieve the current records for one pair across all checks, combine the relation and both endpoint filters.

```sh
depmesh checks query --context local --relation governs --source @/rules.md --target @/app.py
```

To find pending records for either check in the [example summary](#summary), repeat the check filter.

```sh
depmesh checks query --context local --status pending --check conformance --check test_coverage
```

### Frontier

A coordinator can use `query --frontier` to avoid checking files that may change when it processes earlier records.
For example, the first query below treats only pending records as unresolved.
The second also treats failures as unresolved so the coordinator can address them before checking dependent records.

```sh
depmesh checks query --context local --status pending --frontier
depmesh checks query --context local --status pending --status failed --frontier
```

The ordinary query filters determine which records count as unresolved for this invocation.
`--frontier` MUST NOT imply a status filter or assign special meaning to any result status.
Depmesh MUST reject `--frontier` with `--outdated`.

#### Dependencies between records

The dependency graph MUST include all visible current records in the selected context, including records that do not match the query.
An edge from A to B means A precedes B.
Depmesh MUST compare artifacts by normalized project path when determining these edges.
Depmesh MUST apply the following rules for direct dependencies.

- Within one check, follow the direction of its configured `relation`.
  With the canonical ID, A precedes B when A's target is B's source.
  With the reverse ID, A precedes B when A's source is B's target.
- Between different checks, A precedes B when B's check lists A's check in `prerequisites` and the records share at least one artifact.
  Either endpoint of A can match either endpoint of B.

For example, suppose `governs` connects `a → b → c → d`.
The check's choice of relation ID determines the order of the same three canonical pairs.

| Configured relation ID | First | Second | Third |
|---|---|---|---|
| `governs` | `(a, b)` | `(b, c)` | `(c, d)` |
| `governed_by` | `(c, d)` | `(b, c)` | `(a, b)` |

In the [example configuration](#configuration), the `conformance` record for `(rules.md, app.py)` precedes the `test_coverage` record for `(test_app.py, app.py)`.
Both records have `app.py` as their canonical target.
The `conformance` record for `(rules.md, worker.py)` shares no artifact with that test record and does not delay it.

Suppose all three records are pending.
`query --status pending --frontier` returns the two `conformance` records.
Adding `--check test_coverage` returns the test record because the query now excludes both `conformance` records from unresolved work.
To enforce the prerequisite, include both checks in the query.

#### Selecting the frontier

Depmesh MUST treat each strongly connected component as one group for determining precedence.
Records in a cycle can reach one another and MUST NOT block one another.
A matching record belongs to the frontier exactly when no matching record in another group precedes it, directly or transitively.
Paths through nonmatching visible current records MUST preserve precedence.
Obsolete records, records of unconfigured checks and pairs without a current record MUST NOT contribute paths.
Depmesh MUST NOT discover relations or compute file digests to fill gaps during a query.

For example, consider the three `governs` records in the order above.

| `(a, b)` | `(b, c)` | `(c, d)` | Result of `query --status pending --frontier` |
|---|---|---|---|
| pending | passed | pending | `(a, b)` |
| passed | passed | pending | `(c, d)` |
| pending | never scanned | pending | `(a, b)` and `(c, d)` |

In the first row, processing `(a, b)` could change `b`, requiring another assessment of `(b, c)`.
That assessment could lead to a change in `c`.
In the last row, the selected context contains no record connecting the two pending pairs.

The same gap can occur after a partial scan.
Suppose all three pairs are pending, then `b` changes and a scan covers only `(a, b)`.
The scan replaces the record for `(a, b)` and [makes the pending record obsolete](#changes-to-file-versions) for `(b, c)`.
The frontier now includes both `(a, b)` and `(c, d)`.
If the coordinator needs to preserve this dependency, it can scan both pairs involving `b` before querying the frontier.

Depmesh MUST determine the frontier before applying ordering, limits or field selection.
The [default query order](#query) applies within the frontier unless the caller supplies `--order-by`.
Requesting a frontier MUST leave the stored queue unchanged.
Without `--frontier`, dependencies MUST NOT restrict query results.

## Recording results

`mark` MUST apply the requested status to every eligible match.
The positional `STATUS` is the new status.
The optional `--status` filter selects records by their status before the update.
Depmesh MUST reject a bare `mark STATUS`, even when a report is supplied.
By default, an explicit `--record` ID MUST identify a visible current record or a visible obsolete pending record receiving a result. Otherwise the entire update fails.

Suppose a checker starts assessing record 17.
Before the checker finishes, a scan retains 17 as obsolete and queues record 18 for new file versions.
The checker can run `depmesh checks mark passed --context local --record 17 --status pending` as soon as it has the result for the original versions.
This leaves 17 obsolete and 18 pending. A rollback can reuse the result for 17.
The checker is responsible for knowing which versions it assessed. Depmesh does not require the record to remain on the frontier.

If the checker read live files, rescan the relevant pairs in the same context before submitting the original IDs with `--if-current`.
This option requires at least one `--record` and updates only the current records that match all filters.
For example, `depmesh checks mark passed --context local --record 17 --if-current --status pending` skips the obsolete record 17 and leaves 18 pending.
Skipped IDs do not prevent other matches in the same batch.

The requested status MUST belong to every matching check's `statuses` list.
If any matching check disallows the requested status, Depmesh MUST reject the entire update.

Reports are optional free-form text for every result status.
Only a result can carry a report.
`--report TEXT` supplies the same report for every matching record.
`--report -` reads the report once from standard input and MUST NOT be combined with `--files-from -`.
When assigning a result status without `--report`, Depmesh MUST preserve each record's existing report, even when the status changes.
Repeating the same result status and report MUST preserve the result's age and count as zero changes for that record.
`mark pending` MUST reject `--report` because a pending record has no result.
For each completed record, `mark pending` MUST withdraw the result, including any report, and append the record to the end of the queue.
Marking an already pending record as pending MUST leave its position unchanged.
Records assigned any result status leave the queue.
An update MUST preserve the relative order of records that remain pending.
Replacing or withdrawing a result MUST NOT create a log of successive results.
Retained results for different input versions belong to separate records.

Suppose the queue contains A, B, C and D, in that order.
After A and B receive results, the queue contains C and D.
Marking A pending again produces C, D, A.

To preview the current records that `mark` will update, use `query` with the same filters. Use `query --outdated --status pending` to inspect IDs eligible for late results.
The following commands list failed records and then queue them for reassessment.

```sh
depmesh checks query --context local --status failed
depmesh checks mark pending --context local --status failed
```

The caller can also request reassessment for one specification or for all visible current records in the selected context.

```sh
depmesh checks mark pending --context local --source @/rules.md
depmesh checks mark pending --context local --all
```

A valid finding is a completed assessment.
If a checker exits unsuccessfully, reports an execution error or violates its protocol, the coordinator MUST leave the assessment unchanged.
The coordinator can retry or ask for help.
It can dismiss a finding using a result status supported by the check, optionally recording an explanation.
After a fix to a file, the coordinator scans the affected pairs again.
A file edit alone supplies no verdict.

### Rejected optimization — collecting independent results for one CLI call

We considered a `checks submit` command that would accept a list of updates, each with its own record ID, status and optional report.
The goal was to reduce CLI startup costs when several checkers run in parallel.
Leave this optimization out of scope, including the equivalent proposal to add batch input to `checks mark`.

Parallel checkers finish independently.
If record 17 passes while record 18 is still being assessed, the coordinator should record the result for 17 immediately.
Waiting for 18 delays reuse of the first result and risks losing it if the coordinator stops.
The [temporary coordinator](../bin/inconsistency-check.py) collects results in batches as an implementation choice specific to that script.
Do not treat its batching strategy as a requirement for Depmesh.

Keep the existing ability to apply one decision to several records, for example `depmesh checks mark passed --context local --record 17 --record 18` when both results are already known.

## Deleting records

For visible records, `checks delete` MUST remove exactly the records that `query` would return for the same filters at the time of deletion.
Deleting visible records requires at least one filter or an explicit `--all`.
Deleting a record removes its result or its place in the queue.
A later scan can rediscover the same check and pair and create a pending record.

To clear the queue while keeping completed assessments, delete pending records.

```sh
depmesh checks delete --context local --status pending
```

To preview and then delete obsolete results older than 30 days, use the same filters for both commands.

```sh
depmesh checks query --context local --outdated --older-than 30d
depmesh checks delete --context local --outdated --older-than 30d
```

Each command evaluates its filters independently.
Another result can cross the 30-day threshold between commands.
To delete only a reviewed record, use `depmesh checks delete --context local --outdated --record RECORD_ID`.

`delete --outdated` removes all visible obsolete records.
`delete --all` removes all visible current records, including completed assessments.
`delete --check conformance` limits that operation to current records of the named check.

### Deleting records of unconfigured checks

To discard the cached records of checks absent from the selected configuration, run the following command.

```sh
depmesh checks delete --context local --unconfigured
```

Within the selected context, this command MUST delete all pending records and retained results whose check names are absent from the loaded configuration.
It MUST preserve every record of a configured check, including results with removed statuses.
Depmesh MUST reject `--unconfigured` combined with record filters or `--all`.
The same transaction and affected record count rules apply as for filtered deletion.

For example, removing `checks.test_coverage` from the [sample configuration](#configuration) hides its records.
Running `delete --unconfigured` deletes those records and any others whose checks are absent, even temporarily.

### Invalidating results after a checker change

After updating the external checker for `conformance`, a coordinator can request reassessment of all current records for that check and discard its obsolete results.
To preview the obsolete records, run `depmesh checks query --context local --outdated --check conformance`.

```sh
depmesh checks mark pending --context local --check conformance
depmesh checks delete --context local --outdated --check conformance
```

The first command keeps the current records and withdraws their results.
The second prevents a later file revert from reusing a result produced by the old checker.
Both commands leave other checks untouched.

## Storage

### Database lifecycle

Depmesh MUST use `sqlite-utils` to store check records and results in one SQLite database per project within the selected cache root.
`llm_tool_cli` selects the cache root, honoring the global `--cache-dir` override.
The database MUST reside in an owned cache entry keyed by the resolved absolute path of the configuration root.
Invocations from different working directories that select the same configuration root and cache root MUST use the same database.
Within that database each context MUST have independent records, results and queue order.
Different configuration roots MUST have independent queues and results even when check names, project paths and file contents match.
Selecting a different cache root for the same project MUST also select an independent database.

The [shared cache contract](../../llm-tool-cli/specs/behavior/cache.md) governs entry ownership, exclusive access and cleanup.

`cache clean` MUST use the [shared cleanup command](../../llm-tool-cli/specs/behavior/cli.md#cache-cleanup-command) on the `cache` command group.
Clearing a project removes its pending records, results and manual decisions.
`--global` clears only shared data and `--all` clears shared data and every project in the selected cache root.
Cleanup MUST preserve unrelated content.

Only one process at a time may access entries under the same cache root, even for different projects.
Depmesh MUST hold exclusive cache access throughout database use and close the database before releasing access.
The coordinator MUST be able to run a checker between CLI calls without retaining the cache lock.

Depmesh MUST initialize the database lazily on first access.
Selecting a cache location alone MUST NOT create storage.
Generic SQLite lifecycle and migration behavior belongs in Depmesh initially and MUST remain separate from relation-specific storage rules so it can move to `llm_tool_cli`.

### Migrations

The `feature/consistency-checks` branch introduces the first version of the check record database.
While working on this branch, contributors MUST make all schema changes in the existing [`create_check_records` migration](../depmesh/storage/migrations.py).
They MUST NOT add migrations or backfills for databases created by earlier revisions of this branch.
For example, define `queued_at` directly in `CREATE TABLE current_records`.

Depmesh MUST use one ordered set of [`sqlite-utils` migrations](https://sqlite-utils.datasette.io/en/latest/migrations.html).
The set and each migration in it MUST have stable names.
After the first release of relation checks, schema changes MUST append forward steps to the set.

On first database access in each invocation, Depmesh MUST apply the migration set before using the application tables.
`sqlite-utils` creates and maintains the `_sqlite_migrations` table as part of this process.
It applies all migrations to a new database and skips previously applied migrations on subsequent accesses.
Each migration MUST commit its changes and its entry in `_sqlite_migrations` together.
If a migration fails, it MUST remain pending and database initialization MUST fail for that invocation.

### Application tables

Depmesh MUST use the following tables for relation checks.

| Table | Columns | Key constraints |
|---|---|---|
| `catalog` | `id`, `word` | Primary key `id`, unique text |
| `check_records` | `id`, `context_id`, `check_id`, `source_id`, `source_digest`, `target_id`, `target_digest`, `status_id`, `created_at`, `updated_at` | Primary key `id`, unique record identity within a context |
| `current_records` | `context_id`, `check_id`, `source_id`, `target_id`, `record_id`, `queued_at` | Primary key `(context_id, check_id, source_id, target_id)`, unique `record_id` |
| `check_reports` | `record_id`, `report` | Primary key `record_id` |

Each `id` is a database-assigned integer key.
The CLI MUST expose `check_records.id` as `record_id`.
The database MUST NOT reuse a deleted `check_records.id`.
`record_id` in both `current_records` and `check_reports` MUST reference `check_records.id`.

The database MUST enforce uniqueness of `(context_id, check_id, source_id, source_digest, target_id, target_digest)` across all stored records.
For this constraint, two missing values in the same digest column MUST compare equal.

Contexts, check names, normalized paths and statuses share the [catalog](../specs/architecture/storage.md#catalog).
`context_id`, `check_id`, `source_id`, `target_id` and `status_id` reference `catalog.id`.
Each record MUST retain its own endpoint digests, including the distinct missing value for an absent file.
The active configuration determines [check visibility](#record-visibility), allowed status assignments and status ordering.

### Current records and reports

A record is current exactly when `current_records` references it.
The context, check and both endpoint IDs in each mapping MUST match those of the referenced record.
Pending and completed records can each be current or obsolete.

When a scan invalidates a record, Depmesh MUST remove only its mapping.
When a scan [reactivates an obsolete record](#reconciling-pairs-in-scope), Depmesh MUST restore the mapping.
Recording a result MUST preserve whether the record is current or obsolete.
An unchanged match MUST leave the mapping in place.

`check_reports` MUST contain one row for each result with a report and no rows for records without a report.
Withdrawing a result MUST remove its report.
Deleting a record MUST also remove its mapping and report if present.

### Timestamps and queue order

Depmesh MUST store `created_at` and `updated_at` as integer microseconds since the Unix epoch.
Both timestamps MUST initially equal the record's creation time.
`created_at` MUST remain unchanged for the lifetime of the record.
[`mark`](#recording-results) MUST advance `updated_at` if and only if it changes the status or report.
A scan MUST preserve both timestamps on every retained record, including during invalidation and reactivation.
For pending records, cleanup measures age from `updated_at`, set at creation or when a result is withdrawn.
For completed records, [`--older-than`](#record-filters) MUST measure result age from `updated_at`.

`current_records.queued_at` records when pending work most recently entered the queue and is NULL for completed records.
Depmesh MUST derive [FIFO order](#query) from `(queued_at, record_id)` in ascending order.
Each newly queued or requeued record MUST have a later `queued_at` than all surviving current pending records in that context, including those of temporarily hidden checks.
Records queued together MAY share a timestamp, with `record_id` breaking ties.
Marking an already pending record as pending MUST preserve its timestamp and queue position.

## Output and errors

Human output SHOULD be compact and agent output SHOULD identify records and paths explicitly.
For `-p automation`, commands MUST follow the [automation protocol](../specs/behavior/cli.md#automation-output).
A query MUST emit one result per record remaining after filtering, optional frontier selection, ordering and the limit.
The protocol's generated cell `id` and Depmesh's `record_id` serve different purposes.
For a single-record update, pass `record_id` to `mark` through `--record`.

The [query](#query) with `--fields record_id,target` can return this JSON Lines record for a pending implementation.

```jsonl
{"content":null,"id":"cell1","record_id":17,"target":"@/app.py","type":"check_record"}
```

A successful command MUST exit with zero even when it reports failed checks.
Invalid selections, unknown fields and invalid limits are argument errors.
Invalid check declarations are configuration errors.
Operational failures MUST follow the existing CLI diagnostics and exit statuses.
