# Configuration

## Goal of the document

This document describes Depmesh configuration and the rules that establish relations between members of named filesets.

## Scope

This specification applies to the configuration file, its validation, and the observable semantics of filesystem-backed dependency discovery.

## Dictionary

- `configuration root` — the directory containing the selected configuration file.
- `binding` — a name paired with a string or the distinguished value `MISSING`.
- `MISSING` — a binding value that represents an absent resolved property.
- `UNBOUND` — the absence of a binding for a name in a match.

## Configuration file discovery

Depmesh MUST follow the Path resolution, Existing configuration selection, Configuration loading, and Configuration initialization contracts in `specs/behavior/config.md` in `llm-tool-cli`.
The default configuration filename MUST be `depmesh.toml`.
Configuration-dependent commands MUST select and validate the file using the invocation directory and optional `--config` before performing their requested work.
The selected configuration file and configuration root MUST remain consistent through execution and output.
Configuration failures MUST preserve the diagnostic information specified by the shared contract.

## TOML structure

The configuration MUST accept these top-level fields.

- `version` — the required integer `2`, validated under the Version contract in `specs/behavior/config.md` in `llm-tool-cli`.
- `relations` — an array of relation declarations, defaulting to an empty array.
- `filesets` — a table of named fileset definitions, defaulting to an empty table.
- `rules` — an array of relation rules, defaulting to an empty array.

Validation MUST reject unknown schema fields.

This configuration relates every `.py` file under the configuration root to `@/specs/python.md`.

```toml
version = 2

[[relations]]
id = "governed_by"
reverse_id = "governs"
description = "Specifications that apply to the artifact."
reverse_description = "Artifacts governed by the specification."

[filesets]
python_files = { glob = "@/**/*.py" }
python_spec = "@/specs/python.md"

[[rules]]
relation = "governed_by"
source = "python_files"
target = "python_spec"
```

## Relations

Each relation MUST be declared once.
The declaration MUST include a canonical `id` and a `reverse_id`.
Both IDs MUST contain one or more lowercase ASCII letters, ASCII digits, or underscores.
Canonical and reverse IDs MUST be distinct across all declarations, including within a single declaration.

A declaration MAY include `description` and `reverse_description`.
Each supplied description MUST be a nonempty string and applies to its corresponding query direction.
Each direction's description SHOULD be written independently and explain the returned artifacts and the queried artifact's role.
Use `artifact` for a generic input and a specific role for the input when the description calls the outputs artifacts.

Depmesh MUST apply the same rule semantics to every relation ID.
Depmesh MUST return only direct relations established by configured rules.
A rule MAY establish a relation from an artifact to itself.

## Filesets

Depmesh MUST support project-defined filesets and properties across programming languages and project layouts.
The `filesets` table maps names to definitions.
Fileset names MUST be nonempty, unique, and case-sensitive.
Fileset names beginning with `@/` MUST fail validation.
Dots in names are literal characters.
Use quoted TOML keys for names that contain dots.

A definition MUST be either a selection expression or a descriptor with a required `files` selection expression and an optional `properties` table.
The shorthand expression and a descriptor with no `properties` both declare an empty property map.
Descriptors MAY use inline or ordinary TOML tables.

A fileset MAY have zero or more members.
Membership and member properties MUST follow from the configuration and the normalized path under [File existence](#file-existence).
Membership and property resolution for a known path MUST be independent of other fileset members.
A member MUST have exactly one resolved property map in a fileset, including an empty map when no properties resolve.
A file MAY belong to any number of filesets, including none.
Each membership MUST retain its own property map.

Fileset definitions MAY refer to other filesets, including filesets declared later in the configuration.
This applies to both bare fileset references and scoped property selectors.
References MUST name declared filesets and MUST form an acyclic graph.

## Selection expressions

Fileset definitions and rule endpoints MUST use the expression forms below.
For a given path, a successful match MUST produce one unambiguous binding assignment.

| Expression | Example | Where allowed |
|---|---|---|
| Exact path | `"@/README.md"` | Fileset definitions |
| Glob | `{ glob = "@/src/**/*.py" }` | Fileset definitions |
| Bare fileset reference | `"backend_python"` | Fileset definitions and rule endpoints |
| Scoped property selector | `{ fileset = "backend_modules", properties = { module = "library" } }` | Fileset definitions and rule endpoints |
| Catalog-wide property selector | `{ properties = { kind = "module_artifacts" } }` | Rule endpoints |
| Union | `{ union = ["backend_python", "frontend_typescript"] }` | Fileset definitions and rule endpoints |
| Intersection | `{ intersection = ["backend_python", "backend_tests"] }` | Fileset definitions and rule endpoints |
| Difference | `{ difference = ["backend_python", "backend_tests"] }` | Fileset definitions and rule endpoints |

The allowed forms and context restrictions MUST apply at every nesting level.
A set operation in a fileset definition MAY combine exact paths, globs, bare fileset references, and scoped property selectors.
A set operation MUST use its named form.
A union MAY have no operands, in which case it selects no paths.
An intersection MUST have at least one operand.
A difference MUST have two operands, in inclusion and exclusion order.

A bare fileset reference MUST evaluate the named fileset's selection with that definition's relevant bindings.
It MUST report ambiguous matches and select members without evaluating the referenced fileset's own property templates.
Property selectors within that fileset's selection still resolve properties from the filesets they select.
A bare reference supplies no bindings to the enclosing expression and exports no captures or properties.

### Paths and globs

Exact paths MUST follow the Identifiers, Normalization, and Filesystem containment contracts in `specs/behavior/paths.md` in `llm-tool-cli`.
Configured globs MUST follow the project glob contract under Glob patterns in that specification.
Depmesh MUST normalize and validate configured globs during configuration loading.
Configured paths and patterns use the configuration root as their base.
Configuration and output MUST use `/` as the separator and `@/` to identify a project-root-anchored path.
A string selection beginning with `@/` is the literal identity of a file.
Depmesh MUST compare and deduplicate paths by their normalized identities.

Globs match the entire normalized path.
A glob MAY declare captures using `{*name}` for one segment and `{**name}` for text that can span segments.
Capture syntax and matching MUST follow the shared Glob patterns contract.
Each declared capture MUST supply a binding on a match, including when its value is the empty string.

### Bindings

Capture names and property-selector variables MUST start with an ASCII letter or underscore and contain only ASCII letters, ASCII digits, and underscores.
Names are case-sensitive and local to the containing fileset definition or relation rule.
Captures and property selectors within that scope use the same binding namespace.

A supplied string, including the empty string, MUST compare equal only to the same string.
`MISSING` MUST compare equal only to `MISSING`.
An `UNBOUND` name supplies no value for an equality comparison.
The strings `"MISSING"` and `"UNBOUND"` are ordinary literal strings in configuration.

For ambiguity checks, a binding is relevant when used by an enclosing expression comparison, a property template, or a shared rule variable.
Depmesh MUST determine relevant names from the containing fileset definition or rule.
They MUST be independent of the query, requested properties, and values supplied by the opposite rule endpoint.
Unused captures MAY differ or be absent across matching alternatives.

### Property selectors

A property selector MUST have a nonempty `properties` table.
In a fileset definition it MUST name a fileset with the `fileset` field.
In a rule it MAY omit that field to select across the catalog.

All constraints MUST be satisfied by one member's resolved property map in a fileset, together with the member's `identity` when requested.
A catalog-wide selector MUST combine the scoped matches under the same ambiguity rules as a union.
A constraint MUST name a property declared in at least one fileset or the built-in `identity`.
A member's map can lack a property, including when its fileset leaves that property undeclared.
Catalog-wide selectors that accept an absent property can match members of these filesets.

Each constraint MUST use one of the following forms.

- A literal string matches an equal resolved value. The empty string matches an absent property.
- A nonempty array of literal strings matches any of those literals. An empty string entry matches an absent property.
- `"$NAME"` requires a resolved value and binds that value to `NAME`.
- `"$NAME?"` binds `NAME` to the resolved value if present or to `MISSING` if absent.

An initial `$$` escapes one leading dollar and makes the value a literal.
An initial single dollar introduces a variable, with an optional trailing `?`.
All other strings are literals.
Depmesh MUST compare literals for exact equality without interpreting pattern or template syntax.

A literal beginning with `@/` MUST be normalized as a file identity.
Such literals are permitted only in fileset definitions.
The built-in `identity` supplies the normalized path of an individual member and MUST take a variable constraint.
The optional form has the same meaning for `identity` because each member has a path.

A selector MUST supply only its explicitly named bindings.
Repeated names within a selector MUST bind equal values for it to match.
The selector MUST report an ambiguity in the referenced fileset's selection even when its constraints would accept only one of the conflicting assignments.

### Set operations

Set operations MUST use each evaluated operand's own match and propagate any ambiguity as a configuration error.

A union MUST select a path exactly when at least one operand matches and all matching operands agree on their assignments for every relevant name.
This agreement MUST include whether each name is bound.
Depmesh MUST report conflicts regardless of operand order.

An intersection MUST select a path exactly when every operand matches and their supplied bindings agree on shared names.
An operand in which a name is `UNBOUND` leaves other operands free to supply it.
The result MUST combine the compatible bindings.

A difference MUST select a path exactly when its inclusion matches and its exclusion has no compatible match for that path.
The exclusion MAY use only names guaranteed by the inclusion.
The result MUST contain only the inclusion's bindings.

### Binding availability

Depmesh MUST establish binding guarantees from the expression structure independently of filesystem state.

| Expression | Guaranteed bindings |
|---|---|
| Exact path or bare fileset reference | None |
| Glob | Every capture in the normalized pattern |
| Property selector | Every required or optional variable in its constraints |
| Union | Names guaranteed by every operand, with none for an empty union |
| Intersection | Names guaranteed by any operand |
| Difference | Names guaranteed by its inclusion operand |

A name can be supplied by some alternatives without being guaranteed.
Names used only in an exclusion operand are unavailable to the enclosing expression.

## Property definitions and values

Each fileset MUST have one property definition map.
A property name describes what its value means for a member of that fileset.
Names in the map MUST contain one or more lowercase ASCII letters, ASCII digits, or underscores.
The map MUST reject the reserved name `identity`.

A definition MUST be a string template, with leading and trailing whitespace preserved.
A template MAY be a constant or refer to bindings supplied by the fileset's selection.
A property selector in that selection can bind values from another fileset for use in these templates.
The new fileset resolves only the properties it declares.

A required reference `{name}` MUST name a binding guaranteed by the selection.
Evaluation MUST require a nonempty string value for the binding.
An empty string, `MISSING`, or `UNBOUND` MUST cause a required reference to fail, including when an optional reference would omit the same property.
The diagnostic MUST identify the binding name and the property template.

An optional reference `{name?}` MUST name a binding that the selection can supply.
It MUST substitute any supplied string, including an empty capture.
If the name is `UNBOUND` or the value is `MISSING`, evaluation MUST omit the entire property.

Substitution MUST insert binding text unchanged as literal text.
An empty rendered string, including an empty constant, MUST be omitted from the resolved map.
A rendered value beginning with `@/` MUST be normalized as a file identity.
All other nonempty values MUST retain their surrounding whitespace.

## Rules

Each rule MUST have exactly three fields.

- `relation` — the canonical ID of a declared relation.
- `source` — a selection expression for one endpoint.
- `target` — a selection expression for the other endpoint.

A query using the canonical ID uses the queried artifact as the source.
A query using the reverse ID uses the queried artifact as the target.
Both directions MUST use the same rules, selection conditions, and binding equality.

Variable names are shared across the endpoints, even when they bind different properties.
Each endpoint MUST independently guarantee every name used by the rule.
An optional selector variable guarantees a binding even when the value is `MISSING`.

**Example:** A rule can bind the same variable to a file's `identity` at one endpoint and a test's `named_for` value at the other.

A rule MUST connect two identities exactly when they match their endpoints and their assignments for all rule variables are equal.
When a rule has no variables, endpoint membership is sufficient.
Depmesh MUST establish the unambiguous match at each endpoint independently of the other endpoint's bindings.
All applicable rules MUST contribute their results.
Repeated discoveries of the same pair under the same relation MUST contribute one result.

### Sibling Python tests

When a package puts its tests in a `tests` subdirectory, the test path can identify the module it verifies.
Use a test's `named_for` property to store that path and match it to the module's `identity`.

```toml
version = 2

[[relations]]
id = "tested_by"
reverse_id = "tests"

[filesets]
python_files = { glob = "@/src/**/*.py" }
test_files = { glob = "@/src/**/tests/**/*.py" }
production = { difference = ["python_files", "test_files"] }

[filesets.named_tests]
files = { glob = "@/src/{**package}/tests/test_{*module}.py" }
properties = { named_for = "@/src/{package?}/{module}.py" }

[[rules]]
relation = "tested_by"
source = { fileset = "production", properties = { identity = "$P" } }
target = { fileset = "named_tests", properties = { named_for = "$P" } }
```

For `@/src/tests/test_app.py`, the recursive capture supplies an empty string.
The optional reference substitutes that string and path normalization produces `@/src/app.py`.
The rule connects the test to that file when it also belongs to `production`.

Query `tested_by` from the module and `tests` from the test.

```bash
depmesh -p llm dependencies -r tested_by @/src/app.py
depmesh -p llm dependencies -r tests @/src/tests/test_app.py
```

## File existence

Membership checks and property resolution for a supplied identity MUST consider both existing regular files and missing paths.
Existing directories and other nonregular entries are ineligible.

Glob discovery MUST enumerate existing regular files under the File enumeration contract in `specs/behavior/paths.md` in `llm-tool-cli`.
This includes hidden files and files outside version control.
Exact-path selections MUST also discover eligible missing paths.
Fileset references and property selectors MUST pass through discovered missing paths that satisfy the selection.
A union or intersection can obtain a missing candidate from any operand.
A difference MAY obtain a missing candidate only from its inclusion operand.
Every discovered path MUST satisfy the full expression, including binding constraints and exclusions.

A relation between two existing eligible files MUST be discoverable from either endpoint using its corresponding relation ID.
A supplied missing path can match a glob.
Discovering that path from the other endpoint requires an exact-path selection that contributes it.

Discovery MUST reflect file creation, renaming, and deletion without manual synchronization.
Discovery MUST leave project files intact.
Results MUST be independent of which artifacts were queried previously.
Discovery MUST operate without requiring a separate indexing or refresh command or a running service.

## Validation and errors

Depmesh MUST perform all declaration checks when loading a configuration.
A violation MUST fail configuration loading with a configuration error.
Declaration checks MUST be independent of current fileset membership.
Depmesh MUST accept unused filesets and selections with no current matches when they pass all declaration checks.

### Schema, declarations, and bindings

Configuration loading MUST enforce the declaration constraints in the following contracts.

- [TOML structure](#toml-structure), including the schema version and supported fields.
- [Relations](#relations), including distinct IDs in both directions.
- [Filesets](#filesets), including declared names and acyclic references.
- [Selection expressions](#selection-expressions), including context restrictions and binding availability.
- [Property definitions and values](#property-definitions-and-values), including template references to available bindings.
- [Rules](#rules), including relation IDs and binding guarantees for both endpoints.

### Duplicate physical selectors

This check MUST compare exact-path and glob selectors declared in different filesets, including selectors nested within set operations.
It MUST compare exact paths by their normalized identities and compare globs by their canonical path matchers.
Exact paths and globs are distinct selector forms because they have different discovery behavior for missing files.

To compare globs, Depmesh MUST use the normalized matcher structure under the contract referenced in [Paths and globs](#paths-and-globs).
Captured and uncaptured forms of the same wildcard MUST contribute the same matching operation to this comparison, regardless of capture names.
The comparison MUST preserve wildcard boundaries, character classes, and recursive wildcard behavior.

The check MUST report an error when different filesets declare the same normalized exact path as a selector.
It MUST also report an error when different filesets declare globs with the same canonical matcher, including captured and uncaptured forms.
The error MUST name the fileset and locate the selector for each occurrence.
Each error requires one named fileset to define the shared selector, with references at the other occurrences involved in the error.
A bare reference to that fileset supplies membership.
When a consumer needs capture-derived values, use properties of the shared fileset and bind those properties through a scoped selector.

**Example:** With `readme = "@/README.md"` and a declared `guides` fileset, `documentation = { union = ["readme", "guides"] }` includes the README through the shared declaration.

**Counterexample:** With the same `readme` and `guides` filesets, `documentation = { union = ["@/./README.md", "guides"] }` fails configuration loading.
The nested exact selector normalizes to the identity declared by `readme`.

**Example:** Separate filesets can declare `{ glob = "@/src/{*left}{*right}.py" }` and `{ glob = "@/src/**.py" }`.
The first pattern has two wildcards that each stay within a path segment.
The recursive wildcard in the second pattern can cross directory boundaries.

**Counterexample:** Declaring `{ glob = "@/src/{**package}/{*module}.py" }` in one fileset and `{ glob = "@/src/**/*.py" }` in another fails configuration loading.
Both patterns have the same canonical matcher.

### Repeated selection expressions

Depmesh MUST compare explicitly written set operations with at least one operand in fileset definitions and in both rule endpoints.
The check MUST consider operations at every nesting level and compare occurrences across those locations.
The comparison MUST use the operation and its operands recursively, preserving explicit nesting.
Operands MUST compare by their selection form and normalized values, including referenced fileset names, property constraints, and binding declarations.
A bare reference contributes its fileset name.
The referenced selection is checked at its declaration.
For glob operands, the comparison MUST include capture names and their wildcard positions in addition to the canonical path matcher.
Union and intersection operands MUST compare without regard to order.
Difference operands MUST compare in inclusion and exclusion order.
A flat union contributes a single group containing all of its operands.
A nested operation contributes its own group.

Depmesh MUST report repeated groups as configuration errors.
The error MUST identify each occurrence by its fileset or rule endpoint and its location within the selection.
For this check, a group supplies only membership when all of its leaves are exact paths, globs without captures, bare fileset references, or scoped property selectors with only literal constraints.
When the repeated group supplies only membership and is the complete selection of an existing named fileset, the author MUST use one existing named definition for the group and reference it at the other occurrences.
The error MUST name an eligible fileset when this reuse is required.
Each consuming fileset may declare its own property definitions.

**Example:** Given declared filesets `application_code`, `utility_code`, and `review_scope`, define `project_code = { union = ["application_code", "utility_code"] }`.
A rule can use `source = { intersection = ["project_code", "review_scope"] }` to reuse the named group.
Another rule can use `source = { union = ["application_code", "utility_code", "review_scope"] }`, which declares a single three-operand group.

**Counterexample:** With the same `project_code` definition, `source = { intersection = [{ union = ["utility_code", "application_code"] }, "review_scope"] }` fails configuration loading.
The nested union repeats the named group's selection with its operands reversed.

**Example:** Suppose the disjoint filesets `ingestion_modules` and `export_modules` and the fileset `module_specs` each declare `module`.
Use the union of `{ fileset = "ingestion_modules", properties = { module = "$M" } }` and `{ fileset = "export_modules", properties = { module = "$M" } }` as the `files` expression of `module_sources`.
Its property map `properties = { module = "{M}" }` exposes the value that each operand guarantees.
A rule can reuse the group with `source = { fileset = "module_sources", properties = { module = "$M" } }` and match the corresponding specification with `target = { fileset = "module_specs", properties = { module = "$M" } }`.

**Counterexample:** Copying the `module_sources` union into the rule's `source` repeats the group and fails configuration loading.
The scoped selector in the example preserves the binding needed by the rule.

Resolving a repeated group that uses a catalog-wide selector can require expressing the selection through named scopes.
A new fileset adds a property context to the catalog.
An empty property map can supply `MISSING` to an optional catalog-wide variable and conflict with a value from an existing fileset.

### Property naming

A template directly copies a binding when its complete text consists of a single required or optional binding reference.
If all sources of a copied binding are scoped selectors of the same resolved property name, the property that declares the copied value MUST use that name.
Within one fileset, a direct copy of a binding in a given required or optional form MUST be declared under at most one property name.
A property naming error MUST identify the fileset and the affected properties by name.

**Example:** A fileset using `files = { fileset = "module_sources", properties = { module = "$M" } }` can declare `properties = { module = "{M}" }` to copy the value under the source property name.
The same property map can include `module_label = "Module {M}"` because that template derives a new string.

**Counterexample:** With the same scoped selector, `properties = { module_name = "{M}" }` fails configuration loading because the template copies `module` under a different name.

**Counterexample:** With `files = { glob = "@/modules/{*name}.md" }`, `properties = { module = "{name}", module_name = "{name}" }` fails configuration loading.
Both property names directly copy the same capture.

### Errors during matching and discovery

Depmesh MAY detect an ambiguity that depends on a particular path when it matches that path.
An ambiguous match or conflicting property assignment MUST be a configuration error when encountered.
The diagnostic MUST identify the file, the affected fileset or rule expression, and the conflicting bindings or property assignments.
Template evaluation errors and invalid paths MUST follow the applicable configuration or environment error contracts.
Filesystem access failures MUST follow the shared environment error contract.

## Configuration authoring

Projects SHOULD define semantic filesets before writing relation rules.
Use named singleton filesets for individual files and reuse names for shared scopes.
Physical layout belongs in fileset definitions.
Configurations SHOULD prefer root-anchored paths.
Introduce properties and variables where a repeated relationship depends on a shared value.
A rule MAY rely on its filesets' names and declared properties so that projects can reuse the rule with different physical layouts.

Use property selectors to pull in a specific binding when composing filesets.
Scope selectors to a named fileset when different memberships give a property different meanings.
When a local capture serves only to supply one property by direct copy, authors SHOULD use the property name for the capture to make the mapping clear.
A template that derives a value may name the capture for its role in the path.
For example, `module = "app.{command}"` uses a command name to derive a module.
Agents MUST obtain human developer approval before introducing a new property name or changing the meaning of an existing one.

## Compatibility rules

Breaking changes to the configuration contract MUST be specified before implementation.
