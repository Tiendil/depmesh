# Skill Fixtures

## Goal of the document

This document describes packaged Markdown documentation printed by `depmesh skill`.

## Scope

This specification covers built-in skill fixtures.
The following are out of scope:

- exact prose.
- CLI parsing.
- rendering.
- configuration semantics beyond examples.
- external agent-skill installation.

## Availability

Built-in skill documentation MUST be included in the installed distribution and be available without project configuration.

## Fixture set

Every document offered by the skill command MUST have packaged Markdown content.
Required document names MUST follow the [Skill Command](./cli.md#skill-command) contract.
All Depmesh fixtures MUST follow [Writing Skill Fixtures](../documentation/skill_fixtures.md).
Agent-facing commands SHOULD use `depmesh -p llm ...`.

Usage and configuration MUST distinguish configuration versions from Depmesh releases.
Both MUST explain when an incompatible change requires a new configuration version and a migration step under the [compatibility rules](./config.md#compatibility-rules).
Usage, configuration, and initialization MUST direct agents upgrading an existing configuration to `depmesh -p llm skill migrations`.

## Usage fixture

Usage MUST describe:

- command invocation/output and protocols.
- how to distinguish [journal messages](./cli.md#processing-journal) from ordinary results and action requests.
- how to read [paired relation IDs](./cli.md#relations-command), query either direction and interpret unknown relation errors.
- how to list filesets, [enumerate members](./cli.md#list-members) of a named fileset or preview a selection expression, including when properties appear.
- how to inspect artifact memberships and which fileset commands can run external sources.
- how to [inspect configured policies](./cli.md#policies-command) and their processor transitions without evaluating filesets or opening the task database.
- how to [scan all pairs](./cli.md#scan-tasks) for named policies or use `--all` for every configured policy and interpret the per-policy counts and totals.
- when a scan evaluates filesets, queues work and reuses results without running processors.
- how to name one or more policies to [process current tasks](./cli.md#process-tasks) from earlier scans or refresh all pairs of those policies first with `--scan`.
- how to override the files for processing while keeping each policy's matching mode.
- when processing stops by default, how to combine [work bounds](./processing.md#work-bounds) and how to resume automatic cycles safely.
- how `--jobs` overrides the project's limit on concurrent batches, when newly eligible tasks can start and how work bounds apply to active batches.
- when the `--soft-stop-after` timer starts, how it affects a scan and active batches, and how to resume work after it expires.
- how completion order can affect work before a stop, which results are saved and how concurrent failures are reported.
- how to interpret work counts and frontier size alongside the [task summary](./tasks.md#task-summaries) and resume from committed batches.
- when processing pauses for an action request and how to complete it with an allowed status and optional report.
- when a request ID is reused or replaced, how completion continues processing, when to use `--no-continue` and how to retry a failed continuation.
- how to resume independent Codex review with the stored report.
- how to distinguish a rejected batch, including a Codex assessment failure, from skipped decisions for stale tasks and when to scan again.
- how to distinguish scan scope from invalidation across configured policies.
- how scans retain, reactivate and clean up obsolete pending tasks, including how to interpret the removal count.
- how to summarize current tasks across scans, narrow the counts with task filters and interpret zero counts.
- how to query current tasks across scans and request a limited batch in queue order.
- how to restrict queries and summaries to named policies and when they include every configured policy.
- how to [select and order query fields](./cli.md#query-fields), including how to order by an omitted field and interpret a limited result in each protocol.
- which commands ignore configured file restrictions and how to [select stored tasks directly](./cli.md#direct-file-selection) with a fileset expression or paths from standard input.
- which commands allow a matching mode override.
- which base directory applies to each input, how missing paths and empty file lists affect matches, and when standard input can supply a report.
- which endpoint paths and fileset expressions Depmesh checks before reading standard input.
- how the [query frontier](./tasks.md#frontier) differs from the [processing frontier](./processing.md#processing-frontier), how to choose which tasks count as unresolved and how to interpret dependencies through nonmatching tasks.
- how a caller can save a configured result for a pair with a missing file and how the status filter affects the next frontier.
- how to interpret canonical endpoints, stored file states and task IDs in query results.
- how to specify a duration for [result age](./tasks.md#result-age) and preview and delete obsolete results older than that duration.
- how to scope manual updates and deletions with policy names, checked task IDs or `--all` and narrow that scope with filters.
- how to preview a selection, mark results with optional reports, interpret the changed count and return tasks to the queue.
- how marking current tasks by default works with a status filter after a scan and which IDs it skips in a batch.
- when to use `--allow-late` to submit a result by ID, which IDs cause the update to fail and how to inspect a late result separately from the current task.
- how to preview and delete current tasks or select obsolete tasks with `--obsolete`, interpret the removal count and prevent reuse of a deleted result.
- which tasks [`tasks delete-unconfigured`](./cli.md#delete-unconfigured-tasks) removes, including when a policy is temporarily absent.
- how the project root and `--cache-dir` select the shared task database and queue.
- what `cache clean` removes by default, with `--global` and with `--all`.
- missing dependency markers in text output and file state in automation records.
- root discovery and `--config`.
- when configuration loading imports trusted Python modules and when processing invokes them.
- root-anchored project artifact ids.
- access to other skills.

Usage MUST recommend repeating `--task` in one `tasks mark` command to avoid repeated startup costs when reviewed tasks share a new status.
It MUST explain that a supplied report applies to every match and that a failed manual update leaves the entire batch unchanged.

## Configuration fixture

Configuration MUST describe `depmesh.toml`, the configuration root, and the [current configuration syntax](./config.md#toml-structure) using schema-compatible TOML examples.
It MUST explain the following.

- Paired relation IDs and rules with shared variables.
- How to declare and compose [command and Git filesets](./config.md#fileset-sources), which paths they supply and when Depmesh runs them.
- Named policy definitions and their choice of relation direction.
- How to set the default number of concurrent batches with the [top-level `jobs` setting](./config.md#toml-structure).
- How to enable [journal forwarding](./config.md#journal-forwarding) and supply message fields to the command.
- The project-wide [retention period](./config.md#obsolete-pending-retention), its default, duration syntax and effect on late results.
- How to [describe statuses once per project](./config.md#status-definitions) and [choose and order them for each policy](./config.md#policy-statuses).
- How to identify statuses with no accepting processor and distinguish `pending` from results that need further processing.
- How to declare [processors](./config.md#processor-definitions) of each built-in kind, specify batching for automatic processors and configure action request templates and allowed transitions.
- How to select a [Python processor module](./processing.md#python-processor-modules) by name, make it importable and supply its settings and batch operation.
  Explain when Python initialization runs and why the module must be trusted.
- How a `constant` processor changes stored results and reports without assessing files.
- How to set a timeout per batch for either external processor and exchange [command processor](./processing.md#command-processors) input and decisions, including report handling.
- How to configure [`codex_cli` processors](./processing.md#codex-processors) for assessment and independent review, including execution requirements, prompt context, model and reasoning settings, schema enforcement and report handling.
- How to name prerequisite policies and when a prerequisite declares precedence between tasks.
- How to set a policy's [default fileset and endpoint matching mode](./config.md#policy-file-selection) and what happens when either setting is omitted.
- How the matching mode refers to the canonical rule endpoints in either relation direction.
- How the fileset supplies [additional discovery paths](./tasks.md#scan-scope) while the scan covers all pairs.
- How to compare the tasks selected for processing with the full scan using CLI commands.
- The case-sensitive [identifier syntax](./config.md#identifier-syntax) and the separate rules for [fileset names](./config.md#filesets).
- The selection expression language, fileset composition, and the forms permitted in fileset definitions and rule endpoints.
- Unambiguous matching for overlapping selections.
- Member properties scoped to a fileset and the built-in identity selector.
- Constant and derived property definitions, including glob captures and required and optional template references.
- Optional bindings and the distinct meanings of missing properties, empty strings, and unbound names.

The fixture SHOULD show how a minimal configuration builds on the generated starter and how to validate configuration changes using CLI commands.

## Initialization fixture

Initialization MUST explain:

- creation of `depmesh.toml` with `depmesh -p llm init`.
- no overwrite.
- `--config` target/root selection.
- configuration-only creation.
- the [starter configuration](./cli.md#init-command).
- choosing semantic filesets before writing relation rules.

It SHOULD help agents identify project-specific relations beyond the starter's `governs` relation.
It SHOULD show how to choose which files a rule connects and verify a representative pair in both query directions.
Guidance on relation descriptions SHOULD focus on the returned files and the queried artifact's role.
`artifact` SHOULD be the default term for the queried file.
Use a more specific role for that file when the description calls the returned files artifacts.
Examples SHOULD include governance and predictable test mapping.

## Migration index

The `migrations` fixture MUST explain when to migrate.
It MUST direct agents to `depmesh -p llm skill configuration` for the supported configuration version and MUST NOT state that version itself.
If `version` is missing or invalid, the fixture MUST tell agents to confirm the starting version before choosing a step.
It MUST list every [migration step](#migration-steps) in ascending order with its source version, target version, and command.
It MUST leave version-specific syntax and conversion details to the individual steps.
It MUST require agents to apply all intervening steps in order, even when the installed Depmesh cannot validate intermediate versions.
It MUST direct agents to stop if a step is unavailable and to upgrade Depmesh if the file uses a newer version.

Migration succeeds when the project retains its intended dependency relationships.
The index MUST require agents to preserve a recoverable original and record expected results before editing.
It MUST require checking the final configuration, including relation IDs and descriptions, representative queries in both directions, and expected exclusions.
It MUST require agents to report intentional changes and unresolved differences.

## Migration steps

Each step MUST explain the transformation between its two configuration versions independently of later configuration syntax.
Updates to historical steps MUST preserve the meaning of that transition.
Steps MUST identify cases requiring a developer decision and respect the [configuration authoring rules](./config.md#configuration-authoring).

The version 1 to 2 step MUST show complete before-and-after examples for specification governance and module-to-test mapping.
It MUST explain how to convert directional rules to paired relations over named filesets and how to replace capture-based output templates with properties and shared variables.
It MUST address asymmetric directions, overlapping predicates, missing dependencies, and the lack of general equivalents for regular expressions and command sources.

The version 2 to 3 step MUST explain which identifiers need renaming and when changing only the version is sufficient.
It MUST show how to update declarations and references while preserving both query directions and property selection.
It MUST explain that version 2 had no policies and that adding policies in version 3 is optional.
