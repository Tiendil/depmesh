# Instructions for AI Agents

This document contains project-specific instructions for agents working on `depmesh`.

Every agent MUST follow these instructions.

## Project Overview

`depmesh` is a Python CLI tool that helps coding agents understand dependencies of project artifacts.

## Source Of Truth

Project behavior and architecture are specified in `./specs/`.

Agents MUST read the relevant specifications before making changes.

Start from `./specs/intro.md` to find the relevant specification documents.

When adding, deleting, or significantly changing a specification, agents MUST update `./specs/intro.md`.

Agents MUST NOT create new specifications without explicit instructions.

Agents MUST NOT delete or significantly change existing specifications without explicit instructions.

## Development Environment

Read, edit, and search repository files on the host. Code and file searches MUST use host-installed tools, including `ast-grep` and `rg`, without Docker or development-helper wrappers.

Invoke mise from the host. Task definitions determine whether their commands run on the host or in Docker.

Commands that execute the working-tree depmesh or require its development dependencies MUST run in Docker through the corresponding mise tasks.

- `mise run depmesh:run -- <command>` — run a command in the development container.
- `mise run depmesh:uv -- <arguments>` — run uv in the development container.
- `mise run depmesh:cli -- <arguments>` — run depmesh from the working tree in the development container.
- `mise run depmesh:test -- <pytest-arguments>` — run tests, including targeted tests, in the development container.
- `mise run docker:build` — build the development image; use only after approved Docker or dependency changes.

The existing scripts remain available to the current CI and Donna workflows during migration. Agents MUST use the mise task interface unless an approved workflow or the developer explicitly instructs them otherwise.

## Restricted Changes And Operations

Agents MUST NOT perform these operations without explicit permission:

- Change `docker-compose.yml` or Docker-related configuration.
- Change Docker runtime parameters such as resources or volumes.
- Change running Docker services unrelated to this project.
- Install new dependencies.
- Update lock files.
- Install new tools, utilities, or software on the host machine or in development containers.
- Change project structure by moving files or creating new top-level directories.

If one of these operations seems necessary, agents MUST ask for explicit permission before doing it.

## Implementation Guidance

Follow existing specifications and local project patterns.

Keep changes scoped to the requested task.

Do not implement behavior that is only mentioned as future or possible functionality unless explicitly requested.

When code is added, tests SHOULD follow `./specs/architecture/tests.md`.

When entities, errors, warnings, or module layout are affected, agents MUST check the corresponding architecture specs.

## Tool Priority

### `mise`

Use mise to discover and run project tasks. Project tasks tagged `agent` are available to agents, subject to all other project instructions and task-specific restrictions.

You MUST ask the developer for permission before running any other mise task or directly invoking any project script. Approved tasks and authorized workflows may run their configured scripts and child tasks; this does not authorize invoking those internals directly or bypassing this rule through a generic runner.
Adding the `agent` tag to any other task requires developer approval.

Run `mise tasks ls --no-global --hidden --tag agent` to inspect tagged task metadata.
Pass task arguments after `--`, for example `mise run <task> -- <arguments>`.

### `donna`

Use Donna to run project-local deterministic workflows when the developer, these instructions, or an active Donna workflow explicitly asks for one.

Donna controls workflow state only. Agents remain responsible for reading project instructions, using `depmesh` where applicable, editing files, running checks, and reporting results.

You may need to read the usage instructions for `donna -p llm skill usage` in these cases:

- You need to run a workflow first time in the session.
- You need to list available workflows first time in the session.

Use Donna's `llm` protocol for agent-facing commands unless a human explicitly asks for another protocol.

Depmesh is configured to log significant operation steps via `task` tool.

Special workflows to use:

- `@/workflows/polish.donna.md` — format, fix architecture, lint, and test errors. Run it after making changes to the codebase at the moments when the project is expected to be in a working state: between significant implementation steps, before reporting completion of a task, etc. Run this workflow instead of running individual operations, unless you are explicitly needed to run a specific operation for some reason.

Do not run `donna -p llm new-session` unless the developer explicitly asks to reset or start a fresh Donna session.

### `depmesh`


Use depmesh to discover dependencies between project artifacts.

Agents MUST use `depmesh` for dependency types supported by its configuration.

The `governed_by` relation identifies the specifications that govern an artifact. Agents MUST read each returned specification in full before making decisions about the artifact, reviewing it, or changing it. Agents MUST follow the applicable requirements in those specifications.

Depmesh uses its own working-tree CLI for harness queries. Agents MUST run depmesh through the Docker-backed mise task, not an installed host release:

```bash
mise run depmesh:cli -- -p llm dependencies --relation governed_by @/path/to/artifact
```

At the start of each work session, read the `depmesh` usage instructions:

```bash
mise run depmesh:cli -- -p llm skill usage
```

### `ast-grep`

`ast-grep` — a tool for searching and manipulating Abstract Syntax Trees in code. Use it when you work with particular code patterns, structures, or constructs in the codebase.

Run the host-installed executable directly, for example `ast-grep --help`.

You MUST use it to:

- Search for specific code patterns or structures in the codebase.
- Extract information from code, such as function definitions, variable declarations, or specific code constructs.
- Analyze code for specific patterns or anti-patterns, such as code smells, security vulnerabilities, performance issues, specific usage of libraries or APIs, etc.
- Refactor particular code patterns or structures across the codebase.
- Introduce new small behaviors or features into existing code.

You MUST NOT use it for:

- Implementing huge features or behaviors that require adding massive blocks of code (like adding a new class, module, writing a huge function, etc.).

Agents MUST NOT use `ast-grep` as the main tool for implementing large features that require substantial new code.

### `rg`

Use host-installed `rg` directly for text and file searches unless a structural code query is needed.

`ast-grep` has a higher priority than `rg` whenever a structural code query is needed.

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
