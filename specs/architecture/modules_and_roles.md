# Depmesh modules and roles

## Goal of the document

This document describes Depmesh's package layout, roles, and dependency rules.

## Scope

This specification applies to Python source files under `./depmesh/`, their import boundaries, and ownership of packaged skill and configuration resources.
Observable behavior and repository utility code outside the application package are out of scope.

## File and package layout

The layout follows `./specs/programming/modules_and_roles.md`.
All Depmesh application code MUST belong under `./depmesh/`.
Each declared module MUST use the Python package whose source path corresponds to its fully qualified module name.

## Modules

The `depmesh` root module owns application startup and package-wide test setup.
The following modules are its direct children.

- `depmesh.core` owns project error bases and domain-independent utilities.
- `depmesh.domain` owns universal Depmesh concepts and pure shared logic.
  It owns the shared fileset name, file state and file digest types.
  It MUST NOT contain narrower subsystem concepts merely because multiple modules use them.
  It MUST remain independent of subsystem rules, configuration and workspace specifics, and CLI and rendering concerns.
- `depmesh.discovery` owns relations, their rules, and dependency queries.
  For one relation, it enumerates paths from rule endpoints and separately discovers canonical source and target pairs from supplied paths.
  It also verifies whether two explicitly supplied endpoints still match a rule.
  These operations MUST remain independent of policies and their endpoint matching modes.
  These operations MUST share the invocation's fileset cache.
- `depmesh.policies` owns policy definitions, including the default fileset and endpoint matching mode.
  Each policy definition owns its [ordered list of allowed statuses](../behavior/config.md#policy-statuses) and named processors.
  It owns the shared processor configuration model and [processor kind resolution](../behavior/config.md#processor-definitions).
  It MUST resolve each configured module and use its model to validate the settings without invoking the processor.
  It MUST validate [processor transitions](../behavior/config.md#processor-transitions) and action request templates using only the definition.
  It owns the checked action request ID, the decision presented to the caller and the processing options shared by scheduling and storage.
  For a given status it MUST return the processor accepting it, or no processor.
  It MUST represent the immutable task identity and the integer task ID as distinct types.
  It owns the shared types for task query scope, stored task details, per-task updates and filters on stored values.
  It defines the positive duration type that the configuration schema MUST use for [obsolete pending retention](../behavior/config.md#obsolete-pending-retention) and [processor timeouts](../behavior/config.md#processor-definitions).
  The CLI MUST use the same type for [`--older-than`](../behavior/cli.md#task-filters) and [`--soft-stop-after`](../behavior/cli.md#process-tasks).
  It defines the [query fields](../behavior/cli.md#query-fields) and their values for both ordering and projection.
  It validates each policy's references to [project-wide status definitions](../behavior/config.md#status-definitions).
  It also validates references to relations, other policies and filesets.
  It applies the endpoint matching mode to the canonical source and target paths.
  Pair matching MUST depend only on the resolved file selection and the two supplied paths.
- `depmesh.expressions` owns the syntax of selection and rule expressions and parses them into typed selections from `depmesh.filesets`.
  It MUST remain independent of rule declarations, workspace loading, and filesystem access.
- `depmesh.filesets` owns named filesets, selection expressions, bindings, property definitions and resolution, membership, and member discovery.
  It owns [command and Git sources](../behavior/config.md#fileset-sources), their execution and the shared fileset cache.
  It parses lists of paths using `llm_tool_cli.paths` for normalization.
  It computes file digests for supplied project paths using the same eligibility rules as file state queries.
  It MUST inspect file state without reading file contents.
  It MUST remain independent of relation rules, workspace loading, and CLI and rendering concerns.
- `depmesh.workspace` owns the configuration schema, workspace compilation, and the starter configuration under `depmesh/workspace/fixtures/`.
  The compiled workspace MUST supply the project's [default job count](../behavior/config.md#toml-structure) and [retention period](../behavior/config.md#obsolete-pending-retention).
  It [selects policies by name](../behavior/config.md#selecting-policies-by-name) using the compiled workspace's policy definitions.
  It MUST validate [member listing](../behavior/cli.md#list-members) and [direct selection](../behavior/cli.md#direct-file-selection) expressions against the same catalog without evaluating fileset sources.
  The compiled workspace MUST resolve either configured ID to the canonical relation without exposing its lookup table.
  It MUST supply each requested policy's description and canonical relation direction for task queries.
  It MUST expose both directions and their optional descriptions as a read-only mapping keyed by relation ID.
- `depmesh.tasks` owns the task lifecycle in the active workspace.
  It combines policy selection from `depmesh.workspace` with member discovery from `depmesh.filesets` independently of pair discovery.
  It MUST share the immutable path set across policies using the same fileset.
  Unrestricted selection MUST work without an active fileset cache.
  For [direct file selection](../behavior/tasks.md#direct-file-selection), it uses the workspace to validate fileset expressions and applies any file and matching overrides independently to each participating policy.
  It MUST resolve selections before requesting tasks from `depmesh.storage`.
  Only the [incremental scan](../behavior/tasks.md) discovers pairs and reconciles stored file versions.
  The scan determines which stored pairs and additional paths to examine.
  For each participating policy, it uses `depmesh.discovery` to discover the entire relation and any pairs found from additional selected paths.
  It MUST reuse the invocation's fileset cache across file selection and pair discovery for all participating policies.
  It coordinates file digest reads across policies and constructs task identities from canonical pairs.
  Pair discovery and file observation MUST remain independent of persistence.
  The scan decides which tasks to invalidate or reuse and which new tasks to queue in which order.
  It MUST supply the configured policy names and the [retention](../behavior/tasks.md#retention-of-obsolete-pending-tasks) cutoff to storage with the scan changes.
  It MUST submit all task changes together and return typed [scan statistics](../behavior/tasks.md#scan-statistics) only after success.
  [Task summaries](../behavior/tasks.md#task-summaries) MUST share task selection with queries of current tasks.
  The module MUST preserve the participating policies in declaration order, including those with no matching tasks.
  [Task queries](../behavior/tasks.md#task-queries) select visible tasks, apply any resolved pair selection and determine default or explicit processing order before limiting the results.
  Frontier queries and the [processing frontier](../behavior/processing.md#processing-frontier) MUST share current task selection, [precedence](../behavior/tasks.md#frontier) and default ordering.
  The module MUST derive precedence from the active policy definitions and the endpoints of all visible current tasks.
  It MUST restrict the unresolved tasks to the frontier before determining processing order.
  For processing, it MUST use each policy's definition to select unresolved tasks and return each with its accepting processor.
  It MUST supply the selected and unresolved task counts from the same selection as the processing frontier.
  It MUST load reports only for tasks with results on the processing frontier.
  For task queries, the caller's filters alone determine which tasks are unresolved.
  If ordering uses `report`, the module MUST request reports for matches with results after any frontier restriction and before ordering, even when output omits `report`.
  Otherwise, it MUST request reports only for tasks with results remaining after ordering and any limit, and only when output includes `report`.
  It MUST request the needed reports in one batch and reuse them when ordering and output both need them.
  Manual [result updates](../behavior/tasks.md#recording-results) MUST share task selection with queries.
  By default, the module MUST treat IDs as ordinary filters on current tasks.
  When the caller allows late results, the module MUST validate explicit task IDs and restrict late results to explicitly identified obsolete pending tasks.
  For manual updates, the module MUST validate allowed statuses and return the changed task count only after success.
  For automatic updates, it MUST accept validated decisions for the current batch under the project's writer lock.
  It MUST [verify processor decisions](../behavior/processing.md#verifying-processor-decisions) using file digests from `depmesh.filesets` and stored identities from `depmesh.storage`.
  It MUST issue the selected [action request](../behavior/processing.md#action-requests) with its processing options.
  For completion, it MUST select the request's task, validate the current processor and transition, and return the committed count and inputs for continuation.
  All update paths MUST share report handling and submit only changed results together.
  [Filtered deletion](../behavior/tasks.md#deleting-tasks) MUST share task selection with queries and request the same current or obsolete tasks.
  For deletion limited to hidden tasks, the module MUST supply the complete set of configured policy names to preserve.
  The module MUST remain independent of command invocation, output and database representation.
- `depmesh.lib` owns built-in implementations of the [processor module interface](../behavior/processing.md#python-processor-modules) under `depmesh.lib.processors`.
  Each built-in processor MUST define its configuration model and batch operation in its own Python module.
  These modules own the [command exchange](../behavior/processing.md#command-processors) and the [Codex prompt, batch schema and final message](../behavior/processing.md#codex-processors).
  The external processors MUST share subprocess execution and timeout handling.
- `depmesh.processing` owns [scheduling](../behavior/processing.md#scheduling), work bounds, batch selection, processor execution and selection of the first action request.
  It MUST use the active policy definitions from `depmesh.workspace` and the processor definitions from `depmesh.policies`.
  It MUST dispatch all automatic processors through a single entry point in `depmesh.processing.processors` using the same module resolution as configuration loading.
  It owns the shared decision model and MUST validate each complete response against the dispatched tasks and allowed outputs.
  It MUST remain independent of storage, CLI invocation and output projection.
  A single coordinator MUST enforce the concurrency limit and work bounds across all selected policies.
  The coordinator MUST submit [processing progress](../behavior/processing.md#processing-journal) through shared output independently of the selected protocol.
  It MUST run any requested scan, obtain the processing frontier and commit each batch through `depmesh.tasks`.
  Concurrent processor calls MUST return decisions or failures to the coordinator without accessing the task database.
- `depmesh.storage` owns the [task database](./storage.md), including cache access and transactions.
  It resolves outstanding requests by ID for completion.
  It reads stored pairs and tasks and applies the task changes requested by its caller.
  It MUST apply different statuses and reports by task ID in a single transaction.
  It cleans up obsolete pending tasks after applying the scan changes in the same transaction and returns the removal count.
  It supplies reports separately by task ID.
  It deletes matching tasks or tasks outside a supplied set of policies and returns the committed removal count.
  It counts matching current tasks by policy and status.
  It supplies current task IDs and canonical endpoints by policy without storing or computing precedence.
  It MUST remain independent of `depmesh.tasks`, the active workspace, CLI and output.
- `depmesh.protocol` owns dependency, relation, policy, fileset and task cells and their application-specific projections.
  It MUST apply any [field selection](../behavior/tasks.md#task-contents) when projecting query results in each protocol.
- `depmesh.runtime` owns command-level input normalization, relation selection, cross-input aggregation and ordering, result-cell submission, and relation and policy listings.
  It MUST use the compiled workspace's policy selection for the [policy listing](../behavior/cli.md#policies-command).
  It coordinates fileset listing, member discovery and inspection.
  It invokes `depmesh.tasks` and orders statuses for both scan statistics and task summaries.
  It MUST reuse one resolved selection for the optional scan, processing and the resulting task summary.
  It invokes `depmesh.processing` and supplies the processing result, summary and any action request to `depmesh.protocol`.
  It MUST use the same processing operation for initial calls and automatic continuation after a committed action request.
  It MUST journal issued requests, committed decisions and final processing outcomes, including expected failures.
  For task queries it passes the requested ordering and field selection to `depmesh.tasks`.
  It supplies the returned tasks, their active policy and canonical relation descriptions and any field selection to `depmesh.protocol`.
  It normalizes the shared task filters, including source and target paths, and submits acknowledgements for result updates and deletions.
  It MUST NOT access storage directly.
  It MUST NOT parse CLI arguments, select the output protocol, or write output.
- `depmesh.skills` owns skill document definitions and packaged Markdown under `depmesh/skills/fixtures/`.
- `depmesh.cli` owns argument parsing, reading reports or file lists from standard input, runtime invocation, and integration with shared output and error handling.
  It MUST check supplied policy names against the compiled workspace before reading standard input.
  It MUST obtain normalized endpoint filters from `depmesh.runtime` before reading standard input and check any fileset expression against the workspace before reading a report.
  It MUST validate field lists for ordering and projection before consuming selection input.
  It MUST validate [processing bounds and the job count](../behavior/cli.md#process-tasks) before consuming selection input.
  It MUST validate the choice of input before reading standard input and use the path list parser from `depmesh.filesets`.

The `depmesh.filesets.selections` package is an internal component family owned directly by `depmesh.filesets`, not a separate architectural module.

The `depmesh.processing.processors` and `depmesh.lib.processors` packages belong to their respective parent modules.
Configured processor modules MUST be loaded by name without a registry or static imports of individual implementations by policies or scheduling code.

## Roles

Role placement paths are relative to the root of the most specific owning module.

- **Tests** — Python files below directories named `tests` and pytest `conftest.py` files contain tests or test support code.
- **Entities** — `entities.py` files outside test directories define the module's types, entities, and semantic values.
- **Errors** — `errors.py` directly inside a declared module defines its error models and internal exceptions, following `./specs/architecture/errors.md`.
- **Public** — `__init__.py`, `application.py`, `query.py`, `cells.py`, and `commands.py` directly inside a declared module expose module-specific interfaces.
  Python modules directly under `depmesh.lib.processors` that implement the processor module interface also have this role and expose `Config` and `run`.
- **Database Access** — `database.py`, `records.py`, and `migrations.py` in `depmesh.storage` own database setup, queries, writes and migrations.
  Only standalone functions in this role MAY execute SQL in production.
  Task operations MUST obtain the database from the active context.
  Migration callbacks receive the database from `sqlite-utils`.
- **Private** — All other Python files contain implementation or initialization code for their owning module.

Depmesh follows the DTO-centric architecture in `./specs/programming/dto.md`.

A rich domain entity owns application operations or state transitions beyond pure operations on its fields.
Introducing a rich domain entity or converting a DTO into one MUST have explicit developer approval before implementation.

## Permitted module and role pairs

Every declared module MAY contain files with the Public, Private, and Tests roles.

- `policies`, `tasks`, `cli`, `domain`, `discovery`, `filesets`, `processing`, `storage`, `workspace`, and `skills` MAY also use Entities.
- `policies`, `tasks`, `cli`, `core`, `discovery`, `domain`, `filesets`, `processing`, and `storage` MAY also use Errors.
- `storage` MAY also use Database Access.

## Dependencies and public interfaces

These rules apply to direct Python imports, including imports used only for static type checking.

### Public interfaces

Cross-module production imports MUST use files with the Public or Errors role or module-root `entities.py` files.
These interfaces expose definitions owned by their module, not incidental imports or private implementation details.
Other production files MAY be imported only within their owning module.
An explicit `__all__` re-export is a documented facade at the file's declared visibility.
Named imports follow `./specs/python/language.md`.
The existing `depmesh.protocol.SkillDocument` facade exposes the definition owned by `depmesh.skills.entities`.

The `tests.make`, `tests.helpers`, and `tests.fixtures` submodules are interfaces for test-only reuse, subject to module dependency rules.
Production code MUST NOT import test code.

### Role dependencies

Within the same module, imports between files with the same role are allowed.
Files with any role MAY import files with the Public or Private role.
Files with the Public or Private role MAY import files with any role except Tests.
Other same-module imports are allowed only in the following directions.

- Database Access — Entities, Errors.
- Entities — Errors.
- Errors — Entities.
- Tests — all roles.

## Module kinds

### Definitions

- **Edge modules** adapt external invocations to application operations.
- **Coordination modules** combine lower-level capabilities to perform complete application operations.
- **Projection modules** convert application results into external representations without delivering them.
- **Domain-level modules** implement application capabilities independently of command invocation and output projection.
- **Foundational modules** provide shared technical infrastructure, universal domain concepts, or independent supporting definitions and resources.

### Membership

The following kinds are ordered from the highest to the lowest dependency layer.

- Edge — `depmesh.cli`.
- Coordination — `depmesh.runtime`.
- Projection — `depmesh.protocol`.
- Domain-level — `depmesh.workspace`, `depmesh.processing`, `depmesh.lib`, `depmesh.tasks`, `depmesh.storage`, `depmesh.discovery`, `depmesh.policies`, `depmesh.expressions`, and `depmesh.filesets`.
- Foundational — `depmesh.domain`, `depmesh.skills`, and `depmesh.core`.

The root startup module `depmesh` is outside the declared kinds and follows the explicit startup dependency rule below.

## Module dependencies

Module dependencies MUST go to a module of the same kind or a lower kind, subject to the public-interface and role rules.
Every permitted direct module dependency MUST be declared explicitly in `tach.toml`.
Tach MUST enforce the declared module paths and dependency directions.
The layers in `tach.toml` MUST preserve the order between module kinds and MAY define finer dependency layers within a kind.
The domain-level modules MUST share one layer.

**Exception** The dependency of `depmesh.filesets` on `depmesh.workspace` for access to the active workspace MAY form the following cycles under the acyclicity requirement in `./specs/programming/modules_and_roles.md`.

- `filesets → workspace → filesets`
- `filesets → workspace → discovery → filesets`
- `filesets → workspace → expressions → filesets`

Production code in the startup module MAY depend only on `depmesh.cli`.
Tach represents its `__main__.py` separately as `depmesh.__main__`.
Other modules MUST NOT depend on the startup module.

## Integration with llm-tool-cli

Depmesh MUST directly use the reusable `llm_tool_cli` infrastructure, following the applicable consumer contracts in `specs/architecture/modules_layout.md` in `llm-tool-cli`.
Depmesh MUST NOT duplicate these facilities or introduce wrappers that merely forward shared calls.
Depmesh MUST directly use `llm_tool_cli.core.entities.BaseEntity` as the shared base class under the Pydantic DTO foundation in `./specs/python/libs/pydantic.dto_foundation.md`.

CLI code MUST directly use shared application construction, command scope, project discovery and configuration loading.
The configuration schema MUST use the shared journal configuration.
The CLI MUST bind the configured journal processor through shared output for the command lifetime.
The skill, version, initialization and cache cleanup commands MUST use the corresponding shared registration functions.
Storage MUST use the cache in `llm_tool_cli.runtime` to access the active project's entry and writer lock.
Depmesh supplies the identity, document definitions, schema, and template defined by its own specifications.

Command-facing runtime operations MUST submit complete logic cells directly to shared output and return `Result[None]` when no other value is useful.
Internal discovery, task and workspace APIs MAY return typed data.
CLI code MUST NOT query rules, aggregate results, inspect cell payloads or warning storage, or assemble domain payloads.

Logic cells MUST carry projection data without runtime-state reads or output writes.
Prepared content with identical payloads across protocols MUST use shared content cells that prohibit journaling.
Dependency-result, relation and task cells MUST prohibit journal delivery in their types and construction and MUST NOT implement journal record conversion.
Only `depmesh.protocol` and `depmesh.cli` MAY depend on protocol-specific formatter implementations; constructing typed logic cells is not such formatting.

Tests of output-producing domain code MUST use a fresh function-scoped collecting emitter and restore the previous emitter scope.
CLI tests MUST use the setup and finalization provided by `llm_tool_cli` without resetting application buffers themselves.
Tests SHOULD reuse the automation payload and error assertion helpers provided by `llm_tool_cli` when applicable.

The workspace MUST use shared strict version validation.
It MUST compile the validated configuration loaded from the active project.
Compiled workspaces MUST contain relations with their compiled rules, independent of the input file shape and without copies of the active project path or root.
Compiled workspaces MUST retain each policy definition by name, including the relation ID as declared.
They MUST supply the [project-wide status descriptions](../behavior/config.md#status-definitions).
They MUST preserve the order of each policy's status list and named processors.
Each configuration-dependent command MUST bind one compiled workspace through a shared context value.
The workspace binding MUST remain active through command execution and output finalization.
Runtime access to the compiled workspace and its catalog definitions MUST go through the active binding.
Runtime query operations MUST read the active project root from shared project settings.

Each configuration-dependent command MUST bind one fresh fileset cache through a shared context value for the lifetime of the active workspace.
The cache MUST remain separate from the compiled workspace.
It MUST reuse each named fileset's enumeration across the invocation, including [source failures](../behavior/config.md#source-execution).
It MUST cache individual membership results by fileset name and path.
It MUST share file states by path across filesets, including observations from glob enumeration.
Checking a supplied path MUST NOT require inspecting unrelated paths returned by a command or Git.
File digest reads MUST observe the filesystem independently of cached file states.

Each configuration-dependent command MUST bind fresh storage state for the lifetime of the workspace.
The CLI MUST indicate whether the command can write tasks.
The state owns the lazy connection, writer lock and catalog described in [storage](./storage.md).

The filesets module MUST use `llm_tool_cli.paths` for path processing, glob matching, and file enumeration.
It MUST use shared capture validation during schema loading.
