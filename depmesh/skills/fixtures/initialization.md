# `depmesh` Initialization

`depmesh init` creates a starter `depmesh.toml` with schema version 2, one governance relation with two directions, and commented fileset and rule examples.

For details on syntax and validation, run `depmesh -p llm skill configuration`.

## Create The Starter File

Run initialization from the directory that should contain `depmesh.toml`.

```bash
depmesh -p llm init
```

Use the global `--config` option to choose a different target, for example when preparing a version 2 configuration in a project that already has `depmesh.toml`.

```bash
depmesh -p llm --config depmesh-v2.toml init
depmesh -p llm --config depmesh-v2.toml relations
```

Choose an existing directory for the new configuration. That directory becomes the project root. Initialization creates only the configuration file and refuses to overwrite an existing entry. On success, it reports the path of the new file.

The starter contains this declaration.

```toml
version = 2

[[relations]]
id = "governed_by"
reverse_id = "governs"
description = "Specifications that apply to the artifact."
reverse_description = "Artifacts governed by the specification."
```

## Fill The Configuration

1. Inspect the project's layout and identify the files that play a role in the relationships you want to query. Common examples are source files, tests, and specifications.
2. Name those groups as filesets. Use a named singleton for a specific document and a glob for files that follow a shared layout. Use fileset names that describe what members represent.
3. Give each relation a canonical and reverse ID. Describe the files each direction returns. Use `artifact` for a generic input. If you call the results artifacts, name the input's role, as in “Artifacts governed by the specification.”
4. Connect the filesets in a rule using the canonical ID, `source`, and `target`. The reverse ID queries the same rule from the other endpoint.
5. Add properties and shared variables where many file pairs follow the same convention. Ask a developer to approve new property names or changes to their meaning.

### Connect Implementation To A Specification

For a project with an application spec, use one scope for the implementation files it governs and name the spec separately. Adapt these paths before adding the example to the starter. If you already have a `[filesets]` table, add the entries to that table.

```toml
[filesets]
application = { glob = "@/src/app/**/*.py" }
application_spec = "@/specs/behavior/app.md"

[[rules]]
relation = "governed_by"
source = "application"
target = "application_spec"
```

Use narrow fileset scopes when different specifications govern different parts of the implementation.

### Connect Modules To Tests

When modules and tests have matching names, bind a shared property value to connect each pair.

```toml
[[relations]]
id = "tested_by"
reverse_id = "tests"
description = "Tests that verify the artifact."
reverse_description = "Artifacts verified by the test."

[filesets.modules]
files = { glob = "@/src/{*module}.py" }
properties = { module = "{module}" }

[filesets.module_tests]
files = { glob = "@/tests/test_{*module}.py" }
properties = { module = "{module}" }

[[rules]]
relation = "tested_by"
source = { fileset = "modules", properties = { module = "$M" } }
target = { fileset = "module_tests", properties = { module = "$M" } }
```

For `@/src/app.py`, the source binds `M` to `app`, which also matches `@/tests/test_app.py`. The `tests` direction looks up the module from the test with the same binding.

## Validate The Configuration

List the IDs and descriptions, then query representative paths in each direction. The commands below check the governance rule. Use the IDs and paths for the rules you added. If you created `depmesh-v2.toml`, pass `--config depmesh-v2.toml` before each subcommand to validate that file.

```bash
depmesh -p llm relations
depmesh -p llm dependencies --relation governed_by @/src/app/main.py
depmesh -p llm dependencies --relation governs @/specs/behavior/app.md
```

If a result includes unrelated files, narrow the filesets or add a shared property constraint to the rule. For empty results, check the relation ID, fileset membership, and whether the expected files exist. If the rule uses variables, check that both endpoints bind the same values.
