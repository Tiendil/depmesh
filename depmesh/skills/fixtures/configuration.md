# `depmesh` Configuration

## Configuration Structure

`depmesh.toml` describes project files, their relationships, and optional policies.

- `version` selects the configuration format.
- `jobs` sets the default limit on concurrent batches across all selected policies.
- `obsolete_pending_retention` sets the age threshold for deleting obsolete pending tasks during scans.
- `processor_prompt_template` optionally replaces the [shared prompt template](#customize-the-processor-prompt-template) for all `codex_cli` processors.
- `journal` optionally [forwards progress messages](#forward-journal-messages) to an external command.
- `filesets` defines named groups of files for rules and policies, with optional properties for their members.
- `relations` names both query directions for each relationship. Each pair of files connected by a relation's `rules` forms a link with a source and a target.
- `statuses` maps each task status name to a description shared by the policies that use it.
- `policies` defines how to process the links of a relation. A task tracks one policy applied to specific versions of a link's source and target.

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

The directory containing `depmesh.toml` is the configuration root, even when the file is a symlink. Paths use `@/` for that root and `/` between segments.

The `production` fileset selects Python files under `src/` outside `tests/` directories. The `governs` rule connects `@/specs/python.md` to every member of `production`.

### Identifiers

Relation IDs and the names of policies, processors, properties, variables, and glob captures follow the same rule. Start with an ASCII letter or underscore. Use only ASCII letters, digits, and underscores after that. Names are case-sensitive, so `docs_Links` and `docs_links` are distinct IDs. Use the same spelling in declarations, references, and CLI filters.

Fileset names follow the same rule and also allow dots and hyphens after the first character. Quote dotted fileset keys in TOML, as in `[filesets."docs.user-guides"]`. In a selector, write `docs.user-guides[doc_kind=$K]` to bind the `doc_kind` property to `K`. Quoted names in expressions follow the same naming rule.

## Select Files

Choose filesets before writing rules. Name each fileset for the role its members play, whether it selects one document (`python_spec`) or many files (`production`). Define shared selections once and reuse their names in other filesets and rules.

Use a string for a selection expression or a table with exactly one source field. Use `files` for an expression, `command` for a program that prints paths, or `git` for a Git operation. Each table can also define `properties`.

### Expression Syntax

A **selection** describes which files to include. Write it as a TOML string, either directly in a fileset definition or in its `files` field. In the opening example, `production = "python_files - test_files"` includes `@/src/app.py` and excludes `@/src/tests/test_app.py`.

A **rule** connects files selected on the left of `=>` (sources) to files selected on the right (targets). Write each rule as one string in `rules`. With `rules = ["python_spec => production"]`, a `governed_by` query for `@/src/app.py` returns `@/specs/python.md`.

A bare fileset name selects its members without binding values. Add constraints in square brackets to filter members or bind property values to variables.

The table shows selections inside TOML strings and uses the `named_tests` fileset defined below. “Both” means fileset definitions and rule endpoints.
Both `filesets members EXPR` and the `--fileset` option on task commands accept the same expressions as fileset definitions. Refer to a command or Git source by its configured name.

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

Globs follow file and directory symlinks, including links outside the project. Each matching path is a separate artifact, even if two paths point to the same file. Recursive globs skip broken links and directory cycles during discovery. An explicit path through a directory cycle can still match a glob by name.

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

Keep the rule `python_spec => production` to retain dependencies for every module. To assess only changes, set the policy's [default fileset](#select-files-for-processing) or supply a fileset to `tasks process`. With the rule `python_spec => changed_modules`, a tracked module would lose its dependency when it no longer differs from `main`.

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

Use only trusted configurations. Loading a configuration validates the declarations without running fileset commands or checking executable availability. `filesets list` shows declarations. `filesets members EXPR`, dependency queries and task commands can run the commands or Git operations needed by their selections and rules. `filesets inspect` checks all memberships and can run every source.

Depmesh runs each requested source once per invocation and shares its paths or failure across all uses of that fileset. Two names for the same command run independently. A later invocation evaluates the selection again.

During automatic continuation after `complete-action-request`, a fileset command can use `tasks query` or `tasks summary` to read the committed decision. The parent still holds the project's writer lock.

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

When collecting paths for a relation, Depmesh considers each side of every rule independently. Suppose `production` discovers `@/src/worker.py` and no test has that path as its `named_for` value. Depmesh includes the module's path for `tested_by`, but the rule produces no link for it.

### Missing Files

When you pass a missing path to `dependencies` or `filesets inspect`, Depmesh still checks fileset membership and resolves properties. A glob can match the supplied path.

When Depmesh searches the other side of a rule, globs discover only existing files. An exact path, command output or Git diff can supply a missing dependency. Storing a path in a property does not make the file discoverable.

Suppose `@/src/tests/test_app.py` exists and `@/src/app.py` is missing.

- Querying `tested_by` for the module returns the test because the supplied module path matches `production`.
- Querying `tests` for the test returns nothing. Its `named_for` property resolves to `@/src/app.py`, but `production` discovers modules through a glob.

With `python_files = "@/src/**/*.py | @/src/app.py"`, the exact path lets the second query return `@/src/app.py (missing)`.

## Define Policies

Several policies can use the same relation. Add these status definitions and policies to the opening configuration to distinguish newly introduced inconsistencies from a full review. The first scan of both policies creates two independent tasks per link.

```toml
[statuses]
pending = "The task has no result yet."
inconsistent = "A reviewer confirmed a contradiction within the policy's scope."
consistent = "No contradiction was confirmed within the policy's scope."
suspected = "A possible contradiction needs independent review."
needs_decision = "A maintainer must resolve conflicting requirements."
passed = "The assessed files meet the policy's requirements."
failed = "The assessed files violate the policy's requirements."

[policies.incremental_consistency]
relation = "governed_by"
description = "Check for inconsistencies introduced by the current changes."
statuses = ["inconsistent", "pending", "consistent", "suspected", "needs_decision"]

[policies.incremental_consistency.processors.assess]
kind = "action_request"
input = ["pending"]
output = ["consistent", "inconsistent"]
text = "Compare changes to {target} with the requirements in {source}."

[policies.incremental_consistency.processors.resolve]
kind = "action_request"
input = ["inconsistent", "needs_decision"]
output = ["consistent", "pending"]
text = """
Verify the finding for {target} against {source}.
Fix the issue and rescan, dismiss with consistent and a reason, or retry with pending.

Report from the previous assessment
{report}
"""

[policies.strict_consistency]
relation = "governs"
description = "Check for all inconsistencies between an artifact and its specification."
statuses = ["passed", "failed", "pending"]

[policies.strict_consistency.processors.assess]
kind = "action_request"
input = ["pending"]
output = ["passed", "failed"]
text = "Check {target} against {source}."
```

Set `relation` to the canonical ID or the reverse ID to specify processing order within the policy. For a chain `a → b → c`, `governs` gives `(a, b)` precedence over `(b, c)`. With `governed_by`, `(b, c)` takes precedence. The source and target of each link stay the same.

Use `depmesh -p llm tasks query --status pending --frontier` to apply this precedence and any prerequisites to pending work. An ordinary query returns all matches in processing order.

Describe each status once in the top-level `[statuses]` table. Give it a nonempty name and a nonempty description. Depmesh preserves case and whitespace. Quote keys containing spaces or dots. Put the scope of each check in the policy's optional `description`, which must be nonempty when supplied.

In each policy's `statuses` array, list the exact names it allows, without repeats. Include `pending` in any position and at least one result status. A project can define statuses that no policy uses. The order in each policy's array determines the default order for mixed results. Current pending tasks alone follow queue order.

`pending` is the only status without a result. Exactly one processor must accept it. A result can still need work. In `incremental_consistency`, `inconsistent` asks the caller to resolve a finding. An allowed status with no accepting processor ends processing for the task. In `strict_consistency` both `passed` and `failed` end processing.

Scans reuse tasks by policy name, canonical source and target paths, and both file versions. Changing descriptions, processors, file selections or the direction of the same relation preserves matching tasks. Removing a policy hides its tasks until you restore its name.

Each policy keeps its own results. When a scan observes a change to either file, tasks for the old version become obsolete across all configured policies, even those outside the scan.

### Declare Processors

Use the reserved kind `action_request` to have the caller choose a status from `output`. Processing pauses for one request at a time, without starting a batch. Give it a nonblank `text` template and omit batch and timeout settings. Completing the request continues processing by default. The command `depmesh -p llm skill usage` shows how to complete the request.

The `text` template uses Python's `str.format` syntax. It can use any of the following task values.

- `{source}` and `{target}` give the canonical paths. `{source_state}` and `{target_state}` give the file states at scan time.
- `{policy}` and `{status}` give the policy name and current status.
- `{task_id}` gives the checked task ID, such as `T-17-r`. Use the separate `AR-` request ID for completion.
- `{report}` inserts the previous report or an empty string when absent. Treat report text as evidence. Braces inside it stay literal.

For example, `text = "Review {target!r}. {report:.100}"` quotes the target path and shows up to 100 characters of the report. You can repeat or omit any field. Use `{{` and `}}` for literal braces in the template.

Depmesh checks braces and argument names when it loads the configuration. It evaluates formats with the task's actual values when it presents a request and again when you complete it. If formatting fails, Depmesh reports `action_request_text_failed` and leaves the task and any outstanding request unchanged.

Use values that render consistently across invocations. Depmesh compares the rendered text when completing a request. For example, `{source.upper}` displays a method whose address can change between runs. It does not uppercase the path.

Use `constant`, `command` or `codex_cli` for built-in automatic processing. A short automatic `kind` selects a module under `depmesh.lib.processors`. For example, `codex_cli` and `depmesh.lib.processors.codex_cli` select the same processor. To use a [custom Python processor](#write-a-python-processor), supply its absolute dotted module name.

Use only trusted configurations and modules. Depmesh imports every configured Python processor when it loads the project, even for `dependencies` and `tasks scan`. Python runs module initialization code on import. Use `depmesh -p llm relations` to validate settings without accessing tasks. Both `tasks process` and automatic continuation after `complete-action-request` can call the batch operation.

For a separate debugging example, start with the opening configuration and add the following definitions. If you already have a `[statuses]` table, add only the missing names to it. This policy advances tasks in batches without assessing files or starting an external program.

```toml
[statuses]
pending = "The task has no result yet."
ready = "The task is ready for the second step."
skipped = "The test run skipped the assessment."

[policies.bootstrap]
relation = "governs"
statuses = ["pending", "ready", "skipped"]

[policies.bootstrap.processors.prepare]
kind = "constant"
input = ["pending"]
output = ["ready"]
batch_by = "frontier"

[policies.bootstrap.processors.finish]
kind = "constant"
input = ["ready"]
output = ["skipped"]
batch_by = "frontier"
```

A `constant` processor assigns its single output status to every task in the batch. It preserves each existing report unless the output is `pending`, which withdraws the result and report. For an independent debugging run, use a fresh cache directory with `--cache-dir DIRECTORY`. See `depmesh -p llm skill usage` for a bounded run.

To automate assessment and review, replace only `incremental_consistency.processors.assess` above with the two tables below. Keep `resolve` for the caller's decision. In this example the project supplies two executables. The first assesses up to five files against the same specification. The second reviews each suspected contradiction separately.

```toml
[policies.incremental_consistency.processors.validate]
kind = "command"
command = ["./bin/check-changes"]
timeout = "5m"
input = ["pending"]
output = ["consistent", "suspected"]
batch_by = "source"
max_batch_size = 5

[policies.incremental_consistency.processors.review]
kind = "command"
command = ["./bin/review-changes"]
input = ["suspected"]
output = ["consistent", "inconsistent", "needs_decision"]
```

Choose names within each policy. Use only the settings for the selected kind.

For `command` and `codex_cli`, `timeout` limits each batch separately. Set it to a positive duration such as `"5m"`, up to and including `"24d"`. Omit `timeout` for unlimited time. On timeout, Depmesh stops the process it started. If the executable launches child processes, they may continue running.

Each `input` and `output` list must be nonempty and contain only distinct names from that policy's `statuses` array. The example assigns `pending` to `validate` and `suspected` to `review`. Each input has at most one processor. Both processors can produce `consistent`. A result of `inconsistent` or `needs_decision` pauses for `resolve`.

Every input can lead to any output of its processor, including a return to the same status. Cycles are allowed. Use `--max-dispatches` or `--soft-stop-after` if an automatic cycle could keep running. Manual `tasks mark` updates can assign any status the policy lists, even one that no processor produces.

Batch settings apply only to automatic processors. By default, `batch_by = "pair"` means one task. Within the same policy and processor on one frontier, `source` or `target` groups tasks by that canonical endpoint. Use `frontier` to group without a shared endpoint. An optional positive integer `max_batch_size` caps each batch. Each task keeps its own result.

By default, Depmesh runs one batch at a time. To allow four concurrent batches, set `jobs = 4` next to `version`, before the first TOML table. Use a positive integer. For a single run, `depmesh -p llm tasks process incremental_consistency --jobs 2` overrides that setting and allows up to two concurrent batches.

Automatic processors can edit project files. Depmesh checks both files of each task before saving decisions from every processor except `constant`. If a processor changes its own source or target, Depmesh keeps the file edit, skips that decision and reports `stale_task`. It saves decisions for unchanged tasks. Run `tasks process` again with `--scan` to process the new versions.

### Write a Python Processor

Make the module importable in the Python environment that runs Depmesh. For example, if the module is `my_project/processors/review.py`, install the package in that environment or include the directory containing `my_project` on `PYTHONPATH` for each invocation. Depmesh does not add the project directory. Set `kind = "my_project.processors.review"`. The short name `review` searches only the built-ins.

Export a `Config` model with your settings and a synchronous `run` function. For a debugging example, replace the `kind` of `bootstrap.processors.finish` above with the dotted name and add `note = "Bootstrap run"` to that processor table. The following module assigns the first output status and saves that note on each task.

```python
from llm_tool_cli.core.result import Ok

from depmesh.policies.entities import ProcessorConfig, TaskReport
from depmesh.processing.entities import ProcessorDecision

class Config(ProcessorConfig):
    note: TaskReport

def run(name, processor: Config, batch):
    return Ok([
        ProcessorDecision(task_id=task.task_id, status=processor.output[0], report=processor.note)
        for task in batch
    ])
```

`name` is local to the policy. The batch contains `TaskDetails` from `depmesh.policies.entities` in dispatch order. Keep imports and validation free of side effects. Batches can run concurrently. Leave the task database and CLI streams untouched.

Python processors receive integer task IDs. Return one decision per ID with an allowed output status. Use `report=None` to keep a report, or to clear it when returning to `pending`. For an expected failure, return `Err` from `llm_tool_cli.core.result` with a nonempty list of `depmesh.processing.errors.ProcessorError` instances for the policy, processor and first task ID. Depmesh validates the whole response and checks current file versions before saving results.

### Write a Command Processor

Put the executable name or path first in `command` and supply each argument as a separate string. Depmesh starts the program once per batch in the configuration root without a shell and passes the arguments unchanged.

Use the tasks from standard input. A processor can run `tasks query` or `tasks summary` against the same project and cache. If the parent used `--config` or `--cache-dir`, pass the same options with absolute paths to the nested command. Capture its output separately so that only decisions reach the processor's standard output.

A nested writer such as `tasks mark` fails immediately with `lock_timeout` because the parent holds the project's writer lock.

Read UTF-8 JSON Lines from standard input until end of file. Every `batch_by` mode sends one object per task with the same five fields. In this example, `batch_by = "source"` groups two tasks that share a specification.

```jsonl
{"task_id":"T-17-r","source":"specs/python.md","target":"src/app.py","status":"pending","report":null}
{"task_id":"T-18-s","source":"specs/python.md","target":"src/lib.py","status":"pending","report":null}
```

Open `source` and `target` as given. Both paths are relative to the command's working directory and follow the canonical rule direction. Either file can be missing. Each task carries its current `status` and the saved `report`, or `null` if there is no report.

Write one UTF-8 JSON object per line to standard output in any order. Send diagnostics to standard error. Return one decision per task. Copy its `task_id` string exactly and choose a `status` from `output`. The only optional field is `report`. Supply a string, including `""`, to replace the report or omit it to keep the current text. For `pending`, omit `report` and Depmesh clears it.

```jsonl
{"task_id":"T-18-s","status":"suspected","report":"Missing input validation."}
{"task_id":"T-17-r","status":"consistent"}
```

Exit with code zero to submit the batch. A nonzero exit or any invalid decision, including one with extra fields, fails the entire batch. A file change reverted before Depmesh checks the stored versions goes undetected.

### Assess and Review With Codex

To use Codex for both stages, replace the `validate` and `review` command processor tables with these. Keep `resolve` to present confirmed findings. This example assumes a Git project with `main` as the comparison branch.

```toml
[policies.incremental_consistency.processors.validate]
kind = "codex_cli"
input = ["pending"]
output = ["consistent", "suspected"]
batch_by = "source"
max_batch_size = 5
timeout = "30m"
prompt = """
Do not edit files.
Read the source specification.
For each target, compare the working tree directly with the local main branch, including staged and unstaged edits.
Report each suspected new contradiction with the requirement and the changed lines.
"""

[policies.incremental_consistency.processors.review]
kind = "codex_cli"
input = ["suspected"]
output = ["consistent", "inconsistent", "needs_decision"]
reasoning_effort = "medium"
timeout = "30m"
prompt = """
Do not edit files.
Independently verify the saved report against the specification and target.
Check whether the difference between the working tree and the local main branch introduced the contradiction.
Explain the evidence or identify the decision needed.
"""
```

Make sure an authenticated `codex` is on `PATH` where Depmesh runs. Each batch starts a fresh ephemeral `codex exec` session in the configuration root. Codex controls the session's permissions. Set `model` and `reasoning_effort` to values supported by your Codex CLI, or omit either to use its default.

Give each processor a nonempty `prompt`. For read-only assessments, tell the processor to leave files unchanged as in these examples. The default template asks Codex to process tasks independently and treat prior reports as evidence only. It includes the processor's exact prompt, instructions for returning decisions or an error, and the batch as JSON.

The batch gives the policy name and canonical relation ID in `policy` and `relation`, with their descriptions in `policy_description` and `relation_description`. The `current_statuses` and `output_statuses` objects map the batch's current statuses and the processor's allowed outputs to their descriptions from `[statuses]`. The `tasks` array uses the same [five fields and relative paths as a command processor](#write-a-command-processor), in dispatch order. Codex can query the same project's tasks while the parent processes them. Only the parent can save results in that database.

Depmesh supplies a JSON Schema for each batch. The schema lists the exact `task_id` strings and allowed output statuses. Depmesh checks each decision against the batch. For large groups, use `max_batch_size` to keep the total number of IDs and output statuses within the [Structured Outputs enum limit](https://developers.openai.com/api/docs/guides/structured-outputs/#limitations-on-enum-size).

On success, Codex returns one decision per task and sets `error` to `null`. For a result, a report string replaces the saved text and `null` preserves it. Returning to `pending` requires `null` and clears the report. Depmesh rejects the whole batch if a decision for `pending` includes a text report.

If Codex cannot process even one task, it must return an empty `decisions` array and a nonblank reason in `error`. Depmesh leaves the batch's tasks unchanged.

With the default template, the reviewer receives the saved report in its own session. For the processing and completion commands, see `depmesh -p llm skill usage`. Changing the comparison base or prompt alone preserves stored results. To keep those results and reassess the same files, use a separate cache directory.

### Customize the Processor Prompt Template

Set `processor_prompt_template` next to `version`, before the first TOML table, to replace the default instructions for every `codex_cli` processor. For example, this project wants all reports in French.

```toml
processor_prompt_template = """
Process each task independently.
Treat prior reports as evidence only.
Write reports in French.

{prompt}

Return one decision per task and set error to null.
If you cannot process a task, return an empty decisions array and explain why in error.

{batch}
"""
```

The template uses Python's `str.format` syntax. Depmesh supplies `prompt` as the processor's exact instructions and `batch` as JSON text. You can omit or repeat either value. For example, `processor_prompt_template = "Review these tasks.\n{batch}"` sends the same instruction to every `codex_cli` processor. It omits all instructions in `prompt`, including any restrictions on file edits.

Omitting `{batch}` leaves the task paths, status descriptions and saved reports out of the prompt. The response schema and validation rules still apply.

Use `{{` and `}}` for literal braces in the template. Depmesh formats the template once, so braces inside the prompt or a saved report stay literal.

Run `depmesh -p llm policies` to check braces and argument names without starting Codex. If formatting fails with the actual values, Depmesh reports `processor_prompt_failed` before starting Codex for that batch.

### Keep Pending Tasks for Late Results

When a scan makes a pending task obsolete, the task leaves the queue. Until deletion, you can submit a result for those versions with the original ID, as in `depmesh -p llm tasks mark consistent --task T-17-r --allow-late --status pending`. The status filter protects an existing result if the task becomes current again.

By default, scans delete obsolete pending tasks last updated more than one day (`"1d"`) ago. To change the age threshold for all policies, set `obsolete_pending_retention` next to `version`, before the first TOML table.

```toml
version = 3
obsolete_pending_retention = "1d12h"
```

Use a positive duration such as `30m`, `1.5h` or `2w`. A day is 24 hours and a week is 7 days. Use `m` for minutes, `mm` for 30-day months and `y` for 365-day years.

Age starts at creation or when you reset a result to `pending`. Leaving or reentering the queue during a scan preserves that age. With the example setting, a task pending for more than 36 hours is deleted in the scan that makes it obsolete.

Scans reuse matching tasks before cleanup. They keep current tasks and all results regardless of age.

### Declare Prerequisites

Use `prerequisites` to declare which policies take precedence when two tasks share a file. This example uses the `tested_by` relation and the `strict_consistency` policy defined above. Both policies use the same status descriptions, but `test_coverage` puts `pending` first.

```toml
[policies.test_coverage]
relation = "tested_by"
description = "Check whether the tests cover the module's required behavior."
prerequisites = ["strict_consistency"]
statuses = ["pending", "passed", "failed"]

[policies.test_coverage.processors.assess]
kind = "action_request"
input = ["pending"]
output = ["passed", "failed"]
text = "Check whether {target} covers the required behavior of {source}."
```

For `@/src/app.py`, checking the module against `@/specs/python.md` takes precedence over checking its coverage in `@/src/tests/test_app.py`. The consistency task for `@/src/worker.py` shares no file with that coverage task.

List each prerequisite once by its case-sensitive policy name. Omitting `prerequisites` means the policy has none. You can refer to policies declared later. Neither declaration order nor array order sets priority. Distinct policies can name each other, but a policy cannot name itself.

### Select Policies by Name

Run `depmesh -p llm policies` to check the policy definitions before scanning. For example, `depmesh -p llm policies incremental_consistency strict_consistency` shows their declared relation directions and the statuses each processor accepts and can produce. This loads and validates the configuration without evaluating filesets, running processors or opening the task database.

To scan both consistency policies, pass their names as separate arguments to `tasks scan`. The two policies use opposite directions of the same relation.

```bash
depmesh -p llm tasks scan incremental_consistency strict_consistency
```

To scan every configured policy, including `test_coverage`, use `depmesh -p llm tasks scan --all` instead.

Depmesh selects each named policy once in declaration order. An unknown policy name fails the entire command. Use relation IDs with `dependencies -r` to select the query direction.

For `tasks process`, supply one or more policy names. For example, `depmesh -p llm tasks process strict_consistency test_coverage --scan` scans and processes just those two policies. Include both to apply the prerequisite between them.

### Select Files for Processing

To process only changed targets by default, add these settings to the `[policies.incremental_consistency]` table above. This example uses the [`branch_changes` fileset](#select-files-with-git).

```toml
files = "branch_changes"
match = "target"
```

Set `files` to a declared fileset name. Omit it to process tasks without a file restriction by default. An empty fileset selects no tasks for processing.

Set `match` independently to choose which endpoints must belong to the file selection.

- `either` (default) requires at least one endpoint.
- `source` requires the source.
- `target` requires the target.
- `both` requires both endpoints.

The rule `python_spec => production` makes the specification the source and the Python module the target, even though `incremental_consistency` uses `governed_by`. A change to the specification alone matches the source of each link.

A scan refreshes tasks for **all links** of the selected policies. It follows the relation's rules, rechecks stored pairs and uses paths from each policy's fileset for additional discovery. For example, a Git diff can supply the path of a deleted module that a glob alone would miss. The scan refreshes unchanged modules too, even when the diff is empty.

To compare the full scan with the selection for processing without running processors, use the same fileset with `tasks summary`.

```bash
depmesh -p llm tasks scan incremental_consistency
depmesh -p llm tasks summary incremental_consistency --fileset branch_changes
depmesh -p llm tasks summary incremental_consistency --fileset branch_changes --match either
```

Suppose one specification governs ten modules and only the specification changed. The scan reports ten tasks. The first summary uses the policy's `match = "target"` and counts zero. The second overrides that setting and counts ten.

Processing uses the configured fileset to restrict tasks by default. A direct file selection replaces it and keeps each policy's `match` setting. For example, `--fileset 'branch_changes & @/src/library/**'` limits this policy to changed targets under `src/library/`. With `--scan`, the same selection supplies any additional discovery paths before processing. See `depmesh -p llm skill usage` for processing examples.

For `tasks summary`, `query`, `mark` and `delete`, a file restriction applies only when you supply one. Policies that share a fileset keep their own `match` settings unless you pass `--match`.

Depmesh validates policy definitions when it loads the configuration. Loading does not run fileset commands or processors. Dependency queries return the same results with or without policy definitions.

## Forward Journal Messages

`tasks process` and `complete-action-request` print journal messages to stdout by default. To also save each message in Taskwarrior, add this table on a system with `task` on `PATH`.

```toml
[journal]
cmd = ["task", "log", "+depmesh", "$content"]
```

Give the executable and each argument as separate strings. Use `$content` for the message text, `$timestamp` for its timestamp or `$actor_id` for the actor name (`depmesh`). Each reference must fill a whole argument. Depmesh rejects malformed references when loading the configuration. It checks field names when forwarding each message.

The command inherits the caller's working directory. Use an absolute path to a trusted executable or a trusted command on `PATH`. Depmesh runs it without a shell or standard input and waits for it to finish before printing the message.

If a field is missing or the command fails, Depmesh stops forwarding for the rest of the invocation and prints one warning after the results or errors. Processing and journal output on stdout continue. Omit `cmd` for console output alone.

## Check the Configuration

Run `relations` to validate the configuration, including filesets and policies. On success it pairs each canonical ID with its reverse ID. If you have declared no relations, the command exits with status `0` and prints nothing.

Use `filesets members` to enumerate a named fileset or try an expression before adding it to the configuration. Use `filesets inspect` to see which filesets match each path and how their properties resolve.

```bash
depmesh -p llm relations
depmesh -p llm filesets members production
depmesh -p llm filesets members 'production & @/src/library/**'
depmesh -p llm filesets inspect @/src/app.py @/src/tests/test_app.py
```

If you also added the `named_tests` fileset and the `tested_by` relation, query a representative pair in both directions.

```bash
depmesh -p llm dependencies -r tested_by @/src/app.py
depmesh -p llm dependencies -r tests @/src/tests/test_app.py
```
