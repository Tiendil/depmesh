# Task processing

## Goal of the document

This document describes how Depmesh selects and advances tasks through configured processors.

## Scope

This specification covers the read-only processing frontier, the processor module interface and the behavior of a processing invocation as observed by its caller.
Command syntax and output formatting are out of scope.

## Processing frontier

Every processing invocation, including [continuation](#action-requests), MUST require at least one policy name.
Processing MUST include only the named policies, once each in [declaration order](./config.md#selecting-policies-by-name).
The caller MAY override their default files.
Processing MUST always use each policy's [endpoint matching mode](./config.md#policy-file-selection).
Depmesh MUST apply the [task selection](./tasks.md#task-selection) rules to visible current tasks.
Depmesh MUST report `status_not_allowed` if a selected task has a status absent from its [policy's status list](./config.md#policy-statuses), even if the project still defines that status.
A selected task counts as unresolved exactly when a [processor](./config.md#processor-definitions) accepts its status.
Depmesh MUST return the [frontier](./tasks.md#frontier) of these tasks, once each, in the default [processing order](./tasks.md#processing-order).
Each task MUST include its accepting processor, policy name, task ID and stored status.
It MUST include both canonical paths with their file states at scan time and any stored report.

Selection MUST leave tasks, reports and queue order unchanged.
It MUST NOT scan pairs, read file digests or run processors.
If selection or a storage read fails, Depmesh MUST propagate the failure without returning partial results.

## Action requests

An `action_request` processor MUST present its [rendered instructions](./config.md#processor-definitions) and allowed output statuses in declaration order to the caller.
If formatting fails during presentation or completion, Depmesh MUST report `action_request_text_failed` with the policy, task ID and reason.
It MUST leave the request and task unchanged on this failure.
It MUST NOT start a batch, consume a dispatch or change the task.
Each current task MUST have at most one outstanding request.
Depmesh MUST issue a request only for the decision it presents after scheduling stops.
Each new request MUST receive its own database-wide ID in the checked `AR` format used by Donna.
Depmesh MUST NOT reuse a retired ID.

Presenting the same instructions and ordered choices for the same task with equivalent processing options MUST reuse the outstanding request and its ID.
Otherwise the new request MUST replace the outstanding one, making the previous ID unavailable.
Depmesh MUST compare the following inputs.

- The selected configuration file.
- Policy names, ignoring duplicates and order.
- The file selection override, retaining a fileset expression by its supplied text and paths read from standard input as a set of normalized identities.
- The scan flag, concurrency and [work bounds](#work-bounds) with defaults applied.

The output protocol MUST NOT affect request identity.
Repeating a processing command MUST still run the requested scan and scheduling rules.
An unchanged scan MUST preserve outstanding requests.
Making the task obsolete, deleting it or changing its status or report MUST retire its request.

[Completing a request](./cli.md#complete-an-action-request) MUST use the outstanding ID to select the task within the selected project cache.
The configuration path MUST match the issuing path.
The task MUST be visible and current and its status MUST still select an action request processor with the same rendered instructions and ordered choices.
Otherwise, completion MUST fail with `action_request_unavailable`.
The requested status MUST belong to that processor's `output` or completion MUST fail with `action_request_status_not_allowed`.
Completion MUST atomically apply the [result update rules](./tasks.md#recording-results) to that task and retire the request, even for an unchanged result.
A rejected decision MUST leave the request and tasks unchanged.

By default, after committing the decision Depmesh MUST start a fresh processing invocation with the saved options.
It MUST resolve the selection again, repeat the scan only if requested and start with fresh work bounds.
It MUST reevaluate any saved expression against the active configuration and reuse explicit paths without reading standard input again.
Failure during continuation MUST preserve the completed decision and any subsequent committed work.
When the caller disables continuation, completion MUST stop after the decision without evaluating filesets, scanning or scheduling.

**Example:** Repeating a request with two jobs preserves its ID.
Processing the same task with four jobs replaces that ID.
Completing the replacement starts a new invocation with four jobs.

## Scheduling

A processing invocation MUST use the same resolved selection throughout.
By default it MUST use current tasks from earlier scans.
If requested, it MUST complete one [scan](./tasks.md#scan-scope) before computing the first frontier.
A scan failure MUST prevent dispatch.
After the scan, scheduling MUST leave the stored file versions unchanged.
The [project's `jobs` setting](./config.md#toml-structure) MUST limit the number of active batches across all selected policies unless the caller supplies a positive integer override.
A batch is active from dispatch until Depmesh has handled its decisions or failure.
Active tasks MUST participate in precedence calculations and MUST NOT be dispatched again while active.

Depmesh MUST compute the full processing frontier before the first dispatch.
As batches finish, it MUST handle their results and recompute the frontier before dispatching more work.
It MAY handle several finished batches together before recomputing.
When handling several finished batches together, it MUST commit them in dispatch order to break ties in subsequent processing order.
It MUST fill available slots from the current frontier without waiting for unrelated batches to finish.
If no further batch can start while work is active, it MUST wait for a completion.

When an action request appears anywhere on the frontier or an operation returns an expected error, Depmesh MUST stop dispatching immediately, even when work bounds exclude the task.
It MUST let all active batches finish and apply the [normal result and failure rules](#execution-and-resumption) to each one.
If any operation failed, the invocation MUST report the failures.
Otherwise, Depmesh MUST return only the first action request in processing order on the frontier after the last commit.
Other requests remain available for the next invocation.

**Example:** A full scan saves the chain `(a, b)`, `(b, c)`, `(c, d)` and an independent pair `(x, y)`.
For processing, a [fileset](./config.md#filesets) contains only changed targets `b`, `d` and `y`.
With two slots, `(a, b)` and `(x, y)` start in separate batches.
The unselected pair `(b, c)` still carries precedence from `(a, b)` to `(c, d)`.
If `(a, b)` receives a status with no processor and the work bounds permit another dispatch, `(c, d)` can start while `(x, y)` is still active.

In the absence of requests or failures, processing MUST continue until no batches are active and no further batch can start under the work bounds.
Each successful invocation MUST return the counts of distinct task IDs processed, dispatches and batches.
It MUST report the size of the full processing frontier after the last commit, including tasks excluded from dispatch by the bounds.
It MUST also return a [summary](./tasks.md#task-summaries) of all current tasks matching the resolved selection, including tasks that did not reach the frontier.

**Example:** Two concurrent reviews confirm inconsistencies.
Depmesh saves both reports, returns one action request and counts both tasks in the frontier.
After the caller completes the first request, processing can present the next one.

### Processing journal

Each processing invocation, including a continuation, MUST report the following events through the [journal](./cli.md#processing-journal).

- At the start of processing, identify the participating policies, effective job count, scan choice and any work bounds.
- After a requested scan commits, report files examined, tasks created and obsolete pending tasks deleted.
- On the first frontier, report counts of selected tasks, unresolved tasks and tasks on the frontier.
- At the first dispatch to each automatic processor within its policy, identify the policy and processor.
- When dispatch stops with active batches, report the reason and the number of batches still active.
  An action request, a work bound or a failure can cause this wait.
- After all active batches finish, report the outcome and work counts.
  A successful stop MUST include the remaining frontier size and unresolved count and distinguish an empty frontier, an action request and a work bound.
  For an action request, Depmesh MUST identify the policy, checked task ID and request ID only after issuing the selected request.

Until a processing failure, Depmesh MUST report routine progress when the number of completed batches reaches or passes a power of two, starting at one.
This includes batches that finish while waiting after a work bound or action request stops dispatch.
It MUST count a batch only after handling its result.
If the initial unresolved count exceeds the job count, Depmesh MUST also report the first time the unresolved count falls to the job count or below.
Each progress report MUST give the completed and active batch counts and the number of unresolved tasks across the selection, including those blocked by precedence.
Depmesh MUST combine thresholds crossed together in one report and use the stop or final event for coincident progress.
It MUST NOT emit periodic messages based on elapsed time or individual task updates.

**Example:** With four jobs, the completed batch count advances from three to six while the unresolved count falls from seven to four.
One message covers both the fourth batch and the change to four remaining tasks.
The next routine threshold is eight completed batches.

After committing an [action request completion](#action-requests), Depmesh MUST journal its request ID and chosen status before any continuation.
This applies even when the caller disables continuation or the decision leaves the task unchanged.
A rejected decision MUST NOT produce a completion event.

A failure of [external journal forwarding](./config.md#journal-forwarding) MUST NOT interrupt dispatch, progress reporting or automatic continuation.

### Work bounds

By default, processing MUST be unbounded within the selection.
Any bounds the caller supplies MUST apply together and only to this invocation.
Depmesh MUST count each batch against the bounds at dispatch, including all tasks still active.
The concurrency limit MUST NOT count as a work bound.

- A positive dispatch limit MUST cap the total number of dispatches.
  Each task in each batch MUST count once, including subsequent transitions of the same task.
- A soft stop MUST use a positive duration measured from the start of processing, after file selection and before any requested scan or frontier calculation.
  Depmesh MUST measure elapsed time independently of wall clock adjustments.
  At or after expiry, Depmesh MUST NOT dispatch any batch, including the first.
  It MUST let the scan and any active batches finish and apply the usual result and failure rules.
  Without a soft stop, elapsed time MUST NOT limit dispatch.

**Warning:** An automatic cycle can run indefinitely without a work bound.
A dispatch limit or soft stop bounds new dispatches even when processors keep returning the same status.

**Example:** With a soft stop after five minutes, a scan takes four minutes and a validator starts immediately afterward.
The validator returns a suspected inconsistency two minutes later.
Depmesh saves the candidate report.
A nonempty frontier without an action request tells the caller to resume automatic work.
If the validator instead reaches an action request, Depmesh presents it immediately.

### Batch selection

For each batch, Depmesh MUST choose the first inactive task with an automatic processor allowed by the bounds, in frontier order.
It MUST fill the batch in that order with other inactive tasks from the same frontier, policy and processor that fit the remaining bounds.
Tasks with different input statuses MAY share a batch if that processor accepts them.
Depmesh MUST skip ineligible tasks without excluding eligible tasks later in the order.
It MUST respect the configured [batch size and grouping](./config.md#processor-definitions).

- `pair` includes only the first task.
- `source` or `target` requires the same canonical source or target, respectively, as the first task.
- `frontier` imposes no additional grouping restriction.

### Execution and resumption

A `constant` processor MUST assign its sole output status to each task without assessing files, starting a program or supplying a report.
Every automatic processor MUST supply one independent decision per task to succeed.
For each finished batch, Depmesh MUST commit all eligible decisions together using the [result update rules](./tasks.md#recording-results).
Each batch MUST commit independently of other batches, even when an earlier batch is still running.
A later invocation MUST resume from the stored statuses and reports under the active policy definitions.

Processor failures MUST identify the policy, processor name and first task ID of the batch.
Except for [stale tasks](#verifying-processor-decisions), a failed batch MUST leave all its tasks unchanged.
Depmesh MUST preserve successful commits and propagate all failures to the caller, even if an action request is ready.
It MUST report batch failures in dispatch order and task failures within each batch in batch order.

### Python processor modules

Each module selected by a [processor kind](./config.md#processor-definitions) MUST expose a `Config` subclass of `depmesh.policies.entities.ProcessorConfig` and a synchronous callable `run(name, processor, batch)`.
The model MUST preserve the common processor fields and constraints and reject unknown settings.
Modules MUST process tasks in `run` and keep initialization and validation free of side effects.

Only processing, including [continuation after a decision](#action-requests), MAY call `run`.
Depmesh MUST pass three positional arguments in order.

- The processor name local to the policy.
- The validated `Config` instance for that declaration.
- A nonempty sequence of `depmesh.policies.entities.TaskDetails` in dispatch order.

The in-process Python interface MUST use integer task IDs in the batch, decisions and processor errors.
The same processor MAY receive concurrent calls for different batches.
Processors MAY edit project files during a batch.
The same [file verification](#verifying-processor-decisions) MUST apply to changes made by processors and by other actors.
Processors MUST leave tasks and CLI streams unchanged.
They MUST return a `Result` from `llm_tool_cli.core.result`.

- Success MUST supply a sequence of `depmesh.processing.entities.ProcessorDecision` values in any order.
  Each decision MUST specify a dispatched `task_id`, a status from this processor's `output` and a text report or `None`.
  `None` omits the report and is required when returning to `pending`.
- Failure MUST supply a nonempty list of `depmesh.processing.errors.ProcessorError` instances identifying this batch.
  Depmesh MUST propagate these errors without applying any decisions.

Depmesh MUST reject malformed results, missing, repeated or unexpected IDs and disallowed statuses with `invalid_processor_response` before applying any decisions.
If a third-party module raises an exception during its batch operation, Depmesh MUST report `processor_execution_failed` with the reason.

### External processors

Both `command` and `codex_cli` MUST exchange task IDs as [checked task ID](./config.md#checked-task-ids) strings.
Each decision MUST return the exact ID supplied for its task.
An invalid ID or a bare number MUST fail the batch with `invalid_processor_response`.

For both `command` and `codex_cli`, Depmesh MUST run the executable directly once per batch in the configuration root.
If the process cannot start, Depmesh MUST report `processor_start_failed` with the reason.
On nonzero exit it MUST discard the response and report `processor_failed` with the exit code and standard error decoded as UTF-8, replacing invalid sequences with `U+FFFD`.
If the [configured timeout](./config.md#processor-definitions) expires, Depmesh MUST terminate the process, discard the response and report `processor_timed_out` with the duration.

Depmesh MUST validate the entire response before applying any decisions.
Decisions MAY arrive in any order.
Depmesh MUST reject missing, repeated or unexpected IDs, duplicate or unknown fields, invalid UTF-8 and malformed decisions with `invalid_processor_response`.
The diagnostic MUST explain the failure.

### Command processors

Depmesh MUST pass the configured arguments unchanged without invoking a shell.
It MUST exchange UTF-8 JSON Lines with the command independently of the caller's CLI protocol.
Depmesh MUST send one object per task in batch order to standard input, terminate each line with LF and then close the stream.
For every [batch grouping](#batch-selection), each object MUST contain exactly these fields.

- `task_id` — the checked task ID.
- `source` and `target` — filesystem paths relative to the configuration root in canonical rule order, even when the policy uses the reverse ID.
  Depmesh MUST remove only the leading `@/` anchor from each normalized project path.
- `status` and `report` — the stored status and the exact report text, with `null` for an absent report.

On exit code zero, Depmesh MUST read decisions only from standard output.
It MUST accept LF or CRLF and an optional final line ending.
Each line MUST contain one JSON object with exactly the following required fields and optional report.

- `task_id` MUST be the checked ID of a dispatched task.
- `status` MUST exactly match a status in the processor's `output`.
- `report` MAY supply a string, including an empty one, for a status other than `pending`.
  The processor MUST omit `report` to preserve an existing report or to return a task to `pending`.

Blank lines MUST fail response validation.
The diagnostic MUST identify the line when applicable, counting from one.

### Codex processors

For `codex_cli`, Depmesh MUST start a fresh `codex exec` session for each batch with `--ephemeral`.
It MUST pass any configured `model` and `reasoning_effort` through `--model` and `--effort` respectively.
Codex controls the session's permissions.
Depmesh MUST render the [processor prompt template](./config.md#processor-prompt-template) for the batch and send the resulting UTF-8 text on standard input.
If formatting fails, Depmesh MUST report `processor_prompt_failed` with the reason and MUST NOT start Codex for that batch.
When the project omits the template, Depmesh MUST use a built-in template with one sentence per line.
The default MUST introduce the batch, request independent decisions and instruct Codex to treat prior reports as evidence only.
It MUST include the processor's unchanged prompt, explain how to return decisions or an assessment failure and how to replace or preserve a report, then supply the batch data.
It MUST leave restrictions on file edits to the project.

The batch JSON object MUST contain the following fields.

- `policy` and `policy_description` — the policy name and its description or `null`.
- `relation` and `relation_description` — the canonical relation ID and its description or `null`.
- `current_statuses` and `output_statuses` — separate mappings of status names to [project-wide descriptions](./config.md#status-definitions) for statuses present in the batch and those in the processor's `output`, respectively.
- `tasks` — an array of the same [five-field input objects](#command-processors) as for `command`, in dispatch order.

Depmesh MUST supply a JSON Schema for the batch through `--output-schema`.
The schema MUST require a single object with a `decisions` array and an `error` string or `null`.
Each decision MUST require a string `task_id` from the checked IDs in this batch, a `status` from the declared outputs and a `report` that is a string or `null`.
The schema MUST reject additional fields at both levels.
Depmesh MUST use separate temporary schema and final message files per batch and clean them up after execution.
It MUST read only the final message specified by `--output-last-message` after a successful exit.
It MUST NOT retry without a schema or interpret standard output as a decision.

Depmesh MUST validate the final UTF-8 JSON message independently of Codex.
It MUST accept exactly the following two forms.

- A completed assessment has `error` set to `null` and one decision per task.
  A `null` report preserves the previous report when assigning a result.
  A string replaces the report, including an empty string.
  Returning to `pending` requires `null` and clears the previous result and report.
- If Codex cannot assess even one task, it MUST return no decisions and give a nonblank reason in `error`.
  Depmesh MUST reject the entire batch with `assessment_failed` and that reason.

A missing final message or any other response MUST fail with `invalid_processor_response`.
Other failures accessing temporary files MUST produce `processor_io_failed` with the reason.

When a processor reviews another processor's result, Depmesh MUST include the stored report in the `batch` argument even if a later invocation starts the review.
The [template](./config.md#processor-prompt-template) determines which parts of that argument reach Codex.

**Example:** A policy description asks processors to compare the working tree directly with the local `main` branch.
Only contradictions introduced by changes to the target count.
The validator's prompt asks for possible contradictions within that scope.
The reviewer's prompt asks for independent verification of the saved claims.
With the default template, both sessions receive the same comparison rule in `policy_description`.

### Verifying processor decisions

After accepting a response and before saving any decisions, Depmesh MUST obtain [file digests](./config.md#file-digests) for both endpoints of every dispatched task, once per distinct path in the batch.
Depmesh MUST compare each observation with the corresponding value in the stored [task identity](./config.md#task-identity).
Depmesh MUST skip these file comparisons only for the built-in `constant` processor, whether selected by short name or absolute module name.
Depmesh MUST NOT send digests to processors or accept digests in a response.
This comparison cannot detect a file edited and restored to its scanned contents before verification.

A task is stale for this batch if either endpoint has become ineligible or differs from its stored value, including a change to or from a missing file.
Depmesh MUST leave each stale task unchanged and save decisions for the remaining tasks together.
It MUST then stop with one `stale_task` error per stale task in dispatch order, identifying its ID and recommending a new scan.
Verification MUST NOT invalidate tasks, queue replacements or affect tasks outside this batch.
If a digest read or comparison fails, Depmesh MUST propagate that failure without applying any decisions.

**Example:** A workflow can rescan and retry when every error is `stale_task`.
If another batch also failed because its processor timed out, the workflow reports the failure for investigation.
