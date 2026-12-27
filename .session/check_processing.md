# Processing relation checks

## Goal of the document

This session specification describes how Depmesh can run a sequence of read-only assessments on related files, keep an independent result for each check record and return control to the caller when a decision or a repair is needed.

## Scope

This document covers the `depmesh checks process` command and its configuration.
The primary use case is a coding agent checking an artifact against a governing specification, followed by an independent review of suspected inconsistencies.
A deterministic program can perform an assessment through the same interface.
The calling agent or developer owns repairs and manual decisions.
Donna can coordinate those actions and subsequent invocations, but Depmesh must work without Donna.

## Starting a fresh session

This file contains the decisions needed to resume the discussion without the previous chat or an earlier session draft.
Version 3 supports the built-in processor kinds `constant`, `command` and `codex_cli` as well as custom Python processors.
`checks process` runs [bounded scheduling](../specs/behavior/processing.md#scheduling) with all three kinds against current records from earlier scans.
`--jobs N` allows concurrent batches on the current processing frontier.
`codex_cli` requires an authenticated `codex` executable in Depmesh's environment.
Strict consistency now uses `checks process`. The next discussion concerns [incremental consistency](#6-repository-adoption).

- Work incrementally.
  Propose one coherent chunk, discuss it with the developer and let the developer implement it unless they explicitly ask the agent to do so.
  Group related behavior and architectural decisions together.
  Leave routine implementation choices to the implementer.
- **Every implementation chunk MUST update the corresponding project specifications in `./specs/` as part of that chunk.**
  Transfer the agreed behavior from this document as it is implemented.
  Keep examples, tests, configuration and packaged guidance consistent with that increment.
  Avoid publishing future behavior as already available.
- Follow the repository's `AGENTS.md`.
  For decisions already implemented, the current working tree and project specifications take precedence over this session document.
  Check how far implementation has progressed before proposing the next chunk.
  If a decision changes, use the revised contract in later chunks.
- The target behavior below replaces the earlier assumption that an external coordinator always runs assessments.
  The sections on current behavior and the temporary integration describe the starting point.
  The [remaining choices](#remaining-choices-by-chunk) identify questions that were not settled.
  Examples illustrate the design and do not prescribe project-specific status names, prompts or limits.

## Existing behavior to preserve

### Relations, scope and identity

A check is a named assessment of one configured relation.
Several checks can assess the same relation independently.
A rule connects a source path to a target path in canonical order.
The reverse relation ID changes the direction of precedence within a check.
It never swaps the endpoints supplied for selection, batching or assessment.

A check context is an opaque, nonempty string supplied through `--context`.
Each context has independent records within the selected project and cache.
A record's identity within a context consists of the check name and the two canonical paths with their respective file digests.
An eligible missing file has a distinct missing value.
The database assigns a numeric `record_id` that identifies one stored record.

A scan discovers pairs and observes file versions.
A new identity starts as `pending`.
When a scan observes a changed file version or finds that a pair in scope no longer matches any applicable rule, the old record becomes obsolete.
A later scan of the same identity can reactivate the same record with its stored result, including after a revert.
A record is current according to the last applicable scan.
A database query alone cannot establish that the live files still match it.

A mode selects files and specifies which canonical endpoints must match.
File selectors supply paths.
Modes affect selection only.
Use separate check names for assessments with different criteria, such as strict and incremental consistency.
Changing a prompt, model, processor, status description or batching policy does not create a new record identity.
Use a different context when results need isolation, or explicitly requeue records when criteria change.
Requeueing current records leaves retained obsolete results available for reuse after a revert.

### Existing commands

| Command | Responsibility |
|---|---|
| `checks scan` | Discover and reconcile selected pairs without running processors. |
| `checks process` | Advance selected current records through configured processors and commit each batch. |
| `checks summary` | Count current records by check and stored status. |
| `checks query` | Read current or obsolete records, optionally selecting a frontier of current records. |
| `checks mark` | Assign one status and optional report to matching records, or requeue current records. |
| `checks delete` | Remove selected records or records of unconfigured checks. |

Every `checks` command requires exactly one `--context TEXT`.
Existing query filters define the records that count as unresolved for `checks query --frontier`.
The new automatic processing policy MUST NOT implicitly change which statuses an ordinary query selects.

The queue contains exactly the visible current `pending` records.
A record with any other stored status has a result and can have a report.
That distinction continues to govern queue membership, result age and reuse.
The new distinction between final and unfinished assessments is separate.

For example, the following commands requeue a current record only if its cached status is still `consistent` and then inspect it.
Use the actual ID in the selected database and context.

```sh
depmesh checks mark pending --context local --record 17 --if-current --status consistent
depmesh checks query --context local --record 17
```

Requeueing withdraws the result and report, preserves the ID and appends the record to the queue.
Marking an already pending record as pending preserves its position.
`--if-current` does not scan files.

## Target configuration

The following example describes a complete version 3 project with one automated check.
Suppose `specs/errors.md` and `specs/paths.md` both govern `src/app.py`.
The first processor can assess both records together.
Only records assigned `suspected` require the second processor.

```toml
version = 3

[filesets]
specifications = "@/specs/*.md"
application = "@/src/app.py"

[relations.governs]
reverse_id = "governed_by"
description = "Artifacts governed by the specification."
reverse_description = "Specifications that govern the artifact."
rules = ["specifications => application"]

[checks.consistency]
relation = "governs"
description = "Check that the target follows the source specification."
final_statuses = ["consistent", "inconsistent", "skipped"]

[checks.consistency.statuses]
inconsistent = "An independent review confirmed a contradiction."
suspected = "A possible contradiction needs independent review."
needs_decision = "A developer must resolve conflicting requirements."
pending = "The pair has no assessment result."
consistent = "No justified inconsistency remains."
skipped = "The assessment was intentionally skipped."

[checks.consistency.processors.validate]
kind = "codex_cli"
input = ["pending"]
output = ["consistent", "suspected"]
batch_by = "target"
max_batch_size = 5
prompt = """
Read each governing specification and the target.
Assess each pair independently.
For a suspected contradiction, cite the requirement and the conflicting behavior.
"""

[checks.consistency.processors.review]
kind = "codex_cli"
input = ["suspected"]
output = ["consistent", "inconsistent", "needs_decision"]
batch_by = "pair"
reasoning_effort = "medium"
timeout = "30m"
prompt = """
Read both files independently and verify the claims in the supplied report.
Explain the decisive evidence.
If applicable requirements conflict, identify the decision a developer must make.
"""
```

Here `validate` and `review` are project-chosen names.
Depmesh implements the same transition rules for both.
The names do not select built-in assessment or review behavior.

A manual check can share the relation without declaring processors.
For example, the following fragment adds a check to the project above.

```toml
[checks.signoff]
relation = "governs"
final_statuses = ["accepted", "rejected"]

[checks.signoff.statuses]
pending = "A maintainer has not yet reviewed this pair."
accepted = "The maintainer accepted the pair."
rejected = "The maintainer requested changes."
```

### Status definitions and finality

- Every check MUST explicitly declare a `statuses` table mapping nonempty status names to nonempty text descriptions.
  Define the meaning of each status once.
  Preserve case, whitespace and declaration order.
  Keep the existing rules for ordering mixed statuses and for queue order when all matching current records are pending.
- Every check MUST include `pending` and at least one result status.
  Only `pending` has built-in storage semantics.
  Names such as `consistent`, `failed` and `skipped` have no universal interpretation.
- Every check MUST explicitly supply a nonempty `final_statuses` list, including a check with no processors.
  Its entries must be distinct declared statuses.
  `pending` cannot be final.
  Neither declaration order nor absence of a processor implies finality.
- A final status means that the assessment of these file versions is complete.
  It can represent a confirmed problem.
  A non-final status may have a result and a report.
  It may also have no automatic processor.
- A result's finality is derived from the active check definition.
  The processor graph does not restrict manual `checks mark` transitions.
  Existing rules for status assignment, requeueing and late results still apply.

| Example status | Stored result | Final | Next action |
|---|---|---|---|
| `pending` | No | No | Run `validate`. |
| `suspected` | Yes | No | Run `review` with the candidate report. |
| `needs_decision` | Yes | No | Wait for an external decision. |
| `consistent` | Yes | Yes | No further automatic assessment. |
| `inconsistent` | Yes | Yes | Return control if the caller specified `--stop-on inconsistent`. |
| `skipped` | Yes | Yes | No further automatic assessment. |

### Named processors and transition validation

A check MAY declare a table of named processors.
Names are local to the check and follow the identifier rules for check names.
They start with an ASCII letter or underscore and can also contain ASCII digits after the first character.
Names are case-sensitive.
Each processor has an adapter `kind`, input and output status lists, batching settings and the settings specific to its adapter.

Depmesh MUST validate these declarations when loading configuration, before running an external tool or accessing records.

- `input` and `output` are nonempty lists of distinct status names declared by this check.
- Each status can appear in the input of at most one processor of a check.
  A processor can accept several statuses.
  Different processors can produce the same status.
- A final status MUST NOT appear in any processor's input.
  A status can be assigned manually even if no processor produces it.
- For each processor, add a directed transition from every input status to every output status.
  Reject any cycle in the resulting graph for the check, including self-transitions and cycles unreachable from `pending`.
  For example, `pending → suspected → pending` is invalid.
- There is no separate ban on producing `pending`.
  For example, `retry_requested → pending → consistent` is valid if all other rules hold and there is no return path.
  Assigning `pending` withdraws the report and requeues the record.
- Validate the adapter-specific settings and batching options.
  Reject unknown kinds and incompatible settings.
  A Codex processor requires a nonempty `prompt`.
  A [constant processor](#constant) requires exactly one output status.
  Report configuration errors with enough context to identify the check, affected processors and invalid statuses or transitions.

A compiled check must answer whether a given status is final and which processor, if any, accepts it.
These answers depend only on the active definition.
There is no persisted workflow position beyond the existing record status and report.

The acyclicity rule applies only to automatic transitions within one check.
Relations and prerequisite checks can still form cycles under the existing record precedence rules.

## Processing command

`checks process` schedules automatic transitions for selected current records in one check context.
It always respects record precedence.
`--frontier` limits how far the invocation may advance.

```sh
depmesh checks scan --context local --check consistency
depmesh checks process --context local --check consistency \
    --at-most 100 --max-dispatches 120 \
    --stop-on inconsistent --stop-on needs_decision
```

The explicit scan in these examples establishes the current records.
`process` does not scan automatically.
It accepts check and relation filters and an optional mode or direct file selection.
The example assumes executable processors for the selected check.

### Work bounds and control

| Option | Effect |
|---|---|
| `--at-most N` | Admit at most N distinct record IDs for processing across the invocation. |
| `--max-dispatches N` | Supply records to processors at most N times in total, counting each record in each batch. |
| `--launch-window DURATION` | Allow new batches only until this interval elapses from the first dispatch. Active batches finish. |
| `--frontier` | Admit only members of the initial processing frontier. |
| `--all` | Explicitly allow processing across the entire selected scope without the preceding bounds. |
| `--stop-on STATUS` | Stop dispatching when a selected record on the processing frontier has this status. Repeatable. |
| `--jobs N` | Run at most N processor invocations concurrently. Default to one. |

A dispatch is one record supplied to one processor.
One processor invocation handles one batch and consumes as many dispatches as the batch has records.
A later transition of the same record uses another dispatch but no additional distinct record.

- Require positive integers for all numeric options.
  Require at least one of `--at-most`, `--max-dispatches`, `--launch-window`, `--frontier` or `--all`.
  Reject an unbounded request before doing expensive work.
  Neither `--jobs` nor `--stop-on` suffices, even when both are supplied.
- The two numeric bounds, a positive launch window and `--frontier` can be combined.
  `--all` is exclusive with those bounds.
  All bounds apply within the requested check and file scope.
  `--all` does not widen that scope or disable stop conditions.
- Charge the limits when dispatching, including work still in flight.
  A batch MUST fit the remaining budget.
  Do not dispatch the same record to another processor while its previous transition is in flight.
- When the distinct record limit is reached, previously admitted IDs can still advance through further processors.
  At the dispatch limit no further work can start.
  When `--frontier` is present, a record in the initial frontier can advance through several processors, but a newly unblocked ID outside that snapshot must wait.
- A bound controls this invocation only.
  Committed results remain available on the next invocation.

For example, two batches of five records reach `validate`.
Three of those records need one individual `review` each.
This costs ten distinct records, thirteen dispatches and five processor invocations.
With `--at-most 10 --max-dispatches 12`, if both validation batches ran first, only two reviews fit.
The remaining `suspected` record and its report survive for the next invocation.

### Frontier and stopping statuses

For each selected check, derive the following from the active configuration and invocation.

- A record is unfinished when its status is absent from `final_statuses`.
- A record is processable when one of the check's processors accepts its status.
- A retained status removed from the check definition is unfinished and has no processor.
- Match stopping statuses against the exact stored text, even when some or all checks no longer declare that status.
- For processing, count every selected unfinished record and every selected record matching `--stop-on` as unresolved.
  This includes final results named by the caller.
- Determine the frontier of that unresolved set before restricting it to processable records or applying execution budgets.
  Use the existing precedence rules over **all visible current records in the context**, including paths through records outside the selection.
- An automatic transition may start only for a processable record on that frontier, subject to the stop conditions, bounds and work already in flight.

Within a check using the canonical direction, `(a, b)` precedes `(b, c)`.
The reverse direction reverses that precedence.
A prerequisite check's record precedes a dependent check's record when they share an endpoint.
Precedence extends transitively.
Mutually reachable records form one group for precedence and do not block one another.

For example, if `(a, b)` needs a developer decision and `(b, c)` is pending, the first record blocks the second even though the first has no processor.
Other independent records can still run.
If no further automatic progress is possible while a manual decision is needed, report blocked work.
If `(a, b)` is final and inconsistent, it stops the invocation only when requested through `--stop-on inconsistent`.
Otherwise the dependency can advance.

A repeated `--stop-on` matches any named status.
Examine existing frontier results before dispatching or truncating the frontier to a budget.
A record already at a stopping status takes precedence over its own processor.
On reaching a stopping status, stop launching work, let active invocations finish and preserve their valid results.
Refresh eligibility before presenting an actionable finding.
A new upstream dependency may delay presentation of an unchanged result.

For example, stop before automatic review, inspect the candidate and then resume with a different condition.
Suppose the first command reports record 17.
Use the reported ID in the query, since a query by status alone includes other candidates, even ones blocked by prerequisites.

```sh
depmesh checks process --context local --check consistency --frontier --stop-on suspected
depmesh checks query --context local --check consistency --record 17 --status suspected
depmesh checks process --context local --check consistency --all --stop-on inconsistent
```

Leaving `--stop-on suspected` in the last command would stop again on the saved candidate.
No `problem_statuses`, `finding_statuses` or `--fail-fast` is needed.
Finality, processor eligibility and the caller's stopping policy are independent.

### Batching

Each batch contains records from one check, one processor and one frontier.
A record always retains its canonical source and target.
`batch_by` controls which eligible records the processor sees together.

| Value | Batch membership |
|---|---|
| `pair` | One record. This is the default. |
| `source` | Records sharing a canonical source. |
| `target` | Records sharing a canonical target. |
| `frontier` | All eligible records for this check and processor on that frontier, subject to the bounds. |

An optional positive integer `max_batch_size` caps each batch.
Apply the existing processing order when choosing work.
Grouping must never pull in a blocked record, another check's record or a record outside the allowed selection.

Every processor MUST produce one independent decision for each supplied record.
In the example, the validator can read `src/app.py` once and compare it separately with each specification.
Changing `specs/errors.md` must still allow reuse of the decision for `specs/paths.md` and the unchanged application.
An assessment whose meaning depends on all members of a batch would require another identity and invalidation model.
Such aggregate assessments are outside this design.

### Applying decisions and resuming

- Supply the record's current status and any report to the next processor.
  A reviewer must be able to resume from `suspected` in a new invocation without running the initial validator again.
- Validate the returned ID and status against the dispatched records and that processor's `output`.
  A status declared by the check but absent from this processor's `output` is invalid for this invocation.
- Commit valid decisions for the original records as processor calls complete.
  A batch may return different statuses and reports for its records.
  Do not require a separate public bulk-update command or delay all writes until every processor finishes.
- When a valid response arrives, Depmesh MUST compare both live endpoint digests against the stored identity.
  Leave stale records unchanged, commit the remaining decisions together, then stop with the stale IDs and recommend a scan.
  A read failure prevents the entire update.
  The processor neither receives nor reports digests.
  Detecting edits reverted before the comparison is out of scope, even if the processor read the intervening version.
  A decision MUST NOT be applied to a replacement ID or overwrite a record that has already advanced from the assessed input.
  A change in frontier membership alone does not invalidate an assessment of unchanged inputs.
- Keep one current result per record.
  A supplied report replaces the previous report.
  Omitting a report preserves each record's own report when assigning a result.
  `pending` cannot carry a report.
  A processor failure is not an implicit transition to `pending`.
- Recompute what can advance using the resulting statuses and precedence.
  The same command can traverse successive frontiers until a stop condition applies or no further work is possible.

### Outcomes

The caller must be able to distinguish the following situations across human, LLM and automation output.

- All selected assessments are final, including an empty selection.
- A requested stop status is ready for the caller's attention.
- A count limit, the launch window or the initial frontier boundary prevents further work in this invocation.
- Unfinished work needs external action.
- A processor or another operation failed.

Completing the selected work does not imply that every pair passed.
A valid finding is a successful assessment.
Failures such as an unavailable executable or malformed response are operational errors.
Preserve already committed work when a later invocation fails.
Allow the caller to identify affected records and inspect the stored reports without replaying successful work.

## Processor adapters

Adapters receive a batch and return per-record decisions.
They MUST NOT select the frontier, update the cache directly or edit the assessed artifacts.
The coordinator owns scheduling, status validation and persistence.

### Constant

Use the `constant` kind to exercise scheduling without an external tool or to establish an initial result for existing pairs.
For example, the following definition can replace `validate` in the complete example.

```toml
[checks.consistency.processors.bootstrap]
kind = "constant"
input = ["pending"]
output = ["skipped"]
```

Require exactly one output status and no adapter-specific settings.
For each dispatched record, return that status without assessing the files, launching an external process or supplying a report.
Apply the usual transition and batching rules.
The scheduler still observes precedence, stopping statuses and work bounds, including one dispatch per record.
Only `checks process` runs this processor.
Loading the configuration, scanning or querying records MUST NOT trigger an automatic transition.

Use a separate check context for debugging.
Replacing the processor preserves its stored results, including any final `skipped` results.
When bootstrapping, choose the status deliberately and requeue current records that should receive a real assessment.

### Command

The following fragment can replace the `validate` processor in the complete example.
The project supplies the executable.

```toml
[checks.consistency.processors.validate]
kind = "command"
input = ["pending"]
output = ["consistent", "suspected"]
batch_by = "target"
max_batch_size = 5
command = ["./bin/check-consistency"]
timeout = "5m"
```

Use a nonempty argument array with a nonempty executable name or path.
Run it directly from the configuration root.
Use an optional positive `timeout` per batch, unlimited when omitted.
Terminate the command and reject the batch on timeout.
Use UTF-8 JSON Lines on standard input and standard output, one record per line in each direction.
Keep diagnostic output separate.
Match decisions by numeric `record_id`, independently of response order.
The CLI protocol's generated cell `id` has a different purpose.

The following example illustrates the exchange.
The [command contract](../specs/behavior/processing.md#command-processors) specifies the complete fields.

```jsonl
{"record_id":17,"check":"consistency","relation":"governs","source":"@/specs/errors.md","source_state":"present","target":"@/src/app.py","target_state":"present","status":"pending","report":null}
{"record_id":18,"check":"consistency","relation":"governs","source":"@/specs/paths.md","source_state":"present","target":"@/src/app.py","target_state":"present","status":"pending","report":null}
```

```jsonl
{"record_id":18,"status":"consistent"}
{"record_id":17,"status":"suspected","report":"The specification requires an error for an empty path. The target accepts it."}
```

Require exactly one decision per supplied ID, a permitted status and an optional text report.
A successful assessment exits with zero even when it reports a problem.
A nonzero exit or malformed output fails the processor invocation.
Reject the whole response if an ID is duplicated, unexpected or missing, or a status is outside the processor's `output`.
Keep that failed batch's prior statuses and reports intact, including any report awaiting review.
Other successfully committed batches remain valid.

With the example output, record 18 is final and record 17 stores the candidate report.
With `--stop-on suspected`, the caller can inspect record 17 before any review starts.
On resumption without that stop condition, only record 17 needs the review processor.
If the reviewer fails to run, the next attempt can use the same stored evidence.
If the reviewer confirms the finding, record 17 becomes final with status `inconsistent`.

### Codex

Use `kind = "codex_cli"` to start a fresh ephemeral `codex exec` session per batch in the configuration root.
Leave permissions to Codex and instruct it to assess the files without editing them.
Use Codex defaults for omitted `model` and `reasoning_effort` settings.
Use the same optional timeout per batch as for command processors.
Combine the project's required nonempty `prompt` with the check and relation information, canonical endpoints, observed file states, current results and descriptions of the current and permitted output statuses.
Preserve the prompt without substitution.
Depmesh supplies a mandatory JSON Schema through `--output-schema` and validates the [final response](../specs/behavior/processing.md#codex-processors) from `--output-last-message`.
Each decision includes a report string or `null`, which acts like an omitted command report.
An explicit inability to assess any pair rejects the whole batch with `assessment_failed` and leaves prior reports available for retry.

There is no Depmesh `role` setting, custom role loader or mandatory child agent.
The project can give role or delegation instructions in its prompt.
For incremental assessments, start by instructing the agent how to obtain the relevant Git diff.
Generic parameter injection, commands for additional inputs and Git-specific configuration are deferred.

## Architecture and integration boundaries

### Depmesh responsibilities

- `depmesh.checks` owns check and processor definitions, their invariants and the derived answers about finality and processor selection.
  `depmesh.workspace` owns the configuration schema and compiles the validated definitions.
- `depmesh.discovery` remains independent of processing.
  `depmesh.check_records` owns selection, precedence, observation, record transitions and reuse.
  The scheduler uses those operations for processing.
- `depmesh.processing` owns scheduling, work bounds, batch selection, processor execution and outcomes.
  One coordinator obtains the frontier and commits results through `depmesh.check_records`.
  Concurrent processor calls return decisions or failures to that coordinator.
- `depmesh.storage` owns database access.
  Keep the existing record identity, current mapping, queue and result storage.
  Derive processing state from the active definitions and stored records.
  No additional persistent processing queue, workflow instance or transition history is required.
- `depmesh.cli` owns argument handling, `depmesh.runtime` coordinates command operations and `depmesh.protocol` projects results.
  Use the existing typed interfaces, error handling and `llm_tool_cli` contracts.
  The runtime must continue to access records through the owning application operations.

### Cache access

Keep the current locking lifecycle for this iteration.
One coordinating Depmesh invocation owns record access during processing.
It acquires exclusive access on first database use and holds it through output finalization, including the time spent waiting for processors.

The lock covers the selected cache root across projects and contexts.
A concurrent `checks summary` or other record operation against that root can time out.
A processor can use `depmesh dependencies`, which does not access the record database.
Give processors the required record information directly so they have no need to run nested record commands.
Shorter lock scopes and multiple concurrent coordinators are deferred.
The cache lock does not protect the workspace files from edits.

### Migrating the repository's consistency checks

The temporary consumer consists of `bin/inconsistency-check.py`, `consistency.toml`, `workflows/inconsistency-check.donna.md` and the `check:consistency` mise task.
The Python coordinator runs the working-tree CLI on the host.
Depmesh launches Codex for strict assessments. The coordinator still launches Codex for incremental assessments.
`mise run depmesh:cli` uses uv and the host's `python3` so processors can use the local Codex CLI and its sign-in.
Keep this integration working as the project changes.
Retire its duplicated responsibilities when Depmesh can perform them.
Keep repository-specific prompts, Git rules, temporary scripts and Donna exit codes out of generic Depmesh specifications.

Preserve the following use cases when replacing that integration.

- Both `strict_consistency` and `incremental_consistency` check `governs`.
  Strict assessment checks the full pair in context `strict` without relying on Git.
  Incremental assessment checks contradictions introduced by changes to the target since a pinned Git merge base.
  It uses `incremental:<merge-base>` as a separate context.
  The caller keeps the selected base and the evidence used by the agent consistent.
- Both currently scan the full check.
  Incremental selection then restricts the frontier to changed targets.
  Preserve paths through unselected records, even on a fresh cache.
  A restricted scan alone can miss an intermediate pair needed for precedence.
- Preview refreshes the cache and lists ready targets without running agents.
  The current coordinator marks missing endpoints `skipped` with an explanation without spending an agent invocation.
  A file disappearing during assessment requires a refresh.
  Skipping missing files is a project policy.
- A validator reports a candidate and a separate reviewer confirms or rejects it.
  Strict checks use the non-final `suspected` status to resume this handoff. Incremental checks still pass the report in memory.
  The caller can stop at `inconsistent`, inspect the evidence and fix, dismiss or escalate the finding.
- After a repair, rescan and let the changed file versions determine the next records.
  Before dismissing a report, verify the original context, versions, record ID, status, report and current frontier eligibility.
  The report can change without changing the ID.
  A stale dismissal must never resolve a replacement finding.
- Strict checks pass the configured launch window to Depmesh and wait for active batches.
  Incremental checks still apply the window to complete validation and review jobs in the coordinator.

## Incremental implementation and project specifications

The following chunks group related decisions.
The implemented chunks through 5 provide definitions, read-only frontier selection and bounded concurrent scheduling with constant, command and Codex processors.
The remaining boundaries are proposals for discussion as implementation progresses.
Each chunk includes the applicable `./specs/` changes and verification of its externally observable behavior.

### 1. Check definitions and automatic transitions

Replace status arrays with check-level definitions, require explicit final statuses and support the optional processor graph.
Validate and compile both adapter declarations without starting a processor.
Support looking up the processor for a status and distinguishing stored results from final assessments.
Preserve existing record commands and their ordering.
Keep scheduling, adapter execution and `checks process` outside this chunk.

- Update `specs/dictionary.md`, `specs/behavior/config.md` and `specs/behavior/check_records.md` for terminology, declarations and lifecycle semantics.
- Update `specs/architecture/modules_and_roles.md` for ownership and `specs/behavior/cli.md` for affected examples, initialization and diagnostics.
  Align `specs/behavior/skill_fixtures.md` and the packaged configuration, initialization and migration guidance.
- Migrate the project's own `depmesh.toml`, starter configuration and affected test examples, including configurations embedded in the temporary checker.
  Keep the two existing checks usable by the old coordinator before enabling automatic processing.
- Verify valid automated and manual checks, declaration order, unknown references, overlapping inputs, final inputs, malformed adapter settings, self-transitions and longer cycles.
  Verify that a stored non-final result survives a scan and can still be manually requeued.

The active configuration migration is [`migration-2-to-3.md`](../depmesh/skills/fixtures/migration-2-to-3.md).
Keep this work in version 3.
Version 2 had no check definitions.
Preserve its existing identifier migration instructions and explain that projects can add checks using the new version 3 syntax.
Distinguish these instructions from updating the in-progress version 3 examples in this branch.
For those examples, retain the previous status order, give each status a description and explicitly declare the intended final statuses.
The current repository checks can mark `inconsistent`, `consistent` and `skipped` final while continuing to use the external coordinator.
They can later add `suspected` and any other non-final status when adopting processors.

### 2. Read-only processing frontier

`depmesh.check_records.processing_frontier` selects current records by check, relation and optional mode or direct file selection.
Use the active definitions and the caller's stopping statuses to decide which records are unresolved before applying shared precedence and default processing order.
Return the full ordered frontier as pairs of `RecordDetails` and `FrontierAction`.
The action is `stop` for an exact stop match, otherwise `process` when a processor accepts the status and `manual` for the other unfinished records.
Leave dispatch decisions, file refresh and persistence to subsequent chunks.

- Specify the operation in `specs/behavior/processing.md`, share the precedence rules in `specs/behavior/check_records.md` and update `specs/architecture/modules_and_roles.md`.
- Verify manual blockers, independent work, exact stop matches, retained results, paths through unselected records and unchanged query behavior.

### 3. Bounded scheduling with constant processors

`checks process` runs the [constant processor](#constant) as its first executable kind.
It uses the read-only frontier to select batches and recomputes it after each commit.
The [command contract](../specs/behavior/cli.md#process-check-records) defines the four successful outcomes and how to identify records needing attention.

- Extend `specs/behavior/processing.md` and update the configuration, CLI, record, architecture and skill fixture specifications alongside the implementation.
- Verify a two-stage constant check with `--at-most 2 --max-dispatches 3`.
  If both records run together in the first batch, only one can advance to the second processor in this invocation.
  Verify saved stopping statuses, blocked dependencies and resumption.
  Check all three CLI protocols and confirm that scans and ordinary queries never run processors.

### 4a. Sequential command processors

Run the [command adapter](#command) through the same scheduler with an optional timeout per batch.
Validate the entire response, verify live files on receipt and apply eligible decisions together.

- Update the processing, configuration, CLI, record, storage, module and skill fixture specifications.
- Verify that three final results and two candidates in one batch allow a stop and resumption of only the candidates.
  Verify malformed responses, timeout, nonzero exit, stale records, report handling and preservation of earlier batches.

### 4b. Concurrent execution

`--jobs N` limits active batches across the selection.
After one or more batches finish, commit eligible decisions and recompute the full frontier before filling free slots.
Keep active records in the precedence graph and exclude them from new batches.
Newly unblocked records can start immediately unless a work bound such as `--frontier` excludes them.

On a stopping status or a failure, stop dispatching, wait for active batches and preserve their valid results.
Report stopping IDs in the final frontier order or, if any operation failed, report all batch failures in dispatch order.
The [CLI repeatability contract](../specs/behavior/cli.md#general-behavior) allows the work done before a stop to depend on completion timing.

- Update the processing, CLI, architecture and skill fixture specifications.
- Verify the [worked budget example](#work-bounds-and-control), newly eligible work while another batch runs, stopping and failure handling, and output order.

### 5. Codex assessments and independent review

Run the [Codex adapter](#codex) with the same scheduling, verification and result semantics as command processors.
Verify prompt inputs, mandatory schema constraints, per-record response validation, session isolation and handoff from `validate` to `review` using a simulated executable.
Keep role selection and diff collection in project instructions.

Update the processing, configuration, CLI, record, architecture and skill fixture specifications for the supported adapter behavior.
Keep processor names, review criteria and project policy configurable.

### 6. Repository adoption

Strict checks now use the `validate` and `review` processors in `depmesh.toml` with `--frontier`, `--stop-on inconsistent`, `--jobs` and `--launch-window`.
The coordinator owns scanning, preview, missing-file skips, refreshed findings, dismissal and Donna exit codes.
Move incremental consistency checks to the same command once the comparison base handoff is settled.
Remove the remaining duplicated scheduling and agent execution from the coordinator then.
Verify preview, missing inputs, resumed reviews, stale findings, dismissal and rescanning after a fix.

Update the affected project specifications and packaged guidance for any additional generic Depmesh behavior discovered in this chunk.
Keep the repository integration details in its own instructions and workflow.
Review the existing `governs` rules when adding specifications or modules so dependency discovery covers the new artifacts.

## Remaining choices by chunk

These questions are open.
They do not reopen the approved command name, explicit final statuses, acyclic transitions or work bounds.

- **Repository adoption.** Decide how the agent learns the exact pinned comparison base.
  Avoid adding a general input-command framework in the initial implementation.

## Project references

These are the durable contracts to consult as work progresses.
All paths are relative to the repository root.

- [Configuration and identity](../specs/behavior/config.md) and [record lifecycle and precedence](../specs/behavior/check_records.md).
- [Processing frontier](../specs/behavior/processing.md).
- [Command contracts](../specs/behavior/cli.md) and [packaged skill documentation](../specs/behavior/skill_fixtures.md).
- [Module responsibilities](../specs/architecture/modules_and_roles.md), [storage lifecycle](../specs/architecture/storage.md) and [terminology](../specs/dictionary.md).

The session file is local to `.session/`.
Preserve it before clearing that directory if it is still needed for a later session.
