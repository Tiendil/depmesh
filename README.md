# depmesh

`depmesh` is a CLI for discovering dependencies between project artifacts and processing tasks for related files.

When you change a command, its specification, tests and usage examples may live in different directories.
Define those relationships once in `depmesh.toml` so developers and coding agents can find the affected files before editing.

A **link** connects a source and a target within a relation, such as a specification and a file it governs.
A **policy** defines which processors handle the work for each link.
Depmesh tracks that work as a **task** for one policy and specific versions of the two files.
For example, one processor can ask Codex to flag a possible contradiction and another can review the evidence in a fresh session.

## Example

Before changing a CLI module, ask `depmesh` for the specifications and tests connected to it:

The human protocol is the default:

```bash
depmesh dependencies -r governed_by -r tested_by @/depmesh/cli/application.py
```

```text
relation: governed_by

Specifications that apply to the artifact.

- @/specs/architecture/errors.md
- @/specs/architecture/modules_and_roles.md
- @/specs/behavior/cli.md
- @/specs/programming/code.md
- @/specs/programming/dto.md
- @/specs/programming/errors.md
- @/specs/python/errors.exceptions.md
- @/specs/python/errors.results.md
- @/specs/python/language.md
- @/specs/python/libs/pydantic.dto_foundation.md
- @/specs/python/libs/pydantic.md
- @/specs/python/libs/pytest.md
- @/specs/python/tests.md

relation: tested_by

Tests that verify the artifact.

- @/depmesh/cli/tests/test_application.py

```

For more structured output, use `depmesh -p llm dependencies ...` or `depmesh -p automation dependencies ...`.

## Rationale

Coding agents often need to answer practical questions before editing:

- Which tests should be read before changing this file?
- Which specifications govern this module?
- Which artifacts are affected by this specification change?

`depmesh` answers those questions through configured relations.

For example, a project can define relations such as:

- `tested_by` — tests that verify an artifact.
- `tests` — artifacts verified by a test.
- `governs` — artifacts governed by a specification.
- `governed_by` — specifications that apply to an artifact.

## Features

- **Unified queries** — One interface for discovering project dependencies.
- **Configurable filesets** — Combine paths, globs, properties, Git changes and lists of files from commands.
- **Reverse lookups** — Query either direction of a relation from the same rules.
- **Incremental scans** — Queue tasks for new file versions and reuse matching results across scans.
- **Policies** — Choose which processor handles each task status. Run a command, ask Codex or request a decision.
- **Action requests** — Pause for a decision with the evidence and allowed completion commands in one place.

## Quick Usage

List the available relations to see each canonical ID alongside its reverse ID.

```bash
depmesh relations
```

Query dependencies for an artifact:

```bash
depmesh dependencies ./src/app.py
```

Query selected relations:

```bash
depmesh dependencies --relation governed_by --relation tested_by ./src/app.py
```

Query several artifacts together:

```bash
depmesh dependencies @/src/app.py @/src/service.py
```

You can query a path before the file exists. Exact paths, Git changes and command output can supply missing dependencies. Depmesh merges results across inputs, deduplicates entries within each relation, and sorts by relation and dependency.
Run separate queries when you need to know which input produced each dependency.

### Find changed files

This repository's [`changed_targets` fileset](./depmesh.toml) compares tracked files in the working tree with the local `main` branch, including staged and unstaged edits.
List the fileset names, then see which paths changed.

```bash
depmesh filesets list
depmesh filesets members changed_targets
```

Use a trusted configuration. A fileset can run an external command to obtain its members.
`filesets list` shows declarations without running those commands. `filesets inspect` checks all memberships for a path and can run every fileset command.

### Review this README with Codex

This repository's [`depmesh.toml`](./depmesh.toml) defines a `strict_consistency` policy with two `codex_cli` processors, `validate` and `review`.
Try it from the repository root with the [development setup](#development).
For the working-tree CLI, replace `depmesh` at the start of each command with `mise run depmesh:cli --`.

Run `depmesh policies` to see all configured policies or name one to inspect its file selection, statuses, prerequisites and processors.
This reads the configuration without evaluating filesets or opening the task database.

```bash
depmesh policies strict_consistency
```

Scan all links for this policy to create or reuse tasks without starting Codex.

```bash
depmesh tasks scan strict_consistency
```

If this scan detects a change to the README, it also marks the old `incremental_consistency` task obsolete and retires any request for it.
To refresh both policies together, run `depmesh tasks scan strict_consistency incremental_consistency`. Use `depmesh tasks scan --all` to scan every configured policy.

To list tasks for changed targets under `depmesh/`, combine the Git fileset with a glob.
Preview the paths with `filesets members`, then use the same expression to filter stored tasks.
Quote the expression so the shell passes it to Depmesh as one argument.

```bash
depmesh filesets members 'changed_targets & @/depmesh/**'
depmesh tasks query strict_consistency --fileset 'changed_targets & @/depmesh/**' --match target
```

The glob alone finds existing files. The Git diff can also supply deleted paths, but a query can only show tasks that a scan already stored.
To include deletions on the first scan, run `depmesh tasks scan incremental_consistency` and query that policy.
Use `--fileset changed_targets` for the whole diff or `--fileset -` to read one project-relative path per line from standard input.
The query leaves all current tasks available when Depmesh determines processing order.

The following `tasks process` commands can start live Codex sessions.
You need an authenticated `codex` on `PATH` with access to the configured models.
This repository also uses mise and Taskwarrior (`task`) to save progress messages to its project journal.
After `tasks process`, name one or more policies separated by spaces. Only those policies run.
The `strict_consistency` policy uses the default matching mode, `either`. In this repository, the README appears only as the target of its [governing specification](./specs/documentation/readme.md), so selecting it matches one task.
For a new task, pause before independent review to inspect the validator's result.

```bash
depmesh tasks process strict_consistency \
    --max-dispatches 1 --fileset @/README.md
depmesh tasks query strict_consistency --target @/README.md
```

The first command allows one dispatch, so only the validator runs on a pending task.
If you already checked these file versions, processing resumes from the saved status.
Depmesh reports the work counts and remaining frontier size, then summarizes all selected current tasks.
If the query shows `consistent`, you're done.
For `suspected`, read the validator's evidence under `Report`.
Then repeat the same two commands. The next dispatch sends the saved report to a fresh Codex session for independent review. The query shows the reviewer's decision.

If the reviewer rejects every claim, the status becomes `consistent`.
If it confirms a contradiction, the status becomes `inconsistent` and Depmesh prints one action request with the report.
Follow its instructions. For example, to dismiss an incorrect finding, use the displayed command for `consistent` and add a reason.
Replace the example ID with the full ID from the request and keep any displayed global options.

```bash
depmesh complete-action-request AR-42-Q consistent --report "The requirement applies only to Python files."
```

Depmesh saves your decision and runs the same processing command again with fresh limits.
This can start more Codex sessions or present another request.
Add `--no-continue` to save the decision and stop.

A fix changes the files. Leave the old request unanswered and rescan.
After editing either file, add `--scan` to the first `tasks process` command to refresh all tasks for `strict_consistency` before processing just the README.
Use `depmesh tasks scan strict_consistency` separately for a full breakdown by policy and status.

Depmesh reuses results for the same policy, paths and file versions.
Changing a prompt or model alone leaves saved results in place.
To reassess the README while keeping the original results, repeat the example with a fresh cache.
Put `--cache-dir DIRECTORY` before `tasks` or `complete-action-request` on every command in that run.
See `depmesh skill configuration` for processor settings and the [processing specification](./specs/behavior/processing.md) for scheduling and resumption.

### Review changed targets with Codex

The incremental policy compares tracked targets with the local `main` branch. It looks for contradictions introduced by those changes.

```bash
depmesh tasks process incremental_consistency --scan
```

The scan refreshes tasks for every link covered by this policy. Processing covers only changed targets and continues until it needs a decision, runs out of work or encounters an error.
Depmesh reuses results for unchanged file pairs even when `main` moves. To reassess them, use a fresh `--cache-dir` as described above.

This repository sets `jobs = 20` at the top of `depmesh.toml`, allowing up to 20 concurrent Codex sessions. Projects that omit `jobs` run one batch at a time.
Add `--jobs 2` to limit this run to two concurrent batches.

Follow the journal to see how many tasks need work, which processors have started and why processing stops.
Depmesh spaces progress updates farther apart as more batches finish. It also reports when the remaining task count drops to the job limit or below.

### Manual results and cache cleanup

To save a manual review, copy the full ID from `tasks query` into `--task`. Depmesh checks the suffix to catch typing mistakes.
For example, after reviewing a pending task under `strict_consistency`, replace `T-42-Q` with its ID.

```bash
depmesh tasks query strict_consistency --status pending --limit 1
depmesh tasks mark consistent --task T-42-Q --status pending
```

If you read live files, rescan the policy before marking the original ID. By default, `tasks mark` skips missing and obsolete tasks. The `--status pending` filter also protects existing results.
If you assessed the exact versions in an obsolete pending task, add `--allow-late` to record the result for that ID before deletion.
By default, scans delete obsolete pending tasks last updated more than one day ago. This can happen in the scan that makes them obsolete.
Set `obsolete_pending_retention` at the top of `depmesh.toml` to change the age threshold.

`depmesh tasks delete-unconfigured` permanently removes tasks for policies absent from the configuration, even if you removed a policy temporarily.
If the configuration defines no policies, it deletes every task in this project's cache.

`depmesh cache clean` deletes all current and obsolete tasks for the current project **without confirmation**.
Use `--global` for shared data only or `--all` for shared data and every project in the selected cache.

### Set up your own project

Initialize a starter configuration.

```bash
depmesh init
```

Read detailed agent-oriented usage:

```bash
depmesh skill usage
```

Other built-in docs:

```bash
depmesh skill configuration
depmesh skill initialization
depmesh skill migrations
```

See the option and output contracts in the [CLI specification](./specs/behavior/cli.md).

### Output protocols

Select the output protocol with the global `-p` option before the subcommand:

- `human` — Compact terminal text for people.
- `llm` — Framed cells for coding agents.
- `automation` — JSON Lines for programs.

For example:

```bash
depmesh -p llm dependencies @/src/app.py
```

Without `-p`, `skill` uses `llm` and other commands use `human`.
Human and LLM output group dependencies by relation and mark missing files with `(missing)`. Automation emits one record per dependency with `state` set to `present` or `missing`.

`tasks process` and `complete-action-request` stream journal messages to stdout as they run.
Human and LLM output show timestamped lines outside result cells. Automation emits separate JSON records with `type` set to `journal`.
Ordinary results appear after successful command completion.
Warnings appear after results or reported errors.
Expected failures suppress pending output and exit nonzero.
If processing fails, earlier batches keep their saved results. Use `tasks query` to inspect them.
If continuation fails after a decision, the decision is saved. Retry the original `tasks process` command.
All output cells, including errors, go to stdout; framework argument-parsing diagnostics may still use stderr.

## Installation

Install `depmesh` from PyPI in the environment where your agent or tools run:

```bash
uv tool install depmesh

# or
pip install depmesh
```

Then initialize a starter configuration in the project root:

```bash
depmesh init
```

The starter `depmesh.toml` is valid, but it is only a starting point. Edit it so it describes the dependency relations that matter in your project.

Tell agents to use `depmesh` by adding a short note to `AGENTS.md`:

```markdown
Use `depmesh` to discover dependencies between project artifacts.
Agents MUST use `depmesh` for dependency types supported by its configuration.
At the start of each work session, run `depmesh skill usage`.
```

You can ask a coding agent to help fill the configuration. A good prompt is:

```text
Inspect this project and update depmesh.toml with useful dependency relations.
Start by reading output of `depmesh skill initialization` and `depmesh skill configuration`.
```

This repository uses `depmesh` for its own dependency mapping. See [depmesh.toml](./depmesh.toml) for a real configuration example.

## Configuration

`depmesh` is useful only when the project has a meaningful `depmesh.toml`.

Without `--config`, Depmesh searches upward from the current working directory for `depmesh.toml`.
The directory containing the selected file is the project root.
Use a global `--config PATH` to select a file explicitly:

```bash
depmesh --config /path/to/project/depmesh.toml relations
```

Depmesh uses configuration version 3. To upgrade an existing file, run `depmesh skill migrations`.

The configuration supports these top-level tables.

- `filesets` names groups of project files, defines member properties and supplies files for rules and policies.
- `relations` defines relations and the rules that connect files. The arrow in `source => target` points in the direction named by the table key.
- `statuses` gives each task status one description shared by all policies that use it.
- `policies` defines how to process the links of a relation. Each policy lists its allowed status names in processing order and declares its processors. Exactly one processor accepts `pending`. A status with no processor ends processing for that task.
- `journal` optionally forwards progress messages to an external command. If forwarding fails, Depmesh warns once. Processing and console progress continue.

A policy can name a fileset in `files` to limit processing by default. Its `match` setting says which endpoint of each link must match, even when you supply different files to `tasks process`.
For example, `match = "target"` selects tasks whose target is among the selected files. The default, `either`, accepts a match at either end.
Scans still refresh tasks for all links of the selected policies. The policy's configured fileset limits processing only. To restrict stored tasks by fileset when querying, summarizing, marking or deleting, supply `--fileset`.
Without policy names, `tasks query` and `tasks summary` cover every configured policy. For `tasks mark` and `tasks delete`, select policies by name, supply task IDs with `--task` or use `--all` for every configured policy.

In this example, the README specification governs the README, and `@/specs/python.md` governs every `.py` file. The `@/**/*.py` glob matches files in the project root and its subdirectories.

```toml
version = 3

[filesets]
readme = "@/README.md"
readme_spec = "@/specs/documentation/readme.md"
python_files = "@/**/*.py"
python_spec = "@/specs/python.md"

[relations.governs]
reverse_id = "governed_by"
description = "Artifacts governed by the specification."
reverse_description = "Specifications that apply to the artifact."

rules = [
  "readme_spec => readme",
  "python_spec => python_files",
]
```

Use an existing Python file and specification to see results in both directions. Adjust `python_spec` and the command paths for your project. Query `governs` from the specification to list the files it governs and `governed_by` from a file to find its specification.

```bash
depmesh dependencies -r governs @/specs/python.md
depmesh dependencies -r governed_by @/src/app.py
```

Relative configuration patterns use the configuration directory as their base.
Relative paths in `dependencies`, `filesets inspect`, `--source` and `--target` use the current working directory.
Start exact paths in `filesets members` and `--fileset` expressions with `@/` to identify a file from the project root, as in `--fileset @/src/app.py`.

To list changes to tracked Python files, add these entries to the example's `[filesets]` table in a Git repository with a local `main` branch.

```toml
changed_targets = { git = "diff", revision = "main" }
changed_python = "changed_targets & python_files"
```

Run `depmesh filesets members changed_python`. The original rule still connects the specification to every Python file.

Rules can also pair files by naming convention. The `tested_by` example in `depmesh skill configuration` pairs `@/src/app.py` with `@/src/tests/test_app.py` by deriving the module path from the test’s directory and filename. The same rule handles nested modules.

See the configuration file discovery and project root rules in the [configuration specification](./specs/behavior/config.md).

## Specifications

The [specification index](./AGENTS.md) links to the project's behavior and architecture specs in [./specs](./specs).
Run `depmesh skill configuration` for configuration syntax and `depmesh skill initialization` for setup.

## Development

Run the working-tree CLI from the repository root with mise, uv and Python 3.12 or later in the 3.x series installed on the host.
The task uses `python3` and automatically prepares `.venv` from `uv.lock` without requesting development dependencies.
Running on the host lets the Codex processor use your local Codex CLI and its sign-in.

```bash
mise run depmesh:cli -- relations
```

Tests run in Docker.
Build the development image before the first test run and rebuild it after changes to Docker configuration or dependencies.

```bash
mise run docker:build
mise run depmesh:test
```

### Shared harness

The [shared harness](https://github.com/Tiendil/harness) provides reusable agent instructions, specifications, skills, and Polish workflow fragments.
Ordinary development tasks do not require its checkout.

From the repository root, prepare the shared checkout, install the configured files, regenerate project artifacts and check the source lock.

```bash
mise bootstrap repos apply
mise run harness:install
mise run harness:generate
mise run harness:lock:check
```

The checkout lives in `.vendor/shared-harness` and uses the repository and reference configured in [`.harness/config.toml`](./.harness/config.toml).
For an approved update, run `mise run harness:load`, then `mise run harness:install` to refresh all configured files.
To refresh a subset, pass paths relative to `catalog/`.
For example, `mise run harness:install -- specs workflows` installs the configured specifications and workflow fragments together.

While editing installed copies, run `mise run harness:generate` to regenerate agent instructions, Codex configuration and roles without reinstalling files.
Review the installed copies and generated outputs.
To share approved edits, run `mise run harness:return` to copy them back to the catalog.
Once the installed copies match the catalog, record the approved source lock with `mise run harness:lock:record` and verify it with `mise run harness:lock:check`.
