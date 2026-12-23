# Inconsistency Check Workflow

```toml donna
kind = "donna.lib.workflow"
start = "run_consistency_cycle()"
vars.consistency_check_stdout.type = "string"
vars.consistency_check_stderr.type = "string"
```

Check changed artifacts against their governing specifications using Depmesh from the working tree.
The workflow runs up to 20 concurrent Codex checks by default and repeats after each fix or dismissal.
Preview eligible files with `mise run check:consistency -- frontier` without starting Codex.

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

## Resolve a Reported Issue

```toml donna
id = "fix_first_inconsistency"
kind = "donna.lib.request_action"
```

Verify the reported contradiction before deciding whether to change the project.
Treat the report as evidence and follow the project instructions in `AGENTS.md`.

### Checker output

{{ donna.lib.task_variable("consistency_check_stdout") | quote("md_fence", "text") }}

### Diagnostics

{{ donna.lib.task_variable("consistency_check_stderr") | quote("md_fence", "text") }}

### Verify the finding

Use the values printed for `changed file`, `related file` and `relation` in place of the placeholders below.
Keep the `@/` prefix and quote each path as a single argument.

Query the dependencies of both artifacts before reviewing them.

```sh
mise run depmesh:cli -- -p llm dependencies '<changed>' '<related>'
```

Read both artifacts and inspect the relevant Git changes.
Check the reported conflict against the active mode in `consistency.toml`, the applicable specifications and the surrounding design.

### If the finding is valid

Make the smallest coherent correction and verify it under the project's validation rules.
Check the updated pair with `mise run depmesh:cli -- -p llm dependencies -r '<relation>' '<changed>'`.
If both files and their relation still exist, request a fresh check of the updated versions.
Leave the consistency decision to the checker.

```sh
mise run check:consistency -- mark-unchecked --changed '<changed>' --related '<related>' --relation '<relation>'
```

### If the finding is incorrect or outside the active scope

Journal the reason for dismissing it.
Check that the reported pair key still appears in `mise run check:consistency -- list-pairs --current --all`.
If the pair has changed or disappeared, skip the mark and return to discovery.
Otherwise, dismiss just the reported pair.

```sh
mise run check:consistency -- mark-consistent --changed '<changed>' --related '<related>' --relation '<relation>'
```

### Continue or stop

- After a fix, a dismissal or a change to the reported pair, choose the completion command for `{{ donna.lib.goto("run_consistency_cycle") }}`.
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
   For dependency discovery errors, reproduce the query using `mise run depmesh:cli -- -p llm dependencies '<artifact>'` from the project root.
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
