# `depmesh` Configuration

`depmesh.toml` defines the files that represent project concepts and the relations between them.

## Example Configuration

```toml
version = 2

[[relations]]
id = "governed_by"
reverse_id = "governs"
description = "Specifications that apply to the artifact."
reverse_description = "Artifacts governed by the specification."

[filesets]
readme = "@/README.md"
"spec.documentation.readme" = "@/specs/documentation/readme.md"
python_files = "@/**/*.py"
python_spec = "@/specs/python.md"

[[rules]]
relation = "governed_by"
expression = "readme => spec.documentation.readme"

[[rules]]
relation = "governed_by"
expression = "python_files => python_spec"
```

The required `version` field must be the integer `2`. The top-level `relations` and `rules` arrays and the `filesets` table may be omitted and default to empty. Unknown fields fail validation.

The directory containing the active configuration is the project root. Use `@/` to anchor paths and glob patterns at that root. Use `/` as the separator. Relative patterns in `glob()` use the project root, and relative CLI arguments use the invocation directory. Dependency output uses normalized root-anchored paths.

The Python rule covers `.py` files in the project root and its subdirectories. Query a Python file to find its specification, or query the specification to list the Python files it governs.

```bash
depmesh -p llm dependencies --relation governed_by @/src/app.py
depmesh -p llm dependencies --relation governs @/specs/python.md
```

## Relations And Rules

Each relation declares a canonical `id` and a `reverse_id`. Both IDs must be unique within the configuration, including across directions. They use one or more lowercase ASCII letters, digits, or underscores. Use the canonical `id` in the rule's `relation` field and the `reverse_id` to query the relationship from its target. The optional `description` and `reverse_description` are nonempty strings that describe the files each direction returns.

Each `[[rules]]` table has two fields, `relation` and `expression`. Write `expression = "source => target"` with one selection on each side of the arrow. Spaces around `=>` are optional. An arrow inside a quoted name or literal is part of that value.

A rule with no variables relates every selected source file to every selected target file. All applicable rules contribute, with duplicate results merged within each relation.

## Selection Expressions

Fileset definitions and rule endpoints use the same expression language. The examples below show TOML quotes around one selection. In a rule, quote the entire expression. Single quotes let you use double quotes inside it, as in `expression = 'backend_modules[module="library"] => python_spec'`.

| Expression | Example | Where to use it |
|---|---|---|
| Exact path | `"@/README.md"` | Fileset definitions |
| Glob | `"@/src/**/*.py"` | Fileset definitions |
| Fileset name | `"backend_code"` | Fileset definitions and rules |
| Scoped property selector | `"backend_modules[module=$M]"` | Fileset definitions and rules |
| Catalog-wide property selector | `'*[kind="module_specification", module=$M]'` | Rules |
| Union | See `release_files` below | Fileset definitions and rules |
| Intersection | `"backend_code & tests"` | Fileset definitions and rules |
| Difference | `"backend_code - tests"` | Fileset definitions and rules |
| Empty selection | `"[]"` | Fileset definitions and rules |

The restrictions in the table apply at every nesting level. A rule can use `*[kind="module_code"]` to search every named fileset. Inside a fileset definition, a property selector must name a fileset. Literal file identities in property constraints are allowed only within fileset definitions.

Use `|` for union. Use parentheses when mixing operators, as in `(backend_code | frontend_code) - tests`, or nesting differences. You can nest parentheses up to 128 levels. You can chain unions or intersections. The immediate operands of each union must be distinct after normalization. A difference takes exactly two operands and excludes the second from the first. Put spaces around `-` because a hyphen can be part of a name.

```toml
[filesets]
backend_code = "@/src/**/*.py"
tests = "@/src/**/tests/**/*.py"
production_code = "backend_code - tests"
release_files = '''
  (production_code | @/tools/**/*.py)
  - @/**/drafts/**
'''
```

Fileset names are nonempty and case-sensitive. The `@/` prefix is reserved for paths. Quote TOML keys containing dots so each is one name. Dots in expressions are part of the name. Bare names may contain ASCII letters, digits, underscores, dots and hyphens, with no leading hyphen. For other names and paths containing spaces or operator characters, use a double-quoted JSON string inside the expression, as in `notes = '"@/docs/Project notes.md"'`. Forward references are allowed. Circular references fail validation.

A bare fileset name selects the referenced fileset's members. Use a property selector to filter by their properties or bind property values to variables. Each file has a separate property map in each fileset it belongs to.

### Reusing Fixed Groups

A fixed group is a union, intersection, or difference with at least one operand. All its operands must be bare fileset names, exact paths, globs, or nested set operations using those same forms. An empty union can appear inside a fixed group. A property selector excludes its enclosing groups from this check. Depmesh still checks nested groups independently.

Define a repeated fixed group once in a named fileset and reference it wherever you need the group, including in rule endpoints. Depmesh compares whole groups after normalization. Reordering a union or intersection still repeats the same group. The order of a difference matters.

```toml
[filesets]
docs = "@/docs/**/*.md"
guides = "@/guides/**/*.md"
drafts = "@/**/drafts/**/*.md"
all_documents = "docs | guides"
published_documents = "all_documents - drafts"
```

If a consumer needs values captured by the group, expose them as properties of the shared fileset and bind them with a scoped property selector.

### Paths And Globs

An `@/` path selects an exact file unless it contains glob syntax. Globs match the entire normalized path and are case-sensitive. `*` and `?` stay within one segment, and `**` can cross directories. `**/` also matches zero directory levels. Bracket classes and escapes such as `[*]` are supported.

`{*name}` captures text in one path segment, and `{**name}` can capture text across segments. An omitted directory in a recursive capture supplies an empty string. Capture names start with an ASCII letter or underscore, contain only ASCII letters, digits, and underscores, and must be unique within the pattern.

Exact paths can select missing files. Globs discover existing regular files, including untracked and hidden files. An explicitly queried path can match a glob before the file exists. Use `exact("@/docs/v[1].md")` to treat the brackets as literal filename characters. Use `glob("@/README.md")` to discover the README only when it exists.

Paths must stay inside the project root. Depmesh rejects symlinks below the root when resolving explicit paths or the literal prefix of a glob. Glob discovery skips symlinks encountered during traversal.

### Reusing Physical Selectors

Two filesets cannot declare the same normalized exact path or the same normalized glob, even inside nested set operations. Depmesh compares exact paths and globs separately. Distinct selectors may match the same files.

For this check, Depmesh treats each captured wildcard as its uncaptured form, regardless of the capture name. For example, `@/src/{*module}.py` and `@/src/*.py` count as the same glob. Declare the glob once in a named fileset and reference that fileset elsewhere. If consumers need the captures, expose them as properties and bind them with scoped property selectors.

## Properties And Bindings

Use a fileset descriptor with a `files` expression and an optional `properties` table. A shorthand selection such as `backend_code = "@/src/**/*.py"` defines a fileset with an empty property map. Use the same descriptor syntax in inline or ordinary TOML tables.

```toml
[filesets.backend_modules]
files = "@/src/{*module}/**/*.py"
properties = { kind = "module_code", module = "{module}" }

[filesets.module_specs]
files = "@/specs/modules/{*module}.md"
properties = { kind = "module_specification", module = "{module}" }
```

Property names are nonempty and use lowercase ASCII letters, digits, and underscores. The `identity` name is reserved for the normalized path of an individual member. Refer to it in a selector with a variable.

Property definitions are string templates. A nonempty constant applies to every member. A required reference such as `{module}` must be supplied by every matching alternative and have a nonempty string value when evaluated. An optional reference such as `{module?}` must name a binding supplied by at least one alternative. It substitutes any supplied string, including an empty capture. If no binding is supplied or the bound property is absent, the template omits the whole property. Substitutions preserve the binding text literally. An empty rendered string also omits the property. Values beginning with `@/` are normalized as file identities.

### Property Selectors

Place one or more comma-separated constraints in brackets after a fileset name or `*`. All constraints apply to a single member's property map in a fileset. Each property name must be declared in at least one fileset or be the built-in `identity` selector.

- `module="library"` matches a literal value exactly. Quoted `"$M"` matches the literal text `$M`.
- `module=missing` matches an absent property. An empty string is invalid in a constraint.
- `module in ["library", "cli", missing]` matches any listed value, including an absent property. The list must be nonempty and cannot contain variables.
- `module=$M` requires a property value and binds it to `M`.
- `module=$M?` binds `M` to the property value or to the distinguished value `MISSING` when the property is absent.

Variable names use the same allowed characters as capture names. Repeated names must bind equal values. `MISSING` compares equal only to `MISSING`. A name that a branch never supplies is unbound. An empty string supplied by a glob capture is a separate value.

A catalog-wide selector that accepts an absent property can match members of filesets that leave it undeclared. Choose a named scope or add a constraint when the rule only applies to a particular group.

A new fileset can reuse an existing property by binding a variable in a selector and referencing it in a template. The selected fileset's other properties and captures stay in that fileset.

```toml
[filesets.library_code]
files = 'backend_modules[kind=$K, module="library"]'
properties = { kind = "{K}" }
```

### Property Naming

A template directly copies a binding when the entire template is a single reference. For each binding, a fileset can declare at most one required copy (`"{module}"`) and one optional copy (`"{module?}"`). A template with additional text, such as `"Module {module}"`, derives a value and falls outside these naming rules.

If a binding comes only from scoped selectors that all bind the same resolved property name, a direct copy must keep that name. This applies even when the selectors use different filesets. In `library_code` above, `kind=$K` supplies `K`, so the direct copy keeps the name `kind` in `kind = "{K}"`.

### Combining Bindings

Each matching path has one assignment of the bindings used by the enclosing expression, property templates, or rule. If multiple union operands match a path, their relevant bindings must agree, including whether each name is bound. Conflicts fail the query even if a later constraint would accept one alternative.

An intersection requires every operand to match with compatible bindings. An unbound name places no equality constraint on the other operands. A difference excludes an included path when its exclusion operand also matches with compatible bindings. The exclusion may use only names guaranteed by the inclusion and contributes no bindings to the result.

A glob supplies every declared capture and a property selector supplies each of its variables. An exact path and a bare fileset name supply no bindings. A union guarantees the bindings guaranteed by all its operands. An intersection guarantees those guaranteed by any operand. A difference keeps the inclusion operand's guarantees.

### Shared Rule Variables

Each rule endpoint must independently guarantee every variable used in the rule. Equal bindings connect the files in either direction, even when the property names supplying them differ. For example, these endpoints use the module properties from the filesets above.

```toml
[[rules]]
relation = "governed_by"
expression = "backend_modules[module=$M] => module_specs[module=$M]"
```

Both `@/src/library/operations.py` and `@/specs/modules/library.md` bind `M` to `library`. Query `governed_by` from the source file to find the module specification or `governs` from the specification to find the module's source files.

### Matching by File Reference

Bind a path-valued property and the referenced file's `identity` to the same variable. In this example, the test's filename and package path determine its `named_for` property. The rule matches that path to a member of the `production_code` fileset defined above.

```toml
[[relations]]
id = "tested_by"
reverse_id = "tests"
description = "Tests that verify the artifact."
reverse_description = "Artifacts verified by the test."

[filesets.named_tests]
files = "@/src/{**package}/tests/test_{*module}.py"
properties = { named_for = "@/src/{package?}/{module}.py" }

[[rules]]
relation = "tested_by"
expression = "production_code[identity=$P] => named_tests[named_for=$P]"
```

For `@/src/tests/test_app.py`, the `package` capture is empty. `{package?}` inserts that empty string and path normalization collapses the extra slash, so `named_for` resolves to `@/src/app.py`. For `@/src/library/tests/test_operations.py`, it resolves to `@/src/library/operations.py`.

Query `tested_by` from the module and `tests` from the test.

```bash
depmesh -p llm dependencies -r tested_by @/src/app.py
depmesh -p llm dependencies -r tests @/src/tests/test_app.py
```

## Validation

Use meaningful fileset names and rules that express the intended project relationships. Add properties when matching by a shared value helps express a repeated relationship. Ask a developer to approve new property names or changes to their meaning.

After editing the configuration, run `depmesh -p llm relations` to check the IDs and descriptions. Check representative files in both directions as shown in the opening example.

The commands validate the selected configuration before performing their work. If a query reports ambiguous bindings, check the overlapping selections for the path in the diagnostic. For empty results, check the relation ID, the endpoint selections, shared bindings, and whether the expected files exist.
