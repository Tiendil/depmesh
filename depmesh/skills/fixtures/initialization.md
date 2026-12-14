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

[relations.governs]
reverse_id = "governed_by"
description = "Artifacts governed by the specification."
reverse_description = "Specifications that apply to the artifact."
```

## Fill The Configuration

1. Inspect the project's layout and identify the files that play a role in the relationships you want to query. Common examples are source files, tests, and specifications.
2. Name those groups as filesets. Use a named singleton for a specific document and a glob for files that follow a shared layout. Use fileset names that describe what members represent.
3. Use each relation's canonical ID as its table key, as in `[relations.governs]`. Set `reverse_id` and describe the files each direction returns. Use `artifact` for a generic input. If you call the results artifacts, name the input's role, as in “Artifacts governed by the specification.”
4. Put the relation's rules in its `rules` array. Write each rule as a single string, `"source => target"`. The reverse ID queries the same rule from the target.
5. Add properties and shared variables where many file pairs follow the same convention. Ask a developer to approve new property names or changes to their meaning.

### Connect Implementation To A Specification

For a project with an application spec, use one scope for the implementation files it governs and name the spec separately. The following example shows the starter with a rule enabled. Adapt the paths and edit the existing relation table in place.

```toml
version = 2

[filesets]
application = "@/src/app/**/*.py"
application_spec = "@/specs/behavior/app.md"

[relations.governs]
reverse_id = "governed_by"
description = "Artifacts governed by the specification."
reverse_description = "Specifications that apply to the artifact."

rules = [
  "application_spec => application",
]
```

Use narrow fileset scopes when different specifications govern different parts of the implementation.

### Connect Modules To Tests

When modules and tests have matching names, bind a shared property value to connect each pair.

```toml
[filesets.modules]
files = "@/src/{*module}.py"
properties = { module = "{module}" }

[filesets.module_tests]
files = "@/tests/test_{*module}.py"
properties = { module = "{module}" }

[relations.tested_by]
reverse_id = "tests"
description = "Tests that verify the artifact."
reverse_description = "Artifacts verified by the test."

rules = [
  "modules[module=$M] => module_tests[module=$M]",
]
```

For `@/src/app.py`, the source binds `M` to `app`, which also matches `@/tests/test_app.py`. The `tests` direction looks up the module from the test with the same binding.

## Validate The Configuration

List the IDs and descriptions, then query representative paths in each direction. The commands below check the governance rule. Use the IDs and paths for the rules you added. If you created `depmesh-v2.toml`, pass `--config depmesh-v2.toml` before each subcommand to validate that file.

```bash
depmesh -p llm relations
depmesh -p llm dependencies --relation governs @/specs/behavior/app.md
depmesh -p llm dependencies --relation governed_by @/src/app/main.py
```

If a result includes unrelated files, narrow the filesets or add a shared property constraint to the rule. For empty results, check the relation ID, fileset membership, and whether the expected files exist. If the rule uses variables, check that both endpoints bind the same values.
