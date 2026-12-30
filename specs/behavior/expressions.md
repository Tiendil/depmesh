# Selection and rule expressions

## Goal of the document

This document describes how Depmesh expressions select files, bind values, and define rule endpoints.

## Scope

This specification applies to expressions in fileset definitions, member listings, direct task selections and relation rules.
It covers expression validation and selection matching.
File discovery, property templates and the conditions for connecting two rule endpoints are out of scope.

## Expression forms

In [fileset definitions](./config.md#filesets), a selection expression MUST be a TOML string, either on its own or in the `files` field of a descriptor.
An expression supplied for [member listing](./cli.md#list-members) or [direct file selection](./cli.md#direct-file-selection) MUST follow the same syntax, binding rules and restrictions as the decoded `files` string of a fileset without property templates.
It MUST use the active configuration's fileset and property names without declaring a new fileset.
For a given path, a successful match MUST produce one unambiguous binding assignment.
Depmesh MUST compare selections in their normalized forms.

The examples show the TOML quotes around a single selection.
In a rule, put the quotes around the entire rule expression.

| Expression | Example in TOML | Where allowed |
|---|---|---|
| Exact path | `"@/README.md"` | Fileset definitions |
| Glob | `"@/src/**/*.py"` | Fileset definitions |
| Explicit exact path | `'exact("@/src/[old].py")'` | Fileset definitions |
| Explicit glob | `'glob("@/README.md")'` | Fileset definitions |
| Bare fileset reference | `"backend_python"` | Both |
| Scoped property selector | `'backend_modules[module="library"]'` | Both |
| Catalog-wide property selector | `'*[kind="module_artifacts"]'` | Rule endpoints |
| Union | See the `documentation` expression below | Both |
| Empty union | `"[]"` | Both |
| Intersection | `"backend_python & backend_tests"` | Both |
| Difference | `"backend_python - backend_tests"` | Both |

These restrictions MUST apply at every nesting level.
A rule endpoint MUST reject paths and globs, including explicit forms and literal file identities in constraints.
Neither fileset definitions nor rule endpoints can contain relation queries.

## Expression syntax

Whitespace between tokens and around an expression is insignificant, including newlines.
Bare and quoted fileset names MUST follow the [fileset naming rules](./config.md#filesets).
A bare path starts with `@/` and ends at whitespace, a double quote, a parenthesis, `|` or `&`.
The contents of a glob character class belong to the pattern.
Use a double-quoted JSON string inside the expression for a path containing spaces or operator characters.
Depmesh MUST preserve the decoded contents of the quoted string, including surrounding whitespace.
A quoted operand beginning with `@/` selects a path under the same rules as a bare path.
Other quoted operands name filesets.

Parentheses group an expression.
An expression MUST contain at most 128 levels of nested parentheses.
An expression MUST use parentheses to mix different set operators or to nest a difference.
The difference operator `-` MUST have whitespace on both sides to distinguish it from a hyphen in a name or path.
A difference has exactly two operands in inclusion and exclusion order.
A chain of unions or intersections MUST form one operation with all its immediate operands.
Parentheses around a nested operation preserve that group.
An empty union selects no paths.
A union MUST have distinct immediate operands.

```toml
[filesets]
python_files = "@/src/**/*.py"
tests = "@/src/**/tests/**/*.py"
production = "python_files - tests"
documentation = '''
  "@/Project Notes.md"
  | (@/docs/**/*.md - @/docs/drafts/**)
'''
```

## Rule expressions

Each entry in a relation's [rules array](./config.md#rules) MUST be a single TOML string containing two selection expressions separated by exactly one top-level `=>`.
The left selection is the source and the right selection is the target.
Each selection MUST independently follow the syntax and restrictions for rule endpoints.
Whitespace around `=>` is optional and MAY include newlines.
An arrow inside a quoted literal is part of that value.
In `rules = ['docs[label="a => b"] => guides']`, only the second arrow separates the selections.

## Fileset references

A bare fileset reference MUST evaluate the named fileset's selection with that definition's relevant bindings.
It MUST report ambiguous matches and select members without evaluating the referenced fileset's own property templates.
Property selectors within that fileset's selection still resolve properties from the filesets they select.
A bare reference supplies no bindings to the enclosing expression and exports no captures or properties.

## Paths and globs

Exact paths MUST follow the Identifiers, Normalization, and Filesystem containment contracts in `specs/behavior/paths.md` in `llm-tool-cli`.
Configured globs MUST follow the project glob contract under Glob patterns in that specification.
Depmesh MUST normalize and validate configured globs during configuration loading.
Configured paths and patterns use the configuration root as their base.
Configuration and output MUST use `/` as the separator and `@/` to identify a project-root-anchored path.
For a path operand beginning with `@/`, Depmesh MUST classify the normalized path as a glob when it contains a wildcard (`*` or `?`), a capture, or a bracket character class under the shared glob contract.
An unmatched opening bracket is literal.
Malformed captures MUST fail validation.
All other path operands select exact identities.
The explicit forms `exact("...")` and `glob("...")` take one quoted string and override automatic classification.
An explicit exact path MUST begin with `@/`.
An explicit glob MAY also use a root-relative pattern.
Under [File existence](./config.md#file-existence), an exact selection can discover a missing file, while a glob with the same literal path discovers only an existing regular file.
Depmesh MUST compare and deduplicate paths by their normalized identities.

Globs match the entire normalized path.
A glob MAY declare captures using `{*name}` for one segment and `{**name}` for text that can span segments.
Capture syntax and matching MUST follow the shared Glob patterns contract.
Each declared capture MUST supply a binding on a match, including when its value is the empty string.

## Bindings

Capture names and property-selector variables MUST follow the case-sensitive [identifier syntax](./config.md#identifier-syntax).
Names are local to the containing fileset definition or relation rule.
Captures and property selectors within that scope use the same binding namespace.

A supplied string, including the empty string, MUST compare equal only to the same string.
`MISSING` MUST compare equal only to `MISSING`.
An `UNBOUND` name supplies no value for an equality comparison.
The strings `"MISSING"` and `"UNBOUND"` are ordinary literal strings in configuration.

For ambiguity checks, a binding is relevant when used by an enclosing expression comparison, a [property template](./config.md#property-definitions-and-values), or a shared rule variable.
Depmesh MUST determine relevant names from the containing fileset definition or rule.
They MUST be independent of the query, requested properties, and values supplied by the opposite rule endpoint.
Unused captures MAY differ or be absent across matching alternatives.

## Property selectors

A property selector MUST enclose one or more comma-separated constraints in brackets after its scope.
Property names in constraints MUST follow the [identifier syntax](./config.md#identifier-syntax) and appear without quotes.
For example, `documents[doc_kind=$K]` binds the property `doc_kind` to the variable `K`.
Each property name MUST occur at most once in a selector.
The scope MUST be a fileset name in a fileset definition.
In a rule it MAY be `*` to search all named filesets.

All constraints MUST be satisfied by one member's resolved property map in a fileset, together with the member's `identity` when requested.
A catalog-wide selector MUST combine the scoped matches under the same ambiguity rules as a union.
A constraint MUST name a property declared in at least one fileset or the built-in `identity`.
A member's map can lack a property, including when its fileset leaves that property undeclared.
Catalog-wide selectors that accept an absent property can match members of these filesets.

Each constraint MUST use one of the following forms.

- `module="library"` matches an equal resolved value.
- `module=missing` matches an absent property.
- `module in ["library", "cli", missing]` matches any listed value.
  The list MUST contain at least one literal or `missing` and MUST NOT contain variables.
- `module=$M` requires a resolved value and binds that value to `M`.
- `module=$M?` binds `M` to the resolved value if present or to `MISSING` if absent.

A literal MUST be a nonempty double-quoted JSON string.
Depmesh MUST compare the decoded text literally, preserving whitespace and interpreting no variables, patterns or templates inside it.
For example, `"$M"` and `"missing"` are literal values.

A literal beginning with `@/` MUST be normalized as a file identity.
Such literals are permitted only in fileset definitions.
The built-in `identity` supplies the normalized path of an individual member and MUST take a variable constraint.
The optional form has the same meaning for `identity` because each member has a path.

A selector MUST supply only its explicitly named bindings.
Repeated names within a selector MUST bind equal values for it to match.
The selector MUST report an ambiguity in the referenced fileset's selection even when its constraints would accept only one of the conflicting assignments.

## Set operations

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

## Binding availability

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

## Validation and errors

Validation MUST reject malformed expressions and trailing input.
A table or array used as a selection MUST fail validation.
A syntax error MUST identify the affected field or option and the line and column within the full decoded string or argument, counting from one.
A syntax error in a rule endpoint MUST also identify whether it affects the source or the target.

Depmesh MAY detect an ambiguity that depends on a particular path when it matches that path.
An ambiguous match MUST be a configuration error when encountered.
The diagnostic MUST identify the file, the affected fileset or rule expression, and the conflicting bindings.
