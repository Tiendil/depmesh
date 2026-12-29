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
- canonical and reverse relation queries.
- listing filesets, enumerating members and inspecting artifact memberships, including which commands can run external sources.
- how to [scan all pairs of participating checks](./cli.md#scan-check-pairs), filter checks by name and relation and interpret the per-check counts and totals.
- when a scan evaluates filesets, queues work and reuses results without running checkers.
- how to [process current records](./cli.md#process-check-records) from earlier scans or refresh all pairs first with `--scan`.
- how to override the files and policy for processing independently, limit work and resume automatic cycles safely.
- how `--jobs` limits concurrent batches, when newly eligible records can start and how work bounds apply to active batches.
- how `--launch-window` limits new batches, when it starts and how to resume work after it expires.
- how completion order can affect work before a stop, which results are saved and how concurrent failures are reported.
- how to interpret work counts and frontier size alongside the [record summary](./check_records.md#record-summaries) and resume from committed batches.
- when processing pauses for an action request and how to complete it with an allowed status and optional report.
- when a request ID is reused or replaced, how completion continues processing, when to use `--no-continue` and how to retry a failed continuation.
- how to resume independent Codex review with the stored report.
- how to distinguish a rejected batch, including a Codex assessment failure, from skipped decisions for stale records and when to scan again.
- how to distinguish scan scope from invalidation across configured checks.
- how scans retain, reactivate and clean up obsolete pending records, including how to interpret the removal count.
- how to summarize current records across scans, narrow the counts with record filters and interpret zero counts.
- how to query current records across scans and request a limited batch in queue order.
- how to [select and order query fields](./cli.md#query-fields), including how to order by an omitted field and interpret a limited result in each protocol.
- how to [select stored records directly](./cli.md#direct-file-selection) by paths, directory, named fileset or standard input and override each check's policy for matching canonical endpoints.
- which base directory applies to each input, how missing paths and empty file lists affect matches, and when standard input can supply a report.
- how to request the [frontier](./check_records.md#frontier), choose which records count as unresolved and interpret dependencies through nonmatching records.
- how a caller can record a configured result for a pair with a missing file and how the status filter affects the next frontier.
- how to interpret canonical endpoints, stored file states and record IDs in query results.
- how to specify a duration for [result age](./check_records.md#result-age) and preview and delete obsolete results older than that duration.
- how to preview a selection, mark results with optional reports, interpret the changed count and return records to the queue.
- how to record a late result by ID and inspect it separately from the current record.
- how to use `--if-current` after a scan, combine it with a status filter and interpret skipped IDs in a batch.
- how to preview and delete current or obsolete records, interpret the removal count and prevent reuse of a deleted result.
- which records `checks delete --unconfigured` removes, including when a check is temporarily absent.
- how to use the required `--context` on every check command and how contexts isolate records within a project and cache.
- how project roots and `--cache-dir` select the database shared by those contexts.
- how to list [check contexts](./cli.md#context-command), interpret their record counts and delete one context, including hidden and obsolete records.
- what `cache clean` removes by default, with `--global` and with `--all`.
- missing dependency markers in text output and file state in automation records.
- root discovery and `--config`.
- when configuration loading imports trusted Python modules and when processing invokes them.
- root-anchored project artifact ids.
- access to other skills.

Usage MUST recommend repeating `--record` in one `checks mark` command to avoid repeated startup costs when reviewed records share a new status.
It MUST explain that a supplied report applies to every match and that a failed manual update leaves the entire batch unchanged.

## Configuration fixture

Configuration MUST describe `depmesh.toml`, the configuration root, and the [current configuration syntax](./config.md#toml-structure) using schema-compatible TOML examples.
It MUST explain the following.

- Paired relation IDs and rules with shared variables.
- How to declare and compose [command and Git filesets](./config.md#fileset-sources), which paths they supply and when Depmesh runs them.
- Named check definitions and their choice of relation direction.
- The project-wide [retention period](./config.md#obsolete-pending-retention), its default, duration syntax and effect on late results.
- How to describe statuses in declaration order, identify statuses with no accepting processor and distinguish `pending` from results that need further assessment.
- How to declare [processors](./config.md#processor-definitions) of each built-in kind, specify batching for automatic processors and configure action request templates and allowed transitions.
- How to select a [Python processor module](./processing.md#python-processor-modules) by name, make it importable and supply its settings and batch operation.
  Explain when Python initialization runs and why the module must be trusted.
- How a `constant` processor changes stored results and reports without assessing files.
- How to set a timeout per batch for either external processor and exchange [command processor](./processing.md#command-processors) input and decisions, including report handling.
- How to configure [`codex_cli` processors](./processing.md#codex-processors) for assessment and independent review, including execution requirements, prompt context, model and reasoning settings, schema enforcement and report handling.
- How to name prerequisite checks and when a prerequisite declares precedence between assessments.
- How to set a check's [default fileset and pair selection policy](./config.md#check-file-selection) and what happens when either setting is omitted.
- How the policy refers to the canonical rule endpoints in either relation direction.
- How the fileset supplies [additional discovery paths](./check_records.md#scan-scope) while the scan covers all pairs.
- How to compare the records selected for processing with the full scan using CLI commands.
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
It SHOULD show how to choose which files a rule connects and check a representative pair in both query directions.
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
It MUST explain that version 2 had no checks and that adding checks in version 3 is optional.
