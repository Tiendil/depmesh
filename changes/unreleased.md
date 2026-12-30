
### Migration

- Run `depmesh skill migration-2-to-3` to upgrade a version 2 configuration. Rename relation IDs and property names that start with a digit. Rename filesets that violate the new naming rules and update all references. Set `version = 3` even if no names changed.
- For older files, run `depmesh skill migrations` and follow each step in order.

### Changes

- Allowed uppercase ASCII letters in relation IDs and property names and required each name to start with an ASCII letter or underscore.
- Required fileset names to start with an ASCII letter or underscore and limited later characters to ASCII letters, digits, underscores, dots and hyphens.
- Added optional named policies for processing links in either direction of a relation. Validated policies during configuration loading.
- Added a top-level `[statuses]` table so policies shared status descriptions in Codex prompts. Each policy listed its allowed statuses in processing order.
- Required one processor per policy to accept `pending`. Processing ended for a task when no processor accepted its allowed status.
- Added named `constant`, `command`, `codex_cli` and `action_request` processors. Allowed transition cycles, including retries.
- Added `tasks process POLICY...` to advance tasks for one or more explicitly named policies and resume from saved batches. Processing had no work limit by default. Added `--scan` to refresh all links of the named policies before processing.
- Added `tasks process POLICY... --max-dispatches N` to limit total dispatches across all batches. Each task counted once per batch, including repeated transitions of the same task.
- Reported work counts, frontier size and a summary of all selected current tasks. Paused on the first action request after saving active batches.
- Added `complete-action-request ID STATUS` to save an allowed decision with an optional report and continue processing with the original options and fresh limits. Added `--no-continue` to stop after saving the decision.
- Rejected repeated `--report` options on `tasks mark` and `complete-action-request` before reading standard input.
- Assigned a separate ID to each action request. Repeating the same request reused its ID. Changing the processing options or the decision offered for that task replaced the outstanding request.
- Added `command` processors with per-task JSON Lines decisions. Depmesh checked file versions on receipt, saved matching decisions and reported stale task IDs for rescanning.
- Added the top-level `jobs` setting to limit concurrent batches across selected policies. It defaulted to one. `tasks process POLICY... --jobs N` overrode it for a run.
- Started newly eligible work as batches finished and saved valid results from active batches after a stop or failure.
- Added `codex_cli` execution with a fresh ephemeral session and a required JSON Schema per batch. Supported optional model and reasoning effort settings. Independent reviews resumed from saved reports.
- Allowed per-batch timeouts of up to 24 days for `command` and `codex_cli` processors. Omitting `timeout` allowed unlimited execution time.
- Added `tasks process POLICY... --soft-stop-after DURATION` to stop starting new batches after the specified duration. The timer included the optional scan. Active batches finished and Depmesh saved their valid results.
- Replaced the repository's Donna inconsistency workflow with direct `tasks process` commands for the incremental and strict consistency policies. Set `jobs = 20` in the repository's `depmesh.toml`.
- Checked missing and non-text artifacts and compared tracked targets directly with local `main` with the incremental policy. Saved suspected inconsistencies for independent review across runs and presented confirmed findings as action requests.
- Added optional `prerequisites` to policy definitions and validated references to other policies during configuration loading.
- Added filesets backed by commands, Git diffs and untracked files. These filesets supported the same set operations, properties and relation rules as other filesets.
- Added `filesets members NAME` to list a fileset's paths, file states and resolved properties.
- Added optional `files` and `match` settings to each policy. Processing used all files by default and matched either endpoint when a file selection had no explicit `match` setting.
- Added `--fileset EXPR` to select tasks by exact path, glob, named fileset or other fileset expression. Added `--fileset -` to read paths from standard input. Processing kept each policy's matching mode. Queries, summaries, manual updates and deletions accepted `--match` with `--fileset`.
- Ran command and Git sources on first use and reused each named fileset's paths or failure for the rest of the invocation.
- Accepted space-separated policy names on task commands. Standalone scans required names or `--all`. Queries and summaries included every configured policy when callers omitted names.
- Required policy names, checked task IDs or `--all` to mark or delete tasks of configured policies. Allowed filters such as `--fileset` to narrow the selection across all policies.
- Added `--obsolete` to `tasks query` and `tasks delete` to select only obsolete tasks.
- Added file selection for participating policies and preserved each policy's `match` setting when sharing a fileset.
- Matched links against each policy's file selection.
- Discovered links from supplied paths, returning each link once even when both endpoints were supplied or several rules matched.
- Added discovery of all paths selected by a relation's rules, including paths without a matching counterpart.
- Scanned all links of participating policies even when the file selection for processing was empty. Selected paths helped discover missing files that globs alone could miss.
- Kept separate results for each policy even when several policies applied to the same link.
- Added SHA-256 digests for regular files and kept missing paths distinct from empty files. Digest requests rejected symbolic links below the project root and skipped other nonregular entries.
- Identified each task by the policy name, canonical source and target paths, and their file digests. Kept the integer database ID separate.
- Used checked task IDs such as `T-42-Q` in CLI arguments and output, action request templates and exchanges with `command` and `codex_cli` processors. Kept numeric ordering. Added `--task` to filter by ID.
- Upgraded `llm-tool-cli` to 0.3.14 and reused its parsed glob patterns, identifier validation and URL-safe Base64 encoding for file digests in JSON.
- Changed the diagnostic for a missing file or directory passed to `--config` from `config_unreadable` to `config_not_found` during project discovery.
- Added `tasks scan` to queue new tasks, reuse tasks for matching file versions and invalidate stale tasks across configured policies. Scans reported counts by policy and status, files examined and tasks created and removed.
- Limited `tasks mark` to current tasks by default. Added `--allow-late` to accept results for obsolete pending tasks by ID until deletion.
- After reusing matching versions, scans deleted obsolete pending tasks whose last update was older than `obsolete_pending_retention` (one day by default).
- Preserved task age when pending work left or reentered the queue. Ordered obsolete pending tasks by last update, oldest first.
- Added `cache clean` for the current project, `--global` for shared data only and `--all` for the entire selected cache.
- Added `tasks query` to list current tasks across scans. Grouped human and LLM results into one table with shared descriptions and indented reports. Kept each automation record on its own JSON line.
- Added `--fields` and `--order-by` to `tasks query` so callers can sort tasks before limiting the results and show only the fields they need.
- Changed `tasks query` to read only the reports needed for sorting or output.
- Added help descriptions for `init`, `dependencies` and `relations`. Displayed `ARTIFACT...` for commands that accepted multiple artifacts.
