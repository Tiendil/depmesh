# `depmesh` Usage

`depmesh` finds dependencies between project files using configured relations.

An artifact is identified by its normalized project path, such as `@/src/app.py`.

- `depmesh -p llm skill configuration` explains configuration syntax and how to define relationships.
- `depmesh -p llm skill initialization` explains how to create and fill a starter configuration.
- `depmesh -p llm skill migrations` lists the steps for upgrading an existing configuration.

Configuration versions are independent of Depmesh releases. When a release requires edits to valid configurations or changes their meaning incompatibly, it advances the configuration version by one and provides a migration step.

## Project Paths

Depmesh searches the current directory and its parents for `depmesh.toml`. Use `--config PATH` to select a configuration file directly. Its directory is the project root.

`@/` anchors paths at the project root. Relative arguments start at the current directory. Place global options such as `-p llm` and `--config PATH` before the command.

## List Relations

```bash
depmesh -p llm relations
```

`relations` lists each direction's ID and optional description in a separate cell. This example shows the `governs` direction.

```text
--DEPMESH-CELL <id> BEGIN--
kind=relation
media_type=text/markdown
relation=governs
type=relation

Artifacts governed by the specification.
--DEPMESH-CELL <id> END--
```

## Query Dependencies

Pass an ID to `-r` (`--relation`). Use the canonical ID `governs` to find files governed by a specification. Use the reverse ID `governed_by` to find specifications for an artifact.

```bash
depmesh -p llm dependencies -r governs @/specs/documentation/readme.md
depmesh -p llm dependencies -r governed_by @/README.md
```

The second query returns the specification for the README.

```text
--DEPMESH-CELL <id> BEGIN--
kind=dependencies
media_type=text/markdown
relation=governed_by
type=dependencies

Specifications that apply to the artifact.

- @/specs/documentation/readme.md
--DEPMESH-CELL <id> END--
```

Omit `-r` to query all directions, or repeat it to select several.

```bash
depmesh -p llm dependencies @/src/app.py
depmesh -p llm dependencies -r governed_by -r tested_by @/src/app.py @/src/service.py
```

Results merge across inputs and deduplicate within each relation. Query paths separately to see which input produced each result.

You can query a file before it exists, even if only a glob matches its path. The reverse query can return that missing file only if the configuration selects it by exact path.

## Inspect Filesets

```bash
depmesh -p llm filesets list
depmesh -p llm filesets inspect @/src/app.py
```

`list` shows fileset names and property templates. `inspect` shows each matching artifact's file state, fileset memberships, and resolved properties per fileset.

## Scan Check Pairs

`checks scan` counts the pairs selected for each check and reads both endpoints to identify their file versions. It runs any file selector commands needed by the selected modes. It does not run checkers or store records or results.

```bash
depmesh -p llm checks scan
depmesh -p llm checks scan --check strict_consistency --relation governs
depmesh -p llm checks scan --mode feature
```

Omitting `--mode` selects `default`. To use another mode such as `feature`, the project must define it on at least one check. Without `--check`, the scan considers all checks that support the requested mode. Each explicitly named check must support the requested mode, even if a relation filter excludes it.

Repeat `--check` or `--relation` to allow several values. Each check must match both filters when you supply both. Either ID of a relation selects the same checks.

The total counts a pair once for each check that selects it. The file count includes each distinct endpoint path once across all checks, including missing files.

A check listed with zero pairs participated in the scan but matched no pairs. If no checks participate, the scan succeeds with zero totals and no check rows.

Suppose `strict_consistency` selects one pair connecting `@/specs/python.md` and `@/src/app.py`. Running the second command with `-p automation` gives this summary.

```jsonl
{"checks":[{"check":"strict_consistency","pairs":1}],"content":null,"files_examined":2,"id":"<id>","pairs":1,"type":"check_scan"}
```

## Output

Select a protocol with `-p` or `--protocol`.

- `llm` frames results in Markdown cells. Use it for agent calls. It is the default for `skill`.
- `human` shows compact text and is the default for other commands.
- `automation` emits JSON Lines. Dependency and fileset membership records report `state` as `present` or `missing`.

Human and LLM output group dependencies by relation and show only directions with matches. A missing dependency appears as `- @/specs/documentation/readme.md (missing)`.

With `-p automation`, the README query returns one record per dependency.

```jsonl
{"content":null,"dependency":"@/specs/documentation/readme.md","id":"<id>","relation":"governed_by","state":"present","type":"dependency"}
```

For `filesets inspect`, `memberships` maps each fileset name to its resolved properties.

```jsonl
{"artifact":"@/src/app.py","content":null,"id":"<id>","memberships":{"modules":{"module":"app"}},"state":"present","type":"fileset_memberships"}
```

## Warnings And Errors

Depmesh writes results, warnings, and errors to stdout in every protocol. The argument parser may report errors as plain text on stderr.

On success, Depmesh prints results and exits with `0`. On failure, it discards pending results, reports errors, and exits with a nonzero status. Warnings follow the results or errors and do not affect the exit status.

In `llm` and `automation`, check `type` for `warning` or `error`. Error messages include suggested fixes when available.
