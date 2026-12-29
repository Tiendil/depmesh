# `depmesh` Usage

`depmesh` finds dependencies between project files using configured relations.

An artifact is identified by its normalized project path, such as `@/src/app.py`.

- `depmesh -p llm skill configuration` explains configuration syntax and how to define relationships.
- `depmesh -p llm skill initialization` explains how to create and fill a starter configuration.
- `depmesh -p llm skill migrations` lists the steps for upgrading an existing configuration.

Configuration versions are independent of Depmesh releases. When a release requires edits to valid configurations or changes their meaning incompatibly, it advances the configuration version by one and provides a migration step.

## Project Paths

Depmesh searches the current directory and its parents for `depmesh.toml`. Use `--config PATH` to select a configuration file directly. Its directory is the project root.

Use a trusted configuration. Loading it imports every configured Python processor and runs module initialization code, even for `dependencies` and `checks scan`. Both `checks process` and automatic continuation after `complete-action-request` can send records to processors.

A fileset can run a command or Git to obtain paths. A dependency query, check or fileset inspection can run the sources needed to evaluate its filesets. Each named source runs at most once per invocation. A later invocation evaluates it again.

`@/` anchors paths at the project root. Relative arguments start at the current directory. Place global options such as `-p llm` and `--config PATH` before the command.

## List Relations

```bash
depmesh -p llm relations
```

`relations` lists each direction's ID and optional description in a separate cell. This example shows the `governs` direction.

```text
--DEPMESH-CELL <id> BEGIN--
kind=relation
media_type=text/markdown
relation=governs
type=relation

Artifacts governed by the specification.
--DEPMESH-CELL <id> END--
```

## Query Dependencies

Pass an ID to `-r` (`--relation`). Use the canonical ID `governs` to find files governed by a specification. Use the reverse ID `governed_by` to find specifications for an artifact.

```bash
depmesh -p llm dependencies -r governs @/specs/documentation/readme.md
depmesh -p llm dependencies -r governed_by @/README.md
```

The second query returns the specification for the README.

```text
--DEPMESH-CELL <id> BEGIN--
kind=dependencies
media_type=text/markdown
relation=governed_by
type=dependencies

Specifications that apply to the artifact.

- @/specs/documentation/readme.md
--DEPMESH-CELL <id> END--
```

Omit `-r` to query all directions, or repeat it to select several.

```bash
depmesh -p llm dependencies @/src/app.py
depmesh -p llm dependencies -r governed_by -r tested_by @/src/app.py @/src/service.py
```

Results merge across inputs and deduplicate within each relation. Query paths separately to see which input produced each result.

You can query a file before it exists, even if only a glob matches its path. To find the missing file in the reverse query, the selection needs a source of that path, such as an exact path, command output or Git diff.

## Inspect Filesets

```bash
depmesh -p llm filesets list
depmesh -p llm filesets members production
depmesh -p llm filesets inspect @/src/app.py
```

- `list` shows names and property templates without running fileset commands.
- `members NAME` lists the paths discovered for one fileset in path order. Each path shows its resolved properties as `name=value` pairs. A ` (missing)` suffix marks an absent file. An empty fileset prints nothing.
- `inspect` checks each supplied path against all filesets and can run every fileset command. It shows each matching artifact's file state, memberships and resolved properties per fileset. A supplied missing path can match a glob that would omit it from `members`.

Suppose `production` contains only `@/src/app.py` with no properties. Then `depmesh -p automation filesets members production` returns one record.

```jsonl
{"artifact":"@/src/app.py","content":null,"fileset":"production","id":"<id>","properties":{},"state":"present","type":"fileset_member"}
```

## Choose a Check Context

Supply `--context TEXT` once on every `checks` command. Choose any nonempty text. Case and surrounding spaces matter. The examples below use `local`.

Checks in the same context share a queue. Across scans, each check reuses its own matching results. Choose another context when the same files need independent assessments. For example, a review against a different comparison base can use its own context. A new context starts empty and needs no setup.

Each project root has its own database in the selected cache. Configuration files in the same directory share that database. If you use `--cache-dir DIRECTORY`, put it before `checks` and repeat it for the same database. Keep the directory outside scanned filesets.

Record IDs are unique across contexts in that database. An ID from another context matches nothing in a query or deletion. It makes `checks mark` fail by default and is skipped with `--if-current`. For `checks mark` and `checks delete`, `--context` does not count as a record filter.

Use `depmesh -p llm context list` to find [stored contexts and their record counts](#list-and-delete-check-contexts).

## Scan Check Pairs

`checks scan` refreshes all pairs for the selected checks in one context. It examines both files of each pair and updates the queue without running processors. Use `--check` and `--relation` to choose which checks to scan. Use [file filters](#select-records-by-file) on record commands after the scan.

```bash
depmesh -p llm checks scan --context local
depmesh -p llm checks scan --context local --check strict_consistency --relation governs
```

With no filters, the scan includes every configured check. It evaluates the filesets needed by the rules and uses each check's configured fileset for additional discovery paths. A Git diff can supply a deleted file that a glob alone would miss. If that diff is empty, the scan still refreshes every pair.

Repeat `--check` or `--relation` to allow several values. Each check must match both filters when you supply both. Either ID of a relation selects the same checks.

A new combination of check name, ordered paths and file versions enters the queue as `pending`. A matching record keeps its ID. Work already in the queue keeps its position.

When a scan observes a changed file, records for the old version become obsolete across all configured checks, even outside the scan filters. Pending records leave the queue and can receive a result by ID until deletion. Only pairs of participating checks that still match the rules get replacements. Depmesh applies all record changes together. A fileset failure leaves records and queue order unchanged.

If a scan matches retained versions again, it reuses the result or returns the pending record to the end of the queue. After matching, the scan deletes obsolete pending records whose age exceeds the configured period (one day by default). Age starts at creation or when you reset a result to `pending`. Scans preserve that age, so a record can be deleted in the scan that makes it obsolete.

Invalidation and cleanup cover all configured checks in the selected context. A scan with no participating checks leaves the cache untouched.

### Read the Scan Summary

The pair and status counts cover the current records matched by this scan, including previously queued records and reused results. Each check counts its own pairs. Only statuses with a positive count appear.

- `files_examined` counts each distinct path examined once across all checks, including missing paths and counterparts outside the selection.
- `records_created` counts new IDs. Returning a retained record to the queue keeps its ID and adds nothing to this count.
- `records_removed` counts obsolete pending records deleted during cleanup, including those outside the selection. Leaving the queue counts only if the scan also deletes the record.

A check listed with zero pairs participated in the scan but matched no pairs. If no checks participate, the scan succeeds with zero totals and no check rows.

Suppose `strict_consistency` selects one pair connecting `@/specs/python.md` and `@/src/app.py`. Running the second command with `-p automation` on an empty cache gives this summary.

```jsonl
{"checks":[{"check":"strict_consistency","pairs":1,"statuses":{"pending":1}}],"content":null,"files_examined":2,"id":"<id>","pairs":1,"records_created":1,"records_removed":0,"statuses":{"pending":1},"type":"check_scan"}
```

Repeat the scan with unchanged inputs in the same cache and context. The pair stays pending and both `records_created` and `records_removed` are zero.

## Summarize Check Records

`checks summary` counts current records of configured checks across scans in the selected context. It leaves the queue unchanged. Use the same filters as a query of current records to count the matches before applying `--frontier` or `--limit`.

```bash
depmesh -p llm checks summary --context local
depmesh -p llm checks summary --context local --fileset branch_changes --match target
depmesh -p llm checks summary --context local --check strict_consistency --status pending
```

Suppose a scan queues 500 records and the `branch_changes` fileset includes the targets of 20 of them. The first summary counts all 500, even if processing is configured to cover only changed targets. The second evaluates the fileset and counts 20.

Each check counts its own pairs. Only statuses with positive counts appear. Without a status filter, a positive total with no `pending` records means every match has a result. A result can still need review when a processor accepts its status.

A check with zero pairs participated but had no matching records. A total with no check rows means no checks participated.

For the single pending pair in the scan example, the last command with `-p automation` returns the following summary.

```jsonl
{"checks":[{"check":"strict_consistency","pairs":1,"statuses":{"pending":1}}],"content":null,"id":"<id>","pairs":1,"statuses":{"pending":1},"type":"check_summary"}
```

## Query Check Records

`checks query` reads current records for configured checks across all scans in the selected context by default. It leaves the queue unchanged. File states reflect the scan that matched each record. A file edit alone does not update a record.

```bash
depmesh -p llm checks query --context local --status pending --limit 10
depmesh -p llm checks query --context local --check strict_consistency --target @/src/app.py
depmesh -p llm checks query --context local --record 1
```

Combine filters to narrow the results. Repeat `--check`, `--relation`, `--source`, `--target`, `--status` or `--record` to accept any of that filter's values. A query with no matches succeeds and prints nothing.

Both relation IDs select the same records. The `source` and `target` always follow the canonical rule, even when the check uses the reverse ID.

A query never discovers new pairs. Use a [file selection](#select-records-by-file) to restrict it to stored pairs involving specific files.

By default, current pending records appear in queue order when all matches are pending. With `--outdated --status pending`, Depmesh orders records by last update, oldest first. When any match has a result, each status takes its position in its check's declaration order. Removed statuses remain searchable and come last in this default order. The limit applies after ordering. With `--older-than`, a later query can return a different batch as more results cross the age threshold.

In `human` and `llm`, one `check_records` cell lists the matches in processing order. In the full output, each check names its canonical relation above the table. Descriptions appear once per check and relation. A ` (missing)` suffix marks a file that was missing at scan time. Each report appears indented below its row.

For the example pair above, `depmesh -p llm checks query --context local --status pending --limit 10` can show this table.

```text
Check strict_consistency (relation governs) — Check for all inconsistencies between an artifact and its specification.
Relation governs — Artifacts governed by the specification.

ID  Status   Check               Source             Target
1   pending  strict_consistency  @/specs/python.md  @/src/app.py
```

Automation emits one `check_record` per match. For example, `depmesh -p automation checks query --context local --check strict_consistency --status pending --limit 1` can return this record.

```jsonl
{"check":"strict_consistency","check_description":"Check for all inconsistencies between an artifact and its specification.","content":null,"id":"<id>","record_id":1,"relation":"governs","relation_description":"Artifacts governed by the specification.","report":null,"source":"@/specs/python.md","source_state":"present","status":"pending","target":"@/src/app.py","target_state":"present","type":"check_record"}
```

Use the numeric `ID` from the table or `record_id` from automation with `--record` in the same context. The generated `id` identifies only the output cell. Querying the same record again produces a new cell ID.

### Choose Query Fields and Order

Use `--fields` to choose which values to show and `--order-by` to sort the matches. Each takes one comma-separated list. Both accept these names.

- `record_id`, `check`, `relation`, `status`
- `source`, `source_state`, `target`, `target_state`
- `check_description`, `relation_description`, `report`

For example, get up to ten pending records that can run first, ordered by target path and then by check name. The table shows only the ID and target, even though the query also uses the status and check name.

```bash
depmesh -p llm checks query --context local --status pending --frontier --order-by target,check --limit 10 --fields record_id,target
```

For the single pair above, the table contains one row.

```text
record_id  target
1          @/src/app.py
```

Depmesh applies filters and the frontier before sorting, then takes the limit. Sorts are ascending. IDs sort numerically and other fields sort by exact text, including `--order-by status`. Absent values come last. Ties keep the default order.

With `--fields`, human and LLM tables use the requested column order. Request file states separately to see whether paths were missing. Absent text appears as `null`, an empty report as `""` and literal null text as `"null"`. Multiline text uses JSON escapes on one line.

Automation includes the requested fields plus `type`, `id` and null `content` in each JSON record. Include `record_id` if you need to mark or delete the returned records.

### Select Records by File

To filter by file, choose one input for `checks summary`, `query`, `process`, `mark` or `delete`. It applies to every selected check. Only `process` uses the check's configured fileset by default. Supplying files replaces that default.

- Pass one or more paths to select those files. For `mark`, put the new status first.
- Use `--directory PATH` for all stored paths below a directory, including missing files. For example, `@/src` includes `@/src/lib/old.py` even after deletion and excludes `@/src2/old.py`.
- Use `--fileset NAME` to select the paths discovered for any named fileset, including one based on commands or Git. A glob alone discovers existing files. An exact path, command or Git diff can also supply a missing path.
- Use `--files-from -` to read one UTF-8 path per line from standard input. Supply a report as text if needed. Only one option can read standard input.

Relative file and directory arguments start at the current directory. Paths from a fileset command or standard input start at the configuration root. All forms accept `@/` paths. In a path list, spaces are literal. An empty stream or empty fileset matches no records.

Each check uses its own policy, which defaults to `either`. Optionally pass `--match` to override the policy for all checks. Choose `source` or `target` to require that canonical endpoint, `both` to require both endpoints, or `either` to require at least one. Other filters still apply.

```bash
depmesh -p llm checks query --context local --status pending @/src/app.py
depmesh -p llm checks summary --context local --directory @/src --match target
depmesh -p llm checks query --context local --fileset production --match target
printf 'specs/python.md\nsrc/app.py\n' | depmesh -p llm checks query --context local --files-from - --match both
```

For the single pending pair above, each command matches one record when `production` contains `@/src/app.py`. The first uses the check's default `either` policy. With only `src/app.py` on standard input, the last command matches nothing.

To keep dependencies through unchanged files, scan all pairs for the check and filter the query by changed targets. With the `branch_changes` fileset and `strict_consistency` check from `depmesh -p llm skill configuration`, these commands show which changed targets are ready for assessment.

```bash
depmesh -p llm checks scan --context local --check strict_consistency
depmesh -p llm checks query --context local --check strict_consistency --status pending --frontier --fileset branch_changes --match target
```

`--fileset` on a query only filters stored pairs. On the first scan in a context, a glob alone cannot discover a deleted target. To include such targets, configure the Git fileset on the check or supply it to `checks process --scan`. Later scans can recheck the stored pair.

### Find Records That Can Run First

Add `--frontier` to return the matches that can run first. Your filters decide which records count as unresolved, regardless of processor declarations. Without `--status`, even results with no further processor can block dependent work in a query. The first query considers only pending work. The second also counts failed checks.

```bash
depmesh -p llm checks query --context local --status pending --frontier --limit 10
depmesh -p llm checks query --context local --status pending --status failed --frontier
```

Within a check, its configured relation direction sets precedence. Across checks, a prerequisite takes precedence when the records share a file. Include both checks in the query if you want the prerequisite to block work. Records in a cycle can run together.

Suppose a check follows `a → b → c → d` in that direction. The first and last pairs are pending and the middle pair has passed. The pending frontier contains only `(a, b)`. The middle record still connects the two matches. If `(b, c)` has no current record, both pending pairs can run.

Depmesh applies the requested or default order and the limit after finding the frontier. The query leaves the queue unchanged. To mark only the returned records, repeat `--record` with their IDs.

### Handle a Missing File on the Frontier

Suppose a check named `review` allows the custom status `skipped` and follows `rules.md → guide.md → app.py`. Both pairs are pending. The scan found `rules.md` missing.

```bash
depmesh -p llm checks query --context local --check review --status pending --frontier
```

Only the first pair is ready. Its source appears as `@/rules.md (missing)`. Automation reports `source_state` as `missing`.

If your policy allows skipping this pair and its record ID is 21, record the reason and request the frontier again.

```bash
depmesh -p llm checks mark skipped --context local --check review --record 21 --status pending --report "The source file was missing."
depmesh -p llm checks query --context local --check review --status pending --frontier
```

The pending frontier now contains `guide.md → app.py`. Adding `--status skipped` to that query would include the first pair as unresolved again, so only that pair would appear. If `rules.md` appears, scan again to check the new file versions.

## Process Check Records

`checks process` advances current records from earlier scans. Add `--scan` to refresh all pairs of participating checks once before processing. A scan failure prevents any processor from starting. Use `checks scan` separately to see scan statistics.

A `constant` processor assigns a status without assessing the files. A `command` processor runs an external program. A `codex_cli` processor starts a fresh ephemeral session per batch and needs an authenticated `codex` on `PATH` where Depmesh runs. Both external processors can return a different status and report per record.

This example uses the two-stage `bootstrap` check from `depmesh -p llm skill configuration` in a separate context.

```bash
depmesh -p llm checks process --context debug --check bootstrap --scan --at-most 2 --max-dispatches 3
```

Suppose the scan queued two independent pairs. Both advance to `ready` in one batch. Only one can advance to `skipped` in the next batch. The `-p automation` result shows three dispatches across two batches.

```jsonl
{"batches":2,"content":null,"dispatches":3,"frontier_size":1,"id":"<id-1>","records_processed":2,"type":"check_process"}
{"checks":[{"check":"bootstrap","pairs":2,"statuses":{"ready":1,"skipped":1}}],"content":null,"id":"<id-2>","pairs":2,"statuses":{"ready":1,"skipped":1},"type":"check_summary"}
```

Every successful run returns `check_process` followed by `check_summary`, even when no records were processed. The first reports work counts and the size of the remaining processing frontier. The second counts **all current records in the same selection** after processing, including those outside the frontier. A single `action_request` cell follows when a decision is needed. Even with `--scan`, there is no `check_scan` cell.

Choose at least one bound, or use `--all` for unlimited work within the selection. To process every file even if a check has a default fileset, use `--directory @/`. `--scan` alone does not count as a bound.

- `--at-most N` counts distinct record IDs. An admitted record can advance several times.
- `--max-dispatches N` counts each record once per batch. A second transition costs another dispatch.
- `--launch-window DURATION` limits when new batches can start. For example, `--launch-window 5m` starts the clock at the first dispatch. After five minutes Depmesh waits for active batches to finish and saves their valid results. A review that has yet to start waits for the next invocation.
- `--frontier` admits only IDs on the initial processing frontier, including through later transitions.

Automatic transitions can form cycles. Use `--max-dispatches` or `--launch-window` to bound repeated transitions. With only `--all`, `--frontier` or `--at-most`, an automatic cycle can run indefinitely.

Use `--jobs N` with those bounds or `--all` to run up to N batches at once across all selected checks. The default is one. Work counts against the bounds as soon as a batch starts.

As batches finish, Depmesh saves their results and recalculates the frontier. Newly eligible records can start while unrelated batches are still running, unless `--frontier` excludes their IDs. Active records still block their dependents.

Choose checks with `--check` and `--relation`. By default, each check processes records matching its configured fileset and policy. A [direct file selection](#select-records-by-file) replaces the fileset and `--match` overrides the policy independently. Only `process` accepts `--match` without a file input. In that case a check without a configured fileset still covers all files.

With `--scan`, file paths from the processing selection help discover missing files. A directory filter supplies no paths. The scan still refreshes every pair, even if the processing selection is empty. In the [summary example](#summarize-check-records), `--scan --fileset branch_changes --match target --all` refreshes all 500 pairs. Processing and its summary cover the 20 matches.

Processing respects precedence among selected records with an accepting processor. A declared status with no processor ends processing for that record. A removed status remains queryable but prevents processing if selected.

- If you receive an action request, handle it first. It takes priority over all bounds, even if a previous invocation saved the finding.
- If there is no request and `frontier_size` is positive, repeat processing to continue work left by a bound.
- If `frontier_size` is zero, the selection has no more work. Check the summary to see which statuses the records reached.

### Complete an Action Request

When a request reaches the frontier, Depmesh starts no more batches. It waits for active batches to finish and saves their valid results. Completion order can affect how much work starts before the pause. Depmesh then prints the first request in processing order. Other requests remain available on the next run. Presenting a request costs no dispatch.

For example, the `incremental_consistency` check in the configuration skill can ask you to verify a report. Human and LLM output include commands for the allowed statuses. Automation supplies the instructions and allowed transitions in a separate record.

```jsonl
{"action_request_id":"AR-42-Q","content":"Verify the finding for @/src/app.py against @/specs/python.md.\nFix the issue and rescan, dismiss with consistent and a reason, or retry with pending.\n\nReport from the previous assessment\nMissing input validation.\n","id":"<id-3>","transitions":["consistent","pending"],"type":"action_request"}
```

For a dismissal, copy the full `action_request_id` from the request and supply a reason. Keep the same configuration and cache. The ID selects the context automatically.

```bash
depmesh -p llm complete-action-request AR-42-Q consistent --report "The caller validates this input."
```

Completion accepts only a status offered by the current request. It returns a `check_mark` cell with `records_changed`. Omit `--report` to preserve a report or use `--report -` to replace it from UTF-8 standard input. Choosing `pending` clears the report and takes no `--report`.

After saving the decision, Depmesh automatically runs the original `checks process` operation again. It starts with fresh limits, reevaluates named filesets and repeats the scan if you used `--scan`. It reuses explicit paths, including those read from `--files-from -`. The usual `check_process` and `check_summary` cells follow `check_mark`. Handle any new `action_request` that follows them.

Add `--no-continue` to the completion command when you want to stop after `check_mark`, for example when a workflow runs the next scan itself. If you fixed the files, rerun processing with `--scan` to check the new versions. Leave the old request unanswered.

Each current record can have one outstanding request. Repeating the same processing command for the same decision reuses its ID. Reordering filters or changing the output protocol keeps the ID.

Selecting a different configuration file or changing the processing options, instructions or ordered choices replaces the request when processing presents it again. Use the latest ID. Completion consumes it even when `records_changed` is zero. Changing the record's status or report, deleting it or making it obsolete also retires the ID.

### Pause Before Independent Review and Resume

Configure `incremental_consistency` as shown in “Assess and Review With Codex” in `depmesh -p llm skill configuration`. These commands select one target explicitly, replacing the default fileset. To cover all changed targets, configure `branch_changes` and the `target` policy as shown in “Select Files for Processing” before omitting the path. Without either file restriction, `--all` can send every pending pair in the check to Codex.

For one newly queued target, limit the first invocation to one dispatch. Inspect the validator's report, then resume processing the target.

```bash
depmesh -p llm checks process --context local --check incremental_consistency --scan --max-dispatches 1 --match target @/src/app.py
depmesh -p llm checks query --context local --check incremental_consistency --target @/src/app.py
depmesh -p llm checks process --context local --check incremental_consistency --all --match target @/src/app.py
```

A `suspected` result sends the saved report to an independent reviewer in a fresh session. A new report replaces the saved text. A null Codex report or an omitted command report preserves it unless the record returns to `pending`.

### Resume After a Failure

If you see `action_request_continuation_failed`, Depmesh already saved your decision. Fix the reported problem and rerun the original `checks process` command. The completed ID is no longer available.

If either external processor cannot start, times out, exits unsuccessfully or returns an invalid response, its entire batch stays unchanged. An `assessment_failed` error means Codex could not assess the batch. Check the reason and retry in the same context. A failed review leaves the suspected result and its report available for retry.

A custom Python processor runs inside Depmesh. An exception in its batch operation produces `processor_execution_failed`. An invalid batch result produces `invalid_processor_response`. Both leave the batch unchanged.

On any failure, Depmesh dispatches no further batches and still saves valid results from active batches. It reports all failures in batch dispatch order, even if another batch reached an action request. Query the same context to inspect saved results.

On `stale_record`, one or both files differed from the scan when Depmesh checked the response. Depmesh skipped each reported ID, saved the other decisions and stopped. Repeat the processing command with `--scan` in the same context.

## Record a Result or Requeue Work

Use `checks mark` to record a result, including one that needs further review. You can assign any status allowed by the check, independently of its processor transitions. Supply the new status after `mark`. Use `--status` to restrict the update to records with a particular previous status.

For example, suppose the checker found missing validation for record 1 above and the check allows `failed`. Preview the selection, then record the finding in the same project, cache and context.

```bash
depmesh -p llm checks query --context local --record 1 --status pending
depmesh -p automation checks mark failed --context local --record 1 --status pending --report "Missing validation"
```

```jsonl
{"content":null,"id":"<id>","records_changed":1,"type":"check_mark"}
```

`records_changed` counts records whose status or report changed. Repeating this command returns zero because the record is no longer pending. Repeating an identical result also leaves its age unchanged.

Use the same filters as a query of current records. Marking does not accept `--frontier`, `--order-by`, `--limit` or `--fields`. To update just the records you reviewed, repeat `--record` with their IDs.

**Batch records that share a result.** If you already have the same decision for several records, repeat `--record` in one command so the CLI starts only once. In one benchmark, marking ten IDs together was about 10× faster than running ten commands. This example marks two reviewed records that both passed.

```bash
depmesh -p llm checks mark passed --context local --record 2 --record 3 --status pending
```

With `--status pending`, Depmesh skips current records that already have results. By default, every supplied ID must belong to a configured check and identify a current record or an obsolete pending record eligible for a late result. With `--if-current`, Depmesh skips IDs outside the current selection. In both cases, every matching check must allow the new status. A failed update leaves the entire batch unchanged.

Supply at least one filter or use `--all` for all visible current records. A direct file selection counts as a filter and cannot be combined with `--all`. Other filters still narrow the selection. Marking uses stored file versions without scanning.

One supplied report applies to every match. Use separate commands for different statuses or different new reports. When assigning a result, omit `--report` to keep each record's report, even when changing its status. Use `--report -` to read a UTF-8 report from standard input.

To withdraw a current result and remove its report, mark the record pending without `--report`.

```bash
depmesh -p llm checks mark pending --context local --record 1
```

Requeued records go to the end of the queue in ascending record ID order. Already pending records keep their positions.

### Update Only Current Records

If a checker read live files, scan the assessed pairs again in the same context before submitting their original IDs. This example submits results only if the scan succeeds.

```bash
depmesh -p llm checks scan --context local &&
    depmesh -p llm checks mark passed --context local --record 16 --record 17 --if-current --status pending
```

Suppose the scan replaced 17 with 18 and left 16 current and pending. Only 16 receives the result. Depmesh skips 17 even if it is still pending and leaves 18 untouched. If neither original ID matches, the command succeeds with zero changes.

Use `--if-current` with one or more `--record` IDs. It uses stored records and cannot detect a file edit until a scan observes it. Keep `--status pending` to avoid replacing an existing result. A record with a result can still be current.

### Record a Late Result

Suppose a checker assessed the versions in record 17. Before it reports the result, a scan observes a change to `src/app.py`, retains record 17 and queues record 18. Use the original ID in the same project, cache and context. The same `mark` command works whether 17 is still current or has become obsolete.

```bash
depmesh -p llm checks mark passed --context local --record 17 --status pending
depmesh -p llm checks query --context local --outdated --record 17
depmesh -p llm checks query --context local --record 18
```

Record 17 stays obsolete with its result. Record 18 stays pending. A later scan that matches the original versions can reuse 17 and its result.

Only an explicit `--record` without `--if-current` can give an obsolete pending record a result. Other filters still apply. The ID remains eligible until deletion, even after the retention period has elapsed. By default, Depmesh rejects attempts to mark an obsolete record that already has a result or to requeue an obsolete record.

If a retry fails, inspect the original ID with `checks query --context local --record 17` and `checks query --context local --outdated --record 17`. The first update may already have succeeded. If neither query finds the ID, verify the project, cache and context and check that the check is still configured. A scan may already have deleted the record. Never transfer its result to a replacement ID.

## Preview and Delete Check Records

`checks delete` permanently removes matching records and their reports **without confirmation**. For configured checks, preview the selection with `checks query` in the same project, cache and context. Use the same filters and omit `--all` from the query. Each command evaluates its filters independently, so a fileset's members can change between preview and deletion.

To delete only reviewed records, repeat `--record` with their IDs. Depmesh skips missing, hidden or otherwise excluded IDs and still deletes every matching record. The query options `--limit` and `--frontier` cannot restrict a deletion.

By default, both commands select current records of configured checks. For example, to clear pending work while keeping completed results, use these commands.

```bash
depmesh -p llm checks query --context local --status pending
depmesh -p llm checks delete --context local --status pending
```

Add `--outdated` to both commands to select only obsolete records, including those still awaiting results. Several versions of the same pair can have different record IDs. Summaries and the frontier cover only current records.

For a separate example, start with record 1 still marked `failed`. Edit `src/app.py` and scan again. Record 1 becomes obsolete. Preview it and remove it while keeping its replacement.

```bash
depmesh -p llm checks query --context local --outdated --record 1
depmesh -p automation checks delete --context local --outdated --record 1
```

```jsonl
{"content":null,"id":"<id>","records_removed":1,"type":"check_delete"}
```

`records_removed` counts deleted records. Repeating the deletion returns zero. If a later scan finds the deleted inputs again, it queues a fresh pending record with a new ID.

To invalidate a checker's results after changing the checker, mark its current records pending and delete its obsolete records. Use the same `--check` filter for both commands.

Supply a filter or `--all`. A direct file selection counts as a filter and cannot be combined with `--all`. Use `--all` alone to remove all visible current records, or `--outdated` alone to remove all visible obsolete records. Deleted IDs cannot receive late results. If selection or deletion fails, the entire batch stays unchanged.

**Hidden records** belong to checks absent from the selected configuration. Ordinary queries and deletions skip them. Restoring a check makes its retained records visible again.

`depmesh -p llm checks delete --context local --unconfigured` removes every hidden record in `local`, including pending work and obsolete results, even for temporarily absent checks. Omit all record filters. With no checks configured, it deletes every record in `local` and leaves other contexts untouched.

## Filter by Result Age

Use `--older-than DURATION` with `checks summary`, `checks query`, `checks mark` or `checks delete`. A result matches only when the time since its status or report last changed exceeds the duration. Pending records never match.

Supply a positive duration such as `30m`, `1.5h`, `1d12h`, `2w` or `3y`. Use `m` for minutes and `mm` for months. A day is 24 hours, a week is 7 days, a month is 30 days and a year is 365 days.

Repeating an identical result or scanning again preserves its age. Suppose you recorded a result 40 days ago and a scan made it obsolete today. It already matches `--outdated --older-than 30d`.

To preview and then delete obsolete results older than 30 days, keep `--outdated` on both commands. Omitting it selects current results.

```bash
depmesh -p llm checks query --context local --outdated --older-than 30d
depmesh -p llm checks delete --context local --outdated --older-than 30d
```

Each command evaluates age independently. More results can cross the threshold after the preview. To delete only reviewed results, add their IDs with `--record` to the deletion command.

## List and Delete Check Contexts

Use the same project and cache as the scan. Both commands locate the configuration file without reading its contents.

```bash
depmesh -p llm context list
```

Each `context` cell gives a name and a `records` count. This count includes obsolete records and records of checks removed from the configuration. An empty context has no entry.

For example, a context can have three stored records even when `checks summary` shows only one current pair. With `-p automation`, the listing preserves the exact name.

```jsonl
{"content":null,"context":"local","id":"<id>","records":3,"type":"context"}
```

Human and LLM output quote ambiguous names as JSON strings. Pass the original name as a single positional argument. For a name beginning with `-`, use `context delete -- -draft`.

The following command permanently removes **all** records and reports in `local` **without confirmation**. Other contexts keep their records.

```bash
depmesh -p llm context delete local
```

The `context_delete` cell reports `records_removed`. Repeating the deletion returns zero. A later scan with `--context local` starts with an empty queue and assigns fresh record IDs.

## Clean the Cache

`cache clean` deletes all current and obsolete check records in **every context** of the current project **without confirmation**. It locates the configuration file without reading its contents. Use the same `--cache-dir` as the scan if you selected a custom cache.

```bash
depmesh -p llm cache clean
```

Use `cache clean --global` for shared data only or `cache clean --all` for shared data and every project in the selected cache. Both options work outside a project. Cleanup preserves unrelated files.

The output identifies the cache directory and `scope` (`project`, `global` or `all`). The outcome is `cleaned` if entries were removed or `unchanged` if there was nothing to remove.

## Output

Select a protocol with `-p` or `--protocol`.

- `llm` frames results in Markdown cells. Use it for agent calls. It is the default for `skill`.
- `human` shows compact text and is the default for other commands.
- `automation` emits JSON Lines. Dependency and fileset membership records report `state` as `present` or `missing`.

Human and LLM output group dependencies by relation and show only directions with matches. A missing dependency appears as `- @/specs/documentation/readme.md (missing)`.

With `-p automation`, the README query returns one record per dependency.

```jsonl
{"content":null,"dependency":"@/specs/documentation/readme.md","id":"<id>","relation":"governed_by","state":"present","type":"dependency"}
```

For `filesets inspect`, `memberships` maps each fileset name to its resolved properties.

```jsonl
{"artifact":"@/src/app.py","content":null,"id":"<id>","memberships":{"modules":{"module":"app"}},"state":"present","type":"fileset_memberships"}
```

## Warnings And Errors

Depmesh writes results, warnings, and errors to stdout in every protocol. The argument parser may report errors as plain text on stderr.

On success, Depmesh prints results and exits with `0`. On failure, it suppresses ordinary output, reports errors and exits with a nonzero status. For `checks process`, saved results remain available even when the command prints no summary. Warnings follow the results or errors and do not affect the exit status.

In `llm` and `automation`, check `type` for `warning` or `error`. Error messages include suggested fixes when available.
