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
For [result age](./check_records.md#result-age) filters and [retention](./check_records.md#retention-of-obsolete-pending-records), the invocation environment includes the reference time.
For processing, including continuation after an action request, the invocation environment includes processor responses and the timing of batch dispatches and completions.
Completion order can change which batches start before a stop or a work limit.
Cell IDs MUST follow `specs/behavior/protocol.md` in `llm-tool-cli` and MAY vary per invocation.
Configuration-dependent commands MUST select and validate the configuration before performing their requested work.
Skill, init, version, context management and cache cleanup MUST NOT read existing configuration contents.

## Commands

The CLI MUST support the following forms, with optional global options before commands.
Each command MUST have a single accepted name.

- `dependencies [OPTIONS] ARTIFACT...` — Query one or more artifacts.
- `relations` — List both directions of each configured relation.
- `filesets list` — List fileset names and their property definitions.
- `filesets members NAME` — List one fileset's members, states and resolved properties.
- `filesets inspect ARTIFACT...` — Show fileset memberships and resolved properties.
- `checks scan --context TEXT [--check NAME]... [--relation ID]...` — Reconcile selected pairs with cached check records.
- `checks process --context TEXT [--scan] [OPTIONS] [ARTIFACT]...` — Advance current records through configured processors within explicit work bounds.
- `checks summary --context TEXT [OPTIONS] [ARTIFACT]...` — Count current records across scans by check and status.
- `checks query --context TEXT [OPTIONS] [ARTIFACT]...` — Read current or obsolete records of configured checks across scans.
- `checks mark STATUS --context TEXT [OPTIONS] [ARTIFACT]...` — Record a result or return selected records to the queue.
- `checks delete --context TEXT [OPTIONS] [ARTIFACT]...` — Remove selected records or all records of unconfigured checks.
- `complete-action-request ID STATUS [--report TEXT] [--no-continue]` — Apply an allowed status and continue processing by default.
- `context list` — List stored check contexts and their record counts.
- `context delete TEXT` — Remove all records in one check context.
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
Expected output-delivery failures MUST be reported as command failures.
Unexpected failures MUST propagate.

Dependency results MUST merge across inputs and deduplicate within each relation.
Relations and their dependency identities MUST each sort alphabetically.
Callers that need to attribute results to an input SHOULD query each input separately.

Ordinary output MUST appear only after successful command completion.
Fatal failures MUST suppress pending ordinary results.
Collected non-fatal problems SHOULD use warning cells.
Dependency, fileset and check cells MUST be delivered only as ordinary output.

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

`relations` MUST list the canonical and reverse IDs of every relation, sorted by ID.
The command MUST accept no artifact or query arguments and MUST work regardless of whether filesets have members.
Every protocol MUST emit one `relation` cell per direction with `type = relation`.
The cell MUST carry the direction's ID in `relation` metadata.
The optional description MUST appear only in Markdown content.
A cell for an ID without a description MUST omit content and media type.
Automation MUST represent absent content as null.

An automation record for a reverse direction can look like this.

```jsonl
{"content":"Artifacts verified by the test.","id":"<id-1>","relation":"tests","type":"relation"}
```

## Filesets Command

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

`filesets members NAME` MUST discover the [members](./config.md#file-existence) of one declared fileset and resolve their properties.
It MUST evaluate only that fileset and the definitions it needs.
An undeclared name MUST fail as an argument error.
An empty fileset MUST produce no cells.
Each member MUST appear once, sorted by normalized path.

Human and LLM output MUST use one `fileset_members` Markdown cell identifying the fileset.
Each line MUST show the path with a ` (missing)` suffix for absent files, then any resolved properties in name order.
Automation MUST emit one `fileset_member` record per path with `fileset`, `artifact`, `state`, a `properties` object, `id` and null `content`.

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

## Checks Command

### Check context

Every `checks` subcommand MUST require exactly one `--context TEXT` and restrict its work to that [check context](./check_records.md#check-contexts).
The command MUST reject a missing, repeated or empty value as an argument error before reading standard input, evaluating a fileset or accessing records.
The value MUST be passed through unchanged.
It requires no declaration in the configuration.

`--context` MUST NOT count as a record filter or satisfy the selection requirement for `mark` or `delete`.
It MUST also be supplied with `delete --unconfigured`.

### Scan check pairs

`checks scan` MUST refresh all pairs of the participating checks in the selected project.
It MUST accept repeatable `--check NAME` and `--relation ID` filters, with `-r` as an alias for `--relation`.
It MUST reject positional arguments, direct file selections, `--all`, and pair policy overrides.

The command MUST use each participating check's configured fileset for [additional discovery paths](./check_records.md#scan-scope).
Either ID of a relation MUST select the same checks.
The command MUST apply the [check record lifecycle](./check_records.md) to the selected cache without running checkers.

On success, the command MUST emit one `check_scan` cell with the following [scan statistics](./check_records.md#scan-statistics).

- Pairs and counts by status for each participating check in declaration order, including checks with zero pairs.
- Total pairs and totals by status across the participating checks.
- Files examined, including eligible missing paths and paths examined solely for invalidation.
- Records created and obsolete pending records deleted during cleanup.

Only statuses with positive counts MUST appear.
When no checks participate, the command MUST succeed with no per-check entries, no statuses and all totals equal to zero.
Human and LLM output MUST show a Markdown cell with the check names, pair counts and counts by status followed by the totals.
Within each check, text output MUST list statuses in [status table](./config.md#status-definitions) declaration order followed by any removed statuses in lexicographic order.
Totals MUST use the order in which the statuses first appear across those rows.
Automation MUST emit one record with `type = check_scan`, null `content`, and the generated `id`.
Its `checks` array MUST contain one object with `check`, `pairs` and `statuses` per participating check.
Each `statuses` object MUST map exact status names to record counts.
The top-level fields MUST include `pairs`, `statuses`, `files_examined`, `records_created` and `records_removed` with the corresponding totals.

For example, two checks that select the same single pair of distinct paths in an empty cache produce the following automation record.

```jsonl
{"checks":[{"check":"review","pairs":1,"statuses":{"pending":1}},{"check":"audit","pairs":1,"statuses":{"pending":1}}],"content":null,"files_examined":2,"id":"<id-1>","pairs":2,"records_created":2,"records_removed":0,"statuses":{"pending":2},"type":"check_scan"}
```

### Check record filters

The following commands MUST apply the same [record filters](./check_records.md#record-selection) in the selected project's cache.

- `checks summary`
- `checks query`
- `checks mark`
- `checks delete` without `--unconfigured`

Each command MUST accept the following repeatable filters.

- `--check NAME` selects a configured check.
- `--relation ID` or `-r ID` selects checks for either direction of a configured relation.
- `--source PATH` and `--target PATH` match the corresponding canonical endpoints using the [artifact argument rules](#argument-artifact).
- `--status STATUS` matches a nonempty stored status.
- `--record RECORD_ID` matches a positive integer record ID.

These commands MUST ignore configured file restrictions and apply only the requested filters.

Each command MUST accept `--older-than DURATION` to filter by [result age](./check_records.md#result-age).
The duration MUST use the same syntax, units and precision as [obsolete pending retention](./config.md#obsolete-pending-retention).
The command MUST report an argument error if the duration is invalid, out of range or nonpositive at microsecond precision.
This option alone MUST satisfy the filter requirement for `checks mark` and `checks delete`.

`checks query` and `checks delete` MUST accept `--outdated`.
By default, both commands MUST select visible current records.
With `--outdated`, both commands MUST select only visible obsolete records, including pending records.
The other filters MUST apply to the selected records in either case.
`checks summary` and `checks mark` MUST reject `--outdated`.

#### Direct file selection

Each command that accepts record filters MUST allow an optional [direct file selection](./check_records.md#direct-file-selection) with an optional `--match POLICY`.
The policy MUST be one of the [pair selection policies](./config.md#check-file-selection).
Omitting `--match` MUST use each check's policy.
The caller MUST supply the selection in one of the following forms.

- `ARTIFACT...` supplies one or more paths under the [artifact argument rules](#argument-artifact).
  For `checks mark`, these paths MUST follow the new status.
- `--directory PATH` selects descendants of a project directory.
  The command MUST use the same path rules as for artifacts except that it MUST also accept trailing directory separators.
- `--fileset NAME` selects the discovered paths of a declared [fileset](./config.md#filesets).
- `--files-from -` reads standard input once in the [command output format](./config.md#command-output), including its rules for relative paths and diagnostics.
  An input read failure or invalid stream MUST be an environment error.

A direct selection MUST satisfy the filter requirement for marking or deleting records.
Marking and deletion MUST also reject a direct selection with `--all`.
The command MUST reject repeated or conflicting direct selection options and repeated policies.
Only `checks process` MAY accept `--match` without a direct selection.
The command MUST report these invalid combinations as argument errors.
Unknown policies, undeclared filesets, and values other than `-` for `--files-from` MUST also be argument errors.
The command MUST reject conflicting input sources before reading standard input or evaluating a fileset.

### Process check records

`checks process` MUST apply the [scheduling rules](./processing.md#scheduling) to current records.
It MUST accept repeatable `--check NAME` and `-r ID` or `--relation ID` filters.
By default, it MUST use each check's [configured files and policy](./config.md#check-file-selection).
A [direct file selection](#direct-file-selection) MUST replace the configured files.
`--match POLICY` MUST override the policy independently, including when using the configured files.
A policy alone leaves a check without configured files unrestricted.

The optional flag `--scan` MUST [scan all pairs of the participating checks](./check_records.md#scan-scope) before processing, using the same context and resolved file selections.
The command MUST omit the `check_scan` cell.
Without `--scan`, the command MUST use stored records without a scan.
`--scan` MUST NOT count as a work bound.
It MUST reject other record filters and query options except for the processing bound `--frontier`.
The command MUST accept `--jobs N` to run up to N batches concurrently across the selection.
It MUST default to one and reject nonpositive or noninteger values as argument errors before reading standard input, evaluating filesets or accessing records.
`--jobs` MUST work with any valid choice of bounds, including `--all`.
It MUST NOT satisfy the work bound requirement.

The caller MUST supply one or more of the following [work bounds](./processing.md#work-bounds) or use `--all` without any of them.

- `--at-most N` limits distinct record IDs.
- `--max-dispatches N` limits the total number of dispatches.
- `--launch-window DURATION` limits how long Depmesh can start new batches after the first dispatch.
- `--frontier` limits dispatch to the initial processing frontier's record IDs.

`--at-most` and `--max-dispatches` MUST accept only positive integers.
`--launch-window` MUST accept positive durations using the [retention duration rules](./config.md#obsolete-pending-retention).

`--all` MUST allow unbounded work within the requested selection.
It MUST still pause for an action request.
The command MUST reject missing, conflicting or invalid bounds as argument errors before reading standard input, evaluating filesets or accessing records.

On success every protocol MUST emit one `check_process` cell followed by one [`check_summary` cell](#summarize-check-records), even when no work ran.
The summary MUST count all current records in the processing selection after processing ends, regardless of work bounds.
Human and LLM output MUST show the work counts and frontier size in a Markdown cell.
Automation output MUST include the generated `id`, null `content` and the following fields.

- `records_processed` — number of distinct record IDs processed.
- `dispatches` — number of records supplied to automatic processors across all batches.
- `batches` — number of automatic processor invocations.
- `frontier_size` — number of records on the processing frontier after active batches finish.

If an [action request](./processing.md#action-requests) is ready, Depmesh MUST emit one `action_request` cell after the summary.
All protocols MUST include `action_request_id` and the rendered instructions.
Human and LLM output MUST show one completion command per allowed status in declaration order, preserving the selected configuration and cache.
They MUST explain automatic continuation and how to disable it.
Automation MUST carry the instructions in `content` and the ordered list of status names in `transitions`.
Without a request, a positive `frontier_size` means a bound prevented further processing.
A zero size means the selection has no remaining work.

```jsonl
{"batches":2,"content":null,"dispatches":3,"frontier_size":1,"id":"<id-1>","records_processed":2,"type":"check_process"}
{"checks":[{"check":"review","pairs":2,"statuses":{"approved":1,"inconsistent":1}}],"content":null,"id":"<id-2>","pairs":2,"statuses":{"approved":1,"inconsistent":1},"type":"check_summary"}
{"action_request_id":"AR-42-Q","content":"Review @/app.py against @/rules.md.","id":"<id-3>","transitions":["approved","pending"],"type":"action_request"}
```

The [command and Codex exchanges](./processing.md#external-processors) MUST remain separate from CLI input and output, including when `--files-from -` supplies the selection.
Processor failures MUST produce environment errors with `check`, `processor` and the first `record_id` in the batch.
Each error MUST include the following additional fields for its code.

- `processor_start_failed`, `processor_io_failed`, `processor_execution_failed`, `invalid_processor_response` and `assessment_failed` — `reason`.
- `processor_failed` — `returncode` and `stderr`.
- `processor_timed_out` — `timeout`.

To keep `stderr` and `reason` metadata on one line, Depmesh MUST encode the text as a JSON string literal if it contains nonprintable characters or begins with a double quote.
Otherwise it MUST use the text unchanged.

For [stale decisions](./processing.md#verifying-processor-decisions), the command MUST report `stale_record` with the affected `record_id` for each skipped decision.
The diagnostic MUST explain that decisions for matching records were saved and advise rescanning in the same context.
The command MUST wait for active batches to finish before reporting a stop or failure.
It MUST report all batch failures in [dispatch order](./processing.md#execution-and-resumption).
Processing failures MUST suppress all ordinary cells even when another batch reached an action request.

### Summarize check records

`checks summary` MUST report a [record summary](./check_records.md#record-summaries) for the supplied [filters](#check-record-filters).
With no filters it MUST count all visible current records across scans.
The command MUST reject options specific to querying or marking records.

On success, every protocol MUST emit one cell of kind and type `check_summary`, even when the total is zero.
Human and LLM output MUST use the same per-check rows and totals as [scan output](#scan-check-pairs), including check and status order.
Automation MUST use the same `checks`, `pairs` and `statuses` fields as scan output, with the generated `id` and null `content`.
All protocols MUST omit the counts of files examined and records created or removed.
When no checks participate, the summary MUST contain no check entries, zero pairs and no statuses.

**Example:** After both checks in the scan example receive results in context `local`, `depmesh -p automation checks summary --context local --status failed` reports one failure if only `review` failed.

```jsonl
{"checks":[{"check":"review","pairs":1,"statuses":{"failed":1}},{"check":"audit","pairs":0,"statuses":{}}],"content":null,"id":"<id-1>","pairs":1,"statuses":{"failed":1},"type":"check_summary"}
```

### Query check records

`checks query` MUST return [matching records](./check_records.md#record-queries) for the supplied [filters](#check-record-filters).
For queries, `--frontier` MUST restrict matches to the [frontier](./check_records.md#frontier) before ordering and limiting them.
It MUST apply the caller's filters independently of processor inputs.
The command MUST reject `--frontier` with `--outdated` as an argument error.
Without `--frontier`, precedence MUST NOT restrict the results.
The check's declared relation ID MUST determine precedence within the check regardless of which ID the caller uses to filter records.
The optional `--limit N` MUST accept a positive integer and apply after [processing order](./check_records.md#processing-order).

**Example:** `depmesh checks query --context local --status pending --status failed --frontier --limit 10` treats pending and failed records as unresolved and returns up to ten records that can be processed first.

No matches MUST produce no cells.
The command MUST succeed regardless of the statuses returned.
All protocols MUST preserve the resulting order across checks.

#### Query fields

`checks query` MUST accept `--order-by FIELD,...` for [explicit ordering](./check_records.md#processing-order) and `--fields FIELD,...` for [field selection](./check_records.md#record-contents).
Both options MUST accept the same record fields for current and obsolete records.

- `record_id` is the numeric record ID.
- `check`, `relation` and `status` are the check name, canonical relation ID and stored status.
- `source` and `target` are the root-anchored paths in canonical order.
- `source_state` and `target_state` are the [file states](#file-state) at scan time.
- `check_description`, `relation_description` and `report` contain their exact text or null when absent.

Each option MUST take one comma-separated list of distinct, case-sensitive names.
The command MUST ignore surrounding whitespace on each name.
It MUST reject repeated options, empty names and unknown or duplicate names within a list as argument errors before reading standard input or evaluating a fileset.
The protocol fields `id`, `type` and `content` MUST NOT be accepted in either list.
Omitting `--order-by` MUST preserve the default processing order.
Omitting `--fields` MUST return full records.

#### Human and LLM query output

For a nonempty result, human and LLM output MUST emit one Markdown cell of kind and type `check_records`.
With `--fields`, the cell MUST show only the requested columns in the supplied order, using the field names as headers and one line per record.
It MUST show descriptions, reports and file states only in their own requested columns.
It MUST show absent values as `null` and quote ambiguous text as JSON strings, including empty strings, the literal text `null` and multiline values.

Without `--fields`, the cell MUST identify each returned check and its canonical relation ID before the rows.
It MUST show each available check description once per check and each available canonical relation description once per relation.
Checks and relations MUST appear in order of first occurrence in the result.

The full table MUST show a header and one line per record with these columns in order.

- `ID` — the numeric record ID.
- `Status` — the stored status.
- `Check` — the check name.
- `Source` and `Target` — the root-anchored paths in canonical order.

The full table MUST append ` (missing)` to each path whose file was missing at scan time and leave present files unmarked.
The cell MUST distinguish a literal path ending in that suffix from a missing file.
In the full table, each report MUST appear immediately below its row with the label `Report` and all its lines indented.

#### Automation query output

Automation MUST emit one cell of kind and type `check_record` per returned record.
Each cell MUST include the generated `id`, `type` and null `content` alongside exactly the [record fields](#query-fields) selected for output.
The generated cell `id` MUST remain distinct from the numeric `record_id`.

For example, `depmesh -p automation checks query --context local --status pending --limit 1` can return this record.

```jsonl
{"check":"review","check_description":null,"content":null,"id":"<id-1>","record_id":17,"relation":"governs","relation_description":null,"report":null,"source":"@/rules.md","source_state":"present","status":"pending","target":"@/app.py","target_state":"missing","type":"check_record"}
```

With `--fields record_id,target`, the same query returns only the two requested record fields alongside the protocol fields.

```jsonl
{"content":null,"id":"<id-2>","record_id":17,"target":"@/app.py","type":"check_record"}
```

### Mark check records

`checks mark STATUS` MUST [update results](./check_records.md#recording-results) for visible current records.
By default, the command MUST also accept late results for visible obsolete pending records by explicit `--record` ID.
Without `--if-current`, the command MUST reject ineligible IDs, including attempts to update an obsolete result or requeue an obsolete record.

The mark-only flag `--if-current` MUST restrict the update to matching current records in the selected context.
The command MUST skip all other IDs, including obsolete pending records, without failing the batch.
It MUST reject `--if-current` without at least one `--record` as an argument error before reading standard input or evaluating a fileset.
The flag MUST NOT imply a status filter or trigger a scan.

The positional `STATUS` MUST be a nonempty new status.
The `--status` filter MUST match the stored status before the update.
The command MUST require at least one [record filter](#check-record-filters) or `--all`.
`--all` alone MUST select all visible current records.
When combined with filters, `--all` MUST leave their selection unchanged and respect `--if-current`.
The command MUST NOT accept `--limit`.

`--report TEXT` MUST supply the same text to every matching record.
`--report -` MUST read standard input once as UTF-8 and preserve the text, including line endings.
The command MUST reject `--report -` with `--files-from -` as an argument error before reading standard input.
The command MUST reject any report for `pending`.
Invalid selections and disallowed status assignments MUST be argument errors.
A report read or decoding failure MUST be an environment error.

On success, every protocol MUST emit one metadata-only cell of kind and type `check_mark`.
Its `records_changed` field MUST count the records whose status or report changed, including zero for an empty selection or an unchanged result.

**Example:** If record 17 is current and pending and its check allows `failed`, `depmesh -p automation checks mark failed --context local --record 17 --status pending --report "Missing validation"` returns the following acknowledgement.
Repeating the command while the record is current returns `records_changed` equal to zero because the record is now failed.
Adding `--if-current` to the original command also returns zero if a scan made record 17 obsolete before the first update.

```jsonl
{"content":null,"id":"<id-1>","records_changed":1,"type":"check_mark"}
```

### Delete check records

`checks delete` MUST [delete records](./check_records.md#deleting-records) from the selected project's cache without confirmation.
For visible records, the command MUST require at least one [record filter](#check-record-filters) or `--all`.
`--outdated` alone MUST count as a filter.
`--all` MUST select all visible current records by default or all visible obsolete records with `--outdated`, subject to any other filters.
The command MUST reject query-only or mark-only options.

`checks delete --context TEXT --unconfigured` MUST delete all records in that context whose checks are absent from the loaded configuration.
The command MUST reject `--unconfigured` with any record filter or `--all`.
Invalid selections MUST be argument errors.

On success, every protocol MUST emit one metadata-only cell of kind and type `check_delete`.
Its `records_removed` field MUST count the records deleted, including zero when no records matched.

```jsonl
{"content":null,"id":"<id-1>","records_removed":1,"type":"check_delete"}
```

## Complete an action request

`complete-action-request ID STATUS` MUST [complete the current request](./processing.md#action-requests) for the checked ID in the selected project and cache.
It MUST accept no `--context` or record filters.
Invalid IDs, unavailable requests and disallowed statuses MUST be argument errors.
The optional `--report TEXT` and `--report -` MUST follow the [mark command](#mark-check-records) rules, including rejection of reports for `pending`.
On success, the command MUST emit a `check_mark` acknowledgement with the number of records changed by the decision.
By default it MUST follow that acknowledgement with the normal [processing output](#process-check-records), including any next action request.
With `--no-continue` it MUST emit only the acknowledgement.
If continuation fails, the command MUST suppress ordinary output and report the underlying failures and `action_request_continuation_failed`.
The latter MUST identify the completed request and advise retrying processing without resubmitting the decision.

**Example:** `depmesh complete-action-request AR-42-Q approved` preserves an existing report.
Repeating the command with the consumed ID fails even if the record needs another decision.

## Context Command

Both commands MUST use [project discovery](./config.md#configuration-file-discovery) and the [selected cache](#--cache-dir-directory) for [context management](./check_records.md#managing-contexts).
They MUST NOT load the configuration or evaluate filesets.

### List contexts

`context list` MUST accept no arguments or command-specific options.
It MUST emit one metadata-only cell of kind and type `context` per context, in ascending order by exact context text.
An empty list MUST produce no cells.
Each cell MUST include the context name in `context` and the total record count in `records`.
Human and LLM output MUST quote names with surrounding whitespace, control characters, quotes or backslashes as JSON strings.
Automation MUST preserve the exact name.

```jsonl
{"content":null,"context":"local","id":"<id-1>","records":3,"type":"context"}
```

### Delete a context

`context delete TEXT` MUST accept exactly one nonempty positional argument and reject record filters.
It MUST match the same exact text as [`--context`](#check-context) and delete that context without confirmation.
On success, every protocol MUST emit one metadata-only cell of kind and type `context_delete` with the number of records removed in `records_removed`.

```jsonl
{"content":null,"id":"<id-1>","records_removed":3,"type":"context_delete"}
```

## Cache Command

`cache clean` MUST follow the Cache cleanup command contract in `specs/behavior/cli.md` in `llm-tool-cli`.
By default it MUST discover the current project and remove only its cache entry, including hidden and obsolete records in every check context.
`--global` MUST remove only shared data and `--all` MUST remove shared data and every project's entry.
Both flags MUST skip project discovery.
Cleanup MUST report the selected `scope` without opening a check database.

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
- Commented examples of filesets, rules, and a [check definition](./config.md#check-definitions) with explicit statuses and an action request processor.

Success MUST emit the shared creation acknowledgement with the created configuration path to stdout under the selected protocol.
The command MUST accept no positional arguments or command-specific options.

For example, `depmesh --config ./path/to/depmesh.toml init` selects an explicit target.

## Version Command

The command MUST report the installed version of distribution `depmesh` under the Version command contract in `specs/behavior/cli.md` in `llm-tool-cli`.

## Errors and exit codes

Commands MUST follow the Command error handling and Exit statuses contracts in `specs/behavior/cli.md` in `llm-tool-cli`.
Configuration diagnostics MUST propagate unchanged.
For invalid [processor definitions](./config.md#processor-definitions) or [processor transitions](./config.md#processor-transitions), the command MUST report the configuration failure before evaluating filesets or accessing records.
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
