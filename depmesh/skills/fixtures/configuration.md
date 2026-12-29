# `depmesh` Configuration

## Configuration Structure

`depmesh.toml` describes project files, their relationships, and optional checks.

- `version` selects the configuration format.
- `jobs` sets the default limit on concurrent batches across all selected checks.
- `obsolete_pending_retention` sets the age threshold for deleting obsolete pending records during scans.
- `filesets` defines named groups of files for rules and checks, with optional properties for their members.
- `relations` names both query directions for each relationship. Each relation's `rules` determine which pairs of files it connects.
- `checks` names the assessments defined for those relations.

This release of Depmesh accepts `version = 3`. The number identifies the configuration format, independently of the package version. A release that requires edits to valid configurations or changes their meaning incompatibly increments this number once and provides a migration step. For an existing file in an older format, run `depmesh -p llm skill migrations`.

This example adapts the starter from `depmesh -p llm init`.

```toml
version = 3

[filesets]
python_spec = "@/specs/python.md"
python_files = "@/src/**/*.py"
test_files = "@/src/**/tests/**/*.py"
production = "python_files - test_files"

[relations.governs]
reverse_id = "governed_by"
description = "Artifacts governed by the specification."
reverse_description = "Specifications that apply to the artifact."
rules = ["python_spec => production"]
```

The directory containing `depmesh.toml` is the configuration root. Paths use `@/` for that root and `/` between segments.

The `production` fileset selects Python files under `src/` outside `tests/` directories. The `governs` rule connects `@/specs/python.md` to every member of `production`.

### Identifiers

Relation IDs and the names of checks, processors, properties, variables, and glob captures follow the same rule. Start with an ASCII letter or underscore. Use only ASCII letters, digits, and underscores after that. Names are case-sensitive, so `docs_Links` and `docs_links` are distinct IDs. Use the same spelling in declarations, references, and CLI filters.

Fileset names follow the same rule and also allow dots and hyphens after the first character. Quote dotted fileset keys in TOML, as in `[filesets."docs.user-guides"]`. In a selector, write `docs.user-guides[doc_kind=$K]` to bind the `doc_kind` property to `K`. Quoted names in expressions follow the same naming rule.

## Select Files

Choose filesets before writing rules. Name each fileset for the role its members play, whether it selects one document (`python_spec`) or many files (`production`). Define shared selections once and reuse their names in other filesets and rules.

Use a string for a selection expression or a table with exactly one source field. Use `files` for an expression, `command` for a program that prints paths, or `git` for a Git operation. Each table can also define `properties`.

### Expression Syntax

A **selection** describes which files to include. Write it as a TOML string, either directly in a fileset definition or in its `files` field. In the opening example, `production = "python_files - test_files"` includes `@/src/app.py` and excludes `@/src/tests/test_app.py`.

A **rule** connects files selected on the left of `=>` (sources) to files selected on the right (targets). Write each rule as one string in `rules`. With `rules = ["python_spec => production"]`, a `governed_by` query for `@/src/app.py` returns `@/specs/python.md`.

A bare fileset name selects its members without binding values. Add constraints in square brackets to filter members or bind property values to variables.

The table shows selections inside TOML strings and uses the `named_tests` fileset defined below. “Both” means fileset definitions and rule endpoints.

| Selection | What it matches | Where allowed |
|---|---|---|
| `@/src/app.py` | One exact path, even if the file is missing | Fileset definitions |
| `@/src/**/*.py` | Python files anywhere under `src/` | Fileset definitions |
| `@/src/{*module}.py` | Python files directly in `src/`. For `@/src/app.py`, `module` captures `app`. | Fileset definitions |
| `@/src/{**module_path}.py` | Python files at any depth under `src/`. For `@/src/library/app.py`, `module_path` captures `library/app`. | Fileset definitions |
| `production` | All members of the named fileset | Both |
| `named_tests[package="library"]` | Tests whose `package` property equals `library` | Both |
| `named_tests[package=$M]` | Tests with a package. A test in `library` binds `M` to `library`. | Both |
| `named_tests[named_for="@/src/app.py"]` | Tests for the module at the given path | Fileset definitions |
| `*[kind="test"]` | Files whose `kind` is `test` in any fileset | Rule endpoints |

In a glob, `*` matches within one path segment and `**` can cross `/` separators. Naming either wildcard binds the matched text for use in property templates.

For the same path, `exact("@/README.md")` can return a missing file while `glob("@/README.md")` discovers only an existing file.

Combine selections in either context.

- `production | test_files` selects files in either set (union).
- `python_files & test_files` selects files in both sets (intersection).
- `python_files - test_files` selects Python files outside the test directories (difference). Put spaces around `-` because `python_files-test_files` is one fileset name.
- `[]` selects no files.

Group mixed operators and nested differences with parentheses. For example, `(backend | frontend) - tests` excludes tests from both groups.

#### Grammar

In the grammar, double quotes mark literal tokens, `|` separates alternatives, and parentheses group them. Brackets mean optional and braces mean zero or more repetitions.

```ebnf
rule       = selection "=>" selection
selection  = term
           | term "|" term { "|" term }
           | term "&" term { "&" term }
           | term "-" term
term       = fileset_name | selector | file | "[]" | "(" selection ")"
file       = path | ("exact" | "glob") "(" string ")"
selector   = (fileset_name | "*") "[" constraint { "," constraint } "]"
constraint = property_name "=" (value | variable)
           | property_name "in" "[" value { "," value } "]"
           | "identity" "=" variable
value      = string | "missing"
variable   = "$" binding_name [ "?" ]
```

A `path` is an exact path or glob starting with `@/`. Paths and fileset names can be bare or quoted. A `string` is a nonempty double-quoted JSON string.

### Select Files With Git

In a Git repository with a local `main` branch, add these entries to the opening `[filesets]` table.

```toml
branch_changes = { git = "diff", revision = "main" }
staged_changes = { git = "diff", revision = "HEAD", staged = true }
untracked = { git = "untracked" }
all_changes = "branch_changes | untracked"
changed_modules = "all_changes & production"
```

- `branch_changes` compares tracked files in the working tree directly with `main`, including staged and unstaged edits. For `git = "diff"`, set `revision` to a single branch, tag or commit.
- `staged_changes` compares the index with `HEAD`. Only `git = "diff"` accepts `staged`, which defaults to `false`. This setting selects paths. A scan still reads file contents from the working tree.
- `untracked` includes untracked files that Git does not ignore.
- `all_changes` combines tracked changes and untracked files. Run `depmesh -p llm filesets members all_changes` to list them.
- `changed_modules` limits `all_changes` to production modules. Run `depmesh -p llm filesets members changed_modules` to see the filtered paths.

Git filesets stay within the configuration root, even in a subdirectory of a repository. A diff supplies deleted paths and both paths of a rename within that root. If Git reports a deleted `src/app.py`, its path still matches the glob in `production`, so `changed_modules` includes it as missing.

Keep the rule `python_spec => production` to retain dependencies for every module. To assess only changes, set the check's [default fileset](#select-files-for-processing) or supply a fileset to `checks process`. With the rule `python_spec => changed_modules`, a tracked module would lose its dependency when it no longer differs from `main`.

### Select Files With a Command

If a project script lists generated files, add a fileset for its output. Other filesets can refer to it in expressions such as `production - generated`.

```toml
[filesets.generated]
command = ["./bin/list-generated", "src"]
```

Put the executable name or path first and give each argument its own string. Depmesh preserves spaces and empty arguments. It runs the command from the configuration root without a shell or standard input. Arguments such as `*.py` reach the command literally.

Write one UTF-8 path per line to standard output. Use paths relative to the configuration root or starting with `@/`. For example, `src/app.py` and `@/src/./app.py` select the same path once, even if the file is missing.

Write paths without quoting or escaping. Leading and trailing spaces are part of the path. Use LF or CRLF line endings. The last line can omit its line ending. To select no files, write nothing. An empty or invalid line fails the whole selection.

Send diagnostics to standard error. Depmesh ignores standard error on success. A nonzero exit discards all paths and reports the fileset name, return code and standard error.

### When Commands Run

Use only trusted configurations. Loading a configuration validates the declarations without running fileset commands or checking executable availability. `filesets list` shows declarations. `filesets members NAME`, dependency queries and checks can run the commands or Git operations needed by their selections and rules. `filesets inspect` checks all memberships and can run every source.

Depmesh runs each requested source once per invocation and shares its paths or failure across all uses of that fileset. Two names for the same command run independently. A later invocation evaluates the selection again.

Automatic continuation after `complete-action-request` evaluates filesets while holding the project's cache lock. If a fileset command needs to query records in that cache, use `--no-continue` and run `checks process` separately to avoid a lock timeout.

## Define Member Properties

A file can have different properties in each fileset it belongs to. Ask the developer to approve new property names or changes to their meaning.

The `named_tests` fileset extends the opening example. It uses each test's directory and filename to derive the path of the module it verifies.

```toml
[filesets.named_tests]
files = "@/src/{**package}/tests/test_{*module}.py"

[filesets.named_tests.properties]
kind = "test"
package = "{package?}"
named_for = "@/src/{package?}/{module}.py"
```

The `files` expression supplies bindings to the templates in `properties`. A command or Git source supplies paths without bindings, so it can declare constant properties. To derive values from paths, intersect that fileset with a glob that declares captures.

- `kind` is constant. The other properties use values captured by the glob.
- `{*module}` captures text within one path segment. `{**package}` can span directories.
- `{module}` inserts a required nonempty value. `{package?}` inserts any supplied string, including an empty one. A missing or unbound value in an optional reference omits the whole property.
- Depmesh omits empty property values and normalizes values starting with `@/` as file paths.

For `@/src/library/tests/test_app.py`, `named_for` resolves to `@/src/library/app.py`. For `@/src/tests/test_app.py`, the `package` capture is empty. Depmesh omits the `package` property and normalizes `named_for` to `@/src/app.py`.

### Filter and Bind Properties

Combine constraints with commas. For example, `library_tests = 'named_tests[kind="test", package="library"]'` checks both values in one membership.

| Constraint | Meaning |
|---|---|
| `package="library"` | Match this value |
| `package=missing` | Match an absent property |
| `package in ["library", "cli", missing]` | Match any listed value |
| `package=$M` | Bind the resolved value to `M` |
| `package=$M?` | Bind the value or `MISSING` if absent |

`MISSING` equals only `MISSING`. A name is unbound (`UNBOUND`) when the matching branch supplies no binding for it.

Each path must have one unambiguous set of bindings for the names in use. Overlapping union branches must agree on those names and their values. Intersection combines compatible bindings. Difference excludes compatible matches and keeps the left side's bindings.

### The `identity` Selector

The built-in `identity` selector binds a variable to a file's normalized project path. It works in every fileset without a property declaration.

For `@/src/app.py`, both `production[identity=$P]` and `python_files[identity=$P]` bind `P` to `@/src/app.py`. A rule can match this path against a property of another file, such as a test's `named_for`.

## Define Relations

Both directions of a relation use the same rules. A query returns direct matches from all applicable rules.

Each description explains how the returned files relate to the queried file.

- `description` applies to the canonical ID (the table key). In the opening example, `governs` takes a specification (source) and returns the files it governs (targets).
- `reverse_description` applies to `reverse_id`. Here, `governed_by` takes a file (target) and returns the specifications that apply to it (sources).

Call the queried file an “artifact” by default. If you call the results “artifacts,” name the queried file's role, as in “Artifacts governed by the specification.”

### How Rules Pair Files

Each side of `=>` selects files. A rule without variables connects every selected source to every selected target.

When a rule uses variables, both sides bind the same variable names. The rule connects a source and a target when they agree on the value of every variable. Different properties can supply those values.

In this `tested_by` example, `$P` represents the path of the module under test.

```toml
[relations.tested_by]
reverse_id = "tests"
rules = ["production[identity=$P] => named_tests[named_for=$P]"]
```

The rule connects `@/src/app.py` to `@/src/tests/test_app.py` because the module's `identity` and the test's `named_for` both equal `@/src/app.py`.

When collecting paths for a relation, Depmesh considers each side of every rule independently. Suppose `production` discovers `@/src/worker.py` and no test has that path as its `named_for` value. Depmesh includes the module's path for `tested_by`, but the rule produces no pair for it.

### Missing Files

When you pass a missing path to `dependencies` or `filesets inspect`, Depmesh still checks fileset membership and resolves properties. A glob can match the supplied path.

When Depmesh searches the other side of a rule, globs discover only existing files. An exact path, command output or Git diff can supply a missing dependency. Storing a path in a property does not make the file discoverable.

Suppose `@/src/tests/test_app.py` exists and `@/src/app.py` is missing.

- Querying `tested_by` for the module returns the test because the supplied module path matches `production`.
- Querying `tests` for the test returns nothing. Its `named_for` property resolves to `@/src/app.py`, but `production` discovers modules through a glob.

With `python_files = "@/src/**/*.py | @/src/app.py"`, the exact path lets the second query return `@/src/app.py (missing)`.

## Define Checks

A check definition names one assessment of a relation. Several checks can use the same relation. For example, add these definitions to the opening configuration to distinguish newly introduced inconsistencies from a full review.

```toml
[checks.incremental_consistency]
relation = "governed_by"
description = "Check for inconsistencies introduced by the current changes."

[checks.incremental_consistency.statuses]
inconsistent = "A reviewer confirmed a new contradiction."
pending = "The pair has no result yet."
consistent = "The changes introduced no confirmed contradiction."
suspected = "A possible new contradiction needs independent review."
needs_decision = "A maintainer must resolve conflicting requirements."

[checks.incremental_consistency.processors.assess]
kind = "action_request"
input = ["pending"]
output = ["consistent", "inconsistent"]
text = "Compare changes to {target} with the requirements in {source}."

[checks.incremental_consistency.processors.resolve]
kind = "action_request"
input = ["inconsistent", "needs_decision"]
output = ["consistent", "pending"]
text = """
Verify the finding for {target} against {source}.
Fix the issue and rescan, dismiss with consistent and a reason, or retry with pending.

Report from the previous assessment
{report}
"""

[checks.strict_consistency]
relation = "governs"
description = "Check for all inconsistencies between an artifact and its specification."

[checks.strict_consistency.statuses]
passed = "The artifact follows the specification."
failed = "The artifact contradicts the specification."
pending = "The pair has no result yet."

[checks.strict_consistency.processors.assess]
kind = "action_request"
input = ["pending"]
output = ["passed", "failed"]
text = "Check {target} against {source}."
```

Set `relation` to the canonical ID or the reverse ID to specify processing order within the check. For a chain `a → b → c`, `governs` gives `(a, b)` precedence over `(b, c)`. With `governed_by`, `(b, c)` takes precedence. The source and target of each pair stay the same.

Use `depmesh -p llm checks query --status pending --frontier` to apply this precedence and any prerequisites to pending work. An ordinary query returns all matches in processing order.

If you include `description`, supply a nonempty string explaining what the check assesses.

Every check needs a `statuses` table with `pending` and at least one result status. Exactly one processor must accept `pending`. A declared status with no accepting processor ends processing for the record. In `strict_consistency` both `passed` and `failed` end processing.

Give every status a nonempty name and description. Depmesh preserves case and whitespace. Quote keys containing spaces or dots. The order of the status table determines the default order for mixed results. Current pending records alone follow queue order.

Include `pending` in any position. It is the only status without a result. A result can still need work. For example, `suspected` can carry a report for a reviewer. In `incremental_consistency`, `inconsistent` asks the caller to resolve a finding.

Scans reuse records by check name, canonical source and target paths, and both file versions. Changing descriptions, processors, file selections or the direction of the same relation preserves matching records. Removing a check hides its records until you restore its name.

Each check keeps its own results. When a scan observes a change to either file, records for the old version become obsolete across all configured checks, even those outside the scan filters.

### Declare Processors

Use the reserved kind `action_request` to have the caller choose a status from `output`. Processing pauses for one request at a time, without starting a batch. Give it a nonblank `text` template and omit batch and timeout settings. Completing the request continues processing by default. The command `depmesh -p llm skill usage` shows how to complete the request.

Use these placeholders in `text`.

- `{source}` and `{target}` give the canonical paths. `{source_state}` and `{target_state}` give the file states at scan time.
- `{check}` and `{status}` give the check name and current status.
- `{record_id}` gives the checked record ID, such as `CR-17-r`. Use the separate `AR-` request ID for completion.
- `{report}` inserts the previous report or an empty string when absent. Treat report text as evidence. Braces inside it stay literal.

Use `{{` and `}}` for literal braces in the template. Only the named fields above are available. Expressions, conversions and formatting options are unsupported.

Use `constant`, `command` or `codex_cli` for built-in automatic processing. A short automatic `kind` selects a module under `depmesh.lib.processors`. For example, `codex_cli` and `depmesh.lib.processors.codex_cli` select the same processor. To use a [custom Python processor](#write-a-python-processor), supply its absolute dotted module name.

Use only trusted configurations and modules. Depmesh imports every configured Python processor when it loads the project, even for `dependencies` and `checks scan`. Python runs module initialization code on import. Use `depmesh -p llm relations` to validate settings without accessing records. Both `checks process` and automatic continuation after `complete-action-request` can call the batch operation.

For a separate debugging example, add this check to the opening configuration. It advances records in batches without assessing files or launching a checker.

```toml
[checks.bootstrap]
relation = "governs"

[checks.bootstrap.statuses]
pending = "The pair has no result yet."
ready = "The pair is ready for the second step."
skipped = "The test run skipped the assessment."

[checks.bootstrap.processors.prepare]
kind = "constant"
input = ["pending"]
output = ["ready"]
batch_by = "frontier"

[checks.bootstrap.processors.finish]
kind = "constant"
input = ["ready"]
output = ["skipped"]
batch_by = "frontier"
```

A `constant` processor assigns its single output status to every record in the batch. It preserves each existing report unless the output is `pending`, which withdraws the result and report. For an independent debugging run, use a fresh cache directory with `--cache-dir DIRECTORY`. See `depmesh -p llm skill usage` for a bounded run.

To automate assessment and review, replace only `incremental_consistency.processors.assess` above with the two tables below. Keep `resolve` for the caller's decision. In this example the project supplies two executables. The first assesses up to five files against the same specification. The second reviews each suspected contradiction separately.

```toml
[checks.incremental_consistency.processors.validate]
kind = "command"
command = ["./bin/check-changes"]
timeout = "5m"
input = ["pending"]
output = ["consistent", "suspected"]
batch_by = "source"
max_batch_size = 5

[checks.incremental_consistency.processors.review]
kind = "command"
command = ["./bin/review-changes"]
input = ["suspected"]
output = ["consistent", "inconsistent", "needs_decision"]
```

Choose names within each check. Use only the settings for the selected kind.

For `command` and `codex_cli`, `timeout` limits each batch separately. Set it to a positive duration such as `"5m"`, up to and including `"24d"`. Omit `timeout` for unlimited time. On timeout, Depmesh stops the process it started. If the executable launches child processes, they may continue running.

Each `input` and `output` list needs at least one declared status, with no repeats. The example assigns `pending` to `validate` and `suspected` to `review`. Each input has at most one processor. Both processors can produce `consistent`. A result of `inconsistent` or `needs_decision` pauses for `resolve`.

Every input can lead to any output of its processor, including a return to the same status. Cycles are allowed. Use `--max-dispatches` or `--launch-window` if an automatic cycle could keep running. Manual `checks mark` updates can assign any status declared by the check.

Batch settings apply only to automatic processors. By default, `batch_by = "pair"` means one record. Within a check and processor on one frontier, `source` or `target` groups records by that canonical endpoint. Use `frontier` to group without a shared endpoint. An optional positive integer `max_batch_size` caps each batch. Each record keeps its own result.

By default, Depmesh runs one batch at a time. To allow four concurrent batches, set `jobs = 4` next to `version`, before the first TOML table. Use a positive integer. For a single run, `checks process --jobs 2` overrides that setting and allows up to two concurrent batches.

### Write a Python Processor

Make the module importable in the Python environment that runs Depmesh. For example, if the module is `my_project/processors/review.py`, install the package in that environment or include the directory containing `my_project` on `PYTHONPATH` for each invocation. Depmesh does not add the project directory. Set `kind = "my_project.processors.review"`. The short name `review` searches only the built-ins.

Export a `Config` model with your settings and a synchronous `run` function. For a debugging example, replace the `kind` of `bootstrap.processors.finish` above with the dotted name and add `note = "Bootstrap run"` to that processor table. The following module assigns the first output status and saves that note on each record.

```python
from llm_tool_cli.core.result import Ok

from depmesh.checks.entities import CheckReport, ProcessorConfig
from depmesh.processing.entities import ProcessorDecision

class Config(ProcessorConfig):
    note: CheckReport

def run(name, processor: Config, batch):
    return Ok([
        ProcessorDecision(record_id=record.record_id, status=processor.output[0], report=processor.note)
        for record in batch
    ])
```

`name` is local to the check. The batch contains `RecordDetails` from `depmesh.checks.entities` in dispatch order. Keep imports and validation free of side effects. Batches can run concurrently. Leave project files, the record database and CLI streams untouched.

Python processors receive integer record IDs. Return one decision per ID with an allowed output status. Use `report=None` to keep a report, or to clear it when returning to `pending`. For an expected failure, return `Err` from `llm_tool_cli.core.result` with a nonempty list of `depmesh.processing.errors.ProcessorError` instances for the check, processor and first record ID. Depmesh validates the whole response and checks current file versions before saving results.

### Write a Command Processor

Put the executable name or path first in `command` and supply each argument as a separate string. Depmesh starts the program once per batch in the configuration root without a shell.

Depmesh holds the cache lock while the command runs. Use the records from standard input. Nested record commands using the same cache can time out waiting for the lock.

Read UTF-8 JSON Lines from standard input until end of file. Each object describes one record. The relation ID and paths follow the canonical direction. Remove the `@/` prefix to open a path from the configuration root. File states reflect the scan. A missing report arrives as `null`.

```jsonl
{"record_id":"CR-17-r","check":"incremental_consistency","relation":"governs","source":"@/specs/python.md","source_state":"present","target":"@/src/app.py","target_state":"present","status":"pending","report":null}
{"record_id":"CR-18-s","check":"incremental_consistency","relation":"governs","source":"@/specs/python.md","source_state":"present","target":"@/src/lib.py","target_state":"present","status":"pending","report":null}
```

Write one UTF-8 JSON object per line to standard output in any order. Send diagnostics to standard error. Return one decision per record. Copy its `record_id` string exactly and choose a `status` from `output`. The only optional field is `report`. Supply a string to replace the report or omit it to keep the current text. For `pending`, omit `report` and Depmesh clears it.

```jsonl
{"record_id":"CR-18-s","status":"suspected","report":"Missing input validation."}
{"record_id":"CR-17-r","status":"consistent"}
```

Exit with code zero to submit the batch. Depmesh checks both files against the stored versions after receiving a valid response. Keep files stable during assessment. A change reverted before this check goes undetected.

### Assess and Review With Codex

To use Codex for both stages, replace the `validate` and `review` command processor tables with these. Keep `resolve` to present confirmed findings. This example assumes a Git project with `main` as the comparison branch.

```toml
[checks.incremental_consistency.processors.validate]
kind = "codex_cli"
input = ["pending"]
output = ["consistent", "suspected"]
batch_by = "source"
max_batch_size = 5
timeout = "30m"
prompt = """
Read the source specification. For each target, compare the working tree
directly with the local main branch, including staged and unstaged edits.
Report each suspected new contradiction with the requirement and the changed lines.
"""

[checks.incremental_consistency.processors.review]
kind = "codex_cli"
input = ["suspected"]
output = ["consistent", "inconsistent", "needs_decision"]
reasoning_effort = "medium"
timeout = "30m"
prompt = """
Independently verify the saved report against the specification and target.
Check whether the difference between the working tree and the local main
branch introduced the contradiction. Explain the evidence or identify the decision needed.
"""
```

Make sure an authenticated `codex` is on `PATH` where Depmesh runs. Each batch starts a fresh ephemeral `codex exec` session in the configuration root. Depmesh asks Codex to leave files unchanged. Codex controls the session's permissions. Set `model` and `reasoning_effort` to values supported by your Codex CLI, or omit either to use its default.

Give each processor a nonempty `prompt`. Depmesh passes it literally and adds the check and canonical relation descriptions, record IDs, paths, file states, current statuses, prior reports and descriptions of current and allowed output statuses. Use this information directly. Nested record commands can time out on the parent's cache lock.

Depmesh supplies a JSON Schema for each batch. Each Codex decision must use the exact `record_id` string from the prompt and an allowed status. Depmesh checks both against the batch. For large groups, use `max_batch_size` to keep the total number of IDs and output statuses within the [Structured Outputs enum limit](https://developers.openai.com/api/docs/guides/structured-outputs/#limitations-on-enum-size).

Each decision includes a report string to replace the saved text or `null` to preserve it. Returning to `pending` requires `null` and clears the report. An inability to assess even one pair leaves the whole batch unchanged.

The reviewer receives the saved report in its own session. For the processing and completion commands, see `depmesh -p llm skill usage`. Changing the comparison base or prompt alone preserves stored results. To keep those results and reassess the same files, use a separate cache directory.

### Keep Pending Records for Late Results

When a scan makes a pending record obsolete, the record leaves the queue. Until deletion, a checker that assessed those versions can record its result with `checks mark` and the original `--record` ID.

By default, scans delete obsolete pending records last updated more than one day (`"1d"`) ago. To change the age threshold for all checks, set `obsolete_pending_retention` next to `version`, before the first TOML table.

```toml
version = 3
obsolete_pending_retention = "1d12h"
```

Use a positive duration such as `30m`, `1.5h` or `2w`. A day is 24 hours and a week is 7 days. Use `m` for minutes, `mm` for 30-day months and `y` for 365-day years.

Age starts at creation or when you reset a result to `pending`. Leaving or reentering the queue during a scan preserves that age. With the example setting, a record pending for more than 36 hours is deleted in the scan that makes it obsolete.

Scans reuse matching records before cleanup. They keep current records and all results regardless of age.

### Declare Prerequisites

Use `prerequisites` to declare which checks should come first when two assessments share a file. This example uses the `tested_by` relation and the `strict_consistency` check defined above.

```toml
[checks.test_coverage]
relation = "tested_by"
prerequisites = ["strict_consistency"]

[checks.test_coverage.statuses]
passed = "The tests cover the module's required behavior."
failed = "The tests omit required behavior."
pending = "The pair has no result yet."

[checks.test_coverage.processors.assess]
kind = "action_request"
input = ["pending"]
output = ["passed", "failed"]
text = "Check whether {target} covers the required behavior of {source}."
```

For `@/src/app.py`, checking the module against `@/specs/python.md` takes precedence over checking its coverage in `@/src/tests/test_app.py`. A consistency check for `@/src/worker.py` shares no file with that coverage check.

List each prerequisite once by its case-sensitive check name. Omitting `prerequisites` means the check has none. You can refer to checks declared later. Neither declaration order nor array order sets priority. Distinct checks can name each other, but a check cannot name itself.

### Filter Checks by Name and Relation

Use `depmesh -p llm checks scan --relation governs` to scan both consistency checks in the example above. Filtering checks by `governed_by` selects the same checks. For `dependencies`, each ID selects a single query direction.

Omit `--check` or `--relation` to leave that filter unrestricted. With neither filter, the scan includes every configured check.

Values within one filter are alternatives. When you supply both check names and relation IDs, each check must match both filters. For example, requesting `strict_consistency` and `test_coverage` with `governed_by` selects only `strict_consistency`.

Requesting only `test_coverage` with `governed_by` selects no checks because `test_coverage` assesses `tested_by`. An unknown check name or relation ID fails the whole request.

### Select Files for Processing

To process only changed targets by default, add these settings to the `[checks.incremental_consistency]` table above. This example uses the [`branch_changes` fileset](#select-files-with-git).

```toml
files = "branch_changes"
policy = "target"
```

Set `files` to a declared fileset name. Omit it to process records without a file restriction by default. An empty fileset selects no records for processing.

Set `policy` independently to choose which endpoints must belong to the file selection.

- `either` (default) requires at least one endpoint.
- `source` requires the source.
- `target` requires the target.
- `both` requires both endpoints.

The rule `python_spec => production` makes the specification the source and the Python module the target, even though `incremental_consistency` uses `governed_by`. A change to the specification alone matches the source of each pair.

A scan refreshes **all pairs** for the selected checks. It follows the relation's rules, rechecks stored pairs and uses paths from the check's fileset for additional discovery. For example, a Git diff can supply the path of a deleted module that a glob alone would miss. The scan refreshes unchanged modules too, even when the diff is empty.

To compare the full scan with the selection for processing without running processors, use the same fileset with `checks summary`.

```bash
depmesh -p llm checks scan --check incremental_consistency
depmesh -p llm checks summary --check incremental_consistency --fileset branch_changes
depmesh -p llm checks summary --check incremental_consistency --fileset branch_changes --match either
```

Suppose one specification governs ten modules and only the specification changed. The scan reports ten pairs. The first summary uses the check's `target` policy and counts zero. The second overrides the policy and counts ten.

Processing uses the configured fileset to restrict records by default. A direct file selection replaces it. With `--scan`, the same selection supplies any additional discovery paths before processing. Use `--match` to override the policy with or without changing the files. See `depmesh -p llm skill usage` for processing examples.

For `checks summary`, `query`, `mark` and `delete`, a file restriction applies only when you supply one. Checks that share a fileset keep their own policies unless you pass `--match`.

Depmesh validates check definitions when it loads the configuration. Loading does not run fileset commands or checks. Dependency queries return the same results with or without check definitions.

## Check the Configuration

Run `relations` to validate the configuration, including filesets and checks. On success it lists the relation IDs. If you have declared no relations, the command exits with status `0` and prints nothing.

Use `filesets members` to enumerate one fileset. Use `filesets inspect` to see which filesets match each path and how their properties resolve.

```bash
depmesh -p llm relations
depmesh -p llm filesets members production
depmesh -p llm filesets inspect @/src/app.py @/src/tests/test_app.py
```

If you also added the `named_tests` fileset and the `tested_by` relation, query a representative pair in both directions.

```bash
depmesh -p llm dependencies -r tested_by @/src/app.py
depmesh -p llm dependencies -r tests @/src/tests/test_app.py
```
