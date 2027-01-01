# `depmesh` Usage

`depmesh` finds dependencies between project files using configured relations.

An artifact is identified by its normalized project path, such as `@/src/app.py`.

- `depmesh -p llm skill configuration` explains configuration syntax and how to define relationships.
- `depmesh -p llm skill initialization` explains how to create and fill a starter configuration.
- `depmesh -p llm skill migrations` lists the steps for upgrading an existing configuration.

Configuration versions are independent of Depmesh releases. When a release requires edits to valid configurations or changes their meaning incompatibly, it advances the configuration version by one and provides a migration step.

## Project Paths

Depmesh searches the current directory and its parents for `depmesh.toml`. Use `--config PATH` to select a configuration file directly. Its directory is the project root.

Use a trusted configuration. Loading it imports every configured Python processor and runs module initialization code, even for `dependencies` and `tasks scan`. Both `tasks process` and automatic continuation after `complete-action-request` can send tasks to processors.

A fileset can run a command or Git to obtain paths. A dependency query, task command or fileset inspection can run the sources needed to evaluate its filesets. Each named source runs at most once per invocation. A later invocation evaluates it again.

`@/` anchors paths at the project root. Relative artifact arguments start at the current directory. Place global options such as `-p llm` and `--config PATH` before the command.

## List Relations

```bash
depmesh -p llm relations
```

`relations` pairs each canonical ID with its reverse ID in the `Canonical` and `Reverse` columns, sorted by canonical ID. Each description identifies the direction it describes. With no relations, the command prints nothing.

`depmesh -p automation relations` returns one record per pair. The `relation` field holds the canonical ID. An absent description is null.

```jsonl
{"content":null,"description":"Artifacts governed by the specification.","id":"<id>","relation":"governs","reverse_description":"Specifications that apply to the artifact.","reverse_id":"governed_by","type":"relation"}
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

Omit `-r` to query all directions, or repeat it to select several. If any ID is unknown, the command reports each distinct unknown ID once in the order you first supplied it, returns no dependencies and exits with status `1`.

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
depmesh -p llm filesets members 'production & @/src/library/**'
depmesh -p llm filesets inspect @/src/app.py
```

- `list` shows names and property templates without running fileset commands.
- `members EXPR` lists each selected path once in path order. A ` (missing)` suffix marks an absent file. An empty selection prints nothing. The command can run the sources used by the expression.
- `inspect` checks each supplied path against all filesets and can run every fileset command. It shows each matching artifact's file state and one line per membership with any resolved `name=value` pairs. A supplied missing path can match a glob that would omit it from `members`.

Use `members` to preview a [task file selection](#select-tasks-by-file) without accessing tasks. It accepts the same expressions as `--fileset EXPR`. The example above limits `production` to files under `src/library/`. The `--fileset -` shortcut for reading paths from standard input is available only on task commands.

A single fileset reference shows the fileset name and any resolved `name=value` pairs. Suppose `production` contains only `@/src/app.py` with no properties. Then `depmesh -p automation filesets members production` returns one record.

```jsonl
{"artifact":"@/src/app.py","content":null,"fileset":"production","id":"<id>","properties":{},"state":"present","type":"fileset_member"}
```

Other expressions show just paths and file states, even if a fileset in the expression defines properties. In automation, `fileset` is null and `properties` is `{}`.

## Tasks and the Cache

Each project root has one database in the selected cache. Configuration files in the same directory share that database.

Use a local filesystem for the cache. You can run `tasks query` and `tasks summary` while a scan or processor runs. Each command sees a consistent snapshot of committed results. Run it again to see later changes.

Only one command can write to a project's database at a time. This includes `tasks process` while it waits for processors and `complete-action-request` during continuation. If another writer needs the same database, it fails immediately with `lock_timeout`. Initializing or upgrading a database also requires write access. Other projects can write independently.

A **link** is a source and target connected by a relation. A **policy** defines how to process links of one relation. A **task** tracks the work for one policy and specific versions of the two files. Policies share a queue and keep separate results for the same link.

For an independent run, use a fresh cache directory outside scanned filesets. Put `--cache-dir DIRECTORY` before the command and repeat it for every operation on those tasks. Task IDs are unique within one database.

### Choose Policies

Use `policies` to inspect definitions before a scan. Omit names to list every configured policy or pass names as separate arguments. Depmesh lists each selected policy once in declaration order. It loads the configuration without evaluating filesets, running processors or opening the task database.

```bash
depmesh -p llm policies
depmesh -p llm policies strict_consistency test_coverage
```

Each entry shows the policy's description, declared relation direction, default fileset, matching mode, statuses and prerequisites. Each processor lists its name, kind and possible transitions. Processor settings such as prompts and commands stay in the configuration.

For example, `depmesh -p automation policies strict_consistency` returns one record for the policy in `depmesh -p llm skill configuration`. Here `files` is null, so processing has no default file restriction. Only `pending` has a processor.

```jsonl
{"content":null,"description":"Check for all inconsistencies between an artifact and its specification.","files":null,"id":"<id>","match":"either","policy":"strict_consistency","prerequisites":[],"processors":[{"input":["pending"],"kind":"action_request","name":"assess","output":["passed","failed"]}],"relation":"governs","statuses":["passed","failed","pending"],"type":"policy"}
```

Use the same names in task commands, as in `depmesh -p llm tasks query strict_consistency test_coverage`. An unknown policy name fails the whole command before Depmesh reads a path list or a report from standard input.

| Command | How to select policies |
|---|---|
| `tasks scan` | Name one or more policies or use `--all` for every configured policy. |
| `tasks process` | Name one or more policies, including when using `--scan`. |
| `tasks summary`, `tasks query` | Name policies or omit the names to include every configured policy. |
| `tasks mark STATUS`, `tasks delete` | Name policies, supply checked IDs with `--task` or use `--all` for every configured policy. |

For marking and deletion, you can narrow named policies with `--task`. Use `--all` without policy names or task IDs. Other filters, including `--fileset`, still narrow the selection. For example, `tasks delete --all --status pending` selects current pending tasks across configured policies.

## Scan for Tasks

`tasks scan` refreshes tasks for all links of the selected policies. It examines both files of each link and updates the queue without running processors. Use [file filters](#select-tasks-by-file) on task commands after the scan.

```bash
depmesh -p llm tasks scan strict_consistency
```

To scan every configured policy, use `depmesh -p llm tasks scan --all` instead.

The scan evaluates the filesets needed by the rules and uses each policy's configured fileset for additional discovery paths. A Git diff can supply a deleted file that a glob alone would miss. If that diff is empty, the scan still refreshes every link.

Each new combination of policy name, ordered paths and file versions enters the queue as a `pending` task. A matching task keeps its ID. Work already in the queue keeps its position.

When a scan observes a changed file, tasks for the old version become obsolete across all configured policies, even for policies outside the scan. Pending tasks leave the queue and can receive a result by ID until deletion. Depmesh creates replacement tasks only for links that still match a rule of a participating policy's relation. Depmesh applies all task changes together. A fileset failure leaves tasks and queue order unchanged.

If a scan matches retained versions again, it reuses the result or returns the pending task to the end of the queue. After matching, the scan deletes obsolete pending tasks whose age exceeds the configured period (one day by default). Age starts at creation or when you reset a result to `pending`. Scans preserve that age, so a task can be deleted in the scan that makes it obsolete.

Invalidation and cleanup cover all configured policies. A scan with no participating policies leaves the cache untouched.

### Read the Scan Summary

The task and status counts cover the current tasks matched by this scan, including previously queued tasks and reused results. Each policy counts its own tasks. Only statuses with a positive count appear.

- `files_examined` counts each distinct path examined once across all policies, including missing paths and counterparts outside the selection.
- `tasks_created` counts new IDs. Returning a retained task to the queue keeps its ID and adds nothing to this count.
- `tasks_removed` counts obsolete pending tasks deleted during cleanup, including those outside the selection. Leaving the queue counts only if the scan also deletes the task.

A policy listed with zero tasks participated in the scan but matched no links. If no policies participate, the scan succeeds with zero totals and no policy rows.

Suppose the `strict_consistency` policy applies to one link connecting `@/specs/python.md` and `@/src/app.py`. Running `depmesh -p automation tasks scan strict_consistency` on an empty cache gives this summary.

```jsonl
{"content":null,"files_examined":2,"id":"<id>","policies":[{"policy":"strict_consistency","statuses":{"pending":1},"tasks":1}],"statuses":{"pending":1},"tasks":1,"tasks_created":1,"tasks_removed":0,"type":"task_scan"}
```

Repeat the scan with unchanged inputs in the same cache. The task stays pending and both `tasks_created` and `tasks_removed` are zero.

## Summarize Tasks

`tasks summary` counts current tasks of configured policies across scans. It leaves the queue unchanged. Use the same filters as a query of current tasks to count the matches before applying `--frontier` or `--limit`.

```bash
depmesh -p llm tasks summary
depmesh -p llm tasks summary --fileset branch_changes --match target
depmesh -p llm tasks summary strict_consistency --status pending
```

Suppose a scan queues 500 tasks and the `branch_changes` fileset includes the targets of 20 of them. The first summary counts all 500, even if processing is configured to cover only changed targets. The second evaluates the fileset and counts 20.

Each policy counts its own tasks. Only statuses with positive counts appear. Without a status filter, a positive total with no `pending` tasks means every match has a result. A result can still need review when a processor accepts its status.

A policy with zero tasks participated but had no matches. A total with no policy rows means no policies participated.

For the single pending task in the scan example, the last command with `-p automation` returns the following summary.

```jsonl
{"content":null,"id":"<id>","policies":[{"policy":"strict_consistency","statuses":{"pending":1},"tasks":1}],"statuses":{"pending":1},"tasks":1,"type":"task_summary"}
```

## Query Tasks

`tasks query` reads current tasks for configured policies across all scans by default. It leaves the queue unchanged. File states reflect the scan that matched each task. A file edit alone does not update a task.

```bash
depmesh -p llm tasks query --status pending --limit 10
depmesh -p llm tasks query strict_consistency --target @/src/app.py
depmesh -p llm tasks query --task T-1-b
```

Combine filters to narrow the results. Repeat `--source`, `--target`, `--status` or `--task` to accept any of that filter's values. Supply `--limit` and `--older-than` at most once each. A query with no matches succeeds and prints nothing.

The `source` and `target` always follow the canonical rule, even when the policy uses the reverse ID.

A query never discovers new links. Use a [file selection](#select-tasks-by-file) to restrict it to tasks involving specific files.

By default, current pending tasks appear in queue order when all matches are pending. With `--obsolete --status pending`, Depmesh orders tasks by last update, oldest first. When any match has a result, each status takes its position in its policy's declaration order. Removed statuses remain searchable and come last in this default order. The limit applies after ordering. With `--older-than`, a later query can return a different batch as more results cross the age threshold.

In `human` and `llm`, one `tasks` cell lists the matches in processing order. In the full output, each policy names its canonical relation above the table. Descriptions appear once per policy and relation. A ` (missing)` suffix marks a file that was missing at scan time. Each report appears indented below its row.

For the example task above, `depmesh -p llm tasks query --status pending --limit 10` can show this table.

```text
Policy strict_consistency (relation governs) — Check for all inconsistencies between an artifact and its specification.
Relation governs — Artifacts governed by the specification.

ID     Status   Policy              Source             Target
T-1-b  pending  strict_consistency  @/specs/python.md  @/src/app.py
```

Automation emits one `task` per match. For example, `depmesh -p automation tasks query strict_consistency --status pending --limit 1` can return this task.

```jsonl
{"content":null,"id":"<id>","policy":"strict_consistency","policy_description":"Check for all inconsistencies between an artifact and its specification.","relation":"governs","relation_description":"Artifacts governed by the specification.","report":null,"source":"@/specs/python.md","source_state":"present","status":"pending","target":"@/src/app.py","target_state":"present","task_id":"T-1-b","type":"task"}
```

Copy the full `ID` from the table or the `task_id` string from automation into `--task` in the same project and cache. Depmesh checks the `T-` prefix and case-sensitive suffix to catch typing mistakes. A number alone is invalid. The generated `id` identifies only the output cell. Querying the same task again produces a new cell ID.

### Choose Query Fields and Order

Use `--fields` to choose which values to show and `--order-by` to sort the matches. Each takes one comma-separated list. Both accept these names.

- `task_id`, `policy`, `relation`, `status`
- `source`, `source_state`, `target`, `target_state`
- `policy_description`, `relation_description`, `report`

For example, get up to ten pending tasks that can run first, ordered by target path and then by policy name. The table shows only the ID and target, even though the query also uses the status and policy name.

```bash
depmesh -p llm tasks query --status pending --frontier --order-by target,policy --limit 10 --fields task_id,target
```

For the single task above, the table contains one row.

```text
task_id  target
T-1-b    @/src/app.py
```

Depmesh applies filters and the frontier before sorting, then takes the limit. Sorts are ascending. Task IDs sort by their numeric part, so `T-2-c` precedes `T-10-k`. Other fields sort by exact text, including `--order-by status`. Absent values come last. Ties keep the default order.

With `--fields`, human and LLM tables use the requested column order. Request file states separately to see whether paths were missing. Absent text appears as `null`, an empty report as `""` and literal null text as `"null"`. Multiline text uses JSON escapes on one line.

Automation includes the requested fields plus `type`, `id` and null `content` in each JSON record. Include `task_id` if you need to mark or delete the returned tasks.

### Select Tasks by File

Use `--fileset` once to select files for every selected policy. When working with stored tasks, `tasks summary`, `query`, `mark` and `delete` ignore configured file restrictions. Processing uses each policy's configured fileset by default. Supplying `--fileset` replaces that default.

- Use `--fileset EXPR` with a fileset name or a selection expression. Start paths and globs with `@/` for the project root. Combine paths with `|`, as in `--fileset '@/src/app.py | @/src/service.py'`. Quote the expression so the shell passes it as one argument. Refer to Git and command sources by their configured names.
- Use `--fileset -` to read one UTF-8 path per line from standard input. Paths start at the configuration root, with or without `@/`. Spaces are literal. For `mark`, supply any report as text because `--report -` also needs standard input.

Before reading paths or a report from standard input, Depmesh checks any `--source` and `--target` paths. With `--report -`, `tasks mark` also checks the syntax and references in `--fileset EXPR` first. Depmesh waits until it has read the input to run any fileset sources.

For filenames containing glob characters, use `--fileset 'exact("@/src/[id].py")'` or pass the literal path through `--fileset -`. Even with shell quotes, `--fileset '@/src/[id].py'` matches `i.py` and `d.py` under `src/`.

An empty stream or empty fileset matches no tasks. A glob such as `@/src/**` discovers only existing files, even if a stored task refers to a deleted file. An exact path, a path list, a command or a Git diff can supply missing paths. Filtering leaves the file states recorded at scan time unchanged.

Each policy specifies which endpoints must match. The default is `either`. Processing always uses each policy's matching mode. With a direct file selection, `tasks summary`, `query`, `mark` and `delete` accept `--match` to override the mode for all selected policies. Choose `source` or `target` to require that canonical endpoint, `both` to require both endpoints, or `either` to require at least one. Other filters still apply.

```bash
depmesh -p llm tasks query --status pending --fileset @/src/app.py
depmesh -p llm tasks summary --fileset '@/src/**' --match target
depmesh -p llm tasks query --fileset production --match target
printf 'specs/python.md\nsrc/app.py\n' | depmesh -p llm tasks query --fileset - --match both
```

Each command matches the pending task above when `@/src/app.py` exists and belongs to `production`. The first uses the policy's default `either` setting. With only `src/app.py` on standard input, the last command matches nothing.

Use the fileset expressions described in “Expression Syntax” in `depmesh -p llm skill configuration`. For example, `production | @/README.md` adds the README, `production - @/src/legacy/**` excludes a directory and `named_tests[package="library"]` selects tests by property.

To keep dependencies through unchanged files, scan all links for the policy and filter the query by changed targets. With the `branch_changes` fileset and `strict_consistency` policy from the configuration skill, these commands show which changed targets under `src/` are ready for assessment.

```bash
depmesh -p llm tasks scan strict_consistency
depmesh -p llm tasks query strict_consistency --status pending --frontier --fileset 'branch_changes & @/src/**' --match target
```

The intersection includes deleted paths under `src/` supplied by Git. A query only filters stored tasks. To discover deleted targets on the first scan, configure the Git fileset on the policy or pass the expression to `tasks process strict_consistency --scan` with `--fileset`. Later scans can recheck the stored pair.

### Find Tasks That Can Run First

Add `--frontier` to find the first matches under the precedence rules. A query treats every match as unresolved. Without `--status`, even results with no further processor can block dependent work in a query. The first query considers only pending work. The second also counts failed tasks.

```bash
depmesh -p llm tasks query --status pending --frontier --limit 10
depmesh -p llm tasks query --status pending --status failed --frontier
```

`tasks process` uses each policy's default fileset unless you supply `--fileset`. It counts a task as unresolved only when a processor accepts its status. A query limited to `pending` can therefore include files outside the processing selection and omit results waiting for review.

Within a policy, its configured relation direction sets precedence. Across policies, a prerequisite takes precedence when the tasks share a file. Include both policies in the query if you want the prerequisite to block work. Tasks in a cycle can run together.

Suppose a policy follows `a → b → c → d` in that direction. The first and last tasks are pending and the middle task has passed. The pending frontier contains only the task for `(a, b)`. The middle task still connects the two matches. If `(b, c)` has no current task, both pending tasks can run.

Depmesh applies the requested or default order and the limit after finding the frontier. The query leaves the queue unchanged. To mark only the returned tasks, repeat `--task` with their IDs.

### Handle a Missing File on the Frontier

Suppose a policy named `review` allows the custom status `skipped` and follows `rules.md → guide.md → app.py`. Both tasks are pending. The scan found `rules.md` missing.

```bash
depmesh -p llm tasks query review --status pending --frontier
```

Only the first task is ready. Its source appears as `@/rules.md (missing)`. Automation reports `source_state` as `missing`.

If you can skip this task and its ID is `T-21-v`, record the reason and request the frontier again.

```bash
depmesh -p llm tasks mark skipped review --task T-21-v --status pending --report "The source file was missing."
depmesh -p llm tasks query review --status pending --frontier
```

The pending frontier now contains the task for `guide.md → app.py`. Adding `--status skipped` to that query would count the first task as unresolved again, so only that task would appear. If `rules.md` appears, scan again to check the new file versions.

## Process Tasks

`tasks process` advances current tasks from earlier scans. Give at least one configured policy name. Separate multiple names with spaces, as in `depmesh -p llm tasks process strict_consistency test_coverage`. Depmesh runs only the named policies. An unknown name stops the entire command before any scan or processing.

Add `--scan` to refresh all links of the named policies once before processing. A scan failure prevents any processor from starting. The journal reports scan totals. Run `tasks scan` separately for a full breakdown by policy and status.

A `constant` processor assigns a status without assessing the files. A `command` processor runs an external program. A `codex_cli` processor starts a fresh ephemeral session per batch and needs an authenticated `codex` on `PATH` where Depmesh runs. Both external processors can return a different status and report per task.

This example uses the two-stage `bootstrap` policy from `depmesh -p llm skill configuration`.

```bash
depmesh -p llm tasks process bootstrap --scan --max-dispatches 3
```

Suppose the scan queued two independent tasks. Both advance to `ready` in one batch. Only one can advance to `skipped` in the next batch. After the journal messages, the final `-p automation` records show three dispatches across two batches.

```jsonl
{"batches":2,"content":null,"dispatches":3,"frontier_size":1,"id":"<id-1>","tasks_processed":2,"type":"task_process"}
{"content":null,"id":"<id-2>","policies":[{"policy":"bootstrap","statuses":{"ready":1,"skipped":1},"tasks":2}],"statuses":{"ready":1,"skipped":1},"tasks":2,"type":"task_summary"}
```

Every successful run returns `task_process` followed by `task_summary`, even when no tasks were processed. The first reports work counts and the size of the remaining processing frontier. The second counts **all current tasks in the same selection** after processing, including those outside the frontier. A single `action_request` cell follows when a decision is needed. Even with `--scan`, there is no `task_scan` cell.

By default, processing continues until the selection has no more work, a decision is needed or an error occurs. Automatic cycles can run indefinitely. To limit work, use either or both options.

- `--max-dispatches N` limits the total to N dispatches across all batches. Each task counts once per batch. A second transition of the same task uses another dispatch.
- `--soft-stop-after DURATION` stops new batches from starting when the duration expires. The timer starts after file selection, before any scan. Depmesh waits for running batches to finish and saves their valid results, so the command can take longer than the duration.

For example, with `--scan --soft-stop-after 5m`, a scan that takes five minutes or longer leaves no time to start a batch. Depmesh finishes the scan and reports the frontier size, summary and any action request. If work remains and no request needs a decision, repeat the command without `--scan` to process the scanned tasks with a fresh timer.

Use `--jobs N` to run up to N batches at once across all selected policies. It overrides the project's `jobs` setting, which defaults to one. Supply `--jobs`, `--max-dispatches` and `--soft-stop-after` at most once each. Work counts against the bounds as soon as a batch starts.

As batches finish, Depmesh saves their results and recalculates the frontier. Newly eligible tasks can start while unrelated batches are still running. Active tasks still block their dependents.

Each policy uses its configured fileset by default, or all files if it has no fileset. A [direct file selection](#select-tasks-by-file) replaces the fileset. Each policy keeps its own matching mode. For example, a policy that matches targets skips a task if you supply only its source.

With `--scan`, file paths from the processing selection help discover missing files. The scan still refreshes tasks for every link, even if the processing selection is empty. In the [summary example](#summarize-tasks), `--scan --fileset branch_changes` refreshes all 500 tasks. If the policy matches targets, processing and its summary cover the 20 matches.

Processing respects precedence among selected tasks with an accepting processor. If the policy allows a status and no processor accepts it, processing ends for that task. A status removed from the policy remains queryable but prevents processing if selected, even if another policy still uses it.

- If you receive an action request, handle it first. It takes priority over all bounds, even if a previous invocation saved the finding.
- If there is no request and `frontier_size` is positive, repeat processing to continue work left by a bound.
- If `frontier_size` is zero, the selection has no more work. Check the summary to see which statuses the tasks reached.

### Follow Processing Progress

The journal shows the selected policies and limits, initial task counts, the first use of each automatic processor and why processing stops. An unresolved task still has a processor for its status. It can be waiting for another task, running or awaiting a decision.

Depmesh reports progress after 1, 2, 4, 8, 16, … completed batches. It combines updates when several batches finish together. It also reports when the unresolved count first drops from above the job limit to that limit or below. One task can need several batches. A long batch can run without further messages.

Wait for the final results or diagnostics. If the journal mentions an action request, use the `action_request` cell for instructions and allowed transitions.

A journal forwarding warning means Depmesh stopped sending messages to the external command for this invocation. Depmesh still prints progress to stdout and continues processing after a decision unless you used `--no-continue`. The warning alone requires no retry. If you also see `action_request_continuation_failed`, [resume processing](#resume-after-a-failure) without resubmitting the decision.

### Complete an Action Request

When a request reaches the frontier, Depmesh starts no more batches. It waits for active batches to finish and saves their valid results. Completion order can affect how much work starts before the pause. Depmesh then prints the first request in processing order. Other requests remain available on the next run. Presenting a request costs no dispatch.

For example, the `incremental_consistency` policy in the configuration skill can ask you to verify a report. Human and LLM output include commands for the allowed statuses. Automation supplies the instructions and allowed transitions in a separate record.

```jsonl
{"action_request_id":"AR-42-Q","content":"Verify the finding for @/src/app.py against @/specs/python.md.\nFix the issue and rescan, dismiss with consistent and a reason, or retry with pending.\n\nReport from the previous assessment\nMissing input validation.\n","id":"<id-3>","transitions":["consistent","pending"],"type":"action_request"}
```

For a dismissal, copy the full `action_request_id` from the request and supply a reason. Keep the same configuration and cache.

```bash
depmesh -p llm complete-action-request AR-42-Q consistent --report "The caller validates this input."
```

Completion accepts only a status offered by the current request. It returns a `task_mark` cell with `tasks_changed`. Omit `--report` to preserve a report or use `--report -` to replace it from UTF-8 standard input. Choosing `pending` clears the report and takes no `--report`.
Both `complete-action-request` and `tasks mark` reject repeated `--report` options before reading standard input.

Depmesh journals the request ID and chosen status after saving the decision, even with `--no-continue`. By default it runs the original `tasks process` operation again. It keeps the original concurrency limit, resets work bounds and repeats the scan if you used `--scan`. It reevaluates fileset expressions and applies each policy's current matching mode. It reuses paths from `--fileset -` without reading standard input again. The usual `task_process` and `task_summary` cells follow `task_mark`. Handle any new `action_request` that follows them.

Add `--no-continue` to the completion command when you want to stop after `task_mark`, for example when a workflow runs the next scan itself. If you fixed the files, rerun processing with `--scan` to check the new versions. Leave the old request unanswered.

Each current task can have one outstanding request. Repeating processing for the same decision with the same effective options reuses its ID. For example, specifying `--jobs 2` keeps the ID if the project already uses two jobs. Reordering policy names or changing the output protocol keeps the ID.

To reuse the ID with `--fileset EXPR`, keep the exact expression text, including spaces. For `--fileset -`, only the set of normalized paths matters.

Selecting a different configuration file or changing the processing options, instructions or ordered choices replaces the request when processing presents it again. Use the latest ID. Completion consumes it even when `tasks_changed` is zero. Changing the task's status or report, deleting it or making it obsolete also retires the ID.

### Pause Before Independent Review and Resume

Configure `incremental_consistency` as shown in “Assess and Review With Codex” and “Select Files for Processing” in `depmesh -p llm skill configuration`. This policy matches targets. The commands below replace its `branch_changes` fileset with one path. Omit `--fileset @/src/app.py` to process all changed targets. Without either file restriction, processing can send every pending task for that policy to Codex.

For one newly queued target, limit the first invocation to one dispatch. Inspect the validator's report, then resume processing the target.

```bash
depmesh -p llm tasks process incremental_consistency --scan --max-dispatches 1 --fileset @/src/app.py
depmesh -p llm tasks query incremental_consistency --target @/src/app.py
depmesh -p llm tasks process incremental_consistency --fileset @/src/app.py
```

A `suspected` result sends the saved report to an independent reviewer in a fresh session. A new report replaces the saved text. A null Codex report or an omitted command report preserves it unless the task returns to `pending`.

### Resume After a Failure

If you see `action_request_continuation_failed`, Depmesh already saved your decision and retired the request ID. Fix the reported problem. Rerun the original `tasks process` command only if you want to continue processing.

If either external processor cannot start, times out, exits unsuccessfully or returns an invalid response, its entire batch stays unchanged. An `assessment_failed` error means Codex could not assess the batch. Check the reason and retry. A failed review leaves the suspected result and its report available for retry.

A custom Python processor runs inside Depmesh. An exception in its batch operation produces `processor_execution_failed`. An invalid batch result produces `invalid_processor_response`. Both leave the batch unchanged.

On an expected processing error, Depmesh stops dispatching batches and saves valid results from active batches. It reports all failures in batch dispatch order, even if another batch reached an action request. If Depmesh exits unexpectedly, use `tasks query` to check which results were saved before retrying.

Before saving automatic decisions, Depmesh checks both files against the scan for every processor except the built-in `constant`. On `stale_task`, one or both files differed from the scan when Depmesh checked the response. Depmesh skipped each reported ID, saved the other decisions and stopped. Repeat the processing command with `--scan`.

## Record a Result or Requeue Work

Use `tasks mark` to record a result, including one that needs further review. You can assign any status allowed by the policy, independently of its processor transitions. Supply the new status after `mark`, followed by any [policy names](#choose-policies). Use `--status` to restrict the update to tasks with a particular previous status.

For example, suppose you found missing validation for task `T-1-b` above and the policy allows `failed`. Preview the selection, then record the finding in the same project and cache.

```bash
depmesh -p llm tasks query --task T-1-b --status pending
depmesh -p automation tasks mark failed --task T-1-b --status pending --report "Missing validation"
```

```jsonl
{"content":null,"id":"<id>","tasks_changed":1,"type":"task_mark"}
```

`tasks_changed` counts tasks whose status or report changed. Repeating this command returns zero because the task is no longer pending. Repeating an identical result also leaves its age unchanged.

Use the same filters as a query of current tasks. Marking does not accept `--frontier`, `--order-by`, `--limit` or `--fields`. To update just the tasks you reviewed, repeat `--task` with their IDs.

**Batch tasks that share a result.** If you already have the same decision for several tasks, repeat `--task` in one command so the CLI starts only once. In one benchmark, marking ten IDs together was about 10× faster than running ten commands. This example marks two reviewed tasks that both passed.

```bash
depmesh -p llm tasks mark passed --task T-2-c --task T-3-d --status pending
```

By default, Depmesh updates only current tasks. It skips IDs that are missing, hidden, obsolete or outside the other filters. With `--status pending`, it also skips current tasks that already have results. Every matching policy must allow the new status. A failed update leaves the entire batch unchanged.

One supplied report applies to every match. Use separate commands for different statuses or different new reports. When assigning a result, omit `--report` to keep each task's report, even when changing its status. Use `--report -` to read a UTF-8 report from standard input.

To withdraw a current result and remove its report, mark the task pending without `--report`.

```bash
depmesh -p llm tasks mark pending --task T-1-b
```

Requeued tasks go to the end of the queue in ascending task ID order. Already pending tasks keep their positions.

### Update Only Current Tasks

If you read live files, rescan before marking the original tasks by ID. This example submits results only if the scan succeeds.

```bash
depmesh -p llm tasks scan strict_consistency &&
    depmesh -p llm tasks mark passed --task T-16-q --task T-17-r --status pending
```

Suppose the scan replaced `T-17-r` with `T-18-s` and left `T-16-q` current and pending. Only `T-16-q` receives the result. Depmesh skips the obsolete task even if it is still pending and leaves its replacement untouched. If neither original ID matches, the command succeeds with zero changes.

Marking uses stored tasks and cannot detect a file edit until a scan observes it. Keep `--status pending` to avoid replacing an existing result. A task with a result can still be current.

### Record a Late Result

Suppose you assessed the versions in task `T-17-r`. Before you report the result, a scan observes a change to `src/app.py`, retains the original task and queues `T-18-s`. Use `--allow-late` with the original ID in the same project and cache. This works whether `T-17-r` is still current or has become obsolete.

```bash
depmesh -p llm tasks mark passed --task T-17-r --allow-late --status pending
depmesh -p llm tasks query --obsolete --task T-17-r
depmesh -p llm tasks query --task T-18-s
```

Task `T-17-r` stays obsolete with its result. Task `T-18-s` stays pending. A later scan that matches the original versions can reuse `T-17-r` and its result.

`--allow-late` requires at least one `--task` ID and a new status other than `pending`. Every supplied ID must identify a current task or an obsolete pending task under a configured policy. A missing ID, a hidden task or an obsolete task with a result fails the entire update, even if other filters would exclude it. If all IDs are eligible, Depmesh updates only tasks that match all filters. An obsolete pending task remains eligible until deletion, even after the retention period has elapsed.

If a retry fails, inspect the original ID with `tasks query --task T-17-r` and `tasks query --obsolete --task T-17-r`. The first update may already have succeeded. If neither query finds the ID, verify that you selected the same project and cache and that the policy is still configured. A scan may already have deleted the task. Never transfer its result to a replacement ID.

## Preview and Delete Tasks

`tasks delete` permanently removes matching tasks and their reports **without confirmation**. For configured policies, preview the selection with `tasks query` in the same project and cache. Use the same filters and omit `--all` from the query. Each command evaluates its filters independently, so a fileset's members can change between preview and deletion.

To delete only reviewed tasks, repeat `--task` with their IDs. Depmesh skips missing, hidden or otherwise excluded IDs and still deletes every matching task. The query options `--limit` and `--frontier` cannot restrict a deletion.

By default, both commands select current tasks of configured policies. To clear pending work for `strict_consistency` only, name it in both commands.

```bash
depmesh -p llm tasks query strict_consistency --status pending
depmesh -p llm tasks delete strict_consistency --status pending
```

Add `--obsolete` to both commands to select only obsolete tasks, including those still awaiting results. A single link can have several tasks with different file versions and IDs. Summaries and the frontier cover only current tasks.

For a separate example, start with task `T-1-b` still marked `failed`. Edit `src/app.py` and scan again. The task becomes obsolete. Preview it and remove it while keeping its replacement.

```bash
depmesh -p llm tasks query --obsolete --task T-1-b
depmesh -p automation tasks delete --obsolete --task T-1-b
```

```jsonl
{"content":null,"id":"<id>","tasks_removed":1,"type":"task_delete"}
```

`tasks_removed` counts deleted tasks. Repeating the deletion returns zero. If a later scan finds the deleted inputs again, it queues a fresh pending task with a new ID.

To invalidate a policy's results after changing its processors, mark its current tasks pending and delete its obsolete tasks. Name the same policy in both commands, as in `tasks mark pending strict_consistency` and `tasks delete strict_consistency --obsolete`.

Use `tasks delete --all` to remove every current task of configured policies or `tasks delete --all --obsolete` to remove all their obsolete tasks. Deleted IDs cannot receive late results. If selection or deletion fails, the entire batch stays unchanged.

**Hidden tasks** belong to policies absent from the selected configuration. Ordinary queries and deletions skip them. Restoring a policy makes its retained tasks visible again.

`depmesh -p llm tasks delete-unconfigured` permanently removes every hidden task without confirmation, including pending work and obsolete results, even for temporarily absent policies. This command accepts no policy names or filters. With no policies configured, it deletes every task for the project in the selected cache.

## Filter by Result Age

Use `--older-than DURATION` with `tasks summary`, `tasks query`, `tasks mark` or `tasks delete`. A result matches only when the time since its status or report last changed exceeds the duration. Pending tasks never match.

Supply a positive duration such as `30m`, `1.5h`, `1d12h`, `2w` or `3y`. Use `m` for minutes and `mm` for months. A day is 24 hours, a week is 7 days, a month is 30 days and a year is 365 days.

Repeating an identical result or scanning again preserves its age. Suppose you recorded a result 40 days ago and a scan made it obsolete today. It already matches `--obsolete --older-than 30d`.

To preview and then delete obsolete results older than 30 days for `strict_consistency`, keep `--obsolete` on both commands. Omitting it selects current results.

```bash
depmesh -p llm tasks query strict_consistency --obsolete --older-than 30d
depmesh -p llm tasks delete strict_consistency --obsolete --older-than 30d
```

Each command evaluates age independently. More results can cross the threshold after the preview. To delete only reviewed results, add their IDs with `--task` to the deletion command.

## Clean the Cache

`cache clean` deletes all current and obsolete tasks for the current project **without confirmation**. Wait for commands using the affected entries to finish before cleaning them. Cleanup does not wait for readers or writers.

The command locates the configuration file without reading its contents. Use the same `--cache-dir` as the scan if you selected a custom cache.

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

`tasks process` and `complete-action-request` stream [journal messages](#follow-processing-progress) to stdout before final results or errors. Human and LLM output show timestamped lines with `<depmesh>` outside result cells. Automation emits a separate `journal` record for each message. Each record includes a generated `id`, `timestamp`, `actor_id` and the message text in `content`. Skip records with `type` set to `journal` when you only need results and diagnostics.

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

On success, Depmesh prints results and exits with `0`. On failure, it suppresses ordinary output, reports errors and exits with a nonzero status. For `tasks process`, saved results remain available even when the command prints no summary. Warnings follow the results or errors and do not affect the exit status.

In `llm` and `automation`, check `type` for `warning` or `error`. In automation, `warning` records carry their text in `message`. Both `error` and `journal` records use `content`. Error messages include suggested fixes when available.
