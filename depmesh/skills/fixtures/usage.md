# `depmesh` Usage

`depmesh` is a command line interface for discovering configured dependency relations between project artifacts.

It hides the project-specific discovery mechanism behind one interface. A relation may be backed by path templates, fixed lists, file searches, static-analysis commands, or other configured sources, but the command usage stays the same.

An artifact is usually a root-anchored project path such as `@/src/app.py`. Treat artifact ids as strings accepted by the current project's `depmesh.toml`.

`dependencies` and `relations` require a `depmesh.toml` configuration. For setup and configuration details, read `depmesh -p llm skill initialization` and `depmesh -p llm skill configuration`.

## Project Root

When `--config` is not provided, `depmesh` searches from the current working directory upward until it finds `depmesh.toml`. The directory containing that file is the project root for the command.

When `--config PATH` is provided, `depmesh` uses that file directly, and the directory containing it is the project root.

The project root matters because root-anchored artifact paths, glob patterns, file sources, and command sources are interpreted from that root. Run commands from inside the intended project, and prefer root-anchored artifact paths such as `@/src/app.py`.

## This Documentation

This output is built-in skill-style documentation printed by `depmesh -p llm skill usage`.

Use it as the first reference for command usage in a session. Use the other built-in skill documents for narrower tasks:

- `depmesh -p llm skill configuration` explains `depmesh.toml` syntax and rule shapes.
- `depmesh -p llm skill initialization` explains `depmesh init`, starter configuration, and heuristics for filling useful rules.
- `depmesh -p llm skill usage` prints this document.

## Usage Patterns

1. List configured relations.

List the relation names available for queries:

```bash
depmesh -p llm relations
```

The relation list tells you which dependency types exist in the current project and what each query returns.

Example output:

```text
--DEPMESH-CELL <id-1> BEGIN--
kind=relation
media_type=text/markdown
relation=governed_by
type=relation

Specifications that apply to the artifact.
--DEPMESH-CELL <id-1> END--
--DEPMESH-CELL <id-2> BEGIN--
kind=relation
media_type=text/markdown
relation=tested_by
type=relation

Tests that verify the artifact.
--DEPMESH-CELL <id-2> END--
```

2. Query dependencies of a source file.

Query all configured relations for one source file:

```bash
depmesh -p llm dependencies @/src/app.py
```

If the relation list includes tests, specs, imports, or reverse imports, combine relation filters to focus the result:

```bash
depmesh -p llm dependencies --relation tested_by --relation governed_by --relation imported_by @/src/app.py
```

Example output:

```text
--DEPMESH-CELL <id-1> BEGIN--
kind=dependencies
media_type=text/markdown
relation=governed_by
type=dependencies

Specifications that apply to the artifact.

- @/specs/behavior/app.md
--DEPMESH-CELL <id-1> END--
--DEPMESH-CELL <id-2> BEGIN--
kind=dependencies
media_type=text/markdown
relation=imported_by
type=dependencies

Python files that import the artifact.

- @/src/main.py
--DEPMESH-CELL <id-2> END--
--DEPMESH-CELL <id-3> BEGIN--
kind=dependencies
media_type=text/markdown
relation=tested_by
type=dependencies

Tests that verify the artifact.

- @/tests/test_app.py
--DEPMESH-CELL <id-3> END--
```

3. Query selected relations for a module.

For example, list available relations and query a module's specifications and tests:

```bash
depmesh -p llm relations
depmesh -p llm dependencies --relation governed_by --relation tested_by @/src/existing_module.py
```

Example output:

```text
--DEPMESH-CELL <id-1> BEGIN--
kind=dependencies
media_type=text/markdown
relation=governed_by
type=dependencies

Specifications that apply to the artifact.

- @/specs/architecture/modules.md
--DEPMESH-CELL <id-1> END--
--DEPMESH-CELL <id-2> BEGIN--
kind=dependencies
media_type=text/markdown
relation=tested_by
type=dependencies

Tests that verify the artifact.

- @/tests/test_existing_module.py
--DEPMESH-CELL <id-2> END--
```

4. Query artifacts governed by a specification.

Use a reverse governance relation to find implementation files governed by it:

```bash
depmesh -p llm dependencies --relation governs @/specs/behavior/config.md
```

Example output:

```text
--DEPMESH-CELL <id-1> BEGIN--
kind=dependencies
media_type=text/markdown
relation=governs
type=dependencies

Artifacts governed by the specification.

- @/src/config.py
- @/src/config_loader.py
--DEPMESH-CELL <id-1> END--
```

5. Query callers and tests.

Combine reverse lookup relations to identify callers and tests:

```bash
depmesh -p llm dependencies --relation imported_by --relation tested_by @/src/shared.py
```

Example output:

```text
--DEPMESH-CELL <id-1> BEGIN--
kind=dependencies
media_type=text/markdown
relation=imported_by
type=dependencies

Python files that import the artifact.

- @/src/app.py
- @/src/service.py
--DEPMESH-CELL <id-1> END--
--DEPMESH-CELL <id-2> BEGIN--
kind=dependencies
media_type=text/markdown
relation=tested_by
type=dependencies

Tests that verify the artifact.

- @/tests/test_shared.py
--DEPMESH-CELL <id-2> END--
```

6. Query several artifacts together.

Query them in one command to get a merged dependency set:

```bash
depmesh -p llm dependencies @/src/app.py @/src/service.py
```

Example output:

```text
--DEPMESH-CELL <id-1> BEGIN--
kind=dependencies
media_type=text/markdown
relation=tested_by
type=dependencies

Tests that verify the artifact.

- @/tests/test_app.py
- @/tests/test_service.py
--DEPMESH-CELL <id-1> END--
```

Run separate queries when you need to know which requested artifact produced each dependency.

## Output Protocols

Dependency results, relation lists, warnings, skill documents, versions, and initialization confirmations use shared output cells. LLM cells use `DEPMESH` framing; human output shows readable metadata and content without cell borders or generated IDs. Cell content, metadata, and ordering are deterministic; generated cell IDs in LLM and automation output may differ. IDs in the examples are placeholders.

Human and LLM dependency output groups paths into one cell per relation. Automation emits one cell per dependency, retaining `type`, `relation`, and `dependency`. Relation cells use `relation` for the relation name and `content` for the optional description; `id` identifies the cell. Skill documents use `content` for their text. Human warnings start with `Warning:`; LLM and automation warnings use `type = warning` and `message`. Human errors show `Error:` followed by the message and guidance, then diagnostic fields; LLM and automation errors use `type = error`, a native `code`, diagnostic metadata, and the formatted message in `content`. They retain nonzero exits; all cells, including errors, go to stdout in every protocol.

`depmesh version` emits one cell with `type = version` and the installed package version in `version` metadata. Automation output has null `content`. The command does not require project configuration.

Help remains plain text.

Use `llm` when invoking `depmesh` as a coding agent. It is the normal choice for this documentation's examples.

Use `human` for compact terminal inspection by a person.

Without `--protocol`, `skill` uses `llm` and other commands use `human`. An explicit protocol overrides these defaults.

Use `automation` when an agent or another program needs automatic processing of `depmesh` output. Automation output is JSON Lines: each stdout line is one JSON object.

Example automation command:

```bash
depmesh -p automation dependencies @/src/app.py
```

Example automation output:

```jsonl
{"content":null,"dependency":"@/src/config.py","id":"<id-1>","relation":"imports","type":"dependency"}
{"content":null,"dependency":"@/tests/test_app.py","id":"<id-2>","relation":"tests","type":"dependency"}
```

Use full command names in agent workflows and generated notes. Short forms are human convenience aliases for interactive terminal use:

- `deps` is an alias for `dependencies`.
- `rels` is an alias for `relations`.

Global options go before the subcommand:

```bash
depmesh -p llm dependencies @/src/app.py
```

The shared `--cache-dir DIRECTORY` option selects the invocation's cache location without creating storage.

## List Relations

List configured relation ids and descriptions:

```bash
depmesh -p llm relations
```

Human convenience alias:

```bash
depmesh rels
```

Example output:

```text
--DEPMESH-CELL <id-1> BEGIN--
kind=relation
media_type=text/markdown
relation=imports
type=relation

Python files imported by the artifact.
--DEPMESH-CELL <id-1> END--
--DEPMESH-CELL <id-2> BEGIN--
kind=relation
media_type=text/markdown
relation=tests
type=relation

Tests that verify the artifact.
--DEPMESH-CELL <id-2> END--
```

Use relation ids from this output with `dependencies --relation`.

## Query Dependencies

Query all configured relations for one artifact:

```bash
depmesh -p llm dependencies @/src/app.py
```

Human convenience alias:

```bash
depmesh deps @/src/app.py
```

Query more than one artifact at once:

```bash
depmesh -p llm dependencies @/src/app.py @/src/service.py
```

The result merges dependencies for all requested artifacts. It does not show which requested artifact produced each dependency.

Limit output to one or more relations:

```bash
depmesh -p llm dependencies --relation tests @/src/app.py
depmesh -p llm dependencies --relation imports --relation tests @/src/app.py
```

Example output:

```text
--DEPMESH-CELL <id-1> BEGIN--
kind=dependencies
media_type=text/markdown
relation=imports
type=dependencies

Python files imported by the artifact.

- @/src/config.py
- @/src/service.py
--DEPMESH-CELL <id-1> END--
--DEPMESH-CELL <id-2> BEGIN--
kind=dependencies
media_type=text/markdown
relation=tests
type=dependencies

Tests that verify the artifact.

- @/tests/test_app.py
--DEPMESH-CELL <id-2> END--
```

## Reverse Lookups

Relations are single-directional. Reverse lookups use a separate configured relation id.

Example:

```bash
depmesh -p llm dependencies --relation imported_by @/src/config.py
```

If the reverse relation is not listed by `depmesh -p llm relations`, it is not available.

## Warnings And Errors

Non-fatal problems can be included in command output:

```text
--DEPMESH-CELL <id-1> BEGIN--
kind=warning
message=relation `imports`: command stderr: skipped unresolved dependency `third_party_package`
type=warning
--DEPMESH-CELL <id-1> END--
```

A missing configuration file, invalid relation id, invalid arguments, or query failure exits non-zero. Read the diagnostic and either fix the invocation or inspect the relevant configuration documentation:

```bash
depmesh -p llm skill configuration
depmesh -p llm skill initialization
```

Success exits with `0`. Explicit invalid arguments use `1`, configuration errors use `2`, and other environment errors use `3`. When several errors occur, the highest status wins. Framework argument-parsing errors retain status `2` and may use plain-text stderr diagnostics, including under automation.
