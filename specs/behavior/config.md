# Configuration

## Goal of the document

This document describes Depmesh configuration and the rules that establish relations between members of named filesets.

## Scope

This specification applies to the configuration file and its validation.
It covers the observable behavior of policy selection, fileset sources and dependency discovery.
It also covers file digests for project paths and the identity of tasks.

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
- `jobs` — an optional positive integer limiting [concurrent batches](./processing.md#scheduling) across all selected policies, defaulting to `1`.
- `obsolete_pending_retention` — the optional [retention period](#obsolete-pending-retention) for obsolete pending tasks, defaulting to `"1d"`.
- `processor_prompt_template` — an optional project-wide [processor prompt template](#processor-prompt-template).
- `journal` — an optional table for [journal forwarding](#journal-forwarding).
- `filesets` — a table of named fileset definitions, defaulting to an empty table.
- `relations` — a table of relation declarations keyed by canonical ID, defaulting to an empty table.
- `statuses` — a table of project-wide [status definitions](#status-definitions), defaulting to an empty table.
- `policies` — a table of [policy definitions](#policy-definitions) keyed by name, defaulting to an empty table.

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

[statuses]
pending = "The task has no result yet."
approved = "The file follows the specification."
needs_changes = "The file contradicts the specification."

[policies.conformance]
relation = "governed_by"
description = "Check that each Python file follows its specification."
statuses = ["needs_changes", "pending", "approved"]

[policies.conformance.processors.assess]
kind = "action_request"
input = ["pending"]
output = ["approved", "needs_changes"]
text = "Check {target} against {source}."
```

## Journal forwarding

The optional `cmd` in `[journal]` MUST follow the external command processor rules in the Output delivery contract in `specs/behavior/protocol.md` in `llm-tool-cli`.
Depmesh MUST validate the template syntax when loading the configuration.
It MUST resolve field names at delivery and run the command in the invocation directory only for [processing journal events](./processing.md#processing-journal).
The available fields MUST be `$content`, `$actor_id` and `$timestamp`.
Each reference MUST occupy a whole argument.
Omitting the table or `cmd` MUST disable external forwarding while preserving [console delivery](./cli.md#processing-journal).

## Obsolete pending retention

The top-level `obsolete_pending_retention` setting MUST apply to [cleanup](./tasks.md#retention-of-obsolete-pending-tasks) across all configured policies.
Its value MUST be a string in [durationpy syntax](https://github.com/icholy/durationpy#parse), including fractional values and adjacent components such as `1d12h`.
A day MUST equal 24 hours and a week MUST equal 7 days.
A month (`mm`) MUST equal 30 days and a year (`y`) MUST equal 365 days.
Configuration loading MUST reject invalid durations, values outside the supported range and durations that are nonpositive at microsecond precision.

## Template formatting

Depmesh MUST use Python's `str.format` syntax for the [processor prompt template](#processor-prompt-template) and [action request text](#processor-definitions).
Each template MAY use any of its named arguments zero or more times.
Depmesh MUST preserve whitespace and format the template once, leaving braces in the inserted values uninterpreted.

Configuration loading MUST check balanced braces and references to the available arguments, including those in nested format specifications.
Depmesh MUST evaluate attributes, indexes, conversions and format specifications with the actual values when rendering the template.

**Example:** `{report:.100}` includes at most the first 100 characters of an action request's report.

## Processor prompt template

The top-level `processor_prompt_template` MUST replace the [default template](./processing.md#codex-processors) for all `codex_cli` processors when supplied.
It MUST be a [format string](#template-formatting) with the following named arguments available.

- `{prompt}` — the processor's exact `prompt` text.
- `{batch}` — the [batch data](./processing.md#codex-processors) serialized as JSON text.

## Identifier syntax

Relation IDs, policy names, and property names MUST start with an ASCII letter or underscore.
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
Using it as a policy filter leaves the relation unchanged.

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
Every later request MUST reuse the selected paths or the failure across matching, discovery and policies.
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

## Status definitions

The top-level `statuses` table MUST map nonempty status names to nonempty text descriptions.
Depmesh MUST preserve the exact text of names and descriptions, including case and surrounding whitespace.
Every policy that uses a status MUST use the same description from this table.
The table MAY contain statuses that no policy uses.
Only `pending` denotes the absence of a [task result](./tasks.md#visibility-and-currency).

## Policy definitions

Each entry in `policies` MUST name one policy definition.
Several policies MAY apply to the same relation independently.
For each link, a scan maintains a separate [task](./tasks.md) per participating policy and combination of file versions.

Each definition MUST specify `relation` using the canonical or reverse ID of a declared relation.
The declared ID sets the processing order within the policy.
For a chain `a → b → c`, the canonical ID gives `(a, b)` precedence over `(b, c)` and the reverse ID gives `(b, c)` precedence over `(a, b)`.
The source and target of each link MUST follow the [canonical rule](#rules) in both directions.
An optional `description` MUST be a nonempty string describing the purpose of the policy.

Each policy MAY list other policies by name in a `prerequisites` array.
Omitting the array MUST be equivalent to specifying `prerequisites = []`.
A prerequisite declares that the named policy takes precedence when tasks from both policies share an artifact.
Neither the order of the names in the array nor the order of policy definitions gives a policy precedence.

Each name MUST refer to a declared policy, which MAY appear later in the configuration.
The array MUST NOT contain duplicate names or the declaring policy's own name.
Depmesh MUST accept cycles between distinct policies.

Depmesh MUST validate policy definitions when loading the configuration without running the policies.
For each unknown relation reference, the diagnostic MUST identify the policy name and the supplied relation ID.
For each unknown prerequisite or self-reference, the diagnostic MUST identify the declaring policy and the offending name.
Declaring a policy MUST leave relation rules and dependency query results unchanged.

### Policy statuses

Every policy MUST declare a `statuses` array of distinct names from the [top-level table](#status-definitions).
The array MUST include `pending` in any position and at least one result status.
Status references MUST match names exactly, even when the table appears later in the configuration.
For each unknown status, the diagnostic MUST identify the policy and the supplied name.
The array determines which statuses the policy allows and their order for [task processing](./tasks.md#processing-order) and [summaries](./cli.md#summarize-tasks).
The order of the top-level table MUST have no effect on either.

### Processor definitions

Each policy MUST declare a `processors` table keyed by names local to that policy.
Processor names MUST follow the case-sensitive [identifier syntax](#identifier-syntax).
Each processor MUST declare a case-sensitive `kind`.
It MUST declare `input` and `output` as nonempty arrays of distinct names from the [policy's statuses](#policy-statuses).

The reserved kind `action_request` asks the caller to choose an output for one task.
It MUST accept only the shared fields and a required `text` template containing at least one non-whitespace character.
The [format string](#template-formatting) has the following named arguments from the current task.

- `{task_id}` — the [checked task ID](#checked-task-ids).
- `{policy}` and `{status}` — policy name and stored status.
- `{source}` and `{target}` — canonical root-anchored paths.
- `{source_state}` and `{target_state}` — file states at scan time.
- `{report}` — the stored report or an empty string when absent.

Every other kind MUST name a [Python processor module](./processing.md#python-processor-modules) for automatic processing.
The value MUST consist of one or more [identifiers](#identifier-syntax) separated by single dots.
Depmesh MUST resolve a single identifier only under `depmesh.lib.processors` and use a dotted name as an absolute module name.
It MUST use the Python import path of the running Depmesh environment without adding the project directory or trying alternative names.

For example, `codex_cli` and `depmesh.lib.processors.codex_cli` select the same built-in.
If only `my_project.processors.review` exists, `review` fails and the project must supply the dotted name.

Configuration loading MUST import each configured module and validate the processor table against that module's configuration model.
An invalid kind, import failure, missing or incompatible interface, or invalid settings MUST fail configuration loading and identify the policy and processor.
Importing a module runs its Python initialization code, including for commands that only query dependencies.
Projects SHOULD use only trusted modules.

The built-in automatic processors accept the following settings in addition to the shared fields.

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

For automatic processors the optional `batch_by` setting MUST be one of the following values.
Grouping refers to tasks of the same policy and processor on one frontier.

- `pair` — one task, the default.
- `source` — tasks sharing the canonical source.
- `target` — tasks sharing the canonical target.
- `frontier` — tasks grouped without requiring a shared endpoint.

The optional `max_batch_size` MUST be a positive integer limiting the number of tasks per batch.
Omission imposes no additional limit.
Neither setting changes [task identity](#task-identity).
Depmesh MUST validate declarations without looking up executables, calling a batch operation or accessing tasks.

### Processor transitions

Within a policy, a status MUST occur in the input of at most one processor.
Exactly one processor MUST accept `pending`.
A status allowed by the policy with no accepting processor ends processing for that task.
Different processors MAY declare the same output status.
A status MAY have no processor that produces it.
Diagnostics MUST identify the policy and the offending declaration, including both processors and the status in an input conflict.

A processor MAY transition from any of its input statuses to any of its output statuses.
Depmesh MUST accept cycles, including self-transitions.

**Example:** An automatic review can send a task to an action request.
The caller can return it to `pending` to repeat the review.

### Selecting policies by name

Depmesh MUST select the named policies or all configured policies when the [command's scope](./cli.md#policy-selection) permits an unrestricted policy selection.
Depmesh MUST return each selected policy once in declaration order and preserve its declared relation ID.
Depmesh MUST report each distinct unknown policy name once in order of first occurrence.
Any unknown name MUST fail the entire selection as an argument error without returning partial results.
Selecting policies MUST NOT evaluate filesets.

### Policy file selection

A policy MAY specify `files` and `match` independently.
When present, `files` MUST name a declared [fileset](#filesets), which MAY appear later in the configuration.
For each unknown fileset, the diagnostic MUST identify the policy and supplied fileset name.
[Processing](./processing.md#processing-frontier) MUST use this fileset by default.
Omitting `files` MUST leave processing unrestricted by file unless the caller supplies a selection.

The `match` value MUST default to `either` and accept the following strings.
Depmesh MUST evaluate it against the original file selection.
Discovering a related file MUST NOT add it to that selection.

| Mode | Endpoints required in the file selection |
|---|---|
| `source` | The source, whether or not the target is selected |
| `target` | The target, whether or not the source is selected |
| `both` | Both endpoints |
| `either` | At least one endpoint |

### Resolving file selections

Depmesh MUST [select policies by name](#selecting-policies-by-name) before resolving their file selections.
If filtering fails, Depmesh MUST return its diagnostics unchanged without evaluating filesets.
Depmesh MUST resolve one file selection per participating policy in declaration order.
A [direct file selection](./tasks.md#direct-file-selection) MUST replace the configured fileset for each participating policy.
Policies using the same fileset MUST retain their own matching modes unless a [permitted override](./tasks.md#direct-file-selection) applies.
With no participating policies, Depmesh MUST return an empty result without evaluating filesets.

When neither the caller nor the policy supplies files, Depmesh MUST return an unrestricted selection without enumerating files.
For a named fileset or a directly supplied expression, Depmesh MUST use the normalized paths [discovered](#file-existence) by its selection.
Selecting a named fileset by name alone MUST NOT render its own property templates.
An empty set MUST select no files.
Resolving file selections MUST leave relation discovery and pair matching to separate operations.

Depmesh MUST resolve filesets in the order of the participating policies and stop at the first failure.
It MUST return the fileset's diagnostics unchanged without returning partial selections.

### Matching a pair against a file selection

Depmesh MUST match the supplied source and target paths in [canonical rule order](#rules), even when the policy uses the reverse relation ID.
An unrestricted selection MUST match every supplied pair.
For a set of selected paths, Depmesh MUST apply the [endpoint matching mode](#policy-file-selection) to each endpoint's membership in that set.
An empty set MUST match no pairs.
When both endpoints have the same path, selecting that path MUST count as selecting both endpoints.

### Discovering pairs for a policy

Depmesh MUST discover all pairs from the [paths discovered for the relation](#discovering-relation-paths).
For a [resolved file selection](#resolving-file-selections) with explicit paths, Depmesh MUST also include [pairs discovered from those paths](#discovering-relation-pairs-from-supplied-paths).
This can recover a deleted path that a glob alone cannot enumerate.
An empty selection or an endpoint matching mode MUST NOT restrict discovery.

When the caller supplies previously known pairs, Depmesh MUST also test each such pair against the relation with both paths supplied explicitly.
It MUST include each pair that still satisfies a rule, even when glob enumeration omits one or both missing paths.
Matching one rule MUST NOT suppress an error from another rule.
This additional matching MUST NOT expand the original selection or discover unrelated pairs from the supplied pairs.
If path or pair discovery fails, Depmesh MUST propagate the failure without returning partial results.

### Discovering pairs across policies

Given [resolved file selections](#resolving-file-selections) for configured policies, Depmesh MUST [discover pairs for each policy](#discovering-pairs-for-a-policy) in the supplied order.
Each policy MUST use the canonical endpoints of its declared relation, whichever relation ID it uses.
Depmesh MUST return one set of pairs per supplied policy in that order, including empty sets.
A pair that matches several policies MUST appear once under each matching policy.
With no participating policies, Depmesh MUST return an empty result.

Depmesh MUST stop at the first discovery failure and return its diagnostics unchanged without returning partial results.

### Observing policy pairs

Given the [pairs discovered across policies](#discovering-pairs-across-policies), Depmesh MUST produce one [task identity](#task-identity) per pair for each participating policy.
It MUST preserve the order of the policies and include policies with no pairs.

Depmesh MUST obtain [file digests](#file-digests) for both endpoints of every pair, including counterparts outside the original file selection.
It MUST determine the file digest or missing value for each distinct endpoint path once across all policies and use that observation wherever the path occurs.
It MUST also observe [paths required for invalidation](./tasks.md#scan-scope) and share each observation across all pairs and policies.
It MUST NOT read the contents of any other selected files.

Depmesh MUST propagate digest failures unchanged without returning partial observations.
If an endpoint has become a directory or another nonregular entry since discovery, Depmesh MUST fail the observation with an environment error identifying the first such path in lexicographic order.
For paths examined solely because a current task references them, Depmesh MUST distinguish ineligible paths from missing files for [invalidation](./tasks.md#invalidation).
An eligible missing path MUST still contribute a task identity.

### Task identity

Two tasks MUST have the same identity exactly when all of the following match.

- The policy name.
- The canonical source path and its [file digest](#file-digests).
- The canonical target path and its [file digest](#file-digests).

Both paths MUST be normalized and follow [canonical rule order](#rules), whichever relation ID the policy declares.
Each endpoint MUST supply its digest or an explicit `None` for a missing file.
Two missing values at the same endpoint MUST compare equal.
A missing value MUST differ from every file digest, including the digest of an empty file.

The task identity MUST depend only on those inputs, regardless of the policy's file selection or other settings.
Restoring the same file contents at the same paths MUST restore the previous identity for that policy.

The database MUST assign each new task a unique positive integer task ID.
The database MUST allow at most one stored task per identity, including identities with missing files.
A retained task MUST keep its ID.
The database MUST NOT reassign a deleted task's ID, even when the same identity is stored again.

### Checked task IDs

The checked form of a task ID MUST use the same format as an [action request ID](./processing.md#action-requests) with the prefix `T`.
It MUST consist of `T-`, the positive task ID in decimal without leading zeros, a hyphen and the same number in Base62 using the alphabet `abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789` in that order.
The whole string MUST match exactly, including case.

**Example:** Task 42 has the checked ID `T-42-Q`.
Changing only the number to `T-43-Q` leaves an invalid suffix.
Task 62 has the checked ID `T-62-ba`.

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
Each distinct pair connected by a relation forms one link, even when several rules establish it.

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
Depmesh MUST follow symbolic links to determine file state, including links outside the configuration root.
It MUST treat a link to a missing target as missing and keep distinct project paths to the same target separate.

Glob discovery MUST enumerate existing regular files under the File enumeration contract in `specs/behavior/paths.md` in `llm-tool-cli`.
This includes hidden files and files outside version control.
Exact paths and paths supplied by [fileset sources](#fileset-sources) MUST also discover eligible missing paths.
Fileset references and property selectors MUST pass through discovered missing paths that satisfy the selection.
A union or intersection can obtain a missing candidate from any operand.
A difference MAY obtain a missing candidate only from its inclusion operand.
Every discovered path MUST satisfy the full expression, including binding constraints and exclusions.

When both endpoints are discoverable, Depmesh MUST find the relation in either direction.
A glob MUST match a supplied path by name even if the file is missing or recursive discovery skipped a directory cycle.
To find that path from the other endpoint, the selection MUST include an operand that can discover it.

**Example:** If `alias` points back to the configuration root, `@/**/*.py` skips `alias` during discovery.
The intersection `@/alias/file.py & @/**/*.py` still selects `@/alias/file.py` because the exact path supplies the name.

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
Depmesh MUST resolve paths under the Filesystem containment contract in `specs/behavior/paths.md` in `llm-tool-cli`.
For a symbolic link to a regular file, it MUST associate the target's digest with the link's project path.
It MUST preserve path resolution and inspection diagnostics.
If Depmesh cannot open or read a file it identified as regular, it MUST report an environment error with the project path and reason.

## Validation and errors

Depmesh MUST perform all declaration validation when loading a configuration.
A violation MUST fail configuration loading with a configuration error.
Declaration checks MUST be independent of current fileset membership.
Depmesh MUST accept unused filesets and selections with no current matches when they pass all declaration validation.

### Schema, declarations, and bindings

Configuration loading MUST enforce the declaration constraints in the following contracts.

- [TOML structure](#toml-structure), including the schema version and supported fields.
- [Template formatting](#template-formatting), including the [processor prompt template](#processor-prompt-template).
- [Identifier syntax](#identifier-syntax).
- [Relations](#relations), including distinct IDs in both directions.
- [Fileset sources](#fileset-sources), including command arrays and Git settings.
- [Status definitions](#status-definitions).
- [Policy definitions](#policy-definitions), including [policy statuses](#policy-statuses), [processor definitions](#processor-definitions) and [processor transitions](#processor-transitions).
- [Policy file selection](#policy-file-selection) and policy references to relations, prerequisite policies and filesets.
- [Filesets](#filesets), including declared names and acyclic references.
- [Selection and rule expressions](./expressions.md), including context restrictions and binding availability.
- [Property definitions and values](#property-definitions-and-values), including template references to available bindings.
- [Rules](#rules), including binding guarantees for both endpoints.

### Duplicate physical selectors

This validation MUST compare exact-path and glob selectors declared in different filesets, including selectors nested within set operations.
It MUST compare exact paths by their normalized identities and compare globs by their canonical path matchers.
Exact paths and globs are distinct selector forms because they have different discovery behavior for missing files.

To compare globs, Depmesh MUST use the normalized matcher structure under the contract referenced in [Paths and globs](./expressions.md#paths-and-globs).
Captured and uncaptured forms of the same wildcard MUST contribute the same matching operation to this comparison, regardless of capture names.
The comparison MUST preserve wildcard boundaries, character classes, and recursive wildcard behavior.

Depmesh MUST report an error when different filesets declare the same normalized exact path as a selector.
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
