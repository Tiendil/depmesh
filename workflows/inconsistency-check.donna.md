# Inconsistency Check Workflow

```toml donna
kind = "donna.lib.workflow"
vars.mode.type = "string"
vars.mode.default = "incremental"
vars.mode.description = "Compare tracked targets with local main (incremental) or check every pair (strict)."
vars.jobs.type = "integer"
vars.jobs.default = 20
vars.jobs.description = "Maximum concurrent Codex sessions. Use a positive integer."
vars.output.type = "string"
vars.diagnostics.type = "string"
contract.inputs = ["mode", "jobs"]
```

Check artifacts against their specifications and repeat after each fix or dismissal.
The default incremental mode compares tracked targets in the working tree directly with the local `main` branch, including staged and unstaged edits.
The `incremental` context reuses results for unchanged file pairs even when `main` moves.
Deleted targets are included when the scan can still discover the pair through an exact path or a stored record.
Pass `--var mode=strict` to check every pair independently of Git.
Use `--var jobs=2` to limit concurrency for the run. The default is 20 Codex sessions at once.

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

```python donna script
#!/usr/bin/env python3
import json
import subprocess
import sys

mode, jobs = sys.argv[1:]
if mode not in ("incremental", "strict"):
    sys.exit("Use mode=incremental or mode=strict.")
if int(jobs) < 1:
    sys.exit("Use a positive number of jobs.")

cache = ".session/inconsistency-check/depmesh"
check = f"{mode}_consistency"
checks = ["mise", "run", "depmesh:cli", "--", "-p", "automation", "--cache-dir", cache, "checks"]
scope = ["--context", mode, "--check", check]
print(f"check: {check}\ncontext: {mode}\ncache directory: {cache}", flush=True)

# Scan the full check so unchanged pairs can carry precedence between changed targets.
if subprocess.run([*checks, "scan", *scope]).returncode:
    sys.exit(1)

selection = ["--selector", "changed_targets", "--match", "target"] if mode == "incremental" else []
result = subprocess.run(
    [*checks, "process", *scope, *selection, "--jobs", jobs, "--launch-window", "5m", "--stop-on", "inconsistent"],
    stdout=subprocess.PIPE, encoding="utf-8",
)
print(result.stdout, end="")
try:
    cells = (json.loads(line) for line in result.stdout.split("\n") if line)
    messages = [cell for cell in cells if cell["type"] != "warning"]
except (ValueError, KeyError, TypeError):
    sys.exit("Invalid Depmesh output")

if result.returncode:
    if messages and all(cell["type"] == "error" and cell.get("code") == "stale_record" for cell in messages):
        sys.exit(20)
    sys.exit(1)

match messages:
    case [{"type": "check_process", "outcome": "completed"}]:
        sys.exit(0)
    case [{"type": "check_process", "outcome": "stopped", "record_ids": [_, *_]}]:
        sys.exit(10)
    case [{"type": "check_process", "outcome": "limited"}]:
        sys.exit(20)
    case [{"type": "check_process", "outcome": "blocked"}]:
        sys.exit(1)
    case _:
        sys.exit("Expected one valid check_process result")
```

## Resolve a Finding

```toml donna
id = "resolve"
kind = "donna.lib.request_action"
```

{{ donna.lib.task_variable("output") | quote("md_fence", "text") }}
{{ donna.lib.task_variable("diagnostics") | quote("md_fence", "text") }}

Use the reported cache directory and context. Read the finding for `record_ids[0]` in the `check_process` result.

```bash
mise run depmesh:cli -- -p llm --cache-dir '<cache>' checks query --context '<context>' --record '<id>'
```

Follow AGENTS.md. Query dependencies for the source and target and inspect the available artifacts in full.
Verify every claim against the source specification.
In incremental mode, use difft to compare the working tree directly with `main` and verify that a change to the target introduced the contradiction.
Include both paths for renames.
In strict mode, pre-existing contradictions count.

- If any claim is valid, fix and verify the issue. Leave the record for the next scan.
- If all claims are invalid or outside scope, journal the reason and dismiss the entire finding with the command below.

```bash
mise run depmesh:cli -- -p llm --cache-dir '<cache>' checks mark consistent --context '<context>' --record '<id>' --report '<explanation>'
```

After a fix or dismissal, choose {{ donna.lib.goto("cycle") }}.
If the report is missing or you cannot resolve the finding, choose {{ donna.lib.goto("blocked") }}.

## Handle Checker Failure

```toml donna
id = "failure"
kind = "donna.lib.request_action"
```

{{ donna.lib.task_variable("output") | quote("md_fence", "text") }}
{{ donna.lib.task_variable("diagnostics") | quote("md_fence", "text") }}

Diagnose the failure under AGENTS.md. Invalid workflow inputs block this run. Report how to correct them.
When an error gives a `record_id` or a `blocked` result lists `record_ids`, inspect the saved records before retrying.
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
