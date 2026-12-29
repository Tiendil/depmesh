# Check processing

## Goal of the document

This document describes how Depmesh selects and advances check records through configured processors.

## Scope

This specification covers the read-only processing frontier, the processor module interface and the behavior of a processing invocation as observed by its caller.
Command syntax and output formatting are out of scope.

## Processing frontier

The caller MAY select checks by name and relation and override each check's default files or pair selection policy independently.
Depmesh MUST apply the [record selection](./check_records.md#record-selection) rules to visible current records in the selected [check context](./check_records.md#check-contexts).
Depmesh MUST report `status_not_allowed` if a selected record has a status absent from its check's [status table](./config.md#status-definitions).
A selected record counts as unresolved exactly when a [processor](./config.md#processor-definitions) accepts its status.
Depmesh MUST return the [frontier](./check_records.md#frontier) of these records, once each, in the default [processing order](./check_records.md#processing-order).
Each record MUST include its accepting processor, check name, record ID and stored status.
It MUST include both canonical paths with their file states at scan time and any stored report.

Selection MUST leave records, reports and queue order unchanged.
It MUST NOT scan pairs, read file digests or run processors.
If selection or a storage read fails, Depmesh MUST propagate the failure without returning partial results.

## Action requests

An `action_request` processor MUST present its [rendered instructions](./config.md#processor-definitions) and allowed output statuses in declaration order to the caller.
It MUST NOT start a batch, consume a dispatch or change the record.
Each current record MUST have at most one outstanding request.
Depmesh MUST issue a request only for the decision it presents after scheduling stops.
Each new request MUST receive its own database-wide ID in the checked `AR` format used by Donna.
Depmesh MUST NOT reuse a retired ID.

Presenting the same instructions and ordered choices for the same record with equivalent processing options MUST reuse the outstanding request and its ID.
Otherwise the new request MUST replace the outstanding one, making the previous ID unavailable.
Depmesh MUST compare the following inputs.

- The selected configuration file.
- Check and relation filters, ignoring duplicates and order.
- File and pair policy overrides, retaining named filesets by name and explicit paths as a set of normalized identities, including paths read from standard input.
- The scan flag, concurrency and [work bounds](#work-bounds) with defaults applied.

The output protocol MUST NOT affect request identity.
Repeating a processing command MUST still run the requested scan and scheduling rules.
An unchanged scan MUST preserve outstanding requests.
Making the record obsolete, deleting it or changing its status or report MUST retire its request.

[Completing a request](./cli.md#complete-an-action-request) MUST use the outstanding ID to select the record and its context within the selected project cache.
The configuration path MUST match the issuing path.
The record MUST be visible and current and its status MUST still select an action request processor with the same rendered instructions and ordered choices.
Otherwise, completion MUST fail with `action_request_unavailable`.
The requested status MUST belong to that processor's `output` or completion MUST fail with `action_request_status_not_allowed`.
Completion MUST atomically apply the [result update rules](./check_records.md#recording-results) to that record and retire the request, even for an unchanged result.
A rejected decision MUST leave the request and records unchanged.

By default, after committing the decision Depmesh MUST start a fresh processing invocation in the same context with the saved options.
It MUST resolve the selection again, repeat the scan only if requested and start with fresh work bounds.
Failure during continuation MUST preserve the completed decision and any subsequent committed work.
When the caller disables continuation, completion MUST stop after the decision without evaluating filesets, scanning or scheduling.

**Example:** Repeating a request with two jobs preserves its ID.
Processing the same record with four jobs replaces that ID.
Completing the replacement starts a new invocation with four jobs.

## Scheduling

A processing invocation MUST use the same resolved selection throughout.
By default it MUST use current records from earlier scans.
If requested, it MUST complete one [scan](./check_records.md#scan-scope) in the same context before computing the first frontier.
A scan failure MUST prevent dispatch.
After the scan, scheduling MUST leave the stored file versions unchanged.
The caller MAY set a positive integer limit on the number of active batches across all selected checks.
The default MUST be one batch at a time.
A batch is active from dispatch until Depmesh has handled its decisions or failure.
Active records MUST participate in precedence calculations and MUST NOT be dispatched again while active.

Depmesh MUST compute the full processing frontier before the first dispatch.
As batches finish, it MUST handle their results and recompute the frontier before dispatching more work.
It MAY handle several finished batches together before recomputing.
When handling several finished batches together, it MUST commit them in dispatch order to break ties in subsequent processing order.
It MUST fill available slots from the current frontier without waiting for unrelated batches to finish.
If no further batch can start while work is active, it MUST wait for a completion.

When an action request appears anywhere on the frontier or an operation fails, Depmesh MUST stop dispatching immediately, even when work bounds exclude the record.
It MUST let all active batches finish and apply the [normal result and failure rules](#execution-and-resumption) to each one.
If any operation failed, the invocation MUST report the failures.
Otherwise, Depmesh MUST return only the first action request in processing order on the frontier after the last commit.
Other requests remain available for the next invocation.

**Example:** A full scan records the chain `(a, b)`, `(b, c)`, `(c, d)` and an independent pair `(x, y)`.
For processing, a [fileset](./config.md#filesets) contains only changed targets `b`, `d` and `y`.
With two slots, `(a, b)` and `(x, y)` start in separate batches.
The unselected pair `(b, c)` still carries precedence from `(a, b)` to `(c, d)`.
If `(a, b)` receives a status with no processor while the launch window is open, `(c, d)` can start while `(x, y)` is still active.
Restricting dispatch to the initial frontier leaves `(c, d)` for another invocation.

In the absence of requests or failures, processing MUST continue until no batches are active and no further batch can start under the work bounds.
Each successful invocation MUST return the counts of distinct record IDs processed, dispatches and batches.
It MUST report the size of the full processing frontier after the last commit, including records excluded from dispatch by the bounds.
It MUST also return a [summary](./check_records.md#record-summaries) of all current records matching the resolved selection, including records that did not reach the frontier.

**Example:** Two concurrent reviews confirm inconsistencies.
Depmesh saves both reports, returns one action request and counts both records in the frontier.
After the caller completes the first request, processing can present the next one.

### Work bounds

The caller MUST specify one or more bounds or explicitly allow unbounded work.
The bounds MUST apply together and only to this invocation.
Depmesh MUST count each batch against the bounds at dispatch, including all records still active.
The concurrency limit MUST NOT count as a work bound.

- A positive record limit MUST cap the number of distinct IDs dispatched.
  Reaching it MUST leave previously dispatched IDs eligible for later transitions.
- A positive dispatch limit MUST cap the total number of dispatches.
  Each record in each batch MUST count once, including subsequent transitions of the same record.
- A restriction to the initial frontier MUST allow dispatch only for IDs on the first processing frontier.
  The restriction MUST allow IDs on that frontier to advance through several processors.
- A positive launch window MUST start with the first batch dispatch and measure elapsed time independently of wall clock adjustments.
  At or after expiry, Depmesh MUST NOT dispatch another batch, even for a record that has already advanced.
  Depmesh MUST let active batches finish and apply the usual result and failure rules.
  Without a launch window, elapsed time MUST NOT limit dispatch.

**Warning:** An automatic cycle can run indefinitely with unbounded work, a record limit or an initial frontier restriction.
A dispatch limit or launch window bounds new dispatches even when processors keep returning the same status.

**Example:** A validator starts during a five-minute launch window and returns a suspected inconsistency after the window closes.
Depmesh saves the candidate report.
A nonempty frontier without an action request tells the caller to resume automatic work.
If the validator instead reaches an action request, Depmesh presents it immediately.

### Batch selection

For each batch, Depmesh MUST choose the first inactive record with an automatic processor allowed by the bounds, in frontier order.
It MUST fill the batch in that order with other inactive records from the same frontier, check and processor that fit the remaining bounds.
Records with different input statuses MAY share a batch if that processor accepts them.
Depmesh MUST skip ineligible records without excluding eligible records later in the order.
It MUST respect the configured [batch size and grouping](./config.md#processor-definitions).

- `pair` includes only the first record.
- `source` or `target` requires the same canonical source or target, respectively, as the first record.
- `frontier` imposes no additional grouping restriction.

### Execution and resumption

A `constant` processor MUST assign its sole output status to each record without assessing files, starting a program or supplying a report.
Every automatic processor MUST supply one independent decision per record to succeed.
For each finished batch, Depmesh MUST commit all eligible decisions together using the [result update rules](./check_records.md#recording-results).
Each batch MUST commit independently of other batches, even when an earlier batch is still running.
A later invocation MUST resume from the stored statuses and reports under the active check definitions.

Processor failures MUST identify the check, processor name and first record ID of the batch.
Except for [stale records](#verifying-processor-decisions), a failed batch MUST leave all its records unchanged.
Depmesh MUST preserve successful commits and propagate all failures to the caller, even if an action request is ready.
It MUST report batch failures in dispatch order and record failures within each batch in batch order.

### Python processor modules

Each module selected by a [processor kind](./config.md#processor-definitions) MUST expose a `Config` subclass of `depmesh.checks.entities.ProcessorConfig` and a synchronous callable `run(name, processor, batch)`.
The model MUST preserve the common processor fields and constraints and reject unknown settings.
Modules MUST leave assessments to `run` and keep initialization and validation free of side effects.

Only processing, including [continuation after a decision](#action-requests), MAY call `run`.
Depmesh MUST pass three positional arguments in order.

- The processor name local to the check.
- The validated `Config` instance for that declaration.
- A nonempty sequence of `depmesh.checks.entities.RecordDetails` in dispatch order.

The same processor MAY receive concurrent calls for different batches.
Processors MUST leave project files, check records and CLI streams unchanged.
They MUST return a `Result` from `llm_tool_cli.core.result`.

- Success MUST supply a sequence of `depmesh.processing.entities.ProcessorDecision` values in any order.
  Each decision MUST specify a dispatched `record_id`, a status from this processor's `output` and a text report or `None`.
  `None` omits the report and is required when returning to `pending`.
- Failure MUST supply a nonempty list of `depmesh.processing.errors.ProcessorError` instances identifying this batch.
  Depmesh MUST propagate these errors without applying any decisions.

Depmesh MUST reject malformed results, missing, repeated or unexpected IDs and disallowed statuses with `invalid_processor_response` before applying any decisions.
If a third-party module raises an exception during its batch operation, Depmesh MUST report `processor_execution_failed` with the reason.

### External processors

The [check context](./check_records.md#check-contexts) selects the records available for processing.
Depmesh MUST NOT interpret the context name as assessment instructions or add it to external processor inputs.

**Example:** A project stores records in the `incremental` context and uses a fileset to select targets that differ from `main`.
Changing the context selects a different set of records without changing the fileset or the assessment criteria.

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
Depmesh MUST send one object per record in batch order to standard input, terminate each line with LF and then close the stream.
Each object MUST contain exactly these fields.

- `record_id` — the integer record ID.
- `check` and `relation` — the check name and the canonical relation ID, even when the check uses the reverse ID.
- `source` and `target` — normalized project paths in canonical order.
- `source_state` and `target_state` — `present` or `missing` as observed by the scan.
- `status` and `report` — the stored status and the exact report text, with `null` for an absent report.

On exit code zero, Depmesh MUST read decisions only from standard output.
It MUST accept LF or CRLF and an optional final line ending.
Each line MUST contain one JSON object with exactly the following required fields and optional report.

- `record_id` MUST be the integer ID of a dispatched record.
- `status` MUST exactly match a status in the processor's `output`.
- `report` MAY supply a string, including an empty one, for a status other than `pending`.
  The processor MUST omit `report` to preserve an existing report or to return a record to `pending`.

Blank lines MUST fail response validation.
The diagnostic MUST identify the line when applicable, counting from one.

### Codex processors

For `codex_cli`, Depmesh MUST start a fresh `codex exec` session for each batch with `--ephemeral`.
It MUST pass any configured `model` and `reasoning_effort` through `--model` and `--effort` respectively.
Codex controls the session's permissions.
Depmesh MUST send a UTF-8 prompt on standard input with the configured text unchanged and instructions to assess each pair independently without editing files.
It MUST include the following batch data as JSON.

- The check name, canonical relation ID and their respective descriptions, using `null` for absent descriptions.
- The names and descriptions of the statuses present in the batch and, separately, those in the processor's `output`.
- Each record in dispatch order with its ID, check name, canonical paths, observed file states, current status and exact report or `null`.

Depmesh MUST supply a JSON Schema for the batch through `--output-schema`.
The schema MUST require a single object with a `decisions` array and an `error` string or `null`.
Each decision MUST require an integer `record_id` from this batch, a `status` from the declared outputs and a `report` that is a string or `null`.
The schema MUST reject additional fields at both levels.
Depmesh MUST use separate temporary schema and final message files per batch and clean them up after execution.
It MUST read only the final message specified by `--output-last-message` after a successful exit.
It MUST NOT retry without a schema or interpret standard output as a decision.

Depmesh MUST validate the final UTF-8 JSON message independently of Codex.
It MUST accept exactly the following two forms.

- A completed assessment has `error` set to `null` and one decision per record.
  A `null` report preserves the previous report when assigning a result.
  A string replaces the report, including an empty string.
  Returning to `pending` requires `null` and clears the previous result and report.
- If Codex cannot assess even one record, it MUST return no decisions and give a nonblank reason in `error`.
  Depmesh MUST reject the entire batch with `assessment_failed` and that reason.

A missing final message or any other response MUST fail with `invalid_processor_response`.
Other failures accessing temporary files MUST produce `processor_io_failed` with the reason.

When a processor reviews another processor's result, Depmesh MUST pass the stored report even if a later invocation starts the review.

**Example:** A check description asks processors to compare the working tree directly with the local `main` branch.
Only contradictions introduced by changes to the target count.
The validator's prompt asks for possible contradictions within that scope.
The reviewer's prompt asks for independent verification of the saved claims.
Both sessions receive the same comparison rule in `check_description`.

### Verifying processor decisions

After accepting a response and before saving any decisions, Depmesh MUST obtain [file digests](./config.md#file-digests) for both endpoints of every dispatched record, once per distinct path in the batch.
Depmesh MUST compare each observation with the corresponding value in the stored [record identity](./config.md#check-record-identity).
Depmesh MUST skip these file checks only for the built-in `constant` processor, whether selected by short name or absolute module name.
Depmesh MUST NOT send digests to processors or accept digests in a response.
This comparison cannot detect a file edited and restored to its scanned contents before verification.

A record is stale for this batch if either endpoint has become ineligible or differs from its stored value, including a change to or from a missing file.
Depmesh MUST leave each stale record unchanged and save decisions for the remaining records together.
It MUST then stop with one `stale_record` error per stale record in dispatch order, identifying its ID and recommending a new scan.
Verification MUST NOT invalidate records, queue replacements or affect records outside this batch.
If a digest read or comparison fails, Depmesh MUST propagate that failure without applying any decisions.

**Example:** A workflow can rescan and retry when every error is `stale_record`.
If another batch also failed because its processor timed out, the workflow reports the failure for investigation.
