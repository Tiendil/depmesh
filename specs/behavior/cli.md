# CLI Interface

## Goal of the document

This document describes Depmesh's command-line interface.

## Scope

This specification covers observable behavior through Depmesh's command-line interface.

## General behavior

Depmesh exposes configured artifact dependencies through one CLI.
The root MUST be a command group.
Queries MUST run through a subcommand.
Global options MUST precede the subcommand in `depmesh [GLOBAL_OPTIONS] COMMAND [COMMAND_OPTIONS]`.

Artifacts use normalized project-file paths.
The artifact argument syntax MUST leave room for other identifier types.

All cells MUST use stdout in every protocol, with environment-error delivery following the Command error handling contract in `specs/behavior/cli.md` in `llm-tool-cli`.
Automation cell and error output MUST contain only JSON Lines.
Help MUST use plain text.
Framework parsing MAY use ordinary non-JSON stderr diagnostics even under automation.

For a fixed configuration, filesystem state and initial cache contents, the same arguments, working directory, and invocation environment MUST produce the same payloads and order.
The invocation environment includes the results of any fileset commands and Git queries.
For [result age](./tasks.md#result-age) filters and [retention](./tasks.md#retention-of-obsolete-pending-tasks), the invocation environment includes the reference time.
For processing, including continuation after an action request, the invocation environment includes processor and journal command responses and the timing of batch dispatches and completions.
Journal timestamps MAY vary per invocation.
Completion order can change which batches start before a stop or a work limit.
Cell IDs MUST follow `specs/behavior/protocol.md` in `llm-tool-cli` and MAY vary per invocation.
Configuration-dependent commands MUST select and validate the configuration before performing their requested work.
Skill, init, version and cache cleanup MUST NOT read existing configuration contents.

## Commands

The CLI MUST support the following forms, with optional global options before commands.
Each command MUST have a single accepted name.

- `dependencies [OPTIONS] ARTIFACT...` — Query one or more artifacts.
- `relations` — List each canonical relation ID alongside its reverse ID.
- `policies [POLICY...]` — Describe configured policies and their processors.
- `filesets list` — List fileset names and their property definitions.
- `filesets members EXPR` — List selected paths, file states and any properties of a named fileset.
- `filesets inspect ARTIFACT...` — Show fileset memberships and resolved properties.
- `tasks scan (POLICY... | --all)` — Create or reuse tasks for the selected policies.
- `tasks process [OPTIONS] POLICY...` — Advance current tasks for the named policies through configured processors.
- `tasks summary [OPTIONS] [POLICY...]` — Count current tasks across scans by policy and status.
- `tasks query [OPTIONS] [POLICY...]` — Read current or obsolete tasks of configured policies across scans.
- `tasks mark STATUS [POLICY...] [OPTIONS]` — Save a result or return selected tasks to the queue.
- `tasks delete [OPTIONS] [POLICY...]` — Remove selected tasks of configured policies.
- `tasks delete-unconfigured` — Remove all tasks of policies absent from the configuration.
- `complete-action-request ID STATUS [--report TEXT] [--no-continue]` — Apply an allowed status and continue processing by default.
- `cache clean [--global | --all]` — Clear the current project's cache by default.
- `skill [DOCUMENT]` — Read built-in documentation.
- `init` — Create a starter configuration.
- `version` — Show the installed version.
- `--help` — Show root help.

## Application identity

Depmesh MUST use the canonical tool name `depmesh` under the Application identity contract in `specs/behavior/cli.md` in `llm-tool-cli`.
LLM cell framing MUST use `DEPMESH`, including error cells produced during argument parsing.
The default configuration filename MUST be `depmesh.toml`.

## Output behavior

Depmesh output MUST follow the Cell formatting and Output delivery contracts in `specs/behavior/protocol.md` in `llm-tool-cli`.
Environment errors MUST follow that specification's Environment-error cells contract.
Output MUST be plain and free of styling and control sequences.
Expected failures when submitting ordinary output MUST be reported as command failures.
Unexpected failures MUST propagate.

Dependency results MUST merge across inputs and deduplicate within each relation.
Relations and their dependency identities MUST each sort alphabetically.
Callers that need to attribute results to an input SHOULD query each input separately.

Ordinary output MUST appear only after successful command completion.
Fatal failures MUST suppress pending ordinary results.
Collected non-fatal problems SHOULD use warning cells.
Dependency, fileset and task cells MUST be delivered only as ordinary output.

### Processing journal

`tasks process` and `complete-action-request` MUST emit [processing journal events](./processing.md#processing-journal).
Other commands MUST NOT emit these events.
Depmesh MUST deliver each event immediately with actor `depmesh` under the Output delivery contract in `specs/behavior/protocol.md` in `llm-tool-cli`, including any [configured forwarding](./config.md#journal-forwarding).
Messages MUST be concise and omit prompts, reports and action instructions.
Earlier events MUST remain visible if the command fails.

On the first external forwarding failure, Depmesh MUST stop forwarding for the rest of the command, including any continuation.
It MUST still print the affected event and subsequent events to stdout.
It MUST report one warning after the results or errors without changing the exit status.

Human and LLM protocols MUST show one timestamped line per event outside ordinary cells.
Automation MUST emit one `journal` record per event under the Automation cells contract in `specs/behavior/protocol.md` in `llm-tool-cli`.
Callers MUST use ordinary results for action instructions and final task counts.

### File state

The `state` field MUST have the value `present` for an existing regular file or `missing` for an absent file.
Dependencies and inspected memberships MUST follow the configuration contract for [file existence](./config.md#file-existence).

## Output protocols

Depmesh MUST support the `human`, `llm`, and `automation` protocols defined in `specs/behavior/protocol.md` in `llm-tool-cli`.
Human text SHOULD be compact and easy to scan.
LLM text SHOULD be explicit, stable, and self-contained.

### Output cells

Equivalent data MUST produce equivalent payloads independent of cell IDs.

Human and LLM output MUST emit one Markdown cell of kind and type `dependencies` per relation with matches.
Each cell MUST identify the queried direction in `relation` metadata.
The description for that direction, when present, MUST appear before the dependency list.
An absent description MUST produce neither a placeholder nor a blank description paragraph.
Each line for a missing dependency MUST end with ` (missing)`.

Automation output MUST contain one `dependency` cell per merged relation and normalized dependency identity.
Each record MUST have `type = dependency`, `relation`, `dependency`, `state`, `id`, and null `content`.

Warnings MUST use metadata-only cells with kind and type `warning` and `message` metadata.
They MUST follow ordinary results or fatal diagnostics in insertion order.
Empty dependency results without warnings and empty relation lists MUST emit no cells.

Output records MUST use `id` for the generated cell ID and `content` for cell text.
Automation metadata-only records MUST use null `content`.
Example IDs are placeholders.

### Human output

Human output SHOULD use concise labels and canonical root-anchored paths for project inputs and dependencies.
It MUST follow the Human cells contract in `specs/behavior/protocol.md` in `llm-tool-cli`.

### LLM output

Agents invoking Depmesh as a tool MUST use `llm`.
LLM output MUST be plain Markdown-compatible text.
It SHOULD be concise and favor stable identifiers and explicit paths.

### Automation output

Automation MUST follow the JSON Lines contract in `specs/behavior/protocol.md` in `llm-tool-cli`, with stable fields and deterministic record order.
Records MUST have `type` identifying their role.
Utility-command and error records MUST follow the shared protocol contract.
Future fields MAY be added.
Consumers MUST ignore unknown fields.

## Global options

Each command's output MUST honor its effective protocol and selected project.
The command MUST start with fresh output state.

### Help and completion

Help aliases and completion MUST follow the Application setup contract in `specs/behavior/cli.md` in `llm-tool-cli`.

### `-p`, `--protocol PROTOCOL`

Parsing, defaults, and invalid-value diagnostics MUST follow the Protocol option and Protocol selection contracts in `specs/behavior/cli.md` in `llm-tool-cli`.
Cells and journals MUST honor the selected protocol.

### `--config PATH`

Parsing MUST defer filesystem validation under the Configuration option contract in `specs/behavior/cli.md` in `llm-tool-cli`.
Configuration-dependent commands MUST use the option when selecting the configuration file under [Configuration file discovery](./config.md#configuration-file-discovery).

### `--cache-dir DIRECTORY`

Invocation cache location selection MUST follow the Cache directory option contract in `specs/behavior/cli.md` in `llm-tool-cli`.
Depmesh MUST NOT create cache storage merely by selecting its location.

## Dependencies Command

`dependencies` MUST query one or more artifacts and accept `-r` or `--relation RELATION_ID`.
Both directions MUST use the same [relation rules](./config.md#rules).

### Argument `ARTIFACT...`

The command MUST receive one or more artifact identifiers.
Project-file inputs MUST follow the Mixed path normalization contract in `specs/behavior/paths.md` in `llm-tool-cli`.
Relative inputs use the invocation directory.
Root-anchored inputs use the configuration root.
Normalization MUST precede matching and output.
The command MUST evaluate eligible input paths even when the file is absent.
Dependency results MUST use canonical root-anchored identities.
When a diagnostic identifies the supplied argument, it MUST preserve the argument's spelling under the shared path diagnostic contract.

### Option `-r`, `--relation RELATION_ID`

Each filter MUST name the canonical or reverse ID of a configured relation.
The option MAY repeat.
Output MUST include matches for every selected direction.
Omitting the filter MUST query both directions of every relation.
If any ID is unknown, the command MUST fail as an argument error before querying dependencies.
It MUST report each distinct unknown ID once in order of first occurrence and direct the caller to `depmesh relations`.

For example, `depmesh dependencies -r governed_by -r tested_by @/src/main.py` selects both named directions.

### Examples

If two inputs both relate to `@/specs/behavior/app.md` through `governed_by`, querying them together emits that dependency once.
Querying `governs` from the specification discovers the two inputs using the same rules.

The following human output shows a missing specification discovered through an exact-path selection.

```text
relation: governed_by

Specifications that apply to the artifact.

- @/specs/documentation/readme.md (missing)

```

The LLM protocol frames the same result.

```text
--DEPMESH-CELL <id-1> BEGIN--
kind=dependencies
media_type=text/markdown
relation=governed_by
type=dependencies

Specifications that apply to the artifact.

- @/specs/documentation/readme.md (missing)
--DEPMESH-CELL <id-1> END--
```

The automation protocol reports the missing state in its own field.

```jsonl
{"content":null,"dependency":"@/specs/documentation/readme.md","id":"<id-1>","relation":"governed_by","state":"missing","type":"dependency"}
```

## Relations Command

`relations` MUST pair the canonical and reverse IDs of each [declared relation](./config.md#relations), sorted by canonical ID.
The command MUST accept no artifact or query arguments and MUST work regardless of whether filesets have members.
For a nonempty listing, human and LLM output MUST show one `relations` cell with a table headed `Canonical` and `Reverse`.
The cell MUST identify each available description by its direction's ID.
Automation MUST emit one `relation` record per pair with the canonical ID in `relation` and the reverse ID in `reverse_id`.
It MUST include `description` and `reverse_description` for the respective directions, using null for absent descriptions and for `content`.

An automation record for a relation with only a reverse description can look like this.

```jsonl
{"content":null,"description":null,"id":"<id-1>","relation":"tested_by","reverse_description":"Artifacts verified by the test.","reverse_id":"tests","type":"relation"}
```

## Policies Command

`policies` MUST list all [configured policies](./config.md#policy-definitions) or [select policies by name](./config.md#selecting-policies-by-name) when given one or more names as separate arguments.
The command MUST use the validated configuration without opening the task database, evaluating filesets or running processors.
It MUST emit one `policy` cell per selected policy in declaration order and no cells when no policies are configured.

Each cell MUST include the following information.

- `policy` — the policy name.
- `description` — the policy description, when present.
- `relation` — the relation ID as declared, including a reverse ID when the policy uses one.
- `files` — the default fileset or an indication that processing has no file restriction.
- `match` — the effective endpoint matching mode.
- `statuses` — the allowed statuses in declaration order.
- `prerequisites` — the prerequisite policy names in declaration order.
- `processors` — the processors in declaration order, each with only its name, kind and ordered input and output statuses.

Human and LLM output MUST show each processor's transitions together.
Automation MUST use the field names above, with null `content`, null for an absent description or fileset and arrays for the ordered lists.
Each processor object MUST have `name`, `kind`, `input` and `output` fields.

## Filesets Command

For both `members` and `inspect`, human and LLM output MUST show each resolved property as `name=value` and omit the property list when it is empty.

### List filesets

`filesets list` MUST list every declared fileset and its property templates without enumerating members or resolving individual properties.
It MUST emit one `fileset` cell per declaration, sorted by fileset name.
Each cell MUST have `type = fileset`, `fileset` with the declared name, and `properties` with an array of `name=value` strings sorted by property name.
The values in this array MUST preserve the template text.
A fileset with no property declarations MUST use an empty array.

```jsonl
{"content":null,"fileset":"backend_modules","id":"<id-1>","properties":["kind=module_artifacts","module={module}"],"type":"fileset"}
```

### List members

`filesets members EXPR` MUST discover the [members](./config.md#file-existence) of one [selection expression](./expressions.md#expression-forms) using the same rules as `--fileset EXPR`.
It MUST reject malformed expressions and invalid references as argument errors before evaluating any sources.
It MUST evaluate only the definitions needed by the expression.
The `-` shortcut for standard input MUST NOT be accepted.
When the expression is a single fileset reference, including a quoted or parenthesized name, the command MUST resolve that fileset's properties.
Other expressions MUST return only paths and file states, even if they select members of just one fileset.
An empty selection MUST produce no cells.
Each member MUST appear once, sorted by normalized path.

Human and LLM output MUST use one `fileset_members` Markdown cell with `fileset` metadata only for a single fileset reference.
Each line MUST show the path with a ` (missing)` suffix for absent files, then any resolved properties in name order.
Automation MUST emit one `fileset_member` record per path with `fileset`, `artifact`, `state`, a `properties` object, `id` and null `content`.
For an anonymous expression, `fileset` MUST be null and `properties` MUST be empty.

**Example:** `depmesh filesets members 'changes & @/src/**'` lists the paths selected by `--fileset 'changes & @/src/**'` before any task or endpoint filters apply.

### Inspect memberships

`filesets inspect ARTIFACT...` MUST receive one or more artifact identifiers and use the same path normalization as `dependencies`.
It MUST evaluate the filesets for each distinct normalized identity, including missing paths.
It MUST report each membership with its own resolved property map, including empty maps.
Membership evaluation MUST use the fileset definitions independently of relation rules.
This can run every configured [fileset source](./config.md#source-execution).

Each distinct normalized identity with at least one membership MUST produce one cell of kind and type `fileset_memberships`.
Cells MUST be sorted by normalized artifact identity and carry `artifact` and `state` metadata.
Human and LLM cells MUST list one fileset per content line with its resolved properties, sorted by fileset name and then by property name.
Automation records MUST contain a `memberships` object keyed by fileset name and null `content`.
Each entry in `memberships` MUST be that fileset's resolved property map, including `{}` when none of its properties resolve.

```jsonl
{"artifact":"@/src/library/operations.py","content":null,"id":"<id-1>","memberships":{"backend_modules":{"kind":"module_artifacts","module":"library"},"backend_python":{}},"state":"present","type":"fileset_memberships"}
```

## Tasks Command

### Concurrent task commands

Only one command at a time MAY write tasks for the same project root and cache root.
The following commands MUST reserve write access on their first database request and keep it through command completion.

- `tasks scan`
- `tasks process`
- `tasks mark`
- `tasks delete`
- `tasks delete-unconfigured`
- `complete-action-request`, including automatic continuation

A competing writer MUST fail immediately with `lock_timeout` before reading or changing tasks.
Commands for different project roots or cache roots MUST be able to write independently.

`tasks query` and `tasks summary` MUST each read a consistent snapshot of committed tasks and reports.
They MUST be able to read an initialized database while another command writes, including when a processor invokes them.
If database setup is required, the same exclusive write rule MUST apply during setup only.

### Policy selection

Task commands for configured policies MUST accept [policy names](./config.md#selecting-policies-by-name) as separate positional arguments.
They MUST reject `--policy`, `--relation` and `-r`.
They MUST reject unknown policy names before reading standard input, evaluating filesets or accessing tasks.
The diagnostic for an unknown policy MUST direct the caller to `depmesh policies`.
The following rules apply to configured policies.

| Command | Without policy names |
|---|---|
| `tasks process` | MUST reject the invocation |
| `tasks scan` | MUST require `--all` |
| `tasks summary` and `tasks query` | MUST include every configured policy |
| `tasks mark` and `tasks delete` | MUST require at least one `--task` ID or `--all` |

`tasks scan`, `tasks mark` and `tasks delete` MUST accept `--all`.
All other task commands MUST reject it.
`--all` MUST select all configured policies and allow the command's other filters to narrow the selection.
The command MUST reject `--all` with policy names or `--task`.
Callers MAY combine policy names with `--task` to restrict the supplied IDs to those policies.
Invalid scope combinations MUST fail as argument errors before reading standard input, evaluating filesets or accessing tasks.
Deleting [unconfigured policies' tasks](#delete-unconfigured-tasks) is a separate operation.

**Example:** `depmesh tasks delete review --status pending` deletes current pending tasks of `review`.
Use `depmesh tasks delete --all --status pending` to apply the same filter across all configured policies.

### Scan tasks

`tasks scan` MUST refresh all pairs of the participating policies in the selected project.
It MUST reject direct file selections and endpoint matching mode overrides.

The command MUST use each participating policy's configured fileset for [additional discovery paths](./tasks.md#scan-scope).
The command MUST apply the [task lifecycle](./tasks.md) to the selected cache without running processors.

On success, the command MUST emit one `task_scan` cell with the following [scan statistics](./tasks.md#scan-statistics).

- Task totals and counts by status for each participating policy in declaration order, including policies with zero tasks.
- Total tasks and totals by status across the participating policies.
- Files examined, including eligible missing paths and paths examined solely for invalidation.
- Tasks created and obsolete pending tasks deleted during cleanup.

Only statuses with positive counts MUST appear.
When no policies participate, the command MUST succeed with no per-policy entries, no statuses and all totals equal to zero.
Human and LLM output MUST show a Markdown cell with the policy names, task counts and counts by status followed by the totals.
Within each policy, text output MUST follow the order of the [policy's status list](./config.md#policy-statuses) followed by any removed statuses in lexicographic order.
Totals MUST use the order in which the statuses first appear across those rows.
Automation MUST emit one record with `type = task_scan`, null `content`, and the generated `id`.
Its `policies` array MUST contain one object with `policy`, `tasks` and `statuses` per participating policy.
Each `statuses` object MUST map exact status names to task counts.
The top-level fields MUST include `tasks`, `statuses`, `files_examined`, `tasks_created` and `tasks_removed` with the corresponding totals.

For example, two policies that apply to the same link between two files create two tasks in an empty cache.

```jsonl
{"content":null,"files_examined":2,"id":"<id-1>","policies":[{"policy":"review","statuses":{"pending":1},"tasks":1},{"policy":"audit","statuses":{"pending":1},"tasks":1}],"statuses":{"pending":2},"tasks":2,"tasks_created":2,"tasks_removed":0,"type":"task_scan"}
```

### Task filters

All CLI protocols MUST use [checked task IDs](./config.md#checked-task-ids) in input, output and diagnostics.
An invalid `--task` value, including a bare integer, MUST fail the command as an argument error before reading standard input or changing any tasks.

The following commands MUST apply the same [task filters](./tasks.md#task-selection) in the selected project's cache.

- `tasks summary`
- `tasks query`
- `tasks mark`
- `tasks delete`

Each command MUST accept the following repeatable filters.

- `--source PATH` and `--target PATH` match the corresponding canonical endpoints using the [artifact argument rules](#argument-artifact).
- `--status STATUS` matches a nonempty stored status.
- `--task TASK_ID` matches the task identified by the full checked ID.

The command MUST validate all `--source` and `--target` paths before reading a file list or report from standard input.
These commands MUST ignore configured file restrictions and apply only the requested filters.

Each command MUST accept an optional `--older-than DURATION` to filter by [result age](./tasks.md#result-age).
Repeating the option MUST fail as an argument error before reading standard input or evaluating filesets.
The duration MUST use the same syntax, units and precision as [obsolete pending retention](./config.md#obsolete-pending-retention).
The command MUST report an argument error if the duration is invalid, out of range or nonpositive at microsecond precision.

`tasks query` and `tasks delete` MUST accept `--obsolete`.
By default, both commands MUST select visible current tasks.
With `--obsolete`, both commands MUST select only visible obsolete tasks, including pending tasks.
The other filters MUST apply to the selected tasks in either case.
`tasks summary` and `tasks mark` MUST reject `--obsolete`.

#### Direct file selection

Each command that accepts task filters MUST allow an optional [direct file selection](./tasks.md#direct-file-selection) with an optional `--match MODE`.
The matching mode MUST be one of the [endpoint matching modes](./config.md#policy-file-selection).
Omitting `--match` MUST use each policy's matching mode.
The caller MUST supply a direct file selection through one `--fileset` option in either of the following forms.

- `--fileset EXPR` selects the paths discovered by a [fileset selection expression](./expressions.md#expression-forms).
  The command MUST accept the expression as one argument without the outer TOML quotes.
  A bare name references a declared fileset.
  Command and Git sources MUST be referenced through declared filesets.
- `--fileset -` reads standard input once in the [command output format](./config.md#command-output), including its rules for relative paths and diagnostics.
  An input read failure or invalid stream MUST be an environment error.

The command MUST reject positional artifact arguments and repeated `--fileset` or `--match` options.
The command MUST reject `--match` without `--fileset`.
The command MUST report these invalid combinations as argument errors.
Unknown matching modes, malformed expressions and invalid references MUST also be argument errors.
The command MUST validate the expression and its references before reading a report from standard input.
When standard input is required, the command MUST read it successfully before evaluating fileset sources.
The command MUST reject `--directory` and `--files-from`.
The command MUST reject conflicting input sources before reading standard input or evaluating a fileset.

**Example:** `depmesh tasks query --fileset 'changes & @/src/**'` restricts the configured `changes` fileset to paths under `@/src`.
If `changes` includes a deleted file there, the intersection can select it even though the glob alone would omit it.

### Process tasks

`tasks process` MUST apply the [scheduling rules](./processing.md#scheduling) to current tasks.
It MUST require one or more configured policy names as separate positional arguments.
It MUST reject missing, malformed or unknown policy names as argument errors before reading standard input, evaluating filesets or accessing tasks.
By default, it MUST use each policy's [configured fileset](./config.md#policy-file-selection).
A [direct file selection](#direct-file-selection) MUST replace the configured files.
The command MUST use each policy's matching mode for both configured and directly selected files.
It MUST reject `--match`.

The optional flag `--scan` MUST [scan all pairs of the named policies](./tasks.md#scan-scope) before processing, using the same resolved file selections.
The command MUST omit the `task_scan` cell.
Without `--scan`, the command MUST use stored tasks without a scan.
The command MUST reject `--all`, other task filters and query-only options.

The command MUST use the [configured `jobs` value](./config.md#toml-structure) unless the caller supplies `--jobs N` to run up to N batches concurrently across the selection.
`--jobs` MUST accept only positive integers.

By default, the command MUST process the selection without a work bound and still pause for an action request.
The caller MAY use either or both [work bounds](./processing.md#work-bounds).

- `--max-dispatches N` limits the total number of dispatches.
- `--soft-stop-after DURATION` stops new batches after the specified duration, including time spent on `--scan`.
  Depmesh waits for active batches to finish and saves their valid results.

`--max-dispatches` MUST accept only positive integers.
`--soft-stop-after` MUST accept positive durations using the [retention duration rules](./config.md#obsolete-pending-retention).

The command MUST reject repeated or invalid uses of `--max-dispatches`, `--soft-stop-after` or `--jobs` as argument errors before reading standard input, evaluating filesets or accessing tasks.

On success every protocol MUST emit one `task_process` cell followed by one [`task_summary` cell](#summarize-tasks), even when no work ran.
The summary MUST count all current tasks in the processing selection after processing ends, regardless of work bounds.
Human and LLM output MUST show the work counts and frontier size in a Markdown cell.
Automation output MUST include the generated `id`, null `content` and the following fields.

- `tasks_processed` — number of distinct task IDs processed.
- `dispatches` — number of tasks supplied to automatic processors across all batches.
- `batches` — number of automatic processor invocations.
- `frontier_size` — number of tasks on the processing frontier after active batches finish.

If an [action request](./processing.md#action-requests) is ready, Depmesh MUST emit one `action_request` cell after the summary.
All protocols MUST include `action_request_id` and the rendered instructions.
Human and LLM output MUST show one completion command per allowed status in declaration order, preserving the selected configuration and cache.
They MUST explain automatic continuation and how to disable it.
Automation MUST carry the instructions in `content` and the ordered list of status names in `transitions`.
Without a request, a positive `frontier_size` means a bound prevented further processing.
A zero size means the selection has no remaining work.
The following example shows the ordinary results after the [journal](#processing-journal).

```jsonl
{"batches":2,"content":null,"dispatches":3,"frontier_size":1,"id":"<id-1>","tasks_processed":2,"type":"task_process"}
{"content":null,"id":"<id-2>","policies":[{"policy":"review","statuses":{"approved":1,"inconsistent":1},"tasks":2}],"statuses":{"approved":1,"inconsistent":1},"tasks":2,"type":"task_summary"}
{"action_request_id":"AR-42-Q","content":"Review @/app.py against @/rules.md.","id":"<id-3>","transitions":["approved","pending"],"type":"action_request"}
```

The [command and Codex exchanges](./processing.md#external-processors) MUST remain separate from CLI input and output, including when `--fileset -` supplies the selection.
Automatic processor failures MUST produce environment errors with `policy`, `processor` and the first `task_id` in the batch.
Each error MUST include the following additional fields for its code.

- `processor_prompt_failed`, `processor_start_failed`, `processor_io_failed`, `processor_execution_failed`, `invalid_processor_response` and `assessment_failed` — `reason`.
- `processor_failed` — `returncode` and `stderr`.
- `processor_timed_out` — `timeout`.

If [action request formatting](./processing.md#action-requests) fails during presentation or [completion](#complete-an-action-request), the command MUST report `action_request_text_failed` as a configuration error with `policy`, `task_id` and `reason`.

To keep `stderr` and `reason` metadata on one line, Depmesh MUST encode the text as a JSON string literal if it contains nonprintable characters or begins with a double quote.
Otherwise it MUST use the text unchanged.

For [stale decisions](./processing.md#verifying-processor-decisions), the command MUST report `stale_task` with the affected `task_id` for each skipped decision.
The diagnostic MUST explain that decisions for matching tasks were saved and advise rescanning.
The command MUST wait for active batches to finish before reporting the final outcome or diagnostics.
It MUST report all batch failures in [dispatch order](./processing.md#execution-and-resumption).
Processing failures MUST suppress all ordinary cells even when another batch reached an action request.

### Summarize tasks

`tasks summary` MUST report a [task summary](./tasks.md#task-summaries) for the supplied [filters](#task-filters).
With no filters it MUST count all visible current tasks across scans.
The command MUST reject options specific to querying or marking tasks.

On success, every protocol MUST emit one cell of kind and type `task_summary`, even when the total is zero.
Human and LLM output MUST use the same per-policy rows and totals as [scan output](#scan-tasks), including policy and status order.
Automation MUST use the same `policies`, `tasks` and `statuses` fields as scan output, with the generated `id` and null `content`.
All protocols MUST omit the counts of files examined and tasks created or removed.
When no policies participate, the summary MUST contain no policy entries, zero tasks and no statuses.

**Example:** After both policies in the scan example receive results, `depmesh -p automation tasks summary --status failed` reports one failure if only `review` failed.

```jsonl
{"content":null,"id":"<id-1>","policies":[{"policy":"review","statuses":{"failed":1},"tasks":1},{"policy":"audit","statuses":{},"tasks":0}],"statuses":{"failed":1},"tasks":1,"type":"task_summary"}
```

### Query tasks

`tasks query` MUST return [matching tasks](./tasks.md#task-queries) for the supplied [filters](#task-filters).
For queries, `--frontier` MUST restrict matches to the [frontier](./tasks.md#frontier) before ordering and limiting them.
It MUST apply the caller's filters independently of processor inputs.
The command MUST reject `--frontier` with `--obsolete` as an argument error.
Without `--frontier`, precedence MUST NOT restrict the results.
The policy's declared relation ID MUST determine precedence within the policy.
The optional `--limit N` MUST accept a positive integer and apply after [processing order](./tasks.md#processing-order).
The command MUST reject repeated `--limit` options as an argument error before reading standard input or evaluating filesets.

**Example:** `depmesh tasks query --status pending --status failed --frontier --limit 10` treats pending and failed tasks as unresolved and returns up to ten tasks that can be processed first.

No matches MUST produce no cells.
The command MUST succeed regardless of the statuses returned.
All protocols MUST preserve the resulting order across policies.

#### Query fields

`tasks query` MUST accept `--order-by FIELD,...` for [explicit ordering](./tasks.md#processing-order) and `--fields FIELD,...` for [field selection](./tasks.md#task-contents).
Both options MUST accept the same task fields for current and obsolete tasks.

- `task_id` is the checked task ID string.
  Ordering uses the underlying number.
- `policy`, `relation` and `status` are the policy name, canonical relation ID and stored status.
- `source` and `target` are the root-anchored paths in canonical order.
- `source_state` and `target_state` are the [file states](#file-state) at scan time.
- `policy_description`, `relation_description` and `report` contain their exact text or null when absent.

Each option MUST take one comma-separated list of distinct, case-sensitive names.
The command MUST ignore surrounding whitespace on each name.
It MUST reject repeated options, empty names and unknown or duplicate names within a list as argument errors before reading standard input or evaluating a fileset.
The protocol fields `id`, `type` and `content` MUST NOT be accepted in either list.
Omitting `--order-by` MUST preserve the default processing order.
Omitting `--fields` MUST return full tasks.

#### Human and LLM query output

For a nonempty result, human and LLM output MUST emit one Markdown cell of kind and type `tasks`.
With `--fields`, the cell MUST show only the requested columns in the supplied order, using the field names as headers and one line per task.
It MUST show descriptions, reports and file states only in their own requested columns.
It MUST show absent values as `null` and quote ambiguous text as JSON strings, including empty strings, the literal text `null` and multiline values.

Without `--fields`, the cell MUST identify each returned policy and its canonical relation ID before the rows.
It MUST show each available policy description once per policy and each available canonical relation description once per relation.
Policies and relations MUST appear in order of first occurrence in the result.

The full table MUST show a header and one line per task with these columns in order.

- `ID` — the checked task ID.
- `Status` — the stored status.
- `Policy` — the policy name.
- `Source` and `Target` — the root-anchored paths in canonical order.

The full table MUST append ` (missing)` to each path whose file was missing at scan time and leave present files unmarked.
The cell MUST distinguish a literal path ending in that suffix from a missing file.
In the full table, each report MUST appear immediately below its row with the label `Report` and all its lines indented.

#### Automation query output

Automation MUST emit one cell of kind and type `task` per returned task.
Each cell MUST include the generated `id`, `type` and null `content` alongside exactly the [task fields](#query-fields) selected for output.
The generated cell `id` MUST remain distinct from the checked `task_id`.

For example, `depmesh -p automation tasks query --status pending --limit 1` can return this record.

```jsonl
{"content":null,"id":"<id-1>","policy":"review","policy_description":null,"relation":"governs","relation_description":null,"report":null,"source":"@/rules.md","source_state":"present","status":"pending","target":"@/app.py","target_state":"missing","task_id":"T-17-r","type":"task"}
```

With `--fields task_id,target`, the same query returns only the two requested task fields alongside the protocol fields.

```jsonl
{"content":null,"id":"<id-2>","target":"@/app.py","task_id":"T-17-r","type":"task"}
```

### Mark tasks

`tasks mark STATUS` MUST [update results](./tasks.md#recording-results) for the [selected policies](#policy-selection).
By default, the command MUST update only matching current tasks and skip all other IDs without error.
Marking MUST NOT imply a status filter or trigger a scan.

With `--allow-late`, the command MUST also accept results for explicitly identified visible obsolete pending tasks.
It MUST reject the entire update if any supplied ID is ineligible for a current or late result.
The command MUST reject `--allow-late` without a `--task` ID or with the new status `pending` as an argument error before reading standard input or evaluating a fileset.

The positional `STATUS` MUST be a nonempty new status.
The `--status` filter MUST match the stored status before the update.
The command MUST NOT accept `--limit`.

`--report TEXT` MUST supply the same text to every matching task.
`--report -` MUST read standard input once as UTF-8 and preserve the text, including line endings.
The command MUST reject repeated `--report` options as an argument error before reading standard input.
The command MUST reject `--report -` with `--fileset -` as an argument error before reading standard input.
The command MUST reject any report for `pending`.
Invalid selections and disallowed status assignments MUST be argument errors.
A report read or decoding failure MUST be an environment error.

On success, every protocol MUST emit one metadata-only cell of kind and type `task_mark`.
Its `tasks_changed` field MUST count the tasks whose status or report changed, including zero for an empty selection or an unchanged result.

**Example:** If task `T-17-r` is current and pending and its policy allows `failed`, `depmesh -p automation tasks mark failed --task T-17-r --status pending --report "Missing validation"` returns the following acknowledgement.
Repeating the command while the task is current returns `tasks_changed` equal to zero because the task is now failed.
If a scan made `T-17-r` obsolete before the first update, the command changes zero tasks.
Adding `--allow-late` saves the result if the obsolete task is still pending.

```jsonl
{"content":null,"id":"<id-1>","tasks_changed":1,"type":"task_mark"}
```

### Delete tasks

`tasks delete` MUST [delete tasks](./tasks.md#deleting-tasks) from the selected project's cache without confirmation.
For visible tasks, the command MUST apply the [task filters](#task-filters) within the [selected policies](#policy-selection).
Deleting every visible obsolete task MUST require `--all --obsolete` when no policies or IDs are named.
The command MUST reject query-only or mark-only options.
Invalid selections MUST be argument errors.

On success, every protocol MUST emit one metadata-only cell of kind and type `task_delete`.
Its `tasks_removed` field MUST count the tasks deleted, including zero when no tasks matched.

```jsonl
{"content":null,"id":"<id-1>","tasks_removed":1,"type":"task_delete"}
```

### Delete unconfigured tasks

`tasks delete-unconfigured` MUST [delete every task](./tasks.md#deleting-tasks) whose policy is absent from the loaded configuration, without confirmation.
It MUST reject positional arguments and command-specific options.
It MUST return the same [deletion acknowledgement](#delete-tasks) as `tasks delete`.

## Complete an action request

`complete-action-request ID STATUS` MUST [complete the current request](./processing.md#action-requests) for the checked ID in the selected project and cache.
It MUST reject task filters.
Invalid IDs, unavailable requests and disallowed statuses MUST be argument errors.
The optional `--report TEXT` and `--report -` MUST follow the [mark command](#mark-tasks) rules, including rejection of reports for `pending`.
On success, the command MUST emit a `task_mark` acknowledgement with the number of tasks changed by the decision.
By default it MUST follow that acknowledgement with the normal [processing output](#process-tasks), including any next action request.
With `--no-continue` the acknowledgement MUST be the only ordinary result after the [journal](#processing-journal) event.
If continuation fails, the command MUST suppress ordinary output and report the underlying failures and `action_request_continuation_failed`.
The latter MUST identify the completed request and advise retrying processing without resubmitting the decision.

**Example:** `depmesh complete-action-request AR-42-Q approved` preserves an existing report.
Repeating the command with the consumed ID fails even if the task needs another decision.

## Cache Command

`cache clean` MUST follow the Cache cleanup command contract in `specs/behavior/cli.md` in `llm-tool-cli`.
By default it MUST discover the current project and remove only its cache entry, including hidden and obsolete tasks.
`--global` MUST remove only shared data and `--all` MUST remove shared data and every project's entry.
Both flags MUST skip project discovery.
Cleanup MUST report the selected `scope` without opening a task database.
Concurrent use of an entry during cleanup is unsupported.

## Skill Command

The command MUST follow the Skill command contract in `specs/behavior/cli.md` in `llm-tool-cli`.
It MUST offer `usage`, `configuration`, `initialization`, and `migrations`.
It MUST also offer one document named `migration-N-to-M` for every consecutive pair of [configuration versions](./config.md#compatibility-rules) from 1 through the current version.
`N` is the source version and `M` is the next version, as in `migration-1-to-2`.
Document content MUST follow [Skill Fixtures](./skill_fixtures.md).

## Init Command

Init MUST follow the Initialization command contract in `specs/behavior/cli.md` in `llm-tool-cli`, using the invocation directory, optional `--config`, and default filename `depmesh.toml`.
It MUST create only the configuration file and MUST refuse to overwrite an existing entry.
The created file MUST pass Depmesh configuration validation before success is reported.
Failed validation MUST leave the file and report the shared diagnostics without reporting success.

The generated TOML MUST contain the following.

- The [required configuration version](./config.md#toml-structure).
- A single relation declaration with canonical ID `governs` and reverse ID `governed_by`.
- Commented examples of [journal forwarding](./config.md#journal-forwarding), filesets, rules and [status definitions](./config.md#status-definitions).
- A commented [policy definition](./config.md#policy-definitions) with an ordered list of statuses and an action request processor.

Success MUST emit the shared creation acknowledgement with the created configuration path to stdout under the selected protocol.
The command MUST accept no positional arguments or command-specific options.

For example, `depmesh --config ./path/to/depmesh.toml init` selects an explicit target.

## Version Command

The command MUST report the installed version of distribution `depmesh` under the Version command contract in `specs/behavior/cli.md` in `llm-tool-cli`.

## Errors and exit codes

Commands MUST follow the Command error handling and Exit statuses contracts in `specs/behavior/cli.md` in `llm-tool-cli`.
Configuration diagnostics MUST propagate unchanged.
For invalid [processor definitions](./config.md#processor-definitions) or [processor transitions](./config.md#processor-transitions), the command MUST report the configuration failure before evaluating filesets or accessing tasks.
After schema validation, each distinct kind of declaration error MUST have its own code.
The CLI MUST emit one error cell per reported declaration error in validation order, preserving its context, scope and corrective guidance.
Protocol-option parsing MUST retain the distinct diagnostics and fallback protocol required by the shared contract.

The following automation error for a missing configuration includes the path and reason.

```jsonl
{"code":"<diagnostic-code>","content":"/project: depmesh.toml was not found in this directory or its parents","id":"<cell-id>","path":"/project","reason":"depmesh.toml was not found in this directory or its parents","type":"error"}
```

## Compatibility rules

Compatibility SHOULD preserve the following.

- command names.
- options.
- protocols.
- JSONL types.
- field meanings.

New options, JSONL fields, and record types MAY be compatible additions.
Breaking changes MUST be specified before implementation.
