# Inconsistency Check Workflow

```toml donna
kind = "donna.lib.workflow"
vars.mode.type = "string"
vars.mode.default = "incremental"
vars.mode.description = "Check changes since the Git merge base (incremental) or every pair (strict)."
vars.jobs.type = "integer"
vars.jobs.default = 20
vars.jobs.description = "Maximum concurrent Codex sessions. Use a positive integer."
vars.output.type = "string"
vars.diagnostics.type = "string"
contract.inputs = ["mode", "jobs"]
```

Check artifacts against their specifications and repeat after each fix or dismissal.
The default incremental mode checks changes to tracked targets since the Git merge base, including staged and unstaged edits.
Pass `--var mode=strict` to check every pair independently of Git.
Use `--var jobs=2` to limit concurrency for the run. The default is 20 Codex sessions at once.
Preview ready targets without starting Codex using `mise run check:consistency -- frontier` or `mise run check:consistency -- --mode strict frontier`.

## Run Consistency Cycle

```toml donna
id = "cycle"
kind = "donna.lib.run_script"
arguments = ["$mode", "$jobs"]
capture.output = "stdout"
capture.diagnostics = "stderr"
on_success = "done()"
on_exit.10 = "resolve()"
on_exit.20 = "cycle()"
on_failure = "failure()"
timeout = 7800
```

```bash donna script
#!/usr/bin/env bash
exec mise run check:consistency -- --mode="$1" run-cycle --jobs="$2"
```

## Resolve a Finding

```toml donna
id = "resolve"
kind = "donna.lib.request_action"
```

{{ donna.lib.task_variable("output") | quote("md_fence", "text") }}
{{ donna.lib.task_variable("diagnostics") | quote("md_fence", "text") }}

Follow AGENTS.md. Treat the report as evidence and use the commands from the checker header.
If the report is missing or blank, inspect the record. Use the requeue command only if it is still current, inconsistent and missing evidence. Then return to the cycle.
Query dependencies for the source and target and read both files in full.
If the files, relation or comparison base changed, return to the cycle before acting on the report.
Verify every claim against the source specification.
In incremental mode, use difft to verify that changes to the target since the reported base introduced the contradiction. Include both paths for renames.
In strict mode, pre-existing contradictions count.

- If any claim is valid, fix and verify the issue. Leave the record for the next scan.
- If all claims are invalid or outside scope, journal the reason and append `--reason '<explanation>'` to the printed dismissal command. It replaces the entire report if the finding still applies.

After resolution or a stale finding, choose {{ donna.lib.goto("cycle") }}.
If blocked, choose {{ donna.lib.goto("blocked") }}.

## Handle Checker Failure

```toml donna
id = "failure"
kind = "donna.lib.request_action"
```

{{ donna.lib.task_variable("output") | quote("md_fence", "text") }}
{{ donna.lib.task_variable("diagnostics") | quote("md_fence", "text") }}

Diagnose the failure under AGENTS.md. Invalid workflow inputs block this run. Report how to correct them.
When the error identifies a record, inspect its saved result before retrying.
Use `mise run depmesh:cli -- -p llm --cache-dir '<cache>' checks query --context '<context>' --check '<check>' --record '<id>'` with the reported values.
Preserve saved reports so review can resume.
Only for a current `suspected` record with a missing or blank report, replace `query` with `mark pending --if-current --status suspected` to repeat validation.
After a repair, choose {{ donna.lib.goto("cycle") }}. If unresolved, choose {{ donna.lib.goto("blocked") }}.

## Finish

```toml donna
id = "done"
kind = "donna.lib.finish"
```

{{ donna.lib.task_variable("output") | quote("md_fence", "text") }}

No unresolved records remain in scope. Report changes, dismissals, verification and remaining risks.

## Blocked

```toml donna
id = "blocked"
kind = "donna.lib.finish"
```

Report the blocker, completed work and what remains unresolved.
