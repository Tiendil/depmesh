# `depmesh` Usage

`depmesh` is a command line interface for discovering configured dependency relations between project files.

An artifact is identified by its normalized project path, such as `@/src/app.py`. The `dependencies`, `relations`, `filesets list`, and `filesets inspect` commands require a project configuration.

- `depmesh -p llm skill configuration` explains configuration syntax and how to define relationships.
- `depmesh -p llm skill initialization` explains how to create and fill a starter configuration.

## Project Root

When `--config` is omitted, Depmesh searches from the current working directory upward for `depmesh.toml`. When `--config PATH` is supplied, Depmesh uses that file directly. The selected file's directory is the project root.

Use `@/` to anchor an artifact path at the project root. Relative artifact arguments use your current working directory. Absolute artifact paths must be inside the project root.

Global options such as `--config` and `-p` go before the subcommand.

```bash
depmesh -p llm --config /path/to/project/depmesh.toml relations
```

The global `--cache-dir DIRECTORY` option selects the invocation's cache location without creating storage.

## List Relations

```bash
depmesh -p llm relations
```

The command lists both IDs of every configured relation in alphabetical order, with the description for each direction when provided. For example, a governance relation may produce these two cells.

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
relation=governs
type=relation

Artifacts governed by the specification.
--DEPMESH-CELL <id-2> END--
```

## Query Dependencies

Supply one or more artifact paths, even before the files exist. With no `--relation` filter, Depmesh queries both directions of every relation. Exact selections can return missing files. Globs discover existing regular files.

```bash
depmesh -p llm dependencies @/src/app.py
```

Use `-r` or `--relation` with an ID from `relations` to select a direction. Repeat the option to select several.

```bash
depmesh -p llm dependencies --relation governed_by --relation tested_by @/src/app.py
```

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
relation=tested_by
type=dependencies

Tests that verify the artifact.

- @/tests/test_app.py
--DEPMESH-CELL <id-2> END--
```

### Reverse Lookups

A relation's canonical and reverse IDs query the same rule from opposite endpoints. For example, query `governed_by` from an implementation file to find its specification, and `governs` from the specification to find the governed files.

```bash
depmesh -p llm dependencies --relation governs @/specs/behavior/app.md
```

### Multiple Inputs

```bash
depmesh -p llm dependencies @/src/app.py @/src/service.py
```

Results merge across input artifacts, deduplicate within each relation, and sort by relation ID and dependency path. Run separate queries when you need to know which input produced each result.

Use full command names in agent workflows and notes. For interactive use, `deps` is an alias for `dependencies`, and `rels` is an alias for `relations`.

## Inspect Filesets

List all configured fileset names and their property templates.

```bash
depmesh -p llm filesets list
```

`filesets inspect` emits one cell per distinct normalized path that belongs to a fileset, including paths of missing files. Each cell has the normalized `artifact` and its `state` (`present` or `missing`). Human and LLM output list each membership and its resolved properties on one line.

```bash
depmesh -p llm filesets inspect @/src/app.py
```

Automation emits a record of type `fileset_memberships`. The `memberships` object maps each fileset name to its resolved property map. A membership with no resolved properties has an empty object.

```jsonl
{"artifact":"@/src/app.py","content":null,"id":"<cell-id>","memberships":{"python_files":{}},"state":"present","type":"fileset_memberships"}
```

## Output Protocols

- `human` shows compact text with metadata and content.
- `llm` uses framed `DEPMESH` cells. Use it when invoking Depmesh as a coding agent.
- `automation` emits JSON Lines with one object per line on stdout.

Use the global `-p` or `--protocol` option to select a protocol. Without it, `skill` uses `llm` and other commands use `human`.

Human and LLM output group dependencies into one cell per nonempty relation and append `(missing)` to missing paths. Automation emits one record per dependency. Its dependency and inspection records include `state` (`present` or `missing`).

Relation cells use `relation` for the ID and `content` for the optional description. Cell content, metadata, and ordering are deterministic. Generated cell IDs in LLM and automation output may vary. Example IDs are placeholders.

```bash
depmesh -p automation dependencies --relation tested_by @/src/app.py
```

```jsonl
{"content":null,"dependency":"@/tests/test_app.py","id":"<id-1>","relation":"tested_by","state":"present","type":"dependency"}
```

Skill cells contain the document text in `content`. The `version` command emits one `type = version` cell with the installed package version in `version` metadata and `null` content in automation output. Both commands work without a project configuration. Help uses plain text.

## Warnings And Errors

Ordinary results appear after successful command completion. Warnings follow results or fatal diagnostics. Fatal failures discard pending results.

Human warnings start with `Warning:`. Human errors show the message and guidance after `Error:` and include diagnostic fields when present. LLM and automation warnings carry `type = warning` and `message`. Error cells carry `type = error`, a native `code`, diagnostic metadata, and the formatted message in `content`.

All cells go to stdout in every protocol. Success exits with `0`, invalid arguments detected by Depmesh exit with `1`, configuration errors exit with `2`, and other environment errors exit with `3`. When several errors occur, the highest status wins. Framework argument-parsing errors use status `2` and may use plain-text stderr diagnostics even under automation.
