# `depmesh` Configuration Migration from 1 to 2

Use this step for configuration version 1. Start with `depmesh -p llm skill migrations` to preserve the original and record expected results.

Version 1 runs a separate rule for each direction. Its input predicate selects the queried artifact and its output source produces dependencies. Version 2 uses one rule to connect two sets of files. The canonical relation ID queries from left to right and the reverse ID queries from right to left.

## Convert the Rules

1. Group the old `[[rules]]` by relation ID. Pair directions only when they describe the same relationships in reverse. Choose the canonical direction and keep both IDs and their descriptions.
2. Move exact paths and glob patterns into `[filesets]`. Use `@/` for the configuration root. Name each group by its role. Define shared paths, globs and repeated groups once and reuse their fileset names.
3. Replace each pair of `[[relations]]` entries with one `[relations.ID]` table. Set `reverse_id` and move the reverse direction's description to `reverse_description`. Write its `rules` as `"sources => targets"` in the canonical direction.
4. A rule without variables connects every source to every target. When a v1 output depends on a capture, derive a property from the matching path and bind a shared variable on both sides. Every pair with equal values will match. Ask the developer to approve new property names or changes to their meaning.
5. Account for every old rule, including exceptions and exclusions. Resolve the cases below with the developer before dropping or broadening a rule. Remove the old arrays and set the top-level `version = 2` when the conversion is complete.

## Check for Changes in Behavior

- **One-way or asymmetric rules** — A v2 rule also creates reverse matches. If the original directions disagree or one is absent, agree on the intended pairs and reverse ID before combining them.
- **Overlapping predicates** — A v1 `any` uses captures from the first match. In a v2 union (`a | b`), overlapping branches must agree on every binding in use. Make alternatives disjoint where order mattered. Use intersection (`a & b`) for shared membership and difference (`a - b`) for exclusions.
- **Missing files** — A v1 `list` can produce a missing path. In v2 an exact selection can discover a missing file, while a glob discovers only existing files. A path stored in a property cannot supply a missing dependency. Check whether a generated path must still appear before replacing a template with a glob.
- **Regular expressions and commands** — Version 2 has no general equivalent for a `regex` predicate or a `command` source. Identify the affected pairs. If filesets cannot express them exactly, describe the gap and ask the developer for a decision.

## Connect a Specification to Python Files

In this example, `@/specs/python.md` governs every Python file under `@/src/`. The two v1 rules describe the same pairs.

### Version 1

```toml
version = 1

[[relations]]
id = "governs"
description = "Artifacts governed by the specification."

[[relations]]
id = "governed_by"
description = "Specifications that apply to the artifact."

[[rules]]
relation = "governs"
input = { type = "one_of", artifacts = ["@/specs/python.md"] }
output = { type = "files", pattern = "@/src/**/*.py" }

[[rules]]
relation = "governed_by"
input = { type = "glob", pattern = "@/src/**/*.py" }
output = { type = "list", artifacts = ["@/specs/python.md"] }
```

### Version 2

```toml
version = 2

[filesets]
python_spec = "@/specs/python.md"
python_files = "@/src/**/*.py"

[relations.governs]
reverse_id = "governed_by"
description = "Artifacts governed by the specification."
reverse_description = "Specifications that apply to the artifact."
rules = ["python_spec => python_files"]
```

With `@/src/app.py` present, the first query should include it. The second should return `@/specs/python.md`, even if the specification is missing. The third should return no dependencies.

```bash
depmesh -p llm dependencies -r governs @/specs/python.md
depmesh -p llm dependencies -r governed_by @/src/app.py
depmesh -p llm dependencies -r governed_by @/README.md
```

## Pair Each Module with Its Test

This independent example maps modules directly under `@/src/` to their corresponding tests under `@/src/tests/`. Both v1 directions use an input capture to find an existing file.

### Version 1

```toml
version = 1

[[relations]]
id = "tested_by"

[[relations]]
id = "tests"

[[rules]]
relation = "tested_by"
input = { type = "glob", pattern = "@/src/{*module}.py" }
output = { type = "files", pattern = "@/src/tests/test_{module}.py" }

[[rules]]
relation = "tests"
input = { type = "glob", pattern = "@/src/tests/test_{*module}.py" }
output = { type = "files", pattern = "@/src/{module}.py" }
```

### Version 2

```toml
version = 2

[filesets]
production = "@/src/*.py"

[filesets.named_tests]
files = "@/src/tests/test_{*module}.py"
properties = { named_for = "@/src/{module}.py" }

[relations.tested_by]
reverse_id = "tests"
rules = ["production[identity=$P] => named_tests[named_for=$P]"]
```

The test captures `app` from `test_app.py` and derives `named_for = "@/src/app.py"`. The rule requires that value to equal the module's built-in `identity` through the shared variable `$P`. For captures that can be empty, such as a package directory, use an optional reference like `{package?}` in the property template.

With both files present, check the property and query the pair in each direction. The module should return only `test_app.py`, even when `test_other.py` also exists. The reverse query should return only `app.py`.

```bash
depmesh -p llm filesets inspect @/src/app.py @/src/tests/test_app.py
depmesh -p llm dependencies -r tested_by @/src/app.py
depmesh -p llm dependencies -r tests @/src/tests/test_app.py
```

Use these checks with your own IDs and paths when the installed Depmesh accepts version 2. If version 2 is an intermediate step, continue with the next step from `depmesh -p llm skill migrations` and verify the final result.
