
### Migration

- Run `depmesh skill migration-2-to-3` to upgrade a version 2 configuration. Rename relation IDs and property names that start with a digit. Rename filesets that violate the new naming rules and update all references. Set `version = 3` even if no names changed.
- For older files, run `depmesh skill migrations` and follow each step in order.

### Changes

- Allowed uppercase ASCII letters in relation IDs and property names and required each name to start with an ASCII letter or underscore.
- Required fileset names to start with an ASCII letter or underscore and limited later characters to ASCII letters, digits, underscores, dots and hyphens.
- Added optional named checks for either direction of a relation, with validation during configuration loading.
- Required each check to describe its statuses and assign one processor to `pending`. Processing ended for a record when no processor accepted its declared status.
- Added named `constant`, `command`, `codex_cli` and `action_request` processors. Allowed transition cycles, including retries.
- Added `checks process` to advance current records within work limits and resume from saved batches. Added `--scan` to refresh all pairs before processing selected records.
- Reported work counts, frontier size and a summary of all selected current records. Paused on the first action request after saving active batches.
- Added `complete-action-request ID STATUS` to save an allowed decision with an optional report and continue processing with the original options and fresh limits. Added `--no-continue` to stop after saving the decision.
- Assigned a separate ID to each action request. Repeating the same request reused its ID. Changing the processing options or the decision offered for that record replaced the outstanding request.
- Added `command` processors with per-record JSON Lines decisions. Depmesh checked file versions on receipt, saved matching decisions and reported stale record IDs for rescanning.
- Added `checks process --jobs N` to run up to N batches concurrently. Depmesh started newly eligible work as batches finished and saved valid results from active batches after a stop or failure.
- Added `codex_cli` execution with a fresh ephemeral session and a required JSON Schema per batch. Supported optional model and reasoning effort settings. Independent reviews resumed from saved reports.
- Allowed per-batch timeouts of up to 24 days for `command` and `codex_cli` processors. Omitting `timeout` allowed unlimited execution time.
- Added `checks process --launch-window DURATION` to limit when new batches could start while allowing active batches to finish.
- Moved the repository's incremental and strict consistency checks to `checks process` and saved suspected inconsistencies for independent review across runs.
- Replaced `consistency.toml` with Donna inputs to choose the incremental or strict check and set concurrency. The workflow presented each confirmed finding with its report and completion commands.
- Removed the repository coordinator's preview and dismissal commands. The consistency processors assessed missing and non-text artifacts.
- Moved changed-target selection into `depmesh.toml`. Incremental checks used a fixed `incremental` context and compared the working tree directly with local `main` for selection, validation and review.
- Allowed consistency cycles to start newly eligible pairs within the same launch window.
- Moved the consistency cycle and its exit codes into Donna and removed the standalone script.
- Added optional `prerequisites` to check definitions and validated references to other checks during configuration loading.
- Added filesets backed by commands, Git diffs and untracked files. These filesets supported the same set operations, properties and relation rules as other filesets.
- Added `filesets members NAME` to list a fileset's paths, file states and resolved properties.
- Added optional `files` and `policy` settings to each check. Processing used all files by default and matched either endpoint when a file selection had no explicit policy.
- Allowed direct file selections by path, directory, fileset or standard input on record commands. Optional `--match` overrode the policy for all selected checks.
- Ran command and Git sources on first use and reused each named fileset's paths or failure for the rest of the invocation.
- Added filtering of check definitions by name, either ID of a relation, or both, while preserving each check's declared direction.
- Added file selection for participating checks and preserved each check's pair selection policy when sharing a fileset.
- Added matching of canonical relation pairs against each check's resolved file selection.
- Added discovery of canonical relation pairs from supplied paths, returning each pair once even when both endpoints were supplied or several rules matched.
- Added discovery of all paths selected by a relation's rules, including paths without a matching counterpart.
- Scanned all pairs of participating checks even when the file selection for processing was empty. Selected paths helped discover missing files that globs alone could miss.
- Added pair discovery across checks, keeping separate results for each check even when several checks assess the same relation.
- Added SHA-256 digests for regular files and kept missing paths distinct from empty files. Digest requests rejected symbolic links below the project root and skipped other nonregular entries.
- Defined check record identity by the check name, canonical source and target paths, and their file digests. Kept the integer record ID separate.
- Upgraded `llm-tool-cli` to 0.3.14 and reused its parsed glob patterns, identifier validation and URL-safe Base64 encoding for file digests in JSON.
- Changed the diagnostic for a missing file or directory passed to `--config` from `config_unreadable` to `config_not_found` during project discovery.
- Added `checks scan` to queue new assessments, reuse records for matching file versions and invalidate stale records across configured checks. Scans reported counts by check and status, files examined and records created and removed.
- Accepted late results by ID with `checks mark` until deletion. After reusing matching versions, scans deleted obsolete pending records whose last update was older than `obsolete_pending_retention` (one day by default).
- Added `checks mark --if-current` to update only the specified IDs that still match a query of current records.
- Preserved record age when pending work left or reentered the queue. Ordered obsolete pending records by last update, oldest first.
- Required `--context TEXT` on every `checks` command and isolated queues and results by context within each project's cache.
- Added `context list` to show stored record counts by context and `context delete TEXT` to remove one context with all its records.
- Added `cache clean` for the current project, `--global` for shared data only and `--all` for the entire selected cache.
- Added `checks query` to list current records across scans. Grouped human and LLM results into one table with shared descriptions and indented reports. Kept each automation record on its own JSON line.
- Added `--fields` and `--order-by` to `checks query` so callers can sort records before limiting the results and show only the fields they need.
- Changed `checks query` to read only the reports needed for sorting or output.
