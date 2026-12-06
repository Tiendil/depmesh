
# Instructions for the AI Agents

This document provides instructions and guidelines for the AI agents working on this project.

Every agent MUST follow the rules and guidelines outlined in this document when performing their work.

## Primary agent

The primary agent runs the main session for the developer's overall task.
The primary agent MUST follow the rest of this section.
All other agents MUST skip the rest of this section and follow their assigned role and task.

The primary agent is responsible for completing the overall task.
The primary agent MUST coordinate the work of all other agents on the task.
The primary agent MUST handle communication with the developer.

The primary agent MUST use sub-agents for independent work when delegation would improve speed or quality.

The primary agent SHOULD make project changes directly unless one of the following applies.

- Another agent explicitly takes responsibility for the part of the task that requires the changes.
- The applicable specifications require the primary agent to delegate the changes.
- The developer explicitly instructs the primary agent to delegate the changes.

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
When adding, deleting, or significantly changing a specification, regenerate `AGENTS.md` with `mise run harness:agents.md:generate`.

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
Commands that execute the working-tree depmesh or require its development dependencies MUST run in Docker through the corresponding mise tasks.

- `mise run depmesh:run -- <command>` — run a command in the development container.
- `mise run depmesh:uv -- <arguments>` — run uv in the development container.
- `mise run depmesh:cli -- <arguments>` — run depmesh from the working tree in the development container.
- `mise run depmesh:test -- <pytest-arguments>` — run tests, including targeted tests, in the development container.

Run `mise run docker:build` after approved development Docker configuration or dependency changes.

The existing scripts remain available to the current CI and Donna workflows.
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
If the changes can affect the application code, tests, or checks that the workflow covers, you MUST run it to successful completion against the final repository state:

`donna -p llm run @/workflows/polish.donna.md`

When the Polish workflow applies, you MUST use its Donna command for final validation in place of separate runs of its linters, formatters, or full test suite, unless the developer or an active workflow explicitly requires separate execution at that stage.

Validate changes outside the Polish workflow's scope as follows:

- Agent instructions or their generation: run `mise run harness:agents.md:generate` and inspect the generated `AGENTS.md`.
- Donna workflow definitions: run `donna -p llm validate @/path/to/workflow.donna.md` for each changed workflow and inspect its rendered instructions.
- Prose-only documentation or specifications: review the changed content, examples, references, and consistency with affected artifacts.
- Harness inputs: verify installed copies and generated artifacts, then run `mise run harness:lock:check` against the authorized source lock.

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

- `specs/architecture/entities.md` — project entities and cross-module data.
- `specs/architecture/errors.md` — the architecture of failure handling.
- `specs/architecture/modules_layout.md` — module ownership and public boundaries.
- `specs/architecture/naming.md` — naming conventions for project symbols and modules.
- `specs/architecture/tests.md` — test organization, ownership, and coverage.
- `specs/behavior/cli.md` — Depmesh's command-line interface.
- `specs/behavior/config.md` — Depmesh configuration, relations, and discovery rules.
- `specs/behavior/skill_fixtures.md` — packaged Markdown documentation printed by `depmesh skill`.
- `specs/dictionary.md` — project-specific terminology shared by multiple specifications.
- `specs/documentation/changelog.md` — requirements for changelog documentation.
- `specs/documentation/readme.md` — the root README's content, structure, and tone.
- `specs/meta/content.md` — general requirements for the content and abstraction level of specification contracts.
- `specs/meta/dictionary.md` — conventions for project-level dictionaries and shared project terminology.
- `specs/meta/directories.md` — conventions for organizing specification files into subject areas.
- `specs/meta/format.md` — the structure and style conventions for specifications in this project.
- `specs/meta/language.md` — language conventions for specifications and for written communication among agents and with the developer.
- `specs/meta/project_areas.md` — the specification areas used by depmesh.
- `specs/programming/content.md` — content requirements for programming specifications.

## CLI Tools

These CLI tools MUST have the highest priority when an agent is deciding which tool to use for a given task.

You MUST run all listed tools on the host machine unless explicitly instructed to run them in other ways (in a Docker container, in a virtual environment, etc.).

### `mise`

Use mise to discover and run project tasks. Project tasks tagged `agent` are available to agents, subject to all other project instructions and task-specific restrictions.

You MUST ask the developer for permission before running any other mise task or directly invoking any project script.
Approved tasks and authorized workflows may run their configured scripts and child tasks; this does not authorize invoking those internals directly or bypassing this rule through a generic runner.
Adding the `agent` tag to any other task requires developer approval.

Run `mise tasks ls --no-global --hidden --tag agent` to inspect tagged task metadata.
Pass task arguments after `--`, for example `mise run <task> -- <arguments>`.

The following tasks are available to agents. This list includes task definitions within this repository and its vendored files:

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
- `mise run depmesh:cli` — Run depmesh from the working tree in the development container
- `mise run depmesh:run` — Run a command in the development container
- `mise run depmesh:test` — Run depmesh tests in the development container
- `mise run depmesh:uv` — Run uv in the development container
- `mise run docker:build` — Build the development image after approved Docker or dependency changes
- `mise run harness:agents.md:generate` — Regenerate AGENTS.md
- `mise run harness:generate` — Regenerate harness
- `mise run harness:load` — Update shared harness
- `mise run harness:lock:check` — Check for unapplied harness source changes
- `mise run harness:skills:install` — Install shared harness skills
- `mise run harness:specs:install` — Install selected shared harness specifications
- `mise run journal:tail` — Show or follow project journal records
- `mise run journal:task` — Run Taskwarrior with the project journal configuration

### `donna`

Use Donna to run project-local deterministic workflows.

Run Donna workflows only when explicitly instructed to do so by the developer or by the project instructions.
Do not run workflows on your own initiative.

When you run Donna workflows: Donna controls workflow state and execution flow, you follow the instructions provided by Donna.

Run `donna -p llm skill usage` when:

- You run a workflow first time in the session.
- You need to create a new workflow or modify an existing workflow.
- You need to perform an operation that is not covered by instructions.

Run `donna -p llm new-session` when the developer explicitly instructs you to start a new **Donna** session.

Here is a list of available workflows.

#### Polishing Workflow

Run `donna -p llm run @/workflows/polish.donna.md` to execute the workflow.

Initiate operations to polish and refine the depmesh codebase: running and fixing module-boundary checks, formatters, linting, type checking, spelling checks, and tests. This workflow MUST NOT be used to introduce new logic into the project or refactor it - only to fix existing issues.

Polishing MUST preserve intended behavior and MUST NOT weaken checker configuration merely to hide findings.
Fixes SHOULD address the cause of a finding before adding a suppression.
Suppressions MUST address understood findings, use the smallest practical scope, and respect the applicable architecture.
Use the project development environment for all checks.
Changes requiring new behavior, architectural restructuring, or an uncertain domain decision need developer authorization unless already covered by the current task.


### `depmesh`

`depmesh` — a tool for discovering dependencies between project artifacts.

Agents MUST use `depmesh` to discover dependency types supported by its configuration.

The `governed_by` relation identifies the specifications that govern an artifact.
Agents MUST read each returned specification in full before making decisions about the artifact, reviewing it, or changing it.
Agents MUST follow the applicable requirements in those specifications.

Depmesh uses its own working-tree CLI for harness queries.
Agents MUST run depmesh through the Docker-backed mise task, not an installed host release:

```bash
mise run depmesh:cli -- -p llm dependencies --relation governed_by @/path/to/artifact
```

At the start of each work session, read the `depmesh` usage instructions:

```bash
mise run depmesh:cli -- -p llm skill usage
```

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
- `relation` — a configured single-direction dependency category that connects artifacts.
- `relation id` — the identifier used to select a configured relation.
- `relation description` — optional text configured for a relation and rendered in outputs that need explanatory context.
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

This document describes language conventions for specifications and for written communication among agents and with the developer.

## Scope

This specification applies to prose in specifications and to messages agents write to one another or to the developer.

## Prose

Prose SHOULD address its intended human readers and provide the context they need.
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

Prose SHOULD state conditions, alternatives, and the order of actions explicitly where they affect interpretation.
Prose SHOULD state quantities, units, and bounds precisely where they affect behavior.
Distinctions such as “all” versus “some” or “either” versus “both” SHOULD be explicit where they affect behavior.
Vague qualifiers such as “fast,” “adequate,” or “normally” SHOULD be replaced with concrete criteria when readers need those criteria to act on or verify a statement.

Prose SHOULD NOT use idioms, decorative metaphors, or promotional claims.
Prose SHOULD NOT use rhetorical questions or filler.
Prose SHOULD state uncertainty and missing information plainly where they affect interpretation.
A specification or message MAY depart from these recommendations when doing so improves readability or when strict adherence would add little practical value.

## Normative requirements

Specifications MUST follow [RFC 2119](https://datatracker.ietf.org/doc/html/rfc2119).
Each requirement in a specification SHOULD express one main obligation.
Requirements in specifications SHOULD remain distinguishable from surrounding explanations and examples.

<!-- END SPECIFICATION: specs/meta/language.md -->
