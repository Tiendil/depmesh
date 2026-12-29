# Configuration

## Goal of the document

This document describes Depmesh configuration and the rules that establish relations between members of named filesets.

## Scope

This specification applies to the configuration file and its validation.
It covers the observable behavior of check selection, fileset sources and dependency discovery.
It also covers file digests for project paths and the identity of check records.

## Configuration file discovery

Depmesh MUST follow the Project scopes contract in `specs/behavior/config.md` in `llm-tool-cli`.
The default configuration filename MUST be `depmesh.toml`.
Commands using an existing project MUST discover it from the invocation directory and optional `--config`.
An explicit path to a missing file or directory MUST fail discovery with `config_not_found`.
Commands requiring a workspace MUST load and validate the active project's configuration before performing their requested work.
The selected configuration file and configuration root MUST remain consistent through execution and output.
Configuration failures MUST preserve the diagnostic information specified by the shared contract.

## TOML structure

The configuration MUST accept these top-level fields.

- `version` — the required integer `3`, validated under the Version contract in `specs/behavior/config.md` in `llm-tool-cli`.
- `obsolete_pending_retention` — the optional [retention period](#obsolete-pending-retention) for obsolete pending records, defaulting to `"1d"`.
- `filesets` — a table of named fileset definitions, defaulting to an empty table.
- `relations` — a table of relation declarations keyed by canonical ID, defaulting to an empty table.
- `checks` — a table of [check definitions](#check-definitions) keyed by name, defaulting to an empty table.

Validation MUST reject unknown schema fields.

In this configuration, `@/specs/python.md` governs every `.py` file under the configuration root.

```toml
version = 3

[filesets]
python_files = "@/**/*.py"
python_spec = "@/specs/python.md"

[relations.governs]
reverse_id = "governed_by"
description = "Artifacts governed by the specification."
reverse_description = "Specifications that apply to the artifact."
rules = [
  "python_spec => python_files",
]

[checks.conformance]
relation = "governed_by"
description = "Check that each Python file follows its specification."
final_statuses = ["needs_changes", "approved"]

[checks.conformance.statuses]
needs_changes = "The file contradicts the specification."
pending = "The pair has no result yet."
approved = "The file follows the specification."
```

## Obsolete pending retention

The top-level `obsolete_pending_retention` setting MUST apply to [cleanup](./check_records.md#retention-of-obsolete-pending-records) across all configured checks.
Its value MUST be a string in [durationpy syntax](https://github.com/icholy/durationpy#parse), including fractional values and adjacent components such as `1d12h`.
A day MUST equal 24 hours and a week MUST equal 7 days.
A month (`mm`) MUST equal 30 days and a year (`y`) MUST equal 365 days.
Configuration loading MUST reject invalid durations, values outside the supported range and durations that are nonpositive at microsecond precision.

## Identifier syntax

Relation IDs, check names, and property names MUST start with an ASCII letter or underscore.
Each subsequent character MUST be an ASCII letter, an ASCII digit, or an underscore.
Depmesh MUST compare these identifiers case-sensitively.

## Relations

Each relation MUST be declared once in the `relations` table.
The key is the canonical ID, as in `[relations.governs]`.
The declaration MUST include a `reverse_id`.
Canonical and reverse IDs MUST be distinct across all declarations, including within a single declaration.

A declaration MAY include `description` and `reverse_description`.
Each supplied description MUST be a nonempty string and applies to its corresponding query direction.
Each direction's description SHOULD be written independently and explain the returned artifacts and the queried artifact's role.
Use `artifact` for a generic input and a specific role for the input when the description calls the outputs artifacts.

Depmesh MUST apply the same rule semantics to every relation ID.
Depmesh MUST return only direct relations established by configured rules.
A rule MAY establish a relation from an artifact to itself.

## Fileset sources

A [fileset](#filesets) MAY obtain explicit paths from a command or Git.
These paths MUST act like exact paths for membership and discovery, including eligible missing paths.
The source MUST supply no bindings.
A reference to such a fileset MUST work wherever a fileset reference is allowed.

**Example:** If Git reports a deleted file `src/old.py`, the intersection `changed & python_files` can include it even when the glob in `python_files` cannot discover it alone.
Using this intersection in a rule makes the relation depend on the diff.
Using it as a check filter leaves the relation unchanged.

### Command arguments

Each command MUST be a nonempty array of strings.
The first string MUST be a nonempty executable name or path.
Each subsequent string supplies one argument and MAY be empty.
Depmesh MUST preserve the order and exact text of all strings, including surrounding whitespace.

### Git sources

The `git` field MUST select either `"diff"` or `"untracked"`.

With `git = "diff"`, the descriptor MUST specify `revision` as a nonblank string naming one Git revision, excluding options and revision ranges.
The descriptor MAY specify `staged`, a boolean defaulting to false.
By default, Depmesh MUST compare the revision directly with the working tree, including staged and unstaged changes to tracked paths.
When `staged` is true, Depmesh MUST compare the revision with the index instead.
The result MUST include deleted paths and both paths of a rename.

With `git = "untracked"`, Depmesh MUST select untracked paths outside Git's standard exclusions.
The descriptor MUST NOT specify `revision` or `staged`.

Both operations MUST return only paths beneath the configuration root, even in a subdirectory of a repository.
Git paths MUST be literal UTF-8 filenames relative to that root, preserving whitespace, line breaks and any initial `@/`.
Depmesh MUST reject invalid output as a whole.
Git selects paths only.
File states and digests MUST still refer to the working tree.

### Source execution

Configuration loading MUST validate each declaration without checking executable availability, resolving revisions or running commands.
Depmesh MUST run a command or Git source only on the first request for that fileset in an invocation.
Every later request MUST reuse the selected paths or the failure across matching, discovery and checks.
Different names MUST resolve independently even when their commands are identical.
Depmesh MUST NOT run unused sources or reuse results across invocations.

Depmesh MUST run the configured executable directly without a shell.
The working directory MUST be the configuration root.
The command MUST receive end of file on standard input without consuming Depmesh's input.
Depmesh MUST capture standard output and standard error separately.

On exit code zero, Depmesh MUST use only standard output and ignore standard error.
For a `command` source it MUST parse the [path list](#command-output).
If the command exits unsuccessfully, Depmesh MUST discard standard output and report the return code and standard error.
When reporting standard error, Depmesh MUST decode it as UTF-8, replacing invalid sequences with `U+FFFD`.
If the command cannot start, Depmesh MUST report the reason.

Failure to start, unsuccessful execution, and invalid output MUST each fail the selection with an environment error.
The diagnostic scope MUST identify the fileset by name.

### Command output

A fileset command MUST write one UTF-8 path per line to standard output.
Depmesh MUST accept LF and CRLF line endings.
The last line MAY omit its line ending.
An empty stream selects no files.
Each path MUST be nonempty and MUST NOT contain a NUL byte or a carriage return.
Depmesh MUST preserve whitespace, including leading and trailing spaces, and treat quotes and backslashes literally.

Each path MUST be relative to the configuration root or start with `@/`.
Depmesh MUST reject absolute filesystem paths.
Depmesh MUST normalize both forms under the Identifiers and Normalization contracts in `specs/behavior/paths.md` in `llm-tool-cli`, treating relative paths as if prefixed with `@/`.
Parsing MUST accept missing paths and deduplicate paths by normalized identity.

If a line contains invalid UTF-8 or an invalid path, Depmesh MUST reject the entire selection.
The diagnostic MUST identify the first invalid line, counting from one, and distinguish invalid encoding from an invalid path.
For an invalid path, the diagnostic MUST include its original spelling.

## Check definitions

Each entry in `checks` MUST name one check definition.
Several checks MAY assess the same relation independently.

Each definition MUST specify `relation` using the canonical or reverse ID of a declared relation.
The declared ID sets the processing order within the check.
For a chain `a → b → c`, the canonical ID gives `(a, b)` precedence over `(b, c)` and the reverse ID gives `(b, c)` precedence over `(a, b)`.
The source and target of each pair MUST follow the [canonical rule](#rules) in both directions.
An optional `description` MUST be a nonempty string describing what the check assesses.

Each check MAY list other checks by name in a `prerequisites` array.
Omitting the array MUST be equivalent to specifying `prerequisites = []`.
A prerequisite declares that the named check takes precedence when the two assessments share an artifact.
Neither the order of the names in the array nor the order of check definitions gives a check precedence.

Each name MUST refer to a declared check, which MAY appear later in the configuration.
The array MUST NOT contain duplicate names or the declaring check's own name.
Depmesh MUST accept cycles between distinct checks.

Depmesh MUST validate check definitions when loading the configuration without running the checks.
For each unknown relation reference, the diagnostic MUST identify the check name and the supplied relation ID.
For each unknown prerequisite or self-reference, the diagnostic MUST identify the declaring check and the offending name.
Declaring a check MUST leave relation rules and dependency query results unchanged.

### Status definitions

Every check MUST declare a `statuses` table mapping nonempty status names to nonempty text descriptions.
Depmesh MUST preserve declaration order and the exact text of names and descriptions, including case and surrounding whitespace.
Status references MUST match names exactly.
Each table MUST include `pending` in any position and at least one other status.
Only `pending` denotes the absence of a [check result](./check_records.md#visibility-and-currency).

Every check MUST declare `final_statuses` as a nonempty array of distinct status names from its own table, even when it has no processors.
The array MUST exclude `pending`.
Exactly these statuses count as final for the check.
The order of `final_statuses` MUST NOT affect [processing order](./check_records.md#processing-order).

### Processor definitions

A check MAY declare a `processors` table keyed by names local to that check.
Processor names MUST follow the case-sensitive [identifier syntax](#identifier-syntax).
An absent or empty table declares no processors.
Each processor MUST declare `input` and `output` as nonempty arrays of distinct status names from the check's `statuses` table.
Each processor MUST declare a case-sensitive `kind` that names a [Python processor module](./processing.md#python-processor-modules).
The value MUST consist of one or more [identifiers](#identifier-syntax) separated by single dots.
Depmesh MUST resolve a single identifier only under `depmesh.lib.processors` and use a dotted name as an absolute module name.
It MUST use the Python import path of the running Depmesh environment without adding the project directory or trying alternative names.

For example, `codex_cli` and `depmesh.lib.processors.codex_cli` select the same built-in.
If only `my_project.processors.review` exists, `review` fails and the project must supply the dotted name.

Configuration loading MUST import each configured module and validate the processor table against that module's configuration model.
An invalid kind, import failure, missing or incompatible interface, or invalid settings MUST fail configuration loading and identify the check and processor.
Importing a module runs its Python initialization code, including for commands that only query dependencies.
Projects SHOULD use only trusted modules.

The built-in kinds accept the following settings in addition to the shared fields.

- `constant` requires exactly one status in `output` and accepts no additional settings.
- `command` requires `command`, an argument array following the [command constraints](#command-arguments).
- `codex_cli` requires `prompt`, a nonempty string whose exact text Depmesh MUST preserve.
  It MAY specify `model` and `reasoning_effort` independently.
  Each supplied value MUST be a string containing at least one non-whitespace character.
  Depmesh MUST pass each value unchanged to [Codex](./processing.md#codex-processors) and leave omitted settings at their Codex defaults.
  Codex determines which models and reasoning levels it supports.

Both `command` and `codex_cli` MAY specify `timeout` as a positive duration string such as `"5m"`, using the [retention duration rules](#obsolete-pending-retention).
For these two processors, configuration loading MUST reject a `timeout` longer than 24 days.
The configured timeout MUST apply separately to each batch.
Omitting `timeout` MUST allow unlimited execution time.

The optional `batch_by` policy MUST be one of the following values.
Grouping refers to records of the same check and processor on one frontier.

- `pair` — one record, the default.
- `source` — records sharing the canonical source.
- `target` — records sharing the canonical target.
- `frontier` — records grouped without requiring a shared endpoint.

The optional `max_batch_size` MUST be a positive integer limiting the number of records per batch.
Omission imposes no additional limit.
Neither setting changes [record identity](#check-record-identity).
Depmesh MUST validate declarations without looking up executables, calling a batch operation or accessing check records.

### Automatic transitions

Within a check, a status MUST occur in the input of at most one processor.
Final statuses MUST NOT occur in any input.
Different processors MAY declare the same output status.
A status MAY have no processor that accepts it or no processor that produces it.

Each processor defines an automatic transition from every input status to every output status.
Depmesh MUST reject every cycle of automatic transitions within a check, including self-transitions and cycles unreachable from `pending`.
This restriction MUST NOT apply to prerequisites between checks or to [manual result updates](./check_records.md#recording-results).
Diagnostics MUST identify the check and the offending declaration, including the processors and statuses involved in a conflict or cycle.

**Example:** A processor can declare `retry_requested` as input and `pending` as output if no automatic path leads from `pending` back to `retry_requested`.
Adding a processor with `pending` as input and `retry_requested` among its outputs creates a cycle.

### Filtering checks by name and relation

Depmesh MUST accept check names and relation IDs as independent filters on configured checks.
An omitted or empty filter MUST impose no restriction.
With neither filter, Depmesh MUST select all configured checks.
Otherwise, a check MUST match at least one value in each nonempty filter to be selected.
The canonical and reverse IDs MUST match the same checks, regardless of which ID each check declares.

Depmesh MUST return each matching check once in declaration order and preserve its declared relation ID.
A declared relation with no checks MUST contribute no matches.
When no check satisfies all supplied filters, Depmesh MUST return an empty selection if the filters are valid.

Depmesh MUST validate each filter against the full configuration, independently of the other filter.
Depmesh MUST report unknown check names first, followed by unknown relation IDs.
Within each filter, Depmesh MUST report each distinct unknown value once in order of first occurrence.
Any unknown value MUST fail the entire selection as an argument error without returning partial results.
Filtering checks MUST NOT resolve modes or evaluate filesets.

### Check modes

A mode specifies a file selection and a policy for selecting pairs connected by the check's relation.
Each check MAY declare a `modes` table keyed by mode name.
Mode names MUST follow the same case-sensitive [identifier syntax](#identifier-syntax) as check names.
Each mode belongs to one check.
Different checks MAY define the same mode name independently.

Each declared mode MUST specify `policy`.
When present, `files` MUST be the exact name of a declared [fileset](#filesets), which MAY appear later in the configuration.
Omitting `files` MUST select all files without restricting the check to a fileset.
For each unknown fileset, the diagnostic MUST identify the check, mode and supplied fileset name.

The `policy` value MUST be one of the following strings.
Depmesh MUST evaluate the policy against the mode's original file selection.
Discovering a related file MUST NOT add it to that selection.

| Policy | Endpoints required in the file selection |
|---|---|
| `source` | The source, whether or not the target is selected |
| `target` | The target, whether or not the source is selected |
| `both` | Both endpoints |
| `either` | At least one endpoint |

A check with no declared modes MUST support only an implicit `default` with unrestricted files and `policy = "either"`.
This applies whether the `modes` table is absent or empty.
A check that declares one or more modes MUST support only those modes.
Such a check participates in `default` only if it declares `default` explicitly.
Mode lookup MUST return no mode for any unsupported name.

### Resolving a mode across checks

When no check names are requested, Depmesh MUST include every check that resolves the requested mode.
If this selects no checks, Depmesh MUST return an empty selection for `default` and report any other mode as unknown by name.

When the request names checks explicitly, Depmesh MUST consider only those checks and require each one to resolve the requested mode.
Depmesh MUST report each unknown check by name.
For each known check that lacks the requested mode, Depmesh MUST identify both the check and the mode.
Repeated check names MUST count once.
Diagnostics MUST follow the order of first occurrence.

On success, Depmesh MUST return each participating check's name and its resolved mode.
Any selection error MUST fail the entire request as an argument error without returning a partial selection.
Mode resolution MUST NOT evaluate filesets.

### Selecting check modes with filters

Depmesh MUST [resolve the mode](#resolving-a-mode-across-checks) across the full configuration using any explicitly requested check names before applying the [relation filter](#filtering-checks-by-name-and-relation).
An explicitly requested check MUST support the mode even if the relation filter excludes that check.
Depmesh MUST report unknown relation IDs after any check and mode diagnostics.
Any error MUST fail the entire selection without returning partial results.

On success, Depmesh MUST return the matching check names and their resolved modes in check declaration order.
If the relation filter excludes every check that supports a known mode, Depmesh MUST return an empty selection.

### Resolving file selections

Given a mode name and optional check and relation filters, Depmesh MUST [select the participating check modes](#selecting-check-modes-with-filters) before resolving their file selections.
If mode selection fails, Depmesh MUST return its diagnostics unchanged without evaluating filesets.

Given the selected check modes, Depmesh MUST return one file selection per participating check in the supplied order.
Each selection MUST retain the mode's pair selection policy, even when several checks use the same fileset.
With no participating checks, Depmesh MUST return an empty result without evaluating filesets.

When `files` is absent, Depmesh MUST return an unrestricted selection without enumerating files.
For a named fileset, Depmesh MUST use the normalized paths [discovered](#file-existence) by its selection, without rendering its own property templates.
An empty set MUST select no files.
Resolving file selections MUST leave relation discovery and pair matching to separate operations.

Depmesh MUST resolve filesets in the order of the participating checks and stop at the first failure.
It MUST return the fileset's diagnostics unchanged without returning partial selections.

### Matching a pair against a file selection

Depmesh MUST match the supplied source and target paths in [canonical rule order](#rules), even when the check uses the reverse relation ID.
An unrestricted selection MUST match every supplied pair.
For a set of selected paths, Depmesh MUST apply the [pair selection policy](#check-modes) to each endpoint's membership in that set.
An empty set MUST match no pairs.
When both endpoints have the same path, selecting that path MUST count as selecting both endpoints.

### Discovering pairs for a check

Given one relation and a check's [resolved file selection](#resolving-file-selections), Depmesh MUST choose the inputs to [pair discovery](#discovering-relation-pairs-from-supplied-paths) as follows.

- For an unrestricted selection, use all [paths discovered for the relation](#discovering-relation-paths).
- For a set of selected paths, use exactly that set, even when it is empty.

Depmesh MUST return the set of discovered pairs that [match the original file selection](#matching-a-pair-against-a-file-selection).
When the caller supplies previously known pairs in scope, Depmesh MUST also test each such pair against the relation with both paths supplied explicitly.
It MUST include each pair that still satisfies a rule, even when glob enumeration omits one or both missing paths.
Matching one rule MUST NOT suppress an error from another rule.
This additional matching MUST NOT expand the original selection or discover unrelated pairs from the supplied pairs.
If path or pair discovery fails, Depmesh MUST propagate the failure without returning partial results.

### Discovering pairs across checks

Given [resolved file selections](#resolving-file-selections) for configured checks, Depmesh MUST [discover pairs for each check](#discovering-pairs-for-a-check) in the supplied order.
Each check MUST use its own pair selection policy and the canonical endpoints of its declared relation, whichever relation ID it uses.
Depmesh MUST return one set of pairs per supplied check in that order, including empty sets.
A pair that matches several checks MUST appear once under each matching check.
With no participating checks, Depmesh MUST return an empty result.

Depmesh MUST stop at the first discovery failure and return its diagnostics unchanged without returning partial results.

### Observing check pairs

Given the [pairs discovered across checks](#discovering-pairs-across-checks), Depmesh MUST produce one [record identity](#check-record-identity) per pair for each participating check.
It MUST preserve the order of the checks and include checks with no pairs.

Depmesh MUST obtain [file digests](#file-digests) for both endpoints of every pair, including counterparts outside the original file selection.
It MUST determine the file digest or missing value for each distinct endpoint path once across all checks and use that observation wherever the path occurs.
It MUST also observe [paths required for invalidation](./check_records.md#scan-scope) and share each observation across all pairs and checks.
It MUST NOT read the contents of any other selected files.

Depmesh MUST propagate digest failures unchanged without returning partial observations.
If an endpoint has become a directory or another nonregular entry since discovery, Depmesh MUST fail the observation with an environment error identifying the first such path in lexicographic order.
For paths examined solely because a current record references them, Depmesh MUST distinguish ineligible paths from missing files for [invalidation](./check_records.md#invalidation).
An eligible missing path MUST still contribute a record identity.

### Check record identity

Two assessments MUST have the same record identity exactly when all of the following match.

- The check name.
- The canonical source path and its [file digest](#file-digests).
- The canonical target path and its [file digest](#file-digests).

Both paths MUST be normalized and follow [canonical rule order](#rules), whichever relation ID the check declares.
Each endpoint MUST supply its digest or an explicit `None` for a missing file.
Two missing values at the same endpoint MUST compare equal.
A missing value MUST differ from every file digest, including the digest of an empty file.

The record identity MUST depend only on those inputs, regardless of the check's mode or other settings.
Restoring the same file contents at the same paths MUST restore the previous identity for that check.

The database MUST assign each new check record a unique integer record ID across all [check contexts](./check_records.md#check-contexts).
Each context MUST allow at most one stored record per identity, including identities with missing files.
A retained record MUST keep its ID.
The database MUST NOT reassign a deleted record's ID, even when the same identity is stored again.

## Filesets

Depmesh MUST support project-defined filesets and properties across programming languages and project layouts.
The `filesets` table maps names to definitions.
Fileset names MUST be unique and follow the case-sensitive [identifier syntax](#identifier-syntax) with one extension.
After the first character, a fileset name MAY also contain dots and hyphens.
Dots in names are literal characters.
Use quoted TOML keys for names that contain dots.

A definition MUST be either a selection expression or a descriptor with an optional `properties` table and exactly one of the following sources.

- `files` — a selection expression.
- `command` — an array of [command arguments](#command-arguments).
- `git` — a [Git operation](#git-sources) with its settings.

Both the shorthand and the `files` field MUST follow the [selection expression contract](./expressions.md) for fileset definitions.
The shorthand expression and a descriptor with no `properties` both declare an empty property map.
Descriptors MAY use inline or ordinary TOML tables.

A fileset MAY have zero or more members.
Membership and member properties MUST follow from the configuration, any external source results and the normalized path under [File existence](#file-existence).
Membership and property resolution for a known path MUST be independent of other fileset members.
A member MUST have exactly one resolved property map in a fileset, including an empty map when no properties resolve.
A file MAY belong to any number of filesets, including none.
Each membership MUST retain its own property map.

Fileset definitions MAY refer to other filesets, including filesets declared later in the configuration.
This applies to both bare fileset references and scoped property selectors.
References MUST name declared filesets and MUST form an acyclic graph.

## Property definitions and values

Each fileset MUST have one property definition map.
A property name describes what its value means for a member of that fileset.
The map MUST reject the reserved name `identity`.

A definition MUST be a string template, with leading and trailing whitespace preserved.
A template MAY be a constant or refer to bindings supplied by the fileset's selection.
A property selector in that selection can bind values from another fileset for use in these templates.
The new fileset resolves only the properties it declares.

A required reference `{name}` MUST name a [binding guaranteed by the selection](./expressions.md#binding-availability).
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

Each relation MAY declare a `rules` array of [rule expressions](./expressions.md#rule-expressions).
Omitting `rules` is equivalent to declaring an empty array.
Each rule belongs to its enclosing relation.
Rule order follows relation declaration order and then array order within each relation.
Diagnostics MUST identify a rule by its relation's canonical ID and the full expression as decoded from TOML.
Diagnostics MUST omit rule numbers and rule array indices.

A query using the canonical ID uses the queried artifact as the source.
A query using the reverse ID uses the queried artifact as the target.
Both directions MUST use the same rules, selection conditions, and binding equality.

Variable names are shared across the endpoints, even when they bind different properties.
Each endpoint MUST independently [guarantee a binding](./expressions.md#binding-availability) for every name used by the rule.
An optional selector variable guarantees a binding even when the value is `MISSING`.

**Example:** A rule can bind the same variable to a file's `identity` at one endpoint and a test's `named_for` value at the other.

A rule MUST connect two identities exactly when they match their endpoints and their assignments for all rule variables are equal.
When a rule has no variables, endpoint membership is sufficient.
Depmesh MUST establish the unambiguous match at each endpoint independently of the other endpoint's bindings.
All applicable rules MUST contribute their results.
Repeated discoveries of the same pair under the same relation MUST contribute one result.

### Discovering relation paths

Given one relation, Depmesh MUST return the set of normalized paths discovered by the source and target selections of all its rules under the [file existence rules](#file-existence).
Each endpoint MUST contribute its paths even when the opposite endpoint has no match for their bindings.
A path that appears at several endpoints MUST occur only once in the result.
A relation with no rules MUST yield an empty set.

If discovery fails, Depmesh MUST report the first failure in rule declaration order, considering the source before the target of each rule.
The diagnostic MUST identify the rule and the failing endpoint.
Depmesh MUST NOT return partial results.

### Discovering relation pairs from supplied paths

Given one relation and a set of normalized project paths, Depmesh MUST return the set of direct pairs found by querying each supplied path in both directions of that relation.
Each pair MUST retain the rule's source and target order, even when discovered from the target.
An empty set of paths MUST yield no pairs.

Discovering a counterpart MUST NOT add it to the supplied paths.
In a chain `a → b → c → d`, supplying `b` finds only `(a, b)` and `(b, c)`.
Supplying both `b` and `c` also finds `(c, d)` and still returns `(b, c)` only once.

The [file existence rules](#file-existence) apply separately to the supplied path and the counterpart discovered by each query.
If any query fails, Depmesh MUST propagate the first failure in lexicographic order of the supplied paths without returning partial results.

### Sibling Python tests

When a package puts its tests in a `tests` subdirectory, the test path can identify the module it verifies.
Use a test's `named_for` property to store that path and match it to the module's `identity`.

```toml
version = 3

[filesets]
python_files = "@/src/**/*.py"
test_files = "@/src/**/tests/**/*.py"
production = "python_files - test_files"

[filesets.named_tests]
files = "@/src/{**package}/tests/test_{*module}.py"
properties = { named_for = "@/src/{package?}/{module}.py" }

[relations.tested_by]
reverse_id = "tests"
rules = [
  "production[identity=$P] => named_tests[named_for=$P]",
]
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
Exact paths and paths supplied by [fileset sources](#fileset-sources) MUST also discover eligible missing paths.
Fileset references and property selectors MUST pass through discovered missing paths that satisfy the selection.
A union or intersection can obtain a missing candidate from any operand.
A difference MAY obtain a missing candidate only from its inclusion operand.
Every discovered path MUST satisfy the full expression, including binding constraints and exclusions.

A relation between two existing eligible files MUST be discoverable from either endpoint using its corresponding relation ID.
A supplied missing path can match a glob.
Discovering that path from the other endpoint requires an exact path or a command or Git source that contributes it.

Discovery MUST reflect file creation, renaming, and deletion without manual synchronization.
Discovery MUST leave project files intact.
Results MUST be independent of which artifacts were queried previously.
Discovery MUST operate without requiring a separate indexing or refresh command or a running service.

## File digests

Given normalized project paths, Depmesh MUST return a mapping for the paths eligible under [File existence](#file-existence).
Each regular file, including an empty file, MUST map to the 32-byte SHA-256 digest of its current contents.
Depmesh MUST hash the file bytes without decoding text or converting line endings.
Each missing path MUST map to `None`.
Depmesh MUST omit directories and other nonregular entries.
An empty input MUST yield an empty mapping.

Depmesh MUST process each distinct path once per request in lexicographic order.
It MUST stop at the first failure without returning partial results.
Depmesh MUST resolve paths under the Filesystem containment contract in `specs/behavior/paths.md` in `llm-tool-cli`, which rejects symbolic links below the configuration root.
It MUST preserve path resolution and inspection diagnostics.
If Depmesh cannot open or read a file it identified as regular, it MUST report an environment error with the project path and reason.

## Validation and errors

Depmesh MUST perform all declaration checks when loading a configuration.
A violation MUST fail configuration loading with a configuration error.
Declaration checks MUST be independent of current fileset membership.
Depmesh MUST accept unused filesets and selections with no current matches when they pass all declaration checks.

### Schema, declarations, and bindings

Configuration loading MUST enforce the declaration constraints in the following contracts.

- [TOML structure](#toml-structure), including the schema version and supported fields.
- [Identifier syntax](#identifier-syntax).
- [Relations](#relations), including distinct IDs in both directions.
- [Fileset sources](#fileset-sources), including command arrays and Git settings.
- [Check definitions](#check-definitions), including [status definitions](#status-definitions), [processor definitions](#processor-definitions) and [automatic transitions](#automatic-transitions).
- [Check modes](#check-modes) and check references to relations, prerequisite checks and filesets.
- [Filesets](#filesets), including declared names and acyclic references.
- [Selection and rule expressions](./expressions.md), including context restrictions and binding availability.
- [Property definitions and values](#property-definitions-and-values), including template references to available bindings.
- [Rules](#rules), including binding guarantees for both endpoints.

### Duplicate physical selectors

This check MUST compare exact-path and glob selectors declared in different filesets, including selectors nested within set operations.
It MUST compare exact paths by their normalized identities and compare globs by their canonical path matchers.
Exact paths and globs are distinct selector forms because they have different discovery behavior for missing files.

To compare globs, Depmesh MUST use the normalized matcher structure under the contract referenced in [Paths and globs](./expressions.md#paths-and-globs).
Captured and uncaptured forms of the same wildcard MUST contribute the same matching operation to this comparison, regardless of capture names.
The comparison MUST preserve wildcard boundaries, character classes, and recursive wildcard behavior.

The check MUST report an error when different filesets declare the same normalized exact path as a selector.
It MUST also report an error when different filesets declare globs with the same canonical matcher, including captured and uncaptured forms.
The error MUST name the fileset and locate the selector for each occurrence.
Each error requires one named fileset to define the shared selector, with references at the other occurrences involved in the error.
A bare reference to that fileset supplies membership.
When a consumer needs capture-derived values, use properties of the shared fileset and bind those properties through a scoped selector.

**Example:** With `readme = "@/README.md"` and a declared `guides` fileset, `documentation = "readme | guides"` includes the README through the shared declaration.

**Counterexample:** With the same `readme` and `guides` filesets, `documentation = "@/./README.md | guides"` fails configuration loading.
The nested exact selector normalizes to the identity declared by `readme`.

**Example:** Separate filesets can declare `"@/src/{*left}{*right}.py"` and `"@/src/**.py"`.
The first pattern has two wildcards that each stay within a path segment.
The recursive wildcard in the second pattern can cross directory boundaries.

**Counterexample:** Declaring `"@/src/{**package}/{*module}.py"` in one fileset and `"@/src/**/*.py"` in another fails configuration loading.
Both patterns have the same canonical matcher.

### Repeated fixed groups

A fixed group is a set operation with at least one operand whose leaf selections are bare fileset references, exact paths, or globs.
An empty union MAY appear within a fixed group.
Depmesh MUST check complete fixed groups at every nesting level in fileset definitions and both rule endpoints.
If the same fixed group is used in multiple places, one named fileset MUST define the whole group and the other occurrences MUST reference that fileset.
Consumers that need capture-derived values MUST bind them through scoped property selectors of the shared fileset.
Repeated declarations MUST fail configuration loading.
The diagnostic MUST identify an occurrence by its fileset or rule endpoint and its location within the selection.

The following configuration violates this rule.
`published_documents` repeats the entire union from `search_documents` inside a difference, with its operands in a different order.

```toml
version = 3

[filesets]
docs = "@/docs/**/*.md"
examples = "@/examples/**/*.md"
guides = "@/guides/**/*.md"
readme = "@/README.md"
drafts = "@/**/drafts/**/*.md"
search_documents = "docs | examples | guides | readme"
published_documents = "(examples | docs | guides | readme) - drafts"
```

### Property naming

A template directly copies a binding when its complete text consists of a single required or optional binding reference.
If all sources of a copied binding are scoped selectors of the same resolved property name, the property that declares the copied value MUST use that name.
Within one fileset, a direct copy of a binding in a given required or optional form MUST be declared under at most one property name.
A property naming error MUST identify the fileset and the affected properties by name.

**Example:** A fileset using `files = "module_sources[module=$M]"` can declare `properties = { module = "{M}" }` to copy the value under the source property name.
The same property map can include `module_label = "Module {M}"` because that template derives a new string.

**Counterexample:** With the same scoped selector, `properties = { module_name = "{M}" }` fails configuration loading because the template copies `module` under a different name.

**Counterexample:** With `files = "@/modules/{*name}.md"`, `properties = { module = "{name}", module_name = "{name}" }` fails configuration loading.
Both property names directly copy the same capture.

### Errors during matching and discovery

Depmesh MUST report [ambiguous matches](./expressions.md#validation-and-errors) as specified for selection expressions.
A conflicting property assignment MUST be a configuration error when encountered.
The diagnostic MUST identify the file, the affected fileset or rule expression, and the conflicting property assignments.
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
When a local capture serves only to supply one property by direct copy, authors SHOULD use the property name for the capture.
A template that derives a value may name the capture for its role in the path.
For example, `module = "app.{command}"` uses a command name to derive a module.
Agents MUST obtain human developer approval before introducing a new property name or changing the meaning of an existing one.

## Compatibility rules

Breaking changes to the configuration contract MUST be specified before implementation.
Configuration versions MUST be consecutive positive integers starting at 1.
The configuration version MUST increase by one when a change requires editing a previously valid configuration or changes its meaning incompatibly.
This includes changes to which artifacts a rule connects, even if the configuration still loads.
All such changes in one release MUST share a single version increment.
Compatible additions and changes confined to the CLI or output protocols MUST NOT trigger an increment.

Each increment MUST include the corresponding [migration step](./skill_fixtures.md#migration-steps) and an updated migration index.
The release's [changelog migration section](../documentation/changelog.md#version-record-structure) MUST direct users to that step.
