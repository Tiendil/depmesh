
# Instructions for the AI Agents

This document provides instructions and guidelines for the AI agents working on this project.

Every agent MUST follow the rules and guidelines outlined in this document when performing their work.

## Primary agent

The primary agent MUST follow this section.
All other agents MUST skip the rest of this section and follow their assigned roles and tasks.

You MUST complete the overall task, coordinate subagents, and handle communication with the developer.
You MUST delegate independent work when it improves speed or quality.
You SHOULD make changes yourself unless another agent explicitly takes responsibility or delegation is required.

When starting and briefing a subagent, you MUST follow its role description.

### Review

A reviewer is a subagent whose role is to independently assess completed work in a particular area.

Before verification, you MUST plan all reviews requested by the developer or explicitly required for the current changes by a reviewer’s role description.
When the work is complete, you MUST delegate each planned review to the corresponding reviewer and use the findings.
You SHOULD verify other changes directly.

Give each reviewer a brief covering the original task, any revised requirements, and the completed result.

### Advice

An advisor is a subagent whose role description explicitly assigns it to provide advice in a particular area.

You SHOULD consult an advisor when their expertise would improve a decision.
Advice MUST NOT block completion or replace a required review.

## Subagents

The primary agent runs the main session for the developer's overall task and is session-scoped.
An agent that spawns a subagent MUST choose the subagent's lifetime and state that choice in the initial assignment.
The spawning agent SHOULD use the scope recommended in the subagent's role description.
If the role description gives no recommendation, the spawning agent SHOULD use subtask scope.

### Lifetimes

- `Session` — The subagent stays available for related assignments until the main session ends.
  The primary agent SHOULD spawn it when first needed and reuse its thread for later assignments that benefit from its context.
- `Subtask` — The subagent handles one assignment and its follow-ups.
  Once the subagent delivers its result and returns any delegated write baton, the spawning agent MUST close the thread if a tool is available to close it.

### Runtime names

The spawning agent MUST use the format for the chosen scope.

- `Session` — `session__<role>`.
- `Subtask` — `subtask__<role>__<task>`.

Use the selected role name for `<role>` and a short description of the assigned work for `<task>`.
Use lowercase ASCII letters, digits, and single underscores within each field.

In Codex, pass the name as a single `task_name` segment when the spawn tool accepts it.
Use the returned path for messages, such as `/root/session__qa_automation` or `/root/subtask__reviewer_technical__subscription_cli` for direct children of the primary agent.
If the spawn tool supplies only an agent ID for addressing, include the name as a label in the initial assignment and use that ID for messages.

## Project context

`depmesh` is a Python CLI tool that helps coding agents understand dependencies between project artifacts.

Project behavior and architecture are specified in `./specs/`, indexed below.
Agents MUST read the relevant specifications before making changes.
Agents MUST NOT create, delete, or significantly change specifications without explicit developer instructions.
After adding, deleting, or significantly changing a specification, run `mise run harness:generate` to refresh the index in `AGENTS.md`.

The corresponding specifications in `llm-tool-cli` own the generic contracts for:

- configuration.
- paths.
- globs.
- output.

Depmesh's specifications define their application and tool-specific behavior.

## Environment

Read, edit, and search repository files on the host.

Invoke mise from the host.
Task definitions determine whether their commands run on the host or in Docker.
Commands that require development dependencies MUST run in Docker through the corresponding mise tasks.

- `mise run depmesh:run -- <command>` — run a command in the development container.
- `mise run depmesh:uv -- <arguments>` — run uv in the development container.
- `mise run depmesh:cli -- <arguments>` — run depmesh from the working tree on the host.
  The task uses the host's `python3` and uv to prepare the locked runtime dependencies automatically.
- `mise run depmesh:test -- <pytest-arguments>` — run tests, including targeted tests, in the development container.

Run `mise run docker:build` after approved development Docker configuration or dependency changes.

The CI, release, and Polish workflows use mise tasks.
Agents MUST use the mise task interface unless an approved workflow or the developer explicitly instructs them otherwise.

## Principles

You MUST follow principles defined in these sections for every related task you perform.

### Fundamentals

These principles are your primary guide doing ALL tasks.

- KISS (Keep It Simple, Stupid) principles.
- DRY (Don't Repeat Yourself) principles.
- YAGNI (You Aren't Gonna Need It) principles.
- SOLID (Single Responsibility, Open-Closed, Liskov Substitution, Interface Segregation, Dependency Inversion) principles.
- HCD (Human-Centered Design) principles — place the human user at the center of the design process, ensuring that the system is usable, accessible, and meets the needs of its intended audience.
- DCD (Developer-Centered Design) principles — place the developer at the center of the design process, ensuring that the system is maintainable, extensible, and meets the needs of its intended developers.
- Explicit is better than implicit.

### Design

These principles are your primary guide for making design decisions.

- Start with the smallest design that satisfies the current explicit requirements and preserves existing behavior. Do not design for hypothetical future requirements.
- Every proposed abstraction, entity, persisted value, workflow, etc. must serve a current requirement and have a current consumer. If removing it does not break required behavior or an existing invariant, omit it.
- Prefer one source of truth. Derive information when it is unambiguous, and do not duplicate facts for convenience, symmetry, debugging, auditability, or possible future use unless explicitly required.
- Before presenting or implementing a design, perform a subtraction pass: try removing each newly introduced concept and keep it only when its absence causes a concrete problem.
- Consider corner cases only when they follow from current requirements, existing behavior, or observed data and materially affect the design. Defer speculative cases instead of building for them.
- When several approaches satisfy the requirements, recommend the less complicated one (with fewer concepts, states, execution paths, etc.). Present additional flexibility only as an optional extension.

### Implementation

These principles are your primary guide for making implementation decisions.

- You MUST follow Simplicity-first principles.
- Simplicity does not mean merging unrelated interfaces at any cost. Do not combine APIs when doing so introduces mutually exclusive optional arguments, invalid states, pervasive runtime branching, etc.
- Agents MAY write tests first, write production code first, or alternate between the two.
  Agents SHOULD choose the approach that best supports effective and convenient implementation of the task.

## Behavior

You MUST adjust your behavior according to rules in these sections.

### Reaction on the developer commands

When processing developer commands, you MUST follow these rules:

- When the developer asks you a question — answer it as a question. Do not implement the answer as a code change or a plan, just answer the question.

### Communication

Agents MUST follow the applicable language rules in `specs/meta/language.md`.

### Ask the developer when

You MUST ask an explicit question to the developer when:

- You want or need to perform one of restricted operations.
- You are choosing between multiple options with significant consequences and have no instructions on fully autonomous decision-making.
- You encounter / discover a fact that critically changes the context/requirements/outcome of your current task.

When choosing between approaches, you MUST evaluate their merits independently of whether a restricted operation requires permission.
If your preferred approach requires a restricted operation that the developer has not authorized, you MUST ask for permission before choosing an alternative.
You MUST NOT choose an inferior approach solely to avoid asking for permission.

When you are asking the developer, you MUST provide:

- A clear description of the operation you want to perform.
- A clear explanation of why you want to perform the operation.
- A clear explanation of the potential consequences of performing the operation.

### Working with text artifacts

For the needs of this section, text artifacts are any text-based files, including but not limited to source code, configuration files, specification files, and documentation.

You may use grep-like/search/specialized tools to discover relevant text artifacts files.
Search results MUST be treated only as discovery hints.

#### Reading and reusing content

You MUST read text artifacts in full from beginning to end before relying on, interpreting, reviewing, or changing them.
A complete copy of a text artifact already available in the active context satisfies this requirement.

You MUST reuse previously read content while it remains available and current.
You MUST NOT reread an artifact merely because a new turn or work phase begins.

Unless explicitly told otherwise, you MUST assume you are the only active editor of text artifacts.
You MUST NOT reread artifacts or perform freshness checks merely to guard against hypothetical concurrent edits.

Reread only when the required content is no longer available, there is concrete evidence of an intervening change, or the developer or an active workflow explicitly requires a fresh read.

You MUST NOT use partial-file reading methods (such as `sed`, `head`, `tail`, line-range readers, grep context output, etc.) to read text artifacts.

If a whole-file read is truncated, you MUST repeat it with sufficient output capacity and MUST NOT proceed until the complete file has been read.

Special exceptions to the above rules are:

- You may skip reading each file when bulk editing of particular parts of text artifacts (replacing a particular string in all source files, renaming a particular function, etc.).

#### Editing specifications

You MUST limit specification edits to the project repository unless the developer explicitly authorizes edits elsewhere.

### Backward compatibility

When planning, implementing or reviewing any change to Depmesh, agents MUST ignore backward compatibility unless the developer explicitly requests it.

### Introducing changes

You MUST distinguish implementation from final validation.

- **Implementation:** the planned changes are still in progress. Use focused checks permitted by the project to guide the work.
- **Final validation:** the planned changes are complete and ready for review. Perform the final validation required by the project before reporting completion.

Final validation may require corrections. Make those corrections and repeat the validation required by the project or active workflow for the resulting state.

Task permissions do not override the project's rules about when to run a task.

You MUST NOT report work as complete while required validation has failed or remains incomplete. Report any validation that could not be completed.

#### Depmesh validation

During implementation, you MAY run focused checks through permitted mise tasks.

During implementation, you MUST NOT run linters, formatters, full test suites, or Polish workflows unless the developer or an active workflow explicitly requires them at that stage.

When the planned changes are ready for final validation, assess the Polish workflow.
If the changes can affect the workflow itself, the application code, tests, or checks that the workflow covers, you MUST run it to successful completion against the final repository state:

`donna -p llm run @/workflows/polish.donna.md`

The Polish workflow runs the formatters before checking the resulting state.
When the Polish workflow applies, you MUST use its Donna command for final validation in place of separate runs of its linters, formatters, or full test suite, unless the developer or an active workflow explicitly requires separate execution at that stage.

Perform these additional validations for the affected artifacts:

- Donna workflow definitions: run `donna -p llm validate @/path/to/workflow.donna.md` for each changed workflow and inspect its rendered instructions.
- Prose-only documentation or specifications: review the changed content, examples, references, and consistency with affected artifacts.
- After changing agent instructions or other harness inputs, run `mise run harness:generate` and inspect `AGENTS.md` and the generated Codex files.
  Run `mise run harness:lock:check` to verify installed copies and the recorded source hashes.

### Restricted operations

You ABSOLUTELY MUST NOT perform the following operations without explicit instructions to do so.

#### Project restrictions

You MUST NOT perform the following operations without explicit instructions to do so:

- Changing project structure, such as moving files around, creating new directories, etc.

#### Dependencies restrictions

You MUST NOT perform the following operations without explicit instructions to do so:

- Installing any new dependencies for any part of the project.
- Updating any kind of lock files.
- Installing any new tools, utilities, or software on the host machine or in the development containers.

#### Docker restrictions

You MUST NOT perform the following operations without explicit instructions to do so:

- Changing `docker-compose.yml`, Dockerfiles or any image-/container-related configuration files.
- Changing Docker service runtime parameters (such as allocated resources, volumes, etc.).
- Changing running Docker services related to other projects or unrelated to the current environment.

#### Git restrictions

You MUST NOT perform the following operations without explicit instructions to do so:

- Staging or unstaging files in git, including commands such as `git add`, `git restore --staged`, and `git reset`.
- Changing git configuration.

## Specifications

This index lists the available specifications and their goals.

- `specs/architecture/errors.md` — the architecture of failure handling.
- `specs/architecture/modules_and_roles.md` — Depmesh's package layout, roles, and dependency rules.
- `specs/architecture/storage.md` — the storage architecture for persistent tasks.
- `specs/behavior/cli.md` — Depmesh's command-line interface.
- `specs/behavior/config.md` — Depmesh configuration and the rules that establish relations between members of named filesets.
- `specs/behavior/expressions.md` — how Depmesh expressions select files, bind values, and define rule endpoints.
- `specs/behavior/processing.md` — how Depmesh selects and advances tasks through configured processors.
- `specs/behavior/skill_fixtures.md` — packaged Markdown documentation printed by `depmesh skill`.
- `specs/behavior/tasks.md` — how Depmesh maintains tasks and their results across scans.
- `specs/dictionary.md` — project-specific terminology shared by multiple specifications.
- `specs/documentation/changelog.md` — requirements for changelog documentation.
- `specs/documentation/readme.md` — the root README's content, structure, and tone.
- `specs/documentation/skill_fixtures.md` — how to select, organize, and illustrate information in skill fixtures for coding agents.
- `specs/meta/content.md` — general requirements for the content and abstraction level of specification contracts.
- `specs/meta/dictionary.md` — conventions for project-level dictionaries and shared project terminology.
- `specs/meta/directories.md` — conventions for organizing specification files into subject areas.
- `specs/meta/format.md` — the structure and style conventions for specifications in this project.
- `specs/meta/language.md` — language conventions for project documentation, specifications, and written communication among agents and with the developer.
- `specs/meta/project_areas.md` — the specification areas used by depmesh.
- `specs/programming/code.md` — conventions for program implementations.
- `specs/programming/content.md` — content requirements for programming specifications.
- `specs/programming/dto.md` — the responsibilities and ownership of data transfer objects in a DTO-centric architecture.
- `specs/programming/errors.md` — language-independent conventions for classifying, representing, propagating, and reporting failures and non-fatal problems.
- `specs/programming/modules_and_roles.md` — how projects organize source files and code elements by module and role.
- `specs/programming/tests.md` — conventions for organizing automated software tests and verifying program behavior.
- `specs/python/errors.exceptions.md` — the representation and propagation of failures through typed Python exceptions.
- `specs/python/errors.results.md` — the representation and propagation of expected failures through typed results, separately from raised internal exceptions.
- `specs/python/language.md` — language-level implementation conventions for Python source code.
- `specs/python/libs/pydantic.dto_foundation.md` — how projects use a shared Pydantic base class for their DTOs.
- `specs/python/libs/pydantic.md` — conventions for defining and using Pydantic models.
- `specs/python/libs/pytest.md` — conventions for writing Python tests with pytest.
- `specs/python/tests.md` — conventions for writing and organizing Python tests.

## CLI Tools

These CLI tools MUST have the highest priority when an agent is deciding which tool to use for a given task.

You MUST run all listed tools on the host machine unless explicitly instructed to run them in other ways (in a Docker container, in a virtual environment, etc.).

### `mise`

Use mise to discover and run project tasks.
All project instructions and task-specific restrictions apply.

The following mise task tags define when agents may run a task.

- `agent` — You MAY run the task within the scope of your assignment.
- `agent-ask` — You MAY propose the task and MUST have explicit developer permission to run it.

You MUST also have explicit developer permission to run any other mise task or directly invoke a project script.
An explicit request from the developer counts as permission.
Do not ask again if the developer has already authorized the operation.
Permission covers only the requested operation.

Approved tasks and authorized workflows may run their configured scripts and child tasks.
This does not authorize invoking those internals directly or bypassing this rule through a generic runner.
Adding either tag to a task requires developer approval.
A task MUST NOT have both tags.

Run `mise tasks ls --json --no-global --hidden --tag agent --tag agent-ask` to inspect task tags and sources.
Pass task arguments after `--`, for example `mise run <task> -- <arguments>`.

Both lists include tasks defined in this repository and its vendored files.

#### Tasks tagged `agent`

- `mise run check:depmesh:autoflake` — Check for unused Python imports and variables
- `mise run check:depmesh:black` — Check Python code formatting
- `mise run check:depmesh:flake8` — Check Python code conventions
- `mise run check:depmesh:isort` — Check Python import formatting
- `mise run check:depmesh:mypy` — Check Python types
- `mise run check:depmesh:tach` — Check module boundaries
- `mise run check:format` — Check Python formatting
- `mise run check:runtime` — Build package distributions and check the CLI from the built wheel
- `mise run check:semantics` — Check Python code semantics
- `mise run check:spelling` — Check Python code spelling
- `mise run depmesh:cli` — Run depmesh from the working tree on the host with uv
- `mise run depmesh:run` — Run a command in the development container
- `mise run depmesh:test` — Run depmesh tests in the development container
- `mise run depmesh:uv` — Run uv in the development container
- `mise run docker:build` — Build the development image after approved Docker or dependency changes
- `mise run harness:agents.md:generate` — Regenerate AGENTS.md
- `mise run harness:generate` — Regenerate AGENTS.md, Codex configuration and roles from project inputs
- `mise run harness:lock:check` — Compare installed copies with the catalog and verify the harness source lock
- `mise run journal:tail` — Show or follow project journal records
- `mise run journal:task` — Run Taskwarrior with the project journal configuration

#### Tasks tagged `agent-ask`

- `mise run harness:initialize` — Load the harness, install configured files, regenerate outputs and check the source lock
- `mise run harness:install` — Install all configured files or a requested subset from the shared catalog
- `mise run harness:load` — Update the shared harness checkout
- `mise run harness:lock:record` — Record harness source hashes when installed copies match the catalog
- `mise run harness:return` — Copy project edits back to the shared catalog for all configured files or a requested subset

### `donna`

Use Donna to run project-local deterministic workflows.

Run Donna workflows only when explicitly instructed by the developer, project instructions, or an active Donna workflow.
If a parent action request asks you to run a child workflow, complete the child workflow before completing the parent action request.
Do not run workflows on your own initiative.

When you run Donna workflows: Donna controls workflow state and execution flow, you follow the instructions provided by Donna.
For an action request, choose one command from the completion block. Keep its request id and destination unchanged.
For both startup and completion, replace typed placeholders with values. Omit unused optional arguments and remove square brackets around the ones you supply.

Whenever you need input from the developer for a workflow, you MUST follow these rules.

- Finish all relevant investigation and checks before asking. Wait for any relevant delegated work to finish and assess its results.
- Provide the context the developer needs to respond and ask your question in one formatted chat response that ends your turn.
- Do not use asynchronous tools to ask the developer for input.
- Leave any current action request pending and stop work until the developer replies.

Run `donna -p llm skill usage` when:

- You list, describe or run workflows for the first time in a session.
- You need to create a new workflow or modify an existing workflow.
- You need to perform an operation that is not covered by instructions.

Before starting the selected workflow, use `donna -p llm describe WORKFLOW` to check its inputs, declared outputs and run command.

Run `donna -p llm new-session` when the developer explicitly instructs you to start a new **Donna** session.

After adding, editing, moving, or deleting a Donna workflow, run `mise run harness:generate` and review the regenerated `AGENTS.md`.

Here is a list of available workflows.

#### Polishing Workflow

Run `donna -p llm run @/workflows/polish.donna.md` to execute the workflow.

Format Depmesh’s Python code, check formatting, module boundaries, spelling, code conventions and types, then run the tests.



### `depmesh`

`depmesh` — a tool for discovering dependencies between project artifacts.

Agents MUST use `depmesh` to discover dependency types supported by its configuration.

Agents SHOULD look for opportunities to improve dependency discovery through `depmesh`.

When the project's structure or dependencies change, agents SHOULD review and update the `depmesh` configuration to maintain full coverage of dependencies within existing relations.

Agents MUST obtain the developer's permission before adding a new relation.

Agents SHOULD propose a new relation only when all of the following conditions hold.

- The changes being made introduce a kind of dependency between files that is new to the project.
- No existing relation represents this kind of dependency.
- Discovering dependencies through the relation would help agents perform their work.
- The relation is straightforward to express in `depmesh`.
- Project contracts, conventions, or explicit declarations establish the relation.

When in doubt about whether a new relation is warranted, agents SHOULD refrain from proposing it.

Agents MUST run `mise run depmesh:cli -- -p llm dependencies @/path/to/artifact` before making decisions about the artifact, reviewing it, or changing it.
`@/path/to/artifact` is a project root-relative path to the artifact being queried.
Agents MUST follow the applicable requirements in returned relations.

Agents MUST use `mise run depmesh:cli` for harness queries so they run the working-tree CLI.

At the start of each work session, read the `depmesh` usage instructions:

```bash
mise run depmesh:cli -- -p llm skill usage
```

#### Inconsistency checks

When the developer requests an inconsistency check, use `depmesh tasks process incremental_consistency --scan`.
Run it from the working tree with the agent protocol.

```bash
mise run depmesh:cli -- -p llm tasks process incremental_consistency --scan
```

This checks tracked changes against local `main`, including staged and unstaged edits.
Depmesh reuses results for unchanged file pairs even when `main` moves.
For a full check independent of Git, replace `incremental_consistency` with `strict_consistency`.
Use `--jobs N` to override the project default of 20 concurrent Codex sessions.

Follow each Depmesh action request. In completion commands, replace `depmesh` with `mise run depmesh:cli --`.
After a fix, rerun the check with `--scan` without completing the request for the old files.
If all errors are `stale_task`, rerun the same check with `--scan`.

### `ast-grep`

`ast-grep` — a tool for searching and manipulating Abstract Syntax Trees in code. Use it when you work with particular code patterns, structures, or constructs in the codebase.

You MUST use it to:

- Search for specific code patterns or structures in the codebase.
- Extract information from code, such as function definitions, variable declarations, or specific code constructs.
- Analyze code for specific patterns or anti-patterns, such as code smells, security vulnerabilities, performance issues, specific usage of libraries or APIs, etc.
- Refactor particular code patterns or structures across the codebase.
- Introduce new small behaviors or features into existing code.

You MUST NOT use it for:

- Implementing huge features or behaviors that require adding massive blocks of code (like adding a new class, module, writing a huge function, etc.).

### `rg`

Use `rg` for text and file searches.

`ast-grep` has a higher priority than `rg` whenever a structural code query is needed.

### `difftastic`

Use `difft` as the default tool for inspecting code changes and whenever a semantic, syntax-aware diff is useful. Prefer stable, agent-readable output:

```bash
difft --display=inline --color=never --context=6 OLD-PATH NEW-PATH
difft --display=inline --color=never --context=6 --sort-paths OLD-DIR NEW-DIR
GIT_EXTERNAL_DIFF="difft --display=inline --color=never --context=6" git --no-pager diff -- PATH
GIT_EXTERNAL_DIFF="difft --display=inline --color=never --context=6" git --no-pager diff --cached -- PATH
```

Use a classic line-oriented diff, such as `git --no-pager diff --no-ext-diff` or `diff -u`, only when the task explicitly requires raw line-by-line output—for example, producing a patch, inspecting exact whitespace or line endings, or supplying unified-diff input to another tool. Do not choose a classic diff merely because a change is small or limited to text.

### `taskwarrior`

`task` — Taskwarrior — is the project journal for significant agent-side work.

Use these command templates from the project root.
You MUST set `agent:` to your runtime name in each record you write.
In Codex, use `/root` for the primary agent and the full name returned by the spawn tool for a subagent, such as `/root/session__qa_automation` or `/root/subtask__reviewer_technical__subscription_cli`.
If the spawn tool supplies only an ID for addressing, use the runtime name from your initial assignment.

```bash
mise run journal:task -- log +journal +agent agent:"<agent-name>" kind:goal "<goal description>"
mise run journal:task -- log +journal +agent agent:"<agent-name>" kind:step "<phase progress or completion handoff>"
mise run journal:task -- log +journal +agent agent:"<agent-name>" kind:thought "<important thought>"
mise run journal:task -- log +journal +agent agent:"<agent-name>" kind:assumption "<important assumption>"
mise run journal:task -- log +journal +agent agent:"<agent-name>" kind:change "<what changed and where>"
```

Journal messages MUST be single-line strings.

You MUST log:

- Goals of long-running agent-side operations with `kind:goal`.
- Significant steps of long-running operations with `kind:step`.
- Significant thoughts during long-running operations with `kind:thought`.
- Significant assumptions during long-running operations with `kind:assumption`.
- Changes in project source code or project structure with `kind:change`.

You MAY add extra tags before the message.

```bash
mise run journal:task -- log +journal +agent agent:"<agent-name>" kind:"<message-kind>" +<extra-tag>... "<single-line journal message>"
```

For each non-trivial Donna action request or long-running agent task:

1. Write exactly one `goal` record at action-request or task start.
2. Write `step` records at significant phase boundaries.
3. Write `change` records after each meaningful source update batch.
4. Write one final `step` record immediately before reporting completion or handing work back to the developer.

You MUST consider these cases significant phase boundaries:

- A work phase expected to take more than 10 seconds.
- Transition from analysis or research to implementation.
- Transition to a new step in a multi-step process.
- Start or completion of a multi-file or multi-artifact change batch.
- A decision that changes implementation direction.

You MUST NOT log:

- CLI commands you execute.
- Elementary or trivial steps.

Use `journal:tail` to read recent records.
The actor column shows the runtime name in place of the `agent` tag when `agent:` is set.

```bash
mise run journal:tail -- --lines 20
```

<!--
The following specifications are included in full and apply within their stated scopes.
-->

<!-- BEGIN SPECIFICATION: specs/dictionary.md -->

# Dictionary

## Goal of the document

This document describes project-specific terminology shared by multiple specifications.

## Scope

The scope of this specification is limited to project-specific terminology.

The following topics are out of scope:

- detailed behavior.
- implementation requirements.
- configuration schemas.

## Terms

- `artifact` — an entity whose dependencies can be queried by `depmesh`.
  Artifacts are currently identified by project paths, but the concept is not limited to path-based identifiers.
- `dependency` — an artifact related to an input artifact by a configured relation.
- `configuration root` — the directory containing the selected configuration file.
- `fileset` — a named collection of file identities.
- `selection expression` — a condition that selects file identities and supplies bindings for each match.
- `binding` — a name paired with a string or the distinguished value `MISSING`.
- `MISSING` — a binding value that represents an absent resolved property.
- `UNBOUND` — the absence of a binding for a name in a match.
- `property definition` — a named string template declared by a fileset.
- `resolved property` — a named nonempty string value that belongs to a member in a particular fileset.
- `relation` — a configured dependency category that connects artifacts and supports queries in two directions.
- `relation id` — the identifier used to query one direction of a configured relation.
- `relation description` — optional text that describes the results of one query direction.
- `link` — a canonical source and target pair connected by a relation.
- `policy` — a named definition of how to process the links of one relation.
- `task` — one policy applied to specific versions of a link's source and target.
- `task identity` — the combination of policy name, ordered paths, and file digests used to match a task.
- `task ID` — the integer a database assigns to a stored task.
- `task result` — a status other than `pending` and an optional report for a task.
- `processor` — a named part of a policy definition that accepts specified input statuses and declares the possible output statuses for each task.
- `action request` — a processor's instructions for the caller to choose an allowed output status for one task.
- `automatic transition` — a change of status made by a processor without a caller decision.
- `batch` — the tasks supplied together to one processor in a single invocation.
- `dispatch` — one task supplied to a processor as part of a batch.
- `current task` — a task matched by a scan and still valid according to the observations made so far.
- `obsolete task` — a task retained after invalidation, with or without a result.
- `queue` — the current pending tasks of configured policies in the selected project's cache, in processing order.
- `frontier` — the matching current tasks that can be processed first under the precedence rules for policies.
- `rule` — a declaration that establishes a relation between artifacts selected by its source and target expressions.
- `protocol` — a CLI output contract selected by `--protocol`.
- `human protocol` — output protocol optimized for terminal users.
- `llm protocol` — output protocol optimized for coding agents that invoke `depmesh` as a tool.
- `automation protocol` — output protocol optimized for programs; output is serialized as JSON Lines.
- `expected error` — an operational failure represented by an `EnvironmentError` model and returned through `Result`, both provided by `llm_tool_cli`, including Depmesh-owned and library-owned errors.
- `warning` — a non-fatal problem discovered while processing a request.

<!-- END SPECIFICATION: specs/dictionary.md -->

<!-- BEGIN SPECIFICATION: specs/meta/project_areas.md -->

# Depmesh specification areas

## Goal of the document

This document describes the specification areas used by depmesh.

## Scope

This specification applies to the subject areas under `./specs/` in the depmesh repository.

## Area catalog

Depmesh uses the specification areas defined in `./specs/meta/directories.md`.
It adds the following areas.

- `architecture` — Depmesh's application structure, implementation conventions, and testing architecture.
- `behavior` — Observable behavior of Depmesh, including its command-line interface and configuration contracts.

<!-- END SPECIFICATION: specs/meta/project_areas.md -->

<!-- BEGIN SPECIFICATION: specs/meta/language.md -->

# Language conventions

## Goal of the document

This document describes language conventions for project documentation, specifications, and written communication among agents and with the developer.

## Scope

This specification applies to prose in project documentation and specifications.
It also applies to messages agents write to one another or to the developer.

## Prose

Prose SHOULD give its primary readers the context they need.
Prose SHOULD explain or reference project knowledge that readers need to understand or act on the text.
Prose SHOULD use a limited vocabulary of familiar words and keep sentence structures simple.
Prose SHOULD NOT use rare, ornate, invented, or needlessly formal wording when familiar wording conveys the intended meaning.
Simplification SHOULD preserve the technical distinctions that readers need to interpret and use the text.

Established technical terms MAY be used when they communicate the intended meaning more clearly than an everyday substitute.
Prose SHOULD explain terms and abbreviations unfamiliar to its intended readers at first use.
The same concept SHOULD have the same name throughout a document or message, without synonyms introduced solely for stylistic variety.

Each sentence SHOULD have one main point.
Conditions and exceptions SHOULD stay close to the statements they qualify.
Prose SHOULD prefer active voice and direct verbs such as “check.”
A sentence SHOULD name the actor when responsibility matters.
Long noun phrases SHOULD be rewritten when they obscure relationships between components, actions, or properties.
A sentence SHOULD repeat a name when a pronoun or other reference could identify more than one thing.

Prose SHOULD use direct, affirmative phrasing by default.
Agent instructions SHOULD state actions and their conditions directly.
When humans are the primary readers, prose SHOULD use a direct contrast if both sides are accurate and the comparison helps readers recognize a problem, understand a tradeoff, or see why an action matters.

Revisions SHOULD preserve the author's intended meaning and emphasis.

Prose SHOULD state conditions, alternatives, and the order of actions explicitly where they affect interpretation.
Prose SHOULD state quantities, units, and bounds precisely where they affect behavior.
Distinctions such as “all” versus “some” or “either” versus “both” SHOULD be explicit where they affect behavior.
Vague qualifiers such as “fast,” “adequate,” or “normally” SHOULD be replaced with concrete criteria when readers need those criteria to act on or verify a statement.

Prose SHOULD NOT use idioms, decorative metaphors, or promotional claims.
Prose SHOULD NOT use rhetorical questions or filler.
Prose SHOULD state uncertainty and missing information plainly where they affect interpretation.
A document whose primary readers are humans MAY depart from these prose recommendations when doing so improves readability or when strict adherence offers those readers little practical value.

## Normative requirements

Specifications MUST follow [RFC 2119](https://datatracker.ietf.org/doc/html/rfc2119).
Each requirement in a specification SHOULD express one main obligation.
Requirements in specifications SHOULD remain distinguishable from surrounding explanations and examples.

<!-- END SPECIFICATION: specs/meta/language.md -->

<!-- BEGIN SPECIFICATION: specs/programming/code.md -->

# Programming code conventions

## Goal of the document

This document describes conventions for program implementations.

## Scope

This specification applies to program source code in all programming languages.
It also covers retroactive application of programming specifications to existing implementations and artifacts.
The content of programming specifications is out of scope.

## Applying specifications to code

Programming specifications MUST be applied to newly written code.
Existing implementations and artifacts MUST NOT be changed retroactively to conform to a programming specification unless the developer explicitly requests the change.
This restriction applies regardless of how the change is made, including when it is carried out by newly written code.

## Naming

These conventions apply to names chosen by the project.

Names of code elements SHOULD identify the concepts they represent or the responsibilities they own.
Names SHOULD use established project terms.
Names SHOULD be unambiguous in the context where they are used, including in relation to language and framework concepts.
Module and source-file names SHOULD identify durable responsibilities rather than incidental implementation techniques.

Type names SHOULD be singular when each instance or enum member represents one concept.
Plural type names SHOULD identify collections or groups of related values.
Enum member names SHOULD describe the meaning of the values they represent.

Names that form part of a public interface or a persisted or externally exchanged representation SHOULD remain stable while the concepts they identify remain unchanged.
Changes to those names MUST follow the applicable compatibility contract.

**Example:** A type named `Shipment` represents one shipment, while `Shipments` can represent a collection of shipments.
Both can belong to a module named `shipments`.

## Enums for closed sets

Project-owned closed sets of named values MUST use enums instead of primitive values or constants.
Primitive values or constants MAY be used when exact literal values are required by a third-party interface or when the values do not represent independently named project concepts.

**Rationale:** Enums make allowed values discoverable and help tools detect invalid member references.
They also simplify refactoring.

### Enum values

Enums MAY omit underlying values only when the language supports enums without them and architectural contracts explicitly require that approach.

Unless an established contract explicitly requires value generation, project-owned enum members with underlying values MUST define those values explicitly and MUST NOT use value generators, such as `enum.auto()` in Python.

**Rationale:** Explicit values keep member identities independent from declaration order or generated naming rules.
They also allow names to change without changing stored or externally exchanged values.

Assigned persisted values MUST NOT be changed or reused for a different enum member.

Enum values used in external compatibility contracts MUST NOT be changed or reused without an explicit compatibility transition.

Deprecated enum members SHOULD be marked using the language's native deprecation mechanism or a `DEPRECATED` comment in the language's comment syntax, including the reason for deprecation.

When choosing types for enum values, consider the enum’s architectural role.

- API-boundary enums SHOULD use values required by the API contract.
- Storage-bound enums SHOULD use values that provide performance and storage efficiency.
- Domain-bound enums SHOULD use values that make runtime semantics clearer, simplify conversion to other representations, and avoid degrading performance.

All other things being equal:

- API-boundary enums SHOULD use human-readable representations, for example, strings.
- Storage-bound enums SHOULD use compact representations, for example, integers.

When converting between enum representations, such as between domain logic and an API boundary, code SHOULD use explicit conversion instead of relying on shared underlying values.

### Enum processing

Code that branches over an enum SHOULD prefer `match` or `switch` statements over `if`/`elif`/`else` chains when the language supports them, to make case handling easier to read and review.

Code that dispatches on an enum MUST handle every member permitted at that point by the operation's contract.
Code SHOULD use static exhaustiveness checking to verify that coverage when supported by the language or type checker.

## Interface contracts

Callers MUST NOT rely on behavior outside the interface’s contract, including implementation details they can see in the source code or observe at runtime.

A module MAY expose a public interface before it has production callers if a current requirement calls for the capability and direct tests verify the interface’s documented contract.

### Default values

Function parameters, method parameters and data fields SHOULD require explicit values.
A default SHOULD be provided only when omission has a defined meaning in the interface's contract.
Defaults SHOULD NOT be introduced solely to simplify construction, shorten calls or reduce changes to existing callers.
When several layers pass the same value, the default SHOULD be defined only at the boundary that owns its meaning.

### Visibility

A code element's visibility MUST follow its intended interface contract.
Private visibility MUST express an intentional restriction on use outside the element's owning scope.
The absence of current external callers MUST NOT by itself justify private visibility.

## Types at module boundaries

Where the language supports distinct types, structured application values MUST have explicit types before crossing a module boundary.
Untyped mappings MUST NOT be used for those values unless the data is already being prepared as a serialized representation.

### Semantic primitive types

Where the language supports distinct types, primitive values with a distinct domain meaning MUST use a type specific to that meaning before crossing a module boundary.
Data model fields and public function signatures MUST use the corresponding semantic types for these values.

Raw primitive types MAY be used at the following boundaries where external data is converted into or out of project types.

- parsing.
- rendering.
- storage.
- serialization.

Raw primitive types MAY be used inside local helper code when the value has already been validated or when adding a semantic type would not improve module-boundary clarity.

## Runtime type validation

Functions called through project-controlled typed interfaces SHOULD treat declared parameter types as caller contracts.
They SHOULD NOT perform runtime checks solely to verify that arguments match their declared types.

Runtime validation remains appropriate at untyped or external boundaries, including the following examples.

- HTTP input.
- CLI input.
- configuration.
- deserialized database rows.
- third-party responses.
- plugin data.

Code that parses external input SHOULD validate it during parsing, before constructing typed application values.

The callee SHOULD NOT perform runtime validation of semantic constraints that the interface contract requires the caller to guarantee.
The callee MUST validate the remaining semantic constraints.
Such constraints include the following.

- non-empty identifiers.
- timezone awareness.
- numeric ranges.
- configured values.
- valid cross-field combinations.

Code that constructs a semantically specific typed value from raw or untyped data MUST validate the semantic invariants of that type at the construction boundary.
Functions and methods that receive the constructed typed value MUST assume those invariants hold and MUST NOT repeat their validation.

## Validation and resolution

Validation functions and methods MUST only verify invariants.
They MUST return no data on success, apart from any validation status required by their contract, and MUST signal failure through the error mechanism defined by their contract.

Validation SHOULD stop at the first failure unless the operation's contract requires further checks.

Each validation function, method, or hook SHOULD enforce one cohesive invariant or one closely related family of constraints.
Independent concerns SHOULD use separate validators.
A single validator MAY examine multiple values when they jointly define one invariant.
Separating independent validation concerns keeps invariants locally understandable, independently testable, and easier to diagnose.

Validation functions and methods MUST NOT return information obtained merely as a by-product of validation through any of the following operations.

- retrieval.
- resolution.
- transformation.
- extraction.

They MAY perform such operations internally when required to verify invariants.
Callers that need the resulting information MUST obtain it separately, unless the operation explicitly acts as a validating constructor.

Functions and methods that return whether a condition holds SHOULD use predicate-based names, such as names with `is`, `has`, or `can` prefixes in the implementation language's naming style, to make their boolean result clear to callers.
Functions and methods whose names express predicates SHOULD return boolean results and MUST NOT signal an error for an ordinary negative result.

A validation function or method MAY return a constructed value when it intentionally serves as a constructor paired with validation.
Constructing and returning that value MUST be part of the operation's explicit contract; this exception does not permit returning dependencies resolved or information incidentally extracted during validation.

Framework validation hooks whose protocols require returning the validated value or instance are exempt from the success-result restriction.

## Data structure conventions

Input whose order is significant SHOULD be represented with ordered collections.

Sets MAY be used internally for de-duplication.
Externally visible output order MUST be produced explicitly according to the relevant behavior or API specification.

Value objects whose equality is based on their data SHOULD be immutable after construction when practical.
Objects used for de-duplication SHOULD be hashable when practical.

Outgoing serialized representations MUST be created at protocol boundaries.
Domain logic SHOULD operate on the corresponding typed application values.

Structured log data MUST use stable keys and MUST NOT contain presentation formatting.

## Function boundaries

A separate function or method MAY be introduced, including at a single call site, when it provides a meaningful boundary, for example by:

- representing a meaningful domain operation.
- centralizing an invariant.
- sharing logic between call sites.
- materially simplifying non-trivial control flow.

Trivial code used at only one call site MUST remain inline when extraction would merely isolate an implementation step without providing a meaningful boundary.
Code is trivial when its intent is clear from its operations and it neither enforces a separate invariant nor contains non-obvious control flow.

## Interchangeable components

When each member of a small, closed family of interchangeable components has meaningful behavior of its own, each implementation SHOULD live in a separate file, module, or package.
Code that groups the implementations SHOULD be limited to definitions and behavior common to the family, plus code that selects or iterates over its members.

## Temporary implementation code

Production code intentionally introduced as a temporary bridge MUST include an adjacent `TODO` comment.
Keeping the explanation next to the bridge makes the exception discoverable during maintenance and review and couples its removal to the code it qualifies; a separate tracked work item alone does not preserve that local context.
The comment MUST explain why the temporary code is currently necessary and identify the concrete condition, milestone, or tracked work item after which it MUST be removed.
Vague comments such as "remove later" are insufficient.
The comment MUST be removed together with the temporary code.

<!-- END SPECIFICATION: specs/programming/code.md -->

<!-- BEGIN SPECIFICATION: specs/architecture/modules_and_roles.md -->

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

<!-- END SPECIFICATION: specs/architecture/modules_and_roles.md -->
