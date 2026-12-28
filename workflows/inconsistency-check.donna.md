# Inconsistency Check Workflow

```toml donna
kind = "donna.lib.workflow"
start = "run_consistency_cycle()"
vars.consistency_check_stdout.type = "string"
vars.consistency_check_stderr.type = "string"
```

Check artifacts against their governing specifications using Depmesh from the working tree.
Donna reads `mode` from `consistency.toml` each cycle. Use `mode = "incremental"` to check changes since the Git comparison base.
Set `mode = "strict"` to check every applicable pair independently of Git.
The workflow runs up to 20 concurrent Codex checks by default and repeats after each fix or dismissal.
Preview ready targets without starting Codex using `mise run check:consistency -- frontier`.
Use `mise run check:consistency -- --mode strict frontier` for a one-time strict preview. It leaves Donna’s mode unchanged.

## Run Consistency Cycle

```toml donna
id = "run_consistency_cycle"
kind = "donna.lib.run_script"
fsm_mode = "start"
capture.consistency_check_stdout = "stdout"
capture.consistency_check_stderr = "stderr"
on_success = "finish_success()"
on_failure = "handle_checker_failure()"
on_exit.10 = "fix_first_inconsistency()"
on_exit.20 = "run_consistency_cycle()"
timeout = 7800
```

```bash donna script
#!/usr/bin/env bash

mise run check:consistency -- run-cycle
```

Each cycle uses the mode in `consistency.toml` and scans the entire check.
Both modes share a cache. The checker selects the `strict` context for full checks and `incremental:<merge-base>` for changes since a particular Git comparison base.

- In `incremental` mode, the coordinator limits both the frontier query and processing to targets changed since the merge base of `HEAD` and the first available ref in `comparison_base_refs` (`main`, then `origin/main` by default).
  Git supplies added, copied, modified and renamed targets. Untracked files and deleted targets are outside this selection.
  The validator and reviewer each resolve the base when they run, so a change of branch or ref can affect the comparison. They inspect the working tree, including staged and unstaged changes. Only contradictions introduced by changes to the target count.
- In `strict` mode, the coordinator includes every pair independently of Git. Pre-existing contradictions count.

Preview strict mode with `mise run check:consistency -- --mode strict frontier`. The override applies only to that command.
A preview refreshes the cache and lists target paths, including those with ready records for missing files. It starts no agents and records no results.
Depmesh selects the frontier of pending, suspected and inconsistent records in scope. Other records for a listed file may still depend on earlier work.
When either file was missing at scan time, the coordinator marks the pending or suspected record `skipped` with a reason and runs no agents for that pair.
The next frontier excludes skipped records, so dependent pairs can become ready.
The next scan can reuse a skip for unchanged inputs or queue a new assessment when a file appears.

After the coordinator records skips, Donna starts a fresh cycle.
When the frontier has work and no confirmed findings or missing inputs, the coordinator calls `checks process --frontier --stop-on inconsistent` with the configured concurrency and launch window.
Depmesh runs the `codex_cli` processors from `depmesh.toml` and reuses results for matching file versions.
The validator saves a candidate as `suspected` with its report. The reviewer either confirms it as `inconsistent` or rejects it as `consistent`.
Depmesh checks both file versions before saving each decision. A failed or deferred review leaves the candidate available for the next cycle.
When the window closes, active batches finish. A review that has yet to start waits for another cycle.
Before presenting a newly confirmed finding, the coordinator rescans and checks that the original ID is still inconsistent and on the frontier.
In incremental mode, it checks the comparison base again and refreshes the changed targets. If the base changed, the coordinator requests another cycle in the new context.

After a processing failure, the coordinator requests another cycle only if all errors are recoverable.
These include stale records and, when an input has disappeared, assessment failures and nonzero processor exits.
An unrelated failure takes priority. For example, a timeout and a stale record in the same run go to the failure action.
Other saved results remain available.

To see which file was missing or read the recorded reason after a cycle, copy the cache directory, context, check name and target path from the preview.

```sh
mise run depmesh:cli -- -p llm --cache-dir '<cache>' checks query --context '<context>' --check '<check>' --target '<target>'
```

## Resolve a Reported Issue

```toml donna
id = "fix_first_inconsistency"
kind = "donna.lib.request_action"
```

Review every claim in the report before deciding whether to change the project.
Follow `AGENTS.md` and treat the report as evidence. Use the record details and dismissal command from the checker header above the report.

### Checker output

{{ donna.lib.task_variable("consistency_check_stdout") | quote("md_fence", "text") }}

### Diagnostics

{{ donna.lib.task_variable("consistency_check_stderr") | quote("md_fence", "text") }}

### Verify the finding

If the report is blank or shown as `(no report)`, inspect the original record before taking action.
Use the values printed by the checker.

```sh
mise run depmesh:cli -- -p llm --cache-dir '<cache>' checks query --context '<context>' --check '<check>' --record '<id>'
```

Requeue this ID for validation only if the query still shows a current `inconsistent` record with a missing or blank report.
Do not dismiss a finding because its evidence is missing.

```sh
mise run depmesh:cli -- -p llm --cache-dir '<cache>' checks mark pending --context '<context>' --check '<check>' --record '<id>' --if-current --status inconsistent
```

After requeueing or if the record changed, return to the cycle for a fresh scan.

The source is the governing specification. The target is the artifact under review.
Query both paths before reviewing the files. Keep the `@/` prefix and quote each path as a single argument.

```sh
mise run depmesh:cli -- -p llm dependencies '<source>' '<target>'
```

Read both artifacts in full. Verify which cited requirements apply to the target.
Use the mode reported by the checker.

- In `incremental` mode, use difft to verify that a changed hunk in the target introduced the contradiction relative to the reported comparison base.
  If Git shows the whole file as added, check the project-wide name-status diff with `--find-renames`. For a rename, include both paths in the Git diff and verify what the move or edits introduced.
- In `strict` mode, assess the current files in full. A pre-existing contradiction can also be valid.

If the files or the applicable relation have changed since the report, return to the cycle for a fresh scan.

### If any claim is valid

Address the valid claims and verify the corrections under the project's validation rules.
Leave the reported record unchanged. The next cycle rescans the files and lets Depmesh queue new versions or reuse a result for the same versions.

### If every claim is incorrect or outside the active scope

Dismissal marks the entire record consistent and replaces its report. Journal the reason for dismissal.
Copy the entire `dismiss` command from the checker header. Keep the reported `--context` value so the checker can detect a change of comparison base.
Append `--reason '<explanation>'` to record the reason with the result.
The command rescans, checks that the same report is still eligible and marks the original ID with `--if-current --status inconsistent`. If it skips a stale finding, return to the cycle without marking a replacement.

### Continue or stop

- After fixing, dismissing or requeueing a finding, or if the reported pair changed, choose the completion command for `{{ donna.lib.goto("run_consistency_cycle") }}`. Each cycle refreshes the selected check before starting any agents.
- If you cannot resolve the finding or complete the required checks, record the blocker and choose the completion command for `{{ donna.lib.goto("finish_blocked") }}`.

## Handle Checker Failure

```toml donna
id = "handle_checker_failure"
kind = "donna.lib.request_action"
```

The checker could not complete its work.
Leave the assessment unchanged while diagnosing the failure.

### Checker output

{{ donna.lib.task_variable("consistency_check_stdout") | quote("md_fence", "text") }}

### Diagnostics

{{ donna.lib.task_variable("consistency_check_stderr") | quote("md_fence", "text") }}

1. Identify the failing command and its direct cause.
   For scan or query errors, use the reported cache directory, context and check name. Reproduce the scan with `mise run depmesh:cli -- -p llm --cache-dir '<cache>' checks scan --context '<context>' --check '<check>'`. Replace `scan` with `query` to inspect stored records.
   If processing or a result update failed, check the current status before retrying the cycle. Keep any saved `suspected` report so review can resume.
   If the reviewer reports that the candidate is missing, inspect the current record with `checks query` and the reported ID.
   Only if the record is still `suspected` and has no candidate report, requeue that ID for validation with `mise run depmesh:cli -- -p llm --cache-dir '<cache>' checks mark pending --context '<context>' --check '<check>' --if-current --status suspected --record '<id>'`.
2. Fix the evidenced problem within the project's permissions.
   Preserve unrelated files and cached results.
3. If the repair succeeds, choose the completion command for `{{ donna.lib.goto("run_consistency_cycle") }}`.
4. If the failure remains unresolved, record the blocker and choose the completion command for `{{ donna.lib.goto("finish_blocked") }}`.

## Finish Success

```toml donna
id = "finish_success"
kind = "donna.lib.finish"
```

The checker found no unresolved issues in the selected scope.

{{ donna.lib.task_variable("consistency_check_stdout") | quote("md_fence", "text") }}

Report changes, dismissed findings, verification and any remaining risks.

## Finish Blocked

```toml donna
id = "finish_blocked"
kind = "donna.lib.finish"
```

Report what blocked the consistency check, any changes and verification already completed, and what remains unresolved.
